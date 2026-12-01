//! Selected _nv013844rm ordered stall traversal, 580.178.04.
//! Source: verified C055 listing; not a live interrupt provider.
//! The caller retains the actual controller table, all handlers, and the
//! original shared diagnostic domain across the pass. No reentrant traversal
//! or simultaneous mutation of those objects while the borrows are active.
use super::{
    bringup::ExecutedStatus,
    gv100::stall_routes::{Engine, Engines},
    intr_table::Diagnostics,
    stall_dispatch::{MODULE, SOURCE_COUNT},
};
use nv_rs_abi::NvStatus;

/// Semantic fields of the 12-byte original diagnostic row, not SourceStats.
/// The ledger is shared across GPUs in the original, not a per-IRQ epoch.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct ErrorRow {
    pub count: u32,
    pub status: u32,
    pub generation: u32,
}
pub struct Ledger {
    pub generation: u32,
    pub rows: [ErrorRow; SOURCE_COUNT],
}
impl Ledger {
    pub const fn new(generation: u32) -> Self {
        Self {
            generation,
            rows: [ErrorRow { count: 0, status: 0, generation: 0 }; SOURCE_COUNT],
        }
    }
}

/// Read from the actual GPU, not from readiness inferred from probe identity.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Connection {
    pub attached_915: u8,
    pub reset_917: u8,
    pub reset_918: u16,
    pub reset_926: u8,
}
impl Connection {
    pub fn connected(self) -> bool {
        self.attached_915 != 0 && self.reset_918 == 0
            && self.reset_917 == 0 && self.reset_926 == 0
    }
}

pub trait Owner: Diagnostics {
    /// _nv060224rm(Intr+430). True means actual empty registered vector.
    fn table_empty(&mut self) -> Result<bool, NvStatus>;
    /// Intr+388(GPU, Intr, selected), raw AL.
    fn before_388(&mut self, selected: &Engines) -> Result<u8, NvStatus>;
    fn flag_97b(&mut self) -> Result<bool, NvStatus>;
    fn has_4370(&mut self) -> Result<bool, NvStatus>;
    /// Intr+3d0(GPU, Intr, 1); return value is not consumed.
    fn before_3d0(&mut self) -> Result<(), NvStatus>;
    /// Intr+390(GPU, Intr), raw EAX.
    fn query_390(&mut self) -> Result<u32, NvStatus>;
    /// _nv031550rm(GPU,0x28), write EAX to returned node+30, then
    /// _nv031549rm(GPU,0x28). Must perform actual acquire/write/release,
    /// retain failed ownership and not substitute a synthetic node.
    fn publish_node_28(&mut self, value: u32) -> Result<(), NvStatus>;
    /// Actual ordered vector length AFTER pre callbacks. The provider
    /// preserves the iterator's stable extent and order across source calls.
    fn table_len(&mut self) -> Result<usize, NvStatus>;
    fn connection(&mut self) -> Result<Connection, NvStatus>;
    /// Actual vector row key; repeated keys must remain repeated. Checked
    /// typed engine domain only; invalid raw IDs are not silently skipped.
    fn table_engine(&mut self, index: usize) -> Result<Engine, NvStatus>;
    /// Actual C057 source leaf using retained handler/timing row. Return
    /// executed status and raw admission byte; outer Err != executed error.
    fn dispatch(&mut self, engine: Engine, admitted: &mut u8) -> Result<ExecutedStatus, NvStatus>;
    /// Actual Intr+1678; read when original compares the repeated count and
    /// again for its final threshold diagnostic.
    fn error_limit(&mut self) -> Result<u32, NvStatus>;
    fn flag_e00(&mut self) -> Result<bool, NvStatus>;
    /// _nv060498rm(GPU), no result consumed.
    fn finish_25(&mut self) -> Result<(), NvStatus>;
    /// Intr+1c8(GPU, Intr), executed status.
    fn after_1c8(&mut self) -> Result<ExecutedStatus, NvStatus>;
    fn flag_3f6(&mut self) -> Result<bool, NvStatus>;
    /// Local original helper .text+0x799ac0(GPU, Intr). Body/provider
    /// remains mandatory, no claim of equivalent thermal acknowledgement.
    fn finish_thermal(&mut self) -> Result<(), NvStatus>;
}

fn update_node(owner: &mut impl Owner) -> Result<(), NvStatus> {
    let value = owner.query_390()?;
    owner.publish_node_28(value)
}

/// Returns the original low-byte boolean, not completion of deferred work.
/// Empty selection or disconnected GPU returns zero, including disconnect
/// after a prior executed failure. Provider access errors remain outer Err.
/// All already executed side effects and diagnostics remain with the owner.
pub fn traverse(
    owner: &mut impl Owner,
    selected: &Engines,
    ledger: &mut Ledger,
) -> Result<u8, NvStatus> {
    traverse_with(owner, selected, ledger, |owner, engine, admitted| {
        owner.dispatch(engine, admitted)
    })
}

/// Composition seam: the same ordered algorithm can directly invoke the
/// selected source leaf with the retained timing array, rather than a
/// provider's duplicate implementation of source dispatch.
pub(super) fn traverse_with<O: Owner>(
    owner: &mut O,
    selected: &Engines,
    ledger: &mut Ledger,
    mut dispatch: impl FnMut(&mut O, Engine, &mut u8) -> Result<ExecutedStatus, NvStatus>,
) -> Result<u8, NvStatus> {
    if selected.is_empty() {
        return Ok(0);
    }
    if owner.table_empty()? {
        owner.print(MODULE, 0x539, None);
        owner.assert_failed(0x539);
        owner.print(MODULE, 0x600, Some(0x40));
        owner.assert_status(NvStatus(0x40), 0x600);
        return Ok(0);
    }
    let before = owner.before_388(selected)? != 0;
    if before {
        if owner.flag_97b()? {
            owner.before_3d0()?;
        } else if owner.has_4370()? {
            update_node(owner)?;
        }
    }
    let len = owner.table_len()?;
    let mut any_error = false;
    let mut over_limit = false;
    for index in 0..len {
        if !owner.connection()?.connected() {
            return Ok(0);
        }
        let engine = owner.table_engine(index)?;
        if !selected.contains(engine) {
            continue;
        }
        let mut admitted = 0;
        let status = dispatch(owner, engine, &mut admitted)?.status().0;
        if admitted == 0 {
            continue;
        }
        let row = &mut ledger.rows[usize::from(engine.index())];
        if status != 0 {
            if row.generation != ledger.generation {
                row.generation = ledger.generation;
                row.count = 0;
            } else if row.status == status {
                row.count = row.count.wrapping_add(1);
                if row.count > owner.error_limit()? {
                    owner.print(MODULE, 0x650, Some(u32::from(engine.index())));
                    owner.print(MODULE, 0x654, None);
                    owner.assert_failed(0x654);
                    over_limit = true;
                }
            }
        }
        // A success or changed error status does NOT reset count/generation.
        row.status = status;
        any_error |= status != 0;
    }
    if owner.flag_e00()? && selected.contains(Engine::new(0x25)?) {
        owner.finish_25()?;
    }
    if before {
        // Original re-reads both gates; do not cache pre-phase values.
        if owner.flag_97b()? {
            let status = owner.after_1c8()?.status();
            if status != NvStatus::OK {
                owner.print(MODULE, 0x671, Some(status.0));
                owner.assert_status(status, 0x671);
            }
        } else if owner.has_4370()? {
            update_node(owner)?;
        }
    }
    if (selected.contains(Engine::new(2)?) || selected.contains(Engine::new(0xb1)?))
        && owner.flag_3f6()?
    {
        owner.finish_thermal()?;
    }
    if over_limit {
        let limit = owner.error_limit()?;
        owner.print(MODULE, 0x687, Some(limit));
        return Ok(0);
    }
    Ok(u8::from(any_error))
}

#[cfg(test)]
#[path = "stall_traversal_tests.rs"]
mod tests;
