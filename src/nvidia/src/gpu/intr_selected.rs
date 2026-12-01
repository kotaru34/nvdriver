//! Selected Intr helpers recovered from C068, original 580.178.04.
//! No live caller, pointer casts or initialized graph inferred from identity.
use super::{bringup::ExecutedStatus, gv100::stall_routes::{Engine, Engines},
    intr_table::Diagnostics};
use nv_rs_abi::NvStatus;

/// _nv030645rm traverses GPU+1e68+8*one_based_index for indices 1..=0xbb.
/// It advances the caller's cursor before the cast and returns the
/// adjusted interface, NOT the uncast child or the numeric slot.
pub trait ChildOwner {
    type Child: Copy;
    type Interface: Copy;
    fn child_at(&mut self, one_based_index: u32) -> Result<Option<Self::Child>, NvStatus>;
    /// Actual _nv049082rm(child, class). None only for confirmed absence.
    fn cast(&mut self, child: Self::Child, class: u32) -> Result<Option<Self::Interface>, NvStatus>;
}
pub fn next_child<O: ChildOwner>(owner: &mut O, cursor: &mut u32, class: u32)
    -> Result<Option<O::Interface>, NvStatus>
{
    while *cursor <= 0xba {
        *cursor += 1;
        if let Some(child) = owner.child_at(*cursor)? {
            if let Some(interface) = owner.cast(child, class)? {
                return Ok(Some(interface));
            }
        }
    }
    Ok(None)
}
pub const INTR_SERVICE_CLASS: u32 = 0x2271cc;

/// The verified binder selector profile. This is only a selection
/// check, NOT a construction, live object or hardware readiness receipt.
pub struct Profile { _private: () }
impl Profile {
    pub fn select(architecture_word: u16, runtime_word: u16) -> Result<Self, NvStatus> {
        if (architecture_word, runtime_word) == (0x23, 2) {
            Ok(Self { _private: () })
        } else { Err(NvStatus::NOT_SUPPORTED) }
    }
    /// _nv037700rm does not read or modify the mask.
    pub fn before_388(&self, _: &Engines) -> u8 { 0 }
    /// _nv037683rm.
    pub fn query_390(&self) -> u32 { 0 }
    /// _nv037698rm.
    pub fn after_1c8(&self) -> ExecutedStatus { ExecutedStatus::completed(NvStatus(0x56)) }
    /// _nv037761rm; caller ignores executed status.
    pub fn before_3d0(&self) -> ExecutedStatus { ExecutedStatus::completed(NvStatus(0x56)) }
    /// _nv037744rm. Void; never infer executed EAX success.
    pub fn call_250(&self) {}
    /// _nv037726rm and _nv037723rm. Void.
    pub fn route_2e0(&self) {}
    pub fn route_2e8(&self) {}
}

/// _nv037553rm takes a snapshot of GPU+1f60 BEFORE common augment.
/// The provider must keep the original object alive across callbacks.
/// Selected direct wrapper uses flag=1, key=0, context=None.
pub trait AugmentOwner {
    type Timer: Copy;
    type Context: Copy;
    fn timer_1f60(&mut self) -> Result<Option<Self::Timer>, NvStatus>;
    fn common_037552(&mut self, pending: &mut Engines, flag: u8, key: u16,
        context: Option<Self::Context>) -> Result<(), NvStatus>;
    /// Actual timer+1b0 writes a dword to output. Executed status is
    /// ignored by original. Unwritten output must be an outer error.
    fn timer_1b0(&mut self, timer: Self::Timer, context: Option<Self::Context>)
        -> Result<u32, NvStatus>;
    /// Historical name retained for callers. C070 recovered the actual
    /// GMMU-backed source0x2e pending helper in intr_pending::hub.
    fn thermal_037568(&mut self, pending: &mut Engines, context: Option<Self::Context>)
        -> Result<(), NvStatus>;
}
pub fn augment<O: AugmentOwner>(owner: &mut O, pending: &mut Engines,
    flag: u8, key: u16, context: Option<O::Context>) -> Result<(), NvStatus>
{
    let timer = owner.timer_1f60()?;
    owner.common_037552(pending, flag, key, context)?;
    if flag != 0 || key == 1 {
        if let Some(timer) = timer {
            if owner.timer_1b0(timer, context)? != 0 {
                pending.insert(Engine::new(1)?);
            }
        }
    }
    if flag != 0 || key == 0x2e {
        owner.thermal_037568(pending, context)?;
    }
    Ok(())
}

/// Selected thermal/state helpers. All writes are controller software
/// fields, not MMIO; the actual lower update and slot148 remain mandatory.
pub trait ThermalUpdateOwner: Diagnostics {
    type Context: Copy;
    fn encode_037523(&mut self, mask: &Engines) -> Result<u32, NvStatus>;
    fn store_1684(&mut self, value: u32) -> Result<(), NvStatus>;
    fn store_16bc(&mut self, value: u32) -> Result<(), NvStatus>;
    /// Intr+148(GPU, Intr, value, &Intr+16c0, &Intr+16c4).
    fn slot_148(&mut self, value: u32) -> Result<(), NvStatus>;
    /// _nv013845rm, recovered in C070 intr_pending::update_enables.
    /// A real owner must bind that algorithm to its actual state/accessors.
    fn update_7a07f0(&mut self, context: Option<Self::Context>) -> Result<(), NvStatus>;
    fn value_16d0(&mut self) -> Result<u32, NvStatus>;
    /// Clear both table-ready bytes after the update.
    fn clear_3f8_3f9(&mut self) -> Result<(), NvStatus>;
}
/// _nv037760rm uses all/empty short circuits before route encoding.
pub fn update_mask<O: ThermalUpdateOwner>(owner: &mut O, mask: &Engines,
    context: Option<O::Context>) -> Result<ExecutedStatus, NvStatus>
{
    let all = (0..0xb3).all(|key| mask.contains(Engine::new(key).expect("valid engine")));
    let value = if all { u32::MAX } else if mask.is_empty() { 0 }
        else { owner.encode_037523(mask)? };
    owner.store_1684(value)?;
    owner.update_7a07f0(context)?;
    Ok(ExecutedStatus::completed(NvStatus::OK))
}
/// _nv037753rm: out-of-range value diagnoses but does not stop.
pub fn update_mode<O: ThermalUpdateOwner>(owner: &mut O, value: u32,
    context: Option<O::Context>) -> Result<(), NvStatus>
{
    if value > 3 {
        owner.print(0xeb7b467, 0x63, None);
        owner.assert_failed(0x63);
    }
    owner.store_16bc(value)?;
    owner.slot_148(value)?;
    owner.update_7a07f0(context)
}
/// _nv037770rm, slot100 of the same selected profile.
pub fn reset_table_ready<O: ThermalUpdateOwner>(owner: &mut O) -> Result<ExecutedStatus, NvStatus> {
    let value = owner.value_16d0()?;
    update_mode(owner, value, None)?;
    owner.clear_3f8_3f9()?;
    Ok(ExecutedStatus::completed(NvStatus::OK))
}
#[cfg(test)]
#[path = "intr_selected_tests.rs"]
mod tests;
