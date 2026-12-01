//! Actual CheckedIrq + GPU registry + Linux IRQ adapter, host mock lines only.
use super::{gpu, irq_owner::{CheckedIrq, IrqCallbacks}, registry, Prepared, TEST_LOCK};
use core::{ffi::c_void, ptr::NonNull, sync::atomic::{AtomicI32, AtomicU32, Ordering}};
use std::sync::Arc;
extern "C" {
    fn fixture_irq_register(pci: *mut c_void, out: *mut *mut c_void) -> i32;
    fn fixture_irq_dispatch(threaded: bool) -> i32;
    fn fixture_irq_handlers() -> u32;
    fn fixture_irq_module_refs() -> u32;
    fn fixture_irq_syncs() -> u32;
    fn fixture_irq_pci_refs(pci: *mut c_void) -> u32;
    fn fixture_event_process(value: bool);
    fn fixture_module_pins() -> u32;
}
struct State {
    mask_error: AtomicI32,
    unmask_error: AtomicI32,
    masks: AtomicU32,
    unmasks: AtomicU32,
    tops: AtomicU32,
    threads: AtomicU32,
    drops: Arc<AtomicU32>,
}
impl Drop for State {
    fn drop(&mut self) { self.drops.fetch_add(1, Ordering::SeqCst); }
}
// Own the allocation by its original raw pointer. Moving this descriptor
// does not move a Box-derived unique reference while callbacks use the state.
struct StateOwner(NonNull<State>);
impl core::ops::Deref for StateOwner {
    type Target = State;
    fn deref(&self) -> &State {
        unsafe { self.0.as_ref() }
    }
}
impl Drop for StateOwner {
    fn drop(&mut self) {
        unsafe { drop(Box::from_raw(self.0.as_ptr())) }
    }
}
fn make_state(drops: &Arc<AtomicU32>) -> StateOwner {
    let allocation = Box::new(State {
        mask_error: AtomicI32::new(0),
        unmask_error: AtomicI32::new(0),
        masks: AtomicU32::new(0),
        unmasks: AtomicU32::new(0),
        tops: AtomicU32::new(0),
        threads: AtomicU32::new(0),
        drops: drops.clone(),
    });
    StateOwner(NonNull::new(Box::into_raw(allocation)).unwrap())
}
unsafe extern "C" fn mask(p: *mut c_void) -> i32 {
    let c = &*p.cast::<State>();
    c.masks.fetch_add(1, Ordering::SeqCst);
    c.mask_error.load(Ordering::SeqCst)
}
unsafe extern "C" fn unmask(p: *mut c_void) -> i32 {
    let c = &*p.cast::<State>();
    c.unmasks.fetch_add(1, Ordering::SeqCst);
    c.unmask_error.load(Ordering::SeqCst)
}
unsafe extern "C" fn top(p: *mut c_void, _: u32) -> u32 {
    (&*p.cast::<State>()).tops.fetch_add(1, Ordering::SeqCst);
    2
}
unsafe extern "C" fn thread(p: *mut c_void, _: u32) {
    (&*p.cast::<State>()).threads.fetch_add(1, Ordering::SeqCst);
}
const OPS: IrqCallbacks = IrqCallbacks { mask, unmask, top, thread };
unsafe fn register(p: &Prepared) -> NonNull<c_void> {
    let mut raw = core::ptr::null_mut();
    assert_eq!(fixture_irq_register(p.pci, &mut raw), 0);
    NonNull::new(raw).unwrap()
}
fn context(state: &StateOwner) -> NonNull<c_void> {
    state.0.cast()
}
unsafe fn bind(raw: NonNull<c_void>, lease: gpu::GpuLease, key: registry::Key,
               state: StateOwner) -> CheckedIrq<StateOwner> {
    let ptr = context(&state);
    match CheckedIrq::bind_cold(raw, lease, key, OPS, ptr, state) {
        Ok(owner) => owner,
        Err((code, _, _)) => panic!("unexpected bind error {code}"),
    }
}

#[test]
fn checked_irq_owner_generation_and_deferred_lifetime() {
    let _lock = TEST_LOCK.lock().unwrap();
    unsafe {
        let mut a = Prepared::new();
        let mut b = Prepared::new();
        assert_eq!(a.publish(), 0);
        assert_eq!(b.publish(), 0);
        let lease = registry::acquire(a.key).unwrap();
        let foreign = registry::acquire(b.key).unwrap();
        let raw = register(&a);
        let drops = Arc::new(AtomicU32::new(0));
        let state = make_state(&drops);
        let ptr = context(&state);
        // Wrong generation rejected before C bind. Then correct generation
        // but wrong PCI rejected by the actual C adapter.
        let state = match CheckedIrq::bind_cold(raw, lease.try_clone().unwrap(),
                                                b.key, OPS, ptr, state) {
            Err((-19, returned, state)) => { drop(returned); state }
            _ => panic!("foreign key accepted"),
        };
        let state = match CheckedIrq::bind_cold(raw, foreign.try_clone().unwrap(),
                                                b.key, OPS, ptr, state) {
            Err((-18, returned, state)) => { drop(returned); state }
            _ => panic!("foreign PCI accepted"),
        };
        assert_eq!(state.masks.load(Ordering::SeqCst), 0);
        // A successful binding transfers the exact same stable allocation.
        let mut owner = bind(raw, lease.try_clone().unwrap(), a.key, state);
        assert_eq!(owner.key(), a.key);
        assert_eq!(owner.arm(&foreign, a.key), Err(-19));
        assert_eq!(owner.arm(&lease, b.key), Err(-19));
        fixture_event_process(false);
        assert_eq!(owner.arm(&lease, a.key), Err(-11));
        fixture_event_process(true);
        assert_eq!(owner.arm(&lease, a.key), Ok(()));
        assert_eq!(fixture_irq_dispatch(false), 2);
        assert_eq!(fixture_irq_dispatch(true), 1);
        assert_eq!(owner.quiesce(), Ok(()));
        assert_eq!(fixture_irq_dispatch(false), 0);
        assert!(owner.finish_after_deferred(|| panic!("drain entered before admission")).is_err());
        // Retire only after quiesce. The actual probe slot can now be reused,
        // but neither the old key nor the new owner can arm this registration.
        let old_key = a.key;
        a.remove();
        assert_eq!(a.destroyed.load(Ordering::SeqCst), 0);
        let mut next = Prepared::new();
        assert_eq!(next.publish(), 0);
        assert_eq!(next.key.index(), old_key.index());
        assert_ne!(next.key.generation(), old_key.generation());
        let next_lease = registry::acquire(next.key).unwrap();
        assert_eq!(owner.arm(&lease, old_key), Err(-19));
        assert_eq!(owner.arm(&next_lease, next.key), Err(-19));
        assert_eq!(owner.close_irq(), Ok(()));
        assert_eq!(fixture_irq_handlers(), 0);
        assert_eq!(fixture_irq_module_refs(), 0);
        assert_eq!(drops.load(Ordering::SeqCst), 0);
        assert_eq!(owner.arm(&lease, old_key), Err(-16));
        drop(lease);
        drop(foreign);
        b.remove();
        assert_eq!(b.destroyed.load(Ordering::SeqCst), 1);
        drop(next_lease);
        next.remove();
        assert_eq!(next.destroyed.load(Ordering::SeqCst), 1);
        // Inject an external drain failure AFTER successful Linux IRQ close.
        // Neither the callback state nor the retired GPU may be released.
        assert!(matches!(owner.finish_after_deferred(|| Err(-11)), Err(-11)));
        assert_eq!(drops.load(Ordering::SeqCst), 0);
        assert_eq!(a.destroyed.load(Ordering::SeqCst), 0);
        let (held, state) = owner.finish_after_deferred(|| Ok(())).unwrap();
        assert_eq!(state.tops.load(Ordering::SeqCst), 1);
        assert_eq!(state.threads.load(Ordering::SeqCst), 1);
        assert_eq!(context(&state), ptr);
        assert_eq!(held.identity(), Err(-19));
        assert!(owner.finish_after_deferred(|| panic!("drain entered before admission")).is_err());
        drop(state);
        assert_eq!(drops.load(Ordering::SeqCst), 1);
        drop(held);
        assert_eq!(a.destroyed.load(Ordering::SeqCst), 1);
        assert_eq!(fixture_module_pins(), 0);
    }
}

#[test]
fn checked_irq_owner_failed_close_retains_callback_and_probe_lease() {
    let _lock = TEST_LOCK.lock().unwrap();
    unsafe {
        let mut a = Prepared::new();
        assert_eq!(a.publish(), 0);
        let lease = registry::acquire(a.key).unwrap();
        let raw = register(&a);
        let drops = Arc::new(AtomicU32::new(0));
        let state = make_state(&drops);
        state.mask_error.store(-5, Ordering::SeqCst);
        let ptr = context(&state);
        let state = match CheckedIrq::bind_cold(raw, lease.try_clone().unwrap(),
                                                a.key, OPS, ptr, state) {
            Err((-5, returned, state)) => { drop(returned); state }
            _ => panic!("failed mask was accepted"),
        };
        state.mask_error.store(0, Ordering::SeqCst);
        let mut owner = bind(raw, lease.try_clone().unwrap(), a.key, state);
        assert_eq!(owner.arm(&lease, a.key), Ok(()));
        // Simulate failure without borrowing the live owner mutably from
        // callbacks: atomics in the independent allocation only.
        (&*ptr.as_ptr().cast::<State>()).mask_error.store(-5, Ordering::SeqCst);
        let refs = fixture_irq_pci_refs(a.pci);
        assert_eq!(owner.close_irq(), Err(-5));
        assert_eq!(fixture_irq_handlers(), 2);
        assert_eq!(fixture_irq_module_refs(), 1);
        assert_eq!(fixture_irq_pci_refs(a.pci), refs);
        assert_eq!(fixture_irq_syncs(), 0);
        assert_eq!(owner.arm(&lease, a.key), Err(-16));
        assert!(owner.finish_after_deferred(|| panic!("drain entered before admission")).is_err());
        assert_eq!(fixture_irq_dispatch(true), 1);
        assert_eq!(drops.load(Ordering::SeqCst), 0);
        // Retirement does not erase the checked cleanup identity. The
        // still-accessible mock PCI continues to require a successful mask.
        a.remove();
        drop(lease);
        assert_eq!(a.destroyed.load(Ordering::SeqCst), 0);
        assert_eq!(owner.close_irq(), Err(-5));
        (&*ptr.as_ptr().cast::<State>()).mask_error.store(0, Ordering::SeqCst);
        assert_eq!(owner.close_irq(), Ok(()));
        assert_eq!(fixture_irq_handlers(), 0);
        assert_eq!(fixture_irq_module_refs(), 0);
        assert_eq!(fixture_irq_syncs(), 4);
        assert_eq!(drops.load(Ordering::SeqCst), 0);
        let (held, state) = owner.finish_after_deferred(|| Ok(())).unwrap();
        assert_eq!(state.threads.load(Ordering::SeqCst), 1);
        drop(state);
        drop(held);
        assert_eq!(a.destroyed.load(Ordering::SeqCst), 1);
        assert_eq!(drops.load(Ordering::SeqCst), 1);
        assert_eq!(fixture_module_pins(), 0);
    }
}
