//! Selected common pending and interrupt-enable helpers, original 580.178.04.
//! No initialized provider or live caller. C069 private listing evidence.
use super::{gv100::stall_routes::{Engine, Engines}, bringup::ExecutedStatus};
use core::sync::atomic::{AtomicU32, Ordering};
use nv_rs_abi::NvStatus;

/// _nv037552rm. Objects are sampled before the first callback and retained
/// by the provider. The graphics array is read one slot at a time later.
pub trait CommonOwner {
    type Display: Copy;
    type Manager: Copy;
    type Graphics: Copy;
    type Context: Copy;
    fn display_1f58(&mut self) -> Result<Option<Self::Display>, NvStatus>;
    fn manager_1fd0(&mut self) -> Result<Option<Self::Manager>, NvStatus>;
    fn flag_e00(&mut self) -> Result<u8, NvStatus>;
    fn pending_060463(&mut self, context: Option<Self::Context>) -> Result<u8, NvStatus>;
    fn display_304(&mut self, display: Self::Display) -> Result<u32, NvStatus>;
    fn display_21b(&mut self, display: Self::Display) -> Result<u8, NvStatus>;
    /// Raw AX, interpreted as signed16 by the original.
    fn graphics_count_027520(&mut self, manager: Self::Manager) -> Result<u16, NvStatus>;
    fn graphics_2018(&mut self, index: u8) -> Result<Option<Self::Graphics>, NvStatus>;
    fn graphics_1aa(&mut self, graphics: Self::Graphics) -> Result<u8, NvStatus>;
    fn pending_027613(&mut self, graphics: Self::Graphics) -> Result<u8, NvStatus>;
}
pub fn common<O: CommonOwner>(owner: &mut O, pending: &mut Engines,
    flag: u8, key: u16, context: Option<O::Context>) -> Result<(), NvStatus>
{
    let display = owner.display_1f58()?;
    let manager = owner.manager_1fd0()?;
    if (flag != 0 || key == 0x25) && owner.flag_e00()? != 0
        && owner.pending_060463(context)? != 0
    { pending.insert(Engine::new(0x25)?); }
    if let Some(display) = display {
        if owner.display_304(display)? != 0 {
            pending.insert(Engine::new(if owner.display_21b(display)? != 0 { 0xb1 } else { 2 })?);
        }
    }
    if let Some(manager) = manager {
        if (owner.graphics_count_027520(manager)? as i16) > 0 {
            for index in 0..8 {
                if let Some(graphics) = owner.graphics_2018(index)? {
                    if owner.graphics_1aa(graphics)? != 0 && owner.pending_027613(graphics)? != 0 {
                        pending.insert(Engine::new(0x9c + u16::from(index))?);
                    }
                }
            }
        }
    }
    Ok(())
}

/// _nv037568rm. The retained GMMU counter is not consumed, cleared,
/// synthesized from a hardware register, or equated to _nv040793rm.
pub trait HubOwner {
    type Gmmu: Copy;
    type Context: Copy;
    fn flag_967(&mut self) -> Result<u8, NvStatus>;
    fn gmmu_1f90(&mut self) -> Result<Option<Self::Gmmu>, NvStatus>;
    /// Intr+3c0, selected _nv037569rm, may modify the bitvector.
    fn augment_3c0(&mut self, pending: &mut Engines, context: Option<Self::Context>)
        -> Result<ExecutedStatus, NvStatus>;
    /// Actual _nv040792rm(GMMU,0), retained atomic word.
    fn counter_040792(&mut self, gmmu: Self::Gmmu) -> Result<&AtomicU32, NvStatus>;
}
pub fn hub<O: HubOwner>(owner: &mut O, pending: &mut Engines,
    context: Option<O::Context>) -> Result<(), NvStatus>
{
    let flag = owner.flag_967()?;
    let gmmu = owner.gmmu_1f90()?;
    if flag != 0 { return Ok(()); }
    let Some(gmmu) = gmmu else { return Ok(()); };
    let _ = owner.augment_3c0(pending, context)?;
    let engine = Engine::new(0x2e)?;
    if !pending.contains(engine) {
        // Original same-value locked cmpxchg loop. A seqcst fetch_or(0)
        // has the same atomic observable read/unchanged-value effect;
        // it does not invent an acknowledgement or a counter reset.
        let sampled = owner.counter_040792(gmmu)?.fetch_or(0, Ordering::SeqCst);
        if sampled != 0 { pending.insert(engine); }
    }
    Ok(())
}

/// _nv013845rm: use actual retained software fields and mandatory lower
/// slot3b8. This helper is not a generic mask/ack operation. The owner
/// must serialize actual IRQ writers and retain partial write failures.
pub trait EnableOwner {
    type Context: Copy;
    fn mode_69e4(&mut self) -> Result<u32, NvStatus>;
    /// Intr+1684,+16c0,+16c4,+16bc (in that original read order).
    fn enable_fields(&mut self) -> Result<(u32,u32,u32,u32), NvStatus>;
    fn adjust_3b8(&mut self, mode: u32, clear: &mut u32, set: &mut u32,
        context: Option<Self::Context>) -> Result<ExecutedStatus, NvStatus>;
    fn owned_dec(&mut self) -> Result<u32, NvStatus>;
    fn flag_e00(&mut self) -> Result<u8, NvStatus>;
    fn flag_4de7(&mut self) -> Result<u8, NvStatus>;
    /// _nv060515rm(GPU,0x60,set,context), not a direct PMC write.
    fn alternate_060515(&mut self, set: u32, context: Option<Self::Context>)
        -> Result<ExecutedStatus, NvStatus>;
    /// Actual accessor _nv053912rm; checked access failure is outer Err.
    fn write_enable(&mut self, offset: u32, bits: u32, context: Option<Self::Context>)
        -> Result<(), NvStatus>;
}
pub fn update_enables<O: EnableOwner>(owner: &mut O, context: Option<O::Context>)
    -> Result<(), NvStatus>
{
    if owner.mode_69e4()? == 3 { return Ok(()); }
    let (mask, base_set, base_clear, mode) = owner.enable_fields()?;
    let mut set = base_set & mask;
    let mut clear = base_clear | !mask;
    let _ = owner.adjust_3b8(mode, &mut clear, &mut set, context)?;
    let owned = owner.owned_dec()?;
    set &= owned;
    clear &= owned;
    if owner.flag_e00()? != 0 && owner.flag_4de7()? == 0 {
        let _ = owner.alternate_060515(set, context)?;
    } else {
        owner.write_enable(0x180, clear, context)?;
        owner.write_enable(0x160, set, context)?;
    }
    Ok(())
}
#[cfg(test)]
#[path = "intr_pending_tests.rs"]
mod tests;
