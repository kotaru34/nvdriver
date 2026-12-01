//! Compose selected original direct group-wait dispatch (_nv037739rm).
//! The same controller supplies every low-level HAL call. No live caller;
//! actual ownership/serialization and deferred rundown are still required.
use super::{
    bringup::ExecutedStatus,
    gv100::stall_routes::Engines,
    intr_table::Diagnostics,
    stall_dispatch::{self, PassOwner, PassReport, PendingOwner, SourceOwner,
        SourceStats, TimingOwner, SOURCE_COUNT},
    stall_entry,
    stall_traversal::{self, Ledger},
};
use nv_rs_abi::NvStatus;

const INVALID: NvStatus = NvStatus(0x40);

/// Same actual owner for entry, sampling, registered rows, source handlers
/// and clock. The original source dispatch leaf is invoked by this module,
/// not by the traversal owner's legacy dispatch method. Caller retains the
/// actual global ledger and controller timing array, serializes the whole
/// original diagnostic domain, and keeps all dependencies alive through
/// restoration and any deferred work.
pub trait Owner: stall_entry::Owner + PendingOwner + stall_traversal::Owner
    + SourceOwner + TimingOwner
{
    /// Actual selected restoration. On any failure, retain the exact
    /// context and obligations in the provider as well as this pass.
    fn restore_context(&mut self, context: <Self as stall_entry::Owner>::Context)
        -> Result<ExecutedStatus, NvStatus>;
}

/// Scoped composition, NOT an IRQ completion or hardware readiness receipt.
/// A failed pass is not replayable through this scope. Failed restoration
/// retains the exact token for explicit retry; retry cannot clear other
/// uncertain side effects. The underlying owner must retain all recovery
/// obligations independently if this borrowed scope is abandoned.
#[must_use]
pub struct Pass<'a, O: Owner> {
    owner: &'a mut O,
    ledger: &'a mut Ledger,
    timing: &'a mut [SourceStats; SOURCE_COUNT],
    restoration: Option<<O as stall_entry::Owner>::Context>,
    blocked: bool,
}
impl<'a, O: Owner> Pass<'a, O> {
    pub fn new(
        owner: &'a mut O,
        ledger: &'a mut Ledger,
        timing: &'a mut [SourceStats; SOURCE_COUNT],
    ) -> Self {
        Self { owner, ledger, timing, restoration: None, blocked: false }
    }

    /// The actual group-wait caller uses NULL mask and repeat byte zero.
    /// No public arbitrary mask or repeat override in this selected scope.
    pub fn run(&mut self) -> Result<PassReport, NvStatus> {
        if self.blocked || self.restoration.is_some() { return Err(INVALID); }
        let result = stall_dispatch::one_pass(&mut Adapter(self), None);
        // Original reports executed failures without returning an error.
        // Do not turn those reports into a checked retirement permission.
        match &result {
            Ok(report) => {
                self.blocked |= report.entry != NvStatus::OK
                    || report.sample.is_some_and(|s| s != NvStatus::OK)
                    || report.restore.is_some_and(|s| s != NvStatus::OK)
                    || report.traversal.is_some_and(|value| value != 0);
            }
            Err(_) => self.blocked = true,
        }
        result
    }

    pub fn blocked(&self) -> bool { self.blocked }
    pub fn restoration_pending(&self) -> bool { self.restoration.is_some() }

    /// Explicit restoration only, not a second dispatch or retirement.
    /// On successful retry the token is consumed, but the blocked latch
    /// remains: external recovery/rundown of other effects is separate.
    pub fn retry_restore(&mut self) -> Result<ExecutedStatus, NvStatus> {
        let token = self.restoration.ok_or(INVALID)?;
        let result = self.restore_exact(token)?;
        if result.status() != NvStatus::OK {
            self.owner.print(stall_dispatch::MODULE, 0x6cd, Some(result.status().0));
            self.owner.assert_status(result.status(), 0x6cd);
        }
        Ok(result)
    }

    fn restore_exact(&mut self, token: <O as stall_entry::Owner>::Context)
        -> Result<ExecutedStatus, NvStatus>
    {
        let result = self.owner.restore_context(token)?;
        if result.status() == NvStatus::OK { self.restoration = None; }
        Ok(result)
    }
}
// Private adapter: external callers cannot invoke individual PassOwner
// methods and bypass the checked pass lifecycle.
struct Adapter<'p, 'a, O: Owner>(&'p mut Pass<'a, O>);
impl<O: Owner> Diagnostics for Adapter<'_, '_, O> {
    fn print(&mut self, module: u32, line: u32, value: Option<u32>) {
        self.0.owner.print(module, line, value);
    }
    fn assert_failed(&mut self, line: u32) { self.0.owner.assert_failed(line); }
    fn assert_status(&mut self, status: NvStatus, line: u32) {
        self.0.owner.assert_status(status, line);
    }
}
impl<O: Owner> PassOwner for Adapter<'_, '_, O> {
    type Context = <O as stall_entry::Owner>::Context;
    fn enter(&mut self) -> Result<Result<Self::Context, NvStatus>, NvStatus> {
        if self.0.restoration.is_some() || self.0.blocked { return Err(INVALID); }
        let entered = stall_entry::enter(self.0.owner, self.0.ledger)?;
        if let Ok(token) = entered { self.0.restoration = Some(token); }
        Ok(entered)
    }
    fn pending(&mut self, out: &mut Engines) -> Result<ExecutedStatus, NvStatus> {
        stall_dispatch::sample_pending(self.0.owner, out)
    }
    fn traverse(&mut self, selected: &Engines) -> Result<u8, NvStatus> {
        let timing = &mut *self.0.timing;
        stall_traversal::traverse_with(self.0.owner, selected, self.0.ledger,
            |owner, engine, admitted| {
                stall_dispatch::dispatch_source(owner, engine,
                    &mut timing[usize::from(engine.index())], Some(admitted))
            })
    }
    fn expire(&mut self) -> Result<(), NvStatus> {
        stall_dispatch::expire_sources(self.0.owner, self.0.timing)
    }
    fn restore(&mut self, context: Self::Context) -> Result<ExecutedStatus, NvStatus> {
        // Only one_pass supplies this token from the same enter call. Do
        // not accept a replacement token via a public trait call: use the
        // exact retained token rather than the passed value.
        let _ = context;
        let token = self.0.restoration.ok_or(INVALID)?;
        self.0.restore_exact(token)
    }
}

#[cfg(test)]
#[path = "stall_pass_tests.rs"]
mod tests;
