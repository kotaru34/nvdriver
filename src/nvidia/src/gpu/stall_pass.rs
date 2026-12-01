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

struct Progress<C> {
    restoration: Option<C>,
    blocked: bool,
}
impl<C> Progress<C> {
    const fn new() -> Self {
        Self { restoration: None, blocked: false }
    }
}
enum ProgressSlot<'a, C> {
    Local(Progress<C>),
    Retained(&'a mut Progress<C>),
}
impl<C> core::ops::Deref for ProgressSlot<'_, C> {
    type Target = Progress<C>;
    fn deref(&self) -> &Self::Target {
        match self {
            Self::Local(progress) => progress,
            Self::Retained(progress) => progress,
        }
    }
}
impl<C> core::ops::DerefMut for ProgressSlot<'_, C> {
    fn deref_mut(&mut self) -> &mut Self::Target {
        match self {
            Self::Local(progress) => progress,
            Self::Retained(progress) => progress,
        }
    }
}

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
    progress: ProgressSlot<'a, <O as stall_entry::Owner>::Context>,
}
impl<'a, O: Owner> Pass<'a, O> {
    pub fn new(
        owner: &'a mut O,
        ledger: &'a mut Ledger,
        timing: &'a mut [SourceStats; SOURCE_COUNT],
    ) -> Self {
        Self { owner, ledger, timing, progress: ProgressSlot::Local(Progress::new()) }
    }

    /// The actual group-wait caller uses NULL mask and repeat byte zero.
    /// No public arbitrary mask or repeat override in this selected scope.
    pub fn run(&mut self) -> Result<PassReport, NvStatus> {
        if self.progress.blocked || self.progress.restoration.is_some() { return Err(INVALID); }
        let result = stall_dispatch::one_pass(&mut Adapter(self), None);
        // Original reports executed failures without returning an error.
        // Do not turn those reports into a checked retirement permission.
        match &result {
            Ok(report) => {
                self.progress.blocked |= report.entry != NvStatus::OK
                    || report.sample.is_some_and(|s| s != NvStatus::OK)
                    || report.restore.is_some_and(|s| s != NvStatus::OK)
                    || report.traversal.is_some_and(|value| value != 0);
            }
            Err(_) => self.progress.blocked = true,
        }
        result
    }

    pub fn blocked(&self) -> bool { self.progress.blocked }
    pub fn restoration_pending(&self) -> bool { self.progress.restoration.is_some() }

    /// Explicit restoration only, not a second dispatch or retirement.
    /// On successful retry the token is consumed, but the blocked latch
    /// remains: external recovery/rundown of other effects is separate.
    pub fn retry_restore(&mut self) -> Result<ExecutedStatus, NvStatus> {
        let token = self.progress.restoration.ok_or(INVALID)?;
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
        if result.status() == NvStatus::OK { self.progress.restoration = None; }
        Ok(result)
    }
}
/// Retains one provider and its timing storage across separate ledger
/// borrows and dispatch scopes. No owner swap, no public reset of the
/// blocked latch, and no caller-supplied restoration token.
/// This is a CPU-side composition root; it does not pin a published raw
/// callback address, establish runtime generation, join external workers,
/// or prove readiness. A future live root must retain this owner through
/// explicit external recovery and rundown, rather than dropping it on error.
/// The timing storage is borrowed, not allocated on the kernel stack.
#[must_use]
pub struct Retained<'t, O: Owner> {
    owner: O,
    timing: &'t mut [SourceStats; SOURCE_COUNT],
    progress: Progress<<O as stall_entry::Owner>::Context>,
}
impl<'t, O: Owner> Retained<'t, O> {
    pub fn new(owner: O, timing: &'t mut [SourceStats; SOURCE_COUNT]) -> Self {
        Self { owner, timing, progress: Progress::new() }
    }

    fn pass<'a>(&'a mut self, ledger: &'a mut Ledger) -> Pass<'a, O> {
        Pass {
            owner: &mut self.owner,
            ledger,
            timing: &mut *self.timing,
            progress: ProgressSlot::Retained(&mut self.progress),
        }
    }

    /// The caller serializes and supplies the same actual shared original
    /// diagnostic domain across passes. A different borrow of the same
    /// ledger is allowed; substituting another domain is not.
    pub fn run(&mut self, ledger: &mut Ledger) -> Result<PassReport, NvStatus> {
        self.pass(ledger).run()
    }

    pub fn blocked(&self) -> bool { self.progress.blocked }
    pub fn restoration_pending(&self) -> bool { self.progress.restoration.is_some() }

    /// A retry uses the exact provider and token retained from the failed
    /// scope. It does not re-enter, re-dispatch or clear the blocked latch.
    pub fn retry_restore(&mut self, ledger: &mut Ledger) -> Result<ExecutedStatus, NvStatus> {
        self.pass(ledger).retry_restore()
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
        if self.0.progress.restoration.is_some() || self.0.progress.blocked { return Err(INVALID); }
        let entered = stall_entry::enter(self.0.owner, self.0.ledger)?;
        if let Ok(token) = entered { self.0.progress.restoration = Some(token); }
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
        let token = self.0.progress.restoration.ok_or(INVALID)?;
        self.0.restore_exact(token)
    }
}

#[cfg(test)]
#[path = "stall_pass_tests.rs"]
mod tests;
