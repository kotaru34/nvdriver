//! Selected source25 queue/status algorithms, original 580.178.04.
//! C064 private listings _nv060504rm/_nv060505rm. No live caller.
//! No assertion that this queue is an ordinary FIFO runlist or fault ring.
use super::{bringup::ExecutedStatus, intr_table::Diagnostics};
use nv_rs_abi::NvStatus;

pub const RECORDS: u32 = 102;
pub const RECORD_BYTES: u32 = 40;
pub const MODULE: u32 = 0x0e61_c054;
const INVALID: NvStatus = NvStatus(0x40);
const STATUS: u32 = 0x28;
const PUT: u32 = 0x38;
const GET: u32 = 0x3c;

/// Original routing precedence: GPU+4de7, else GPU+5400 and nonnull
/// GPU+5408 mirror pointer, else the 0x8f000 register window.
/// Mirror writes are stores, NOT emulated W1C. Actual transport handles
/// memory ordering and retains backing across each operation.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct Routing<M> {
    pub alternate_4de7: bool,
    pub mirror_5400: bool,
    pub mirror_5408: Option<M>,
}
pub trait Owner: Diagnostics {
    type Mirror: Copy;
    fn routing(&mut self) -> Result<Routing<Self::Mirror>, NvStatus>;
    fn reg_read(&mut self, offset: u32) -> Result<u32, NvStatus>;
    fn reg_write(&mut self, offset: u32, value: u32) -> Result<(), NvStatus>;
    fn mirror_read(&mut self, mirror: Self::Mirror, offset: u32) -> Result<u32, NvStatus>;
    fn mirror_write(&mut self, mirror: Self::Mirror, offset: u32, value: u32) -> Result<(), NvStatus>;
    /// Actual object+238: nonzero uses coherent indexed GET/PUT,
    /// zero uses byte offsets through the selected access route.
    fn indexed_queue(&mut self) -> Result<bool, NvStatus>;
    fn indexed_get(&mut self) -> Result<u32, NvStatus>;
    fn indexed_put(&mut self) -> Result<u32, NvStatus>;
    fn publish_indexed_get(&mut self, index: u32) -> Result<(), NvStatus>;
    /// Actual retained software fields object+20 and +24.
    fn store_get(&mut self, index: u32) -> Result<(), NvStatus>;
    fn load_get(&mut self) -> Result<u32, NvStatus>;
    fn store_put(&mut self, index: u32) -> Result<(), NvStatus>;
    /// Word +0xc of the actual 40-byte record at object+8+40*index.
    fn record_kind(&mut self, index: u32) -> Result<u32, NvStatus>;
    fn call_060500(&mut self, index: u32) -> Result<ExecutedStatus, NvStatus>;
    fn call_060502(&mut self, index: u32) -> Result<ExecutedStatus, NvStatus>;
    fn call_060503(&mut self) -> Result<ExecutedStatus, NvStatus>;
    /// _nv049781rm(GPU, local .text+0xe5040, object+118->+90, 0x1001).
    fn call_049781(&mut self) -> Result<ExecutedStatus, NvStatus>;
    fn call_060499(&mut self) -> Result<ExecutedStatus, NvStatus>;
    /// Copy object+118->+ac to actual GPU+53b8.
    fn copy_53b8(&mut self) -> Result<(), NvStatus>;
    fn call_060501(&mut self) -> Result<ExecutedStatus, NvStatus>;
    fn call_034325(&mut self) -> Result<ExecutedStatus, NvStatus>;
}
fn read<O: Owner>(owner: &mut O, offset: u32) -> Result<u32, NvStatus> {
    let r = owner.routing()?;
    if r.alternate_4de7 { return owner.reg_read(0xf000 + offset); }
    if r.mirror_5400 {
        if let Some(m) = r.mirror_5408 { return owner.mirror_read(m, offset); }
    }
    owner.reg_read(0x8f000 + offset)
}
fn write<O: Owner>(owner: &mut O, offset: u32, value: u32) -> Result<(), NvStatus> {
    let r = owner.routing()?;
    if r.alternate_4de7 { return owner.reg_write(0xf000 + offset, value); }
    if r.mirror_5400 {
        if let Some(m) = r.mirror_5408 { return owner.mirror_write(m, offset, value); }
    }
    owner.reg_write(0x8f000 + offset, value)
}
fn callback(owner: &mut impl Owner) -> Result<(), NvStatus> {
    let status = owner.call_049781()?.status();
    if status != NvStatus::OK { owner.print(MODULE, 0x227, Some(status.0)); }
    Ok(())
}
fn handle_record(owner: &mut impl Owner, index: u32, kind: u32) -> Result<(), NvStatus> {
    match kind & 0xf {
        0 => { let _ = owner.call_060500(index)?; }
        1 => match kind >> 16 {
            0 => { let _ = owner.call_060502(index)?; }
            3 => { let _ = owner.call_060503()?; }
            4 => callback(owner)?,
            5 => { let _ = owner.call_060499()?; }
            6 => owner.copy_53b8()?,
            7 => { let _ = owner.call_060501()?; }
            8 => { let _ = owner.call_034325()?; }
            _ => owner.print(MODULE, 0x300, Some(kind >> 16)),
        },
        _ => {}
    }
    Ok(())
}
fn checked_index(index: u32) -> Result<u32, NvStatus> {
    if index < RECORDS { Ok(index) } else { Err(INVALID) }
}
fn check_mode(owner: &mut impl Owner, indexed: bool) -> Result<(), NvStatus> {
    if owner.indexed_queue()? == indexed { Ok(()) } else { Err(INVALID) }
}
/// Selected stable backing _nv060504rm. The original dynamically switches
/// backing when +238 changes; checked path intentionally refuses such a
/// transition until the real backing lifetime is established. Nonzero
/// executed callbacks still advance the original cursor. Outer errors stop
/// before subsequent work; owner MUST retain partial effects, and must not
/// blindly replay a record after an uncertain publish or callback.
/// Budget bounds a continuously advancing producer; exhaustion is NOT
/// completion. No allocation, no DMA barriers invented by this core.
pub fn drain(owner: &mut impl Owner, mut budget: u32) -> Result<(), NvStatus> {
    let indexed = owner.indexed_queue()?;
    let get = if indexed { owner.indexed_get()? } else { read(owner, GET)? / RECORD_BYTES };
    owner.store_get(get)?;
    check_mode(owner, indexed)?;
    loop {
        let put = if indexed { owner.indexed_put()? } else { read(owner, PUT)? / RECORD_BYTES };
        owner.store_put(put)?;
        check_mode(owner, indexed)?;
        let get = checked_index(owner.load_get()?)?;
        let put = checked_index(put)?;
        if get == put { return Ok(()); }
        if budget == 0 { return Err(INVALID); }
        budget -= 1;
        let kind = owner.record_kind(get)?;
        handle_record(owner, get, kind)?;
        check_mode(owner, indexed)?;
        // Original reloads software GET after the handler.
        let next = (checked_index(owner.load_get()?)? + 1) % RECORDS;
        owner.store_get(next)?;
        if indexed { owner.publish_indexed_get(next)?; }
        else { write(owner, GET, next * RECORD_BYTES)?; }
        check_mode(owner, indexed)?;
    }
}
/// _nv060505rm. Snapshot status exactly once, then handle and acknowledge
/// each selected bit in original order. Route is re-read for EACH write.
/// Checked drain failure deliberately prevents acknowledging bit0x10.
/// No overall interrupt retirement or actual hardware readiness receipt.
pub fn service_status(owner: &mut impl Owner, queue_budget: u32) -> Result<(), NvStatus> {
    let bits = read(owner, STATUS)?;
    for bit in [0x10, 0x40, 0x80, 0x100, 0x200] {
        if bits & bit == 0 { continue; }
        match bit {
            0x10 => drain(owner, queue_budget)?,
            0x40 => { let _ = owner.call_060503()?; }
            0x80 => callback(owner)?,
            0x100 => { let _ = owner.call_060499()?; }
            0x200 => owner.copy_53b8()?,
            _ => unreachable!(),
        }
        write(owner, STATUS, bit)?;
    }
    Ok(())
}
#[cfg(test)]
#[path = "source25_tests.rs"]
mod tests;
