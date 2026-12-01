//! Selected original group admission and thermal-finish algorithms.
//! Evidence: C061/C062 verified private listings. No live hardware caller.
use super::{bringup::ExecutedStatus, intr_table::Diagnostics};
use nv_rs_abi::NvStatus;

pub const GROUP_MODULE: u32 = 0x0e3b_b2f1;
pub const LOCK_MODULE: u32 = 0x0e09_77a7;
pub trait GroupOwner: Diagnostics {
    /// Actual _nv059471rm setup flags, not derived from runtime readiness.
    fn setup_flags(&mut self) -> Result<u32, NvStatus>;
    /// GPU+cac. Original group-size helper re-reads this field.
    fn group_id(&mut self) -> Result<u32, NvStatus>;
    /// _nv031395rm: actual initialized group mask producer.
    fn member_mask(&mut self, group: u32) -> Result<u32, NvStatus>;
    /// Actual initialized group pointer lookup and +c4 byte.
    /// None means confirmed missing group, not unavailable provider.
    fn group_state(&mut self, group: u32) -> Result<Option<u8>, NvStatus>;
    /// Actual _nv059477rm(out,GPU), executed failure or live node+38 mask.
    /// Original dereferences the output on success, so null or stale on
    /// success must be an outer error. No fabricated context.
    fn thread_mask(&mut self) -> Result<Result<u32, NvStatus>, NvStatus>;
}
fn assertion(owner: &mut impl Diagnostics, module: u32, line: u32) {
    owner.print(module, line, None);
    owner.assert_failed(line);
}

/// Actual manager group lookup and the direct _nv031338rm mask leaf.
/// The caller supplies the initialized manager, not a physical GPU count.
pub trait MemberMaskOwner: Diagnostics {
    type Group: Copy;
    fn find_group(&mut self, group: u32) -> Result<Option<Self::Group>, NvStatus>;
    fn read_member_mask(&mut self, group: Self::Group) -> Result<u32, NvStatus>;
    /// _nv047868rm(GROUP_MODULE,0x2cf1000,group), distinct from print().
    fn report_missing_group(&mut self, group: u32) -> Result<(), NvStatus>;
}

/// _nv031395rm: invalid or absent groups log and return zero. Unavailable
/// graph, mask leaf or report transport is an outer error, not absence.
pub fn member_mask(owner: &mut impl MemberMaskOwner, group: u32) -> Result<u32, NvStatus> {
    let found = if group > 31 {
        assertion(owner, GROUP_MODULE, 0xe5e);
        None
    } else {
        owner.find_group(group)?
    };
    match found {
        Some(object) => owner.read_member_mask(object),
        None => {
            owner.report_missing_group(group)?;
            Ok(0)
        }
    }
}

/// _nv060498rm: selects the actual per-instance object and exactly one
/// of two lower handlers. Neither return is consumed by the traversal.
pub trait Source25Owner {
    type Object: Copy;
    fn canonical_instance(&mut self) -> Result<u32, NvStatus>;
    /// Actual _nv000672rm[instance]. Missing/stale object is outer Err.
    fn source25_object(&mut self, instance: u32) -> Result<Self::Object, NvStatus>;
    fn flag_238(&mut self, object: Self::Object) -> Result<u8, NvStatus>;
    fn call_060504(&mut self, object: Self::Object) -> Result<ExecutedStatus, NvStatus>;
    fn call_060505(&mut self, object: Self::Object) -> Result<ExecutedStatus, NvStatus>;
}
pub fn finish_25(owner: &mut impl Source25Owner) -> Result<(), NvStatus> {
    let instance = owner.canonical_instance()?;
    // Original raw access has no bounds check. Typed provider rejects
    // invalid instance before indexing a 32-entry manager table.
    if instance >= 32 { return Err(NvStatus(0x40)); }
    let object = owner.source25_object(instance)?;
    if owner.flag_238(object)? != 0 {
        let _ = owner.call_060504(object)?;
    } else {
        let _ = owner.call_060505(object)?;
    }
    Ok(())
}

/// _nv031447rm. Invalid group diagnostics precede the actual mask lookup;
/// zero mask also diagnoses. Never substitute system GPU count.
pub fn group_size(owner: &mut impl GroupOwner) -> Result<u32, NvStatus> {
    let group = owner.group_id()?;
    if group > 31 {
        assertion(owner, GROUP_MODULE, 0x87c);
    }
    let mask = owner.member_mask(group)?;
    if mask == 0 {
        assertion(owner, GROUP_MODULE, 0x8a3);
    }
    Ok(mask.count_ones())
}

/// _nv031391rm (also called by _nv031390rm with no supplied thread node).
/// A supplied mask is borrowed from the actual current node by the caller.
/// Original diagnostic lock-state byte is not a checked lock ownership receipt.
pub fn lock_state(
    owner: &mut impl GroupOwner,
    supplied_mask: Option<u32>,
) -> Result<u8, NvStatus> {
    let flags = owner.setup_flags()?;
    let group = owner.group_id()?;
    if group_size(owner)? <= 1 {
        return Ok(0);
    }
    let state = if group > 31 {
        assertion(owner, GROUP_MODULE, 0xe5e);
        None
    } else {
        owner.group_state(group)?
    };
    let Some(state) = state else {
        assertion(owner, LOCK_MODULE, 0xc92);
        return Ok(0);
    };
    if flags & 4 == 0 {
        return Ok(state);
    }
    let mask = match supplied_mask {
        Some(mask) => mask,
        None => match owner.thread_mask()? {
            Ok(mask) => mask,
            Err(_) => return Ok(state),
        },
    };
    Ok(u8::from(mask & (1u32 << (group & 31)) != 0))
}

/// Original _nv054098rm selection, with actual identity/owner provider.
/// Zero mask returns false without reading the identity. Executed identity
/// failures use the original zero output, but outer unavailability is an error.
/// This is a diagnostic predicate only; it cannot grant checked ownership.
pub trait LockMaskOwner: Diagnostics {
    /// Actual initialized manager+0xa70+4*instance; valid index only.
    fn instance_mask(&mut self, instance: u32) -> Result<u32, NvStatus>;
    fn identity(&mut self) -> Result<(ExecutedStatus, u64), NvStatus>;
    fn owner_id(&mut self, index: u8) -> Result<u64, NvStatus>;
}
pub fn context_allowed(owner: &mut impl LockMaskOwner, instance: u32) -> Result<u8, NvStatus> {
    if instance > 31 {
        assertion(owner, GROUP_MODULE, 0xf41);
        return Ok(0);
    }
    let mut mask = owner.instance_mask(instance)?;
    if mask == 0 { return Ok(0); }
    let (status, identity) = owner.identity()?;
    let identity = if status.status() == NvStatus::OK { identity } else { 0 };
    while mask != 0 {
        let index = mask.trailing_zeros();
        if owner.owner_id(index as u8)? != identity { return Ok(0); }
        mask &= mask - 1;
    }
    Ok(1)
}

/// _nv037695rm selected thermal-finish sequence. The actual initialized
/// GPU/controller supplies every operation. No generic PMC ack or default
/// success. The caller retains the original context provider across errors.
pub trait ThermalOwner {
    type Context: Copy;
    /// _nv054118rm(GPU): original returns zero after optional per-instance
    /// lock acquisition. A checked provider may retain its own lock token.
    fn enter_054118(&mut self) -> Result<Self::Context, NvStatus>;
    /// Actual Intr+1680 bit0, not a hardware register bit.
    fn clear_1680_bit0(&mut self) -> Result<(), NvStatus>;
    fn flag_3f4(&mut self) -> Result<u8, NvStatus>;
    /// Intr+250(GPU, Intr, 1, 0). Executed return ignored.
    fn call_250(&mut self) -> Result<ExecutedStatus, NvStatus>;
    /// Intr+348(GPU, Intr, &Intr+1688, 0). Actual retained field.
    fn call_348(&mut self) -> Result<ExecutedStatus, NvStatus>;
    fn flag_16cc(&mut self) -> Result<u8, NvStatus>;
    fn value_16b8(&mut self) -> Result<u32, NvStatus>;
    /// Intr+398(GPU, Intr, value, 0). Executed return ignored.
    fn call_398(&mut self, value: u32) -> Result<ExecutedStatus, NvStatus>;
    /// _nv054119rm(GPU): original ignores saved token and re-reads the
    /// per-instance lock pointer. Checked owner must release the same
    /// retained lock, not a changed pointer. Outer failure retains obligation.
    fn restore_054119(&mut self, context: Self::Context) -> Result<(), NvStatus>;
}
pub fn finish_thermal(owner: &mut impl ThermalOwner) -> Result<(), NvStatus> {
    let context = owner.enter_054118()?;
    let result = (|| {
        owner.clear_1680_bit0()?;
        if owner.flag_3f4()? != 0 { let _ = owner.call_250()?; }
        let _ = owner.call_348()?;
        let value = if owner.flag_16cc()? != 0 { owner.value_16b8()? } else { 0 };
        let _ = owner.call_398(value)?;
        Ok(())
    })();
    // Original has no unavailable-provider ABI. Attempt mandatory restore
    // even on outer failure, preserve first failure and require actual
    // provider to retain any failed restoration for explicit recovery.
    let restored = owner.restore_054119(context);
    result.and(restored)
}

#[cfg(test)]
#[path = "stall_aux_tests.rs"]
mod tests;
