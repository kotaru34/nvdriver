//! Selected _nv013843rm interrupt context admission.
//! C055 original body, C058 partial oracle, C059 corrected rollover address.
//! No live caller, actual context-slot provider or new runtime admission.
use super::{
    intr_table::Diagnostics,
    stall_dispatch::MODULE,
    stall_traversal::{Connection, ErrorRow, Ledger},
};
use nv_rs_abi::NvStatus;

pub trait Owner: Diagnostics {
    type Context: Copy;
    /// _nv031390rm(GPU), raw low byte; the actual current lock state.
    fn lock_state(&mut self) -> Result<u8, NvStatus>;
    /// GPU+0xc9c, only read when lock_state is nonzero.
    fn instance(&mut self) -> Result<u32, NvStatus>;
    /// _nv054098rm(instance), raw low byte.
    fn context_allowed(&mut self, instance: u32) -> Result<u8, NvStatus>;
    /// _nv053907rm(GPU+0x4120,0,0,0,0), actual master read.
    fn master_register(&mut self) -> Result<u32, NvStatus>;
    /// Actual current GPU flags after master read. Typed, nonnull GPU only.
    fn connection(&mut self) -> Result<Connection, NvStatus>;
    /// _nv054076rm(out, NULL). On executed error no context is acquired;
    /// on outer provider error owner must retain any partial transition.
    /// No default context token and no inference from Linux task identity.
    fn enter_null_context(&mut self) -> Result<Result<Self::Context, NvStatus>, NvStatus>;
}

/// Exact selected entry policy: failed lock-context predicate and all-ones
/// master read are original diagnostics, not admission rejection. Transport
/// failures (outer Err) are separate and do not advance the ledger. Caller
/// owns and serializes the shared original diagnostic generation and table
/// throughout entry/traversal. The rollover clears the actual generation
/// and all 179 rows, not a probe generation or IRQ runtime epoch.
pub fn enter<O: Owner>(
    owner: &mut O,
    ledger: &mut Ledger,
) -> Result<Result<O::Context, NvStatus>, NvStatus> {
    if owner.lock_state()? != 0 {
        let instance = owner.instance()?;
        if owner.context_allowed(instance)? == 0 {
            owner.print(MODULE, 0x69b, None);
            owner.assert_failed(0x69b);
        }
    }
    let master = owner.master_register()?;
    if master == u32::MAX {
        owner.print(MODULE, 0x6af, Some(master));
    }
    if !owner.connection()?.connected() {
        return Ok(Err(NvStatus(0xf)));
    }
    let context = match owner.enter_null_context()? {
        Ok(context) => context,
        Err(status) => {
            owner.print(MODULE, 0x6bb, Some(status.0));
            owner.assert_status(status, 0x6bb);
            return Ok(Err(status));
        }
    };
    if ledger.generation == u32::MAX {
        ledger.generation = 0;
        // Mutate retained rows in place, rather than allocate a new table.
        for row in &mut ledger.rows {
            *row = ErrorRow::default();
        }
    } else {
        ledger.generation += 1;
    }
    Ok(Ok(context))
}

#[cfg(test)]
#[path = "stall_entry_tests.rs"]
mod tests;
