//! Stable FIFO IRQ callback allocation, composed with actual CheckedIrq.
//! This is an opt-in ownership adapter, not the original dispatcher.
use crate::{
    fifo_irq_ingress::{FifoIngress, Progress},
    gpu::GpuLease,
    gpu_registry::Key,
    irq_owner::{CheckedIrq, IrqCallbacks},
};
use core::{ffi::c_void, mem, ptr::{self, NonNull}};

extern "C" {
    fn nv_rs_clock_store_alloc(bytes: usize) -> *mut c_void;
    fn nv_rs_clock_store_free(pointer: *mut c_void) -> i32;
    fn nv_rs_clock_store_process_context() -> bool;
    fn nv_rs_irq_mode(irq: *const c_void) -> u32;
}

/// # Safety
/// All methods use the same actual GPU/source ownership as FifoIngress.
/// Implementor owns stable, IRQ-safe dependencies, synchronizes its shared
/// state and keeps all dependencies alive through explicit retirement.
/// No PMC enable changes, no recursive service or transition calls.
/// No success defaults: supply actual controller/EOI preparation, selected
/// source dispatch and external producer/worker/deferred rundown. Drain
/// must be retryable and retain service dependencies until final reclaim;
/// late pending work may require service after a successful drain.
/// This interface alone does not establish original algorithm parity.
pub(crate) unsafe trait FifoService: Sync {
    fn before_enable(&self) -> Result<(), i32>;
    fn service(&self) -> Result<(), i32>;
    fn drain(&self) -> Result<(), i32>;
}

struct State<S> {
    ingress: FifoIngress,
    service: S,
}
/// Sole descriptor of a stable allocation. No implicit freeing Drop; the
/// allocation, service and ingress GPU lease remain intact on all errors.
#[must_use]
pub(crate) struct Allocation<S> {
    raw: NonNull<State<S>>,
}
impl<S: FifoService> Allocation<S> {
    /// # Safety
    /// Same owner/route/power conditions as FifoIngress::prepare. Ingress and
    /// service may be moved until publication; service dependencies that
    /// already have published pointers must independently remain stable.
    /// Allocation failure returns both original owners for retry.
    #[allow(clippy::result_large_err)]
    pub(crate) unsafe fn allocate(
        ingress: FifoIngress, service: S,
    ) -> Result<Self, (i32, FifoIngress, S)> {
        if !nv_rs_clock_store_process_context() {
            return Err((-11, ingress, service));
        }
        // Existing kvzalloc and host calloc alignment contract.
        if mem::align_of::<State<S>>() > mem::align_of::<u64>() {
            return Err((-22, ingress, service));
        }
        let raw = match NonNull::new(nv_rs_clock_store_alloc(mem::size_of::<State<S>>()).cast::<State<S>>()) {
            Some(raw) => raw,
            None => return Err((-12, ingress, service)),
        };
        raw.as_ptr().write(State { ingress, service });
        Ok(Self { raw })
    }
    fn state(&self) -> &State<S> {
        unsafe { self.raw.as_ref() }
    }
    /// # Safety
    /// Caller holds exclusive cold registration ownership. Dedicated MSI/MSI-X
    /// only: the error-wake policy must not claim unrelated shared INTx.
    /// ALL other sources sharing this registration must stay disabled and
    /// no other owner may alter the selected PMC enable bit. Same power,
    /// route/lifetime conditions as CheckedIrq::bind_cold.
    /// On error raw remains owned by caller, both owners are returned.
    #[allow(clippy::result_large_err)]
    pub(crate) unsafe fn bind(
        self, raw: NonNull<c_void>, gpu: GpuLease, key: Key,
    ) -> Result<CheckedIrq<Self>, (i32, GpuLease, Self)> {
        if !matches!(nv_rs_irq_mode(raw.as_ptr()), 1 | 2) {
            return Err((-95, gpu, self));
        }
        if !self.state().ingress.matches(&gpu, key) {
            return Err((-19, gpu, self));
        }
        let ops = IrqCallbacks { mask: mask::<S>, unmask: unmask::<S>, top: top::<S>, thread: thread::<S> };
        let context = self.raw.cast();
        CheckedIrq::bind_cold(raw, gpu, key, ops, context, self)
    }

    /// # Safety
    /// Only after IRQ close and external producer/worker rundown (or before
    /// publication). Move contents only once all published pointers are dead.
    /// A failed free restores exact state at original address. Return ingress
    /// and provider for explicit final release.
    #[allow(clippy::result_large_err)]
    pub(crate) unsafe fn reclaim(self) -> Result<(FifoIngress, S), (i32, Self)> {
        if !nv_rs_clock_store_process_context() { return Err((-11, self)); }
        let value = ptr::read(self.raw.as_ptr());
        let code = nv_rs_clock_store_free(self.raw.as_ptr().cast());
        if code != 0 {
            self.raw.as_ptr().write(value);
            return Err((code, self));
        }
        Ok((value.ingress, value.service))
    }
}

impl<S: FifoService> CheckedIrq<Allocation<S>> {
    /// # Safety
    /// Retain the actual owner and obey FifoIngress::progress lock scope.
    pub(crate) unsafe fn fifo_progress(&self) -> Result<Progress, i32> {
        Ok(self.state()?.state().ingress.progress())
    }
    /// Explicit process-context service retry, including pending first
    /// discovered during shutdown. No automatic rearm.
    /// # Safety
    /// Same power, producer and dispatch conditions as FifoIngress::service.
    pub(crate) unsafe fn retry_fifo(&self) -> Result<(), i32> {
        retry(self.state()?.state())
    }
    /// # Safety
    /// The actual runtime owner has excluded new producers and supplies the
    /// real provider drain contract. Do not hold a lock required by callbacks.
    /// Failure preserves original state inside CheckedIrq. On success retain
    /// BOTH returned owners until explicit reclaim and ingress release.
    pub(crate) unsafe fn finish_fifo(&mut self) -> Result<(GpuLease, Allocation<S>), i32> {
        let context = self.state()?.raw;
        self.finish_after_deferred(|| {
            let state = context.as_ref();
            state.service.drain()?;
            state.ingress.confirm_idle()
        })
    }
}
unsafe fn retry<S: FifoService>(state: &State<S>) -> Result<(), i32> {
    let progress = state.ingress.progress();
    // No recorded work is not a hardware-idle receipt; finish independently
    // resamples PMC and verifies the masked state.
    if !progress.pending { return Ok(()); }
    if !progress.masked { state.ingress.mask()?; }
    state.ingress.service(|| state.service.service())
}
fn errno(result: Result<(), i32>) -> i32 {
    match result { Ok(()) => 0, Err(code) => code }
}
unsafe extern "C" fn mask<S: FifoService>(raw: *mut c_void) -> i32 {
    let Some(state) = raw.cast::<State<S>>().as_ref() else { return -22; };
    errno(state.ingress.mask())
}
unsafe extern "C" fn unmask<S: FifoService>(raw: *mut c_void) -> i32 {
    let Some(state) = raw.cast::<State<S>>().as_ref() else { return -22; };
    errno(state.ingress.confirm_idle()
        .and_then(|_| state.service.before_enable())
        .and_then(|_| state.ingress.enable_retained()))
}
unsafe extern "C" fn top<S: FifoService>(raw: *mut c_void, _: u32) -> u32 {
    let Some(state) = raw.cast::<State<S>>().as_ref() else { return 0; };
    // Dedicated MSI/MSI-X only. Uncertain transport also wakes recovery;
    // pending/error are retained by the actual ingress ledger.
    match state.ingress.capture() { Ok(false) => 0, Ok(true) | Err(_) => 2 }
}
unsafe extern "C" fn thread<S: FifoService>(raw: *mut c_void, _: u32) {
    let Some(state) = raw.cast::<State<S>>().as_ref() else { return; };
    // C ABI has void return. Ingress retains source/transport errors; an
    // unsuccessful or busy service is never an acknowledgement/rearm.
    let _ = retry(state);
}
