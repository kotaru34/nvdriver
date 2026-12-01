//! Conservative FIFO stall-ingress ownership, not the original dispatch body.
//! The fixed controller row is from intr_table::FIXED_ROWS. No acknowledgement
//! of PFIFO/PBDMA/HUB sources and no automatic source rearm in this module.
use crate::{
    gpu::GpuLease,
    gpu_registry::{self, Key},
};
use core::{cell::UnsafeCell, ffi::c_void, mem::ManuallyDrop};
use nv_rs_core::gpu::{
    gv100::stall_routes::{Engine, Engines, StallRoutes},
    intr_table::FIXED_ROWS,
    RuntimeVariant,
};

const PENDING: u32 = 0x100;
const ENABLE: u32 = 0x140;
const SET: u32 = 0x160;
const CLEAR: u32 = 0x180;
const FIFO_ROW: u16 = FIXED_ROWS[0].engine;
const FIFO_MASK: u32 = FIXED_ROWS[0].pmc;
const _: () = assert!(FIFO_ROW == 4 && FIFO_MASK == 0x100);
extern "C" {
    fn nv_rs_pci_fifo_irq_lock(pci: *mut c_void) -> usize;
    fn nv_rs_pci_fifo_irq_unlock(pci: *mut c_void, flags: usize);
    fn nv_rs_pci_read32_irq(pci: *mut c_void, offset: u64, value: *mut u32) -> i32;
    fn nv_rs_pci_write32_irq(pci: *mut c_void, offset: u64, value: u32) -> i32;
    fn nv_rs_clock_store_process_context() -> bool;
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub(crate) struct Progress {
    pub masked: bool,
    pub armed: bool,
    pub pending: bool,
    pub servicing: bool,
    pub error: i32,
}
impl Progress {
    fn uncertain(&mut self, error: i32) -> i32 {
        self.pending = true;
        self.error = error;
        error
    }
}
struct IrqLock {
    pci: *mut c_void,
    flags: usize,
}
impl Drop for IrqLock {
    fn drop(&mut self) {
        unsafe { nv_rs_pci_fifo_irq_unlock(self.pci, self.flags) }
    }
}
fn read(pci: *mut c_void, offset: u32) -> Result<u32, i32> {
    let mut value = 0;
    let code = unsafe { nv_rs_pci_read32_irq(pci, u64::from(offset), &mut value) };
    if code != 0 {
        return Err(code);
    }
    // A conservative transport admission check, not a reconstruction of the
    // original master-register diagnostic policy.
    if value == u32::MAX {
        return Err(-19);
    }
    Ok(value)
}
fn write(pci: *mut c_void, offset: u32, value: u32) -> Result<(), i32> {
    let code = unsafe { nv_rs_pci_write32_irq(pci, u64::from(offset), value) };
    if code == 0 { Ok(()) } else { Err(code) }
}
fn verify_mask(pci: *mut c_void) -> Result<(), i32> {
    if read(pci, ENABLE)? & FIFO_MASK != 0 { Err(-5) } else { Ok(()) }
}
fn mask_locked(pci: *mut c_void, progress: &mut Progress) -> Result<(), i32> {
    progress.masked = false;
    if let Err(error) = write(pci, CLEAR, FIFO_MASK).and_then(|_| verify_mask(pci)) {
        return Err(progress.uncertain(error));
    }
    progress.masked = true;
    progress.armed = false;
    Ok(())
}

/// External callback-owner state, not inside the same GPU's finalizer-owned
/// graph. Its future stable allocation must be owned by CheckedIrq. No raw
/// callback pointer or live registration is published by this module.
/// Dropping without explicit release leaks the GPU lease. This is not a
/// substitute for retention of the actual callback allocation itself.
#[must_use = "retain through IRQ and deferred retirement"]
pub(crate) struct FifoIngress {
    gpu: ManuallyDrop<GpuLease>,
    key: Key,
    progress: UnsafeCell<Progress>,
}
impl FifoIngress {
    /// # Safety
    /// Caller supplies the actual selected GV100 PF monolithic route table from
    /// this GPU's initialized controller, owns ALL engines sharing this bit,
    /// retains power and serializes removal, and excludes other PMC bit writers.
    /// No source is touched by construction. The route table is checked here,
    /// not reconstructed from guessed engine rows or a startup snapshot.
    #[allow(clippy::result_large_err)]
    pub(crate) unsafe fn prepare(
        gpu: GpuLease,
        key: Key,
        variant: RuntimeVariant,
        routes: &StallRoutes<'_>,
        selected: &Engines,
    ) -> Result<Self, (i32, GpuLease)> {
        let checked = (|| {
            if !nv_rs_clock_store_process_context() {
                return Err(-11);
            }
            if gpu_registry::key_for(&gpu)? != key {
                return Err(-19);
            }
            if variant != RuntimeVariant::PfMonolithic
                || gpu.identity()? != (0x14, 0)
                || gpu.pci_identity()?.is_virtfn
            {
                return Err(-95);
            }
            let fifo = Engine::new(FIFO_ROW).map_err(|_| -22)?;
            if !selected.contains(fifo)
                || routes.encode(selected) != FIFO_MASK
                || routes.decode(FIFO_MASK) != *selected
            {
                return Err(-22);
            }
            Ok(())
        })();
        if let Err(error) = checked {
            return Err((error, gpu));
        }
        Ok(Self {
            gpu: ManuallyDrop::new(gpu),
            key,
            progress: UnsafeCell::new(Progress {
                masked: false, armed: false, pending: false, servicing: false, error: 0,
            }),
        })
    }

    // Existing per-PCI FIFO raw_spin_lock_irqsave. No registry lock, sleep,
    // allocation, callback, or full service traversal inside this section.
    // Caller must not already hold this lock; no nested acquisition.
    unsafe fn locked<R>(&self, body: impl FnOnce(*mut c_void, &mut Progress) -> R) -> R {
        let pci = self.gpu.pci_token();
        let _lock = IrqLock { pci, flags: nv_rs_pci_fifo_irq_lock(pci) };
        body(pci, &mut *self.progress.get())
    }

    /// # Safety
    /// Same owner/power/serialization contract as prepare; do not hold FIFO IRQ
    /// lock. May be used by a future IRQ callback through a stable shared state.
    pub(crate) unsafe fn progress(&self) -> Progress {
        self.locked(|_, state| *state)
    }

    /// Mask this source bit only; never clear another PMC route. A failed
    /// readback retains uncertainty and cannot certify a drain.
    /// # Safety
    /// Same contract as progress. Do not mask concurrently with the service
    /// provider; a busy provider returns -EBUSY and caller retains ownership.
    pub(crate) unsafe fn mask(&self) -> Result<(), i32> {
        self.locked(|pci, state| {
            if state.servicing { return Err(-16); }
            mask_locked(pci, state)
        })
    }

    /// Process-only admission of the selected source bit. NOT the complete
    /// original interrupt-enable/EOI path or Linux arm operation.
    /// # Safety
    /// The actual owner must establish the correct preceding controller/HAL
    /// operations (including any EOI), live handler, and external removal gate.
    /// Must not hold any lock needed by IRQ work. No live caller exists yet.
    pub(crate) unsafe fn enable(&self, gpu: &GpuLease, key: Key) -> Result<(), i32> {
        if !nv_rs_clock_store_process_context() { return Err(-11); }
        if key != self.key || !self.gpu.same_owner(gpu) || gpu_registry::key_for(gpu)? != key {
            return Err(-19);
        }
        self.locked(|pci, state| {
            if !state.masked || state.armed || state.pending || state.servicing || state.error != 0 {
                return Err(-16);
            }
            if let Err(error) = verify_mask(pci) {
                state.masked = false;
                return Err(state.uncertain(error));
            }
            match read(pci, PENDING) {
                Ok(value) if value & FIFO_MASK == 0 => {}
                Ok(_) => return Err(state.uncertain(-11)),
                Err(error) => return Err(state.uncertain(error)),
            }
            state.masked = false;
            let result = write(pci, SET, FIFO_MASK).and_then(|_| {
                if read(pci, ENABLE)? & FIFO_MASK == 0 { Err(-5) } else { Ok(()) }
            });
            if let Err(error) = result {
                return Err(state.uncertain(error));
            }
            state.armed = true;
            Ok(())
        })
    }

    pub(super) fn matches(&self, gpu: &GpuLease, key: Key) -> bool {
        self.key == key && self.gpu.same_owner(gpu)
    }

    /// # Safety
    /// All enable power, runtime and serialization conditions apply.
    pub(super) unsafe fn enable_retained(&self) -> Result<(), i32> {
        self.enable(&self.gpu, self.key)
    }

    /// Bounded hardirq ingress. Sample PMC0, preserve work before masking, then
    /// verify the mask. No source acknowledgement, sleeping or worker dispatch.
    /// # Safety
    /// Same lock/owner contract as progress; caller maps errors to a real
    /// recovery/notification path, never ignores a failed mask or read.
    pub(crate) unsafe fn capture(&self) -> Result<bool, i32> {
        self.locked(|pci, state| {
            if state.servicing || state.masked { return Ok(false); }
            if state.pending {
                // A failed mask or access left work uncertain; retry the mask
                // without dropping the pending record.
                mask_locked(pci, state)?;
                return Ok(true);
            }
            if !state.armed { return Ok(false); }
            match read(pci, PENDING) {
                Ok(value) if value & FIFO_MASK == 0 => return Ok(false),
                Ok(_) => state.pending = true,
                Err(error) => {
                    state.uncertain(error);
                    mask_locked(pci, state)?;
                    return Err(error);
                }
            }
            mask_locked(pci, state)?;
            Ok(true)
        })
    }

    /// Checked external source service while masked. Only synchronous ownership
    /// admission/commit is under the raw IRQ lock; the actual dispatch is
    /// deliberately outside it. A failure or still-asserted source retains work.
    /// # Safety
    /// Process/threaded IRQ context. Caller supplies the real selected service
    /// and deferred completion, not a success placeholder. It must not change
    /// PMC enables or call this service recursively; removal is serialized.
    /// No unrelated producer can invalidate a completion sample. No auto rearm.
    pub(crate) unsafe fn service(
        &self, body: impl FnOnce() -> Result<(), i32>,
    ) -> Result<(), i32> {
        if !nv_rs_clock_store_process_context() { return Err(-11); }
        self.locked(|pci, state| {
            if !state.masked || state.armed || !state.pending || state.servicing {
                return Err(-16);
            }
            if let Err(error) = verify_mask(pci) {
                state.masked = false;
                return Err(state.uncertain(error));
            }
            state.servicing = true;
            Ok(())
        })?;
        let result = body();
        self.locked(|pci, state| {
            state.servicing = false;
            if let Err(error) = verify_mask(pci) {
                state.masked = false;
                return Err(state.uncertain(error));
            }
            if let Err(error) = result { return Err(state.uncertain(error)); }
            match read(pci, PENDING) {
                Ok(value) if value & FIFO_MASK == 0 => {
                    state.pending = false;
                    state.error = 0;
                    Ok(())
                }
                Ok(_) => Err(state.uncertain(-11)),
                Err(error) => Err(state.uncertain(error)),
            }
        })
    }

    /// Confirm only the local masked ingress state and actual PMC bit sample.
    /// Not proof of DMA, external work, or all IRQ consumers having drained.
    /// # Safety
    /// Caller excludes producers/removal and retains all required locks/leases.
    pub(crate) unsafe fn confirm_idle(&self) -> Result<(), i32> {
        self.locked(|pci, state| {
            if !state.masked || state.armed || state.pending || state.servicing || state.error != 0 {
                return Err(-16);
            }
            if let Err(error) = verify_mask(pci) {
                state.masked = false;
                return Err(state.uncertain(error));
            }
            match read(pci, PENDING) {
                Ok(value) if value & FIFO_MASK == 0 => Ok(()),
                Ok(_) => Err(state.uncertain(-11)),
                Err(error) => Err(state.uncertain(error)),
            }
        })
    }

    /// # Safety
    /// Only after real producer disable, all Linux IRQ/worker/deferred joins
    /// and hardware references have drained; no published pointer remains.
    /// Finish while the retained PCI mapping is still accessible: a removal
    /// flag cannot satisfy the readback and no removed-device shortcut exists.
    /// Failure returns the original owner. Final lease release in process context.
    #[allow(clippy::result_large_err)]
    pub(crate) unsafe fn release(self) -> Result<GpuLease, (i32, Self)> {
        if !nv_rs_clock_store_process_context() { return Err((-11, self)); }
        if let Err(error) = self.confirm_idle() { return Err((error, self)); }
        Ok(ManuallyDrop::into_inner(self.gpu))
    }
}
