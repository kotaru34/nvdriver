//! Process-owned, checked Linux IRQ registration. No GPU algorithm or
//! hardware readiness is inferred from this ownership boundary.
use crate::{
    gpu::GpuLease,
    gpu_registry::{self, Key},
};
use core::{ffi::c_void, mem::ManuallyDrop, ptr::NonNull};

#[repr(C)]
#[derive(Clone, Copy)]
pub struct IrqCallbacks {
    pub mask: unsafe extern "C" fn(*mut c_void) -> i32,
    pub unmask: unsafe extern "C" fn(*mut c_void) -> i32,
    pub top: unsafe extern "C" fn(*mut c_void, u32) -> u32,
    pub thread: unsafe extern "C" fn(*mut c_void, u32),
}

#[repr(C)]
struct Binding {
    pci: *mut c_void,
    ops: *const IrqCallbacks,
    context: *mut c_void,
}
extern "C" {
    fn nv_rs_irq_bind_owned(irq: *mut c_void, binding: *const Binding) -> i32;
    fn nv_rs_irq_arm_owned(irq: *mut c_void, binding: *const Binding) -> i32;
    fn nv_rs_irq_quiesce_owned(irq: *mut c_void, binding: *const Binding) -> i32;
    fn nv_rs_irq_close_owned(irq: *mut *mut c_void, binding: *const Binding) -> i32;
    fn nv_rs_clock_store_process_context() -> bool;
}

/// External runtime root, never a child of the same GPU's finalizer-owned
/// software graph (that would self-pin it). Explicit IRQ close AND external
/// deferred drain precede release of the context owner and GPU lease.
/// Losing an unclosed owner intentionally leaks both, not dangling callbacks.
/// Non-Send/Sync; callback state has its own IRQ-safe synchronization.
#[must_use = "retain until IRQ close and external deferred drain succeed"]
pub(crate) struct CheckedIrq<C> {
    raw: *mut c_void,
    gpu: Option<ManuallyDrop<GpuLease>>,
    key: Key,
    ops: IrqCallbacks,
    context: NonNull<c_void>,
    state: Option<ManuallyDrop<C>>,
    retiring: bool,
}

impl<C> CheckedIrq<C> {
    /// Transfer one unique unbound cold registration on success only.
    /// # Safety
    /// The caller owns the registration and holds the real open/removal gate
    /// and required power; no other raw aliases may bind, arm, close or recycle
    /// it. `state` owns the stable, independent allocation at `context` and all
    /// callback dependencies (no stack or inline movable state). Its move into
    /// this type cannot move the allocation or invalidate raw callback access.
    /// Callbacks serialize their own state, do not access this outer owner,
    /// never sleep in hardirq, and obey verified HAL mask/unmask contracts.
    /// No lock needed by callbacks may be held across transitions or joins.
    /// On failure raw remains with caller, state and GPU lease are returned.
    #[allow(clippy::result_large_err)]
    pub(crate) unsafe fn bind_cold(
        raw: NonNull<c_void>,
        gpu: GpuLease,
        key: Key,
        ops: IrqCallbacks,
        context: NonNull<c_void>,
        state: C,
    ) -> Result<Self, (i32, GpuLease, C)> {
        let checked = (|| {
            if !nv_rs_clock_store_process_context() {
                return Err(-11);
            }
            if gpu_registry::key_for(&gpu)? != key {
                return Err(-19);
            }
            let binding = Binding {
                pci: gpu.pci_token(),
                ops: &ops,
                context: context.as_ptr(),
            };
            status(nv_rs_irq_bind_owned(raw.as_ptr(), &binding))
        })();
        if let Err(error) = checked {
            return Err((error, gpu, state));
        }
        Ok(Self {
            raw: raw.as_ptr(),
            gpu: Some(ManuallyDrop::new(gpu)),
            key,
            ops,
            context,
            state: Some(ManuallyDrop::new(state)),
            retiring: false,
        })
    }

    pub(super) fn state(&self) -> Result<&C, i32> {
        self.state.as_ref().map(|state| &**state).ok_or(-19)
    }

    fn gpu(&self) -> Result<&GpuLease, i32> {
        self.gpu.as_ref().map(|lease| &**lease).ok_or(-19)
    }

    fn binding(&self) -> Result<Binding, i32> {
        if self.raw.is_null() || self.state.is_none() {
            return Err(-19);
        }
        Ok(Binding {
            pci: self.gpu()?.pci_token(),
            ops: &self.ops,
            context: self.context.as_ptr(),
        })
    }

    fn process_context() -> Result<(), i32> {
        if unsafe { nv_rs_clock_store_process_context() } {
            Ok(())
        } else {
            Err(-11)
        }
    }

    /// Probe generation is not a runtime/reset or topology generation.
    pub(crate) fn key(&self) -> Key {
        self.key
    }

    /// # Safety
    /// The actual runtime owner proves this generation is ready, retains
    /// power, and serializes removal and all transition callers. No locks
    /// needed by callbacks may be held across the C transition.
    pub(crate) unsafe fn arm(&mut self, gpu: &GpuLease, key: Key) -> Result<(), i32> {
        Self::process_context()?;
        if self.retiring {
            return Err(-16);
        }
        if key != self.key || !self.gpu()?.same_owner(gpu) || gpu_registry::key_for(gpu)? != key {
            return Err(-19);
        }
        let binding = self.binding()?;
        status(nv_rs_irq_arm_owned(self.raw, &binding))
    }

    /// # Safety
    /// Same power/transition/join-lock contract as arm. Removal may already
    /// be marked: use the original retained tuple, not a fresh registry lookup.
    pub(crate) unsafe fn quiesce(&mut self) -> Result<(), i32> {
        Self::process_context()?;
        let binding = self.binding()?;
        status(nv_rs_irq_quiesce_owned(self.raw, &binding))
    }

    /// # Safety
    /// Exclusive transition/registration ownership and join-lock contract.
    /// No concurrent raw callers. A failed close retains all resources and
    /// permanently refuses rearm. Success joins Linux handlers ONLY.
    pub(crate) unsafe fn close_irq(&mut self) -> Result<(), i32> {
        Self::process_context()?;
        if self.raw.is_null() {
            return if self.retiring { Ok(()) } else { Err(-19) };
        }
        let binding = self.binding()?;
        self.retiring = true;
        // The C slot is local to avoid exposing a mutable borrow of self to
        // callbacks; only successful close can change it.
        let mut raw = self.raw;
        status(nv_rs_irq_close_owned(&mut raw, &binding))?;
        self.raw = raw;
        Ok(())
    }

    /// # Safety
    /// In addition to successful Linux IRQ close, `drain` must check/join
    /// every queued worker/deferred consumer and prove hardware references to
    /// the callback allocation have drained. A removal flag is not that proof.
    /// A failed drain preserves both owners; there is no success default.
    /// Return the original GPU lease WITH its context owner; caller must
    /// destroy the context/dependencies before releasing that lease if needed.
    pub(crate) unsafe fn finish_after_deferred(
        &mut self,
        drain: impl FnOnce() -> Result<(), i32>,
    ) -> Result<(GpuLease, C), i32> {
        Self::process_context()?;
        if !self.retiring || !self.raw.is_null() || self.gpu.is_none() || self.state.is_none() {
            return Err(-16);
        }
        drain()?;
        let gpu = ManuallyDrop::into_inner(self.gpu.take().ok_or(-19)?);
        let state = ManuallyDrop::into_inner(self.state.take().ok_or(-19)?);
        Ok((gpu, state))
    }
}
fn status(code: i32) -> Result<(), i32> {
    if code == 0 {
        Ok(())
    } else {
        Err(code)
    }
}
