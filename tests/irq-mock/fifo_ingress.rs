//! Actual FifoIngress and GPU registry with checked MMIO fixture.
use super::{fifo_irq_ingress::FifoIngress, gpu, registry, Prepared, TEST_LOCK};
use core::ffi::c_void;
use nv_rs_core::gpu::{
    gv100::stall_routes::{Engine, Engines, Route, StallRoutes},
    RuntimeVariant,
};
use std::sync::atomic::Ordering;
extern "C" {
    fn fixture_ingress_config(pci: *mut c_void, enabled: u32, pending: u32);
    fn fixture_ingress_pending(pending: u32);
    fn fixture_ingress_fail(at: u32);
    fn fixture_ingress_ignore(clear: bool, set: bool);
    fn fixture_ingress_enabled() -> u32;
    fn fixture_ingress_calls() -> u32;
    fn fixture_ingress_locked() -> bool;
    fn fixture_event_process(value: bool);
    fn fixture_module_pins() -> u32;
}
fn selected() -> Engines {
    let mut result = Engines::default();
    result.insert(Engine::new(4).unwrap());
    result
}
unsafe fn prepare(lease: gpu::GpuLease, key: registry::Key) -> FifoIngress {
    match FifoIngress::prepare(lease, key, RuntimeVariant::PfMonolithic,
                               &StallRoutes::new(&[]), &selected()) {
        Ok(owner) => owner,
        Err((code, _)) => panic!("prepare: {code}"),
    }
}
unsafe fn release(owner: FifoIngress) {
    match owner.release() {
        Ok(lease) => drop(lease),
        Err((code, _)) => panic!("release: {code}"),
    }
}

#[test]
fn fifo_irq_ingress_checked_source_and_unlocked_service() {
    let _lock = TEST_LOCK.lock().unwrap();
    unsafe {
        let mut a = Prepared::new();
        let mut b = Prepared::new();
        assert_eq!(a.publish(), 0);
        assert_eq!(b.publish(), 0);
        let lease = registry::acquire(a.key).unwrap();
        let foreign = registry::acquire(b.key).unwrap();
        fixture_ingress_config(a.pci, 0x1100, 0);
        assert!(matches!(FifoIngress::prepare(lease.try_clone().unwrap(), b.key,
            RuntimeVariant::PfMonolithic, &StallRoutes::new(&[]), &selected()), Err((-19, _))));
        assert!(matches!(FifoIngress::prepare(lease.try_clone().unwrap(), a.key,
            RuntimeVariant::Vf, &StallRoutes::new(&[]), &selected()), Err((-95, _))));
        let alias = Engine::new(0x20).unwrap();
        let rows = [Route::device(alias, 8, false)];
        let routes = StallRoutes::new(&rows);
        assert!(matches!(FifoIngress::prepare(lease.try_clone().unwrap(), a.key,
            RuntimeVariant::PfMonolithic, &routes, &selected()), Err((-22, _))));
        let mut both = selected();
        both.insert(alias);
        let owner = match FifoIngress::prepare(lease.try_clone().unwrap(), a.key,
            RuntimeVariant::PfMonolithic, &routes, &both) {
            Ok(owner) => owner,
            Err((code, _)) => panic!("shared route: {code}"),
        };
        assert_eq!(fixture_ingress_calls(), 0);
        assert_eq!(owner.enable(&lease, a.key), Err(-16));
        assert_eq!(owner.mask(), Ok(()));
        assert_eq!(fixture_ingress_enabled(), 0x1000);
        assert_eq!(owner.enable(&foreign, a.key), Err(-19));
        assert_eq!(owner.enable(&lease, b.key), Err(-19));
        fixture_event_process(false);
        assert_eq!(owner.enable(&lease, a.key), Err(-11));
        fixture_event_process(true);
        assert_eq!(owner.enable(&lease, a.key), Ok(()));
        assert_eq!(fixture_ingress_enabled(), 0x1100);
        assert_eq!(owner.capture(), Ok(false));
        fixture_ingress_pending(0x1100);
        assert_eq!(owner.capture(), Ok(true));
        assert_eq!(fixture_ingress_enabled(), 0x1000);
        assert_eq!(owner.capture(), Ok(false));
        assert_eq!(owner.confirm_idle(), Err(-16));
        assert_eq!(owner.service(|| {
            assert!(!fixture_ingress_locked());
            assert!(owner.progress().servicing);
            assert_eq!(owner.mask(), Err(-16));
            assert_eq!(owner.enable(&lease, a.key), Err(-16));
            assert_eq!(owner.capture(), Ok(false));
            assert_eq!(owner.service(|| panic!("nested service entered")), Err(-16));
            fixture_ingress_pending(0x1000);
            Ok(())
        }), Ok(()));
        assert_eq!(owner.confirm_idle(), Ok(()));
        assert_eq!(fixture_ingress_enabled(), 0x1000);
        assert!(!owner.progress().pending);
        release(owner);
        drop(lease);
        drop(foreign);
        a.remove();
        b.remove();
        assert_eq!(a.destroyed.load(Ordering::SeqCst), 1);
        assert_eq!(b.destroyed.load(Ordering::SeqCst), 1);
        assert_eq!(fixture_module_pins(), 0);
    }
}

#[test]
fn fifo_irq_ingress_uncertain_mask_pending_and_retry() {
    let _lock = TEST_LOCK.lock().unwrap();
    unsafe {
        let mut a = Prepared::new();
        assert_eq!(a.publish(), 0);
        let lease = registry::acquire(a.key).unwrap();
        fixture_ingress_config(a.pci, 0x1000, 0);
        let owner = prepare(lease.try_clone().unwrap(), a.key);
        assert_eq!(owner.mask(), Ok(()));
        assert_eq!(owner.enable(&lease, a.key), Ok(()));
        fixture_ingress_pending(0x100);
        // Pending sample succeeds; selected clear write fails.
        fixture_ingress_fail(2);
        assert_eq!(owner.capture(), Err(-5));
        assert!(owner.progress().pending);
        assert!(!owner.progress().masked);
        assert_eq!(owner.service(|| panic!("unmasked service entered")), Err(-16));
        fixture_ingress_fail(0);
        fixture_ingress_ignore(true, false);
        assert_eq!(owner.capture(), Err(-5)); // write succeeds but bit stays enabled
        assert_eq!(fixture_ingress_enabled(), 0x1100);
        fixture_ingress_ignore(false, false);
        assert_eq!(owner.capture(), Ok(true));
        assert_eq!(fixture_ingress_enabled(), 0x1000);
        assert_eq!(owner.service(|| Err(-5)), Err(-5));
        assert!(owner.progress().pending);
        assert_eq!(owner.service(|| Ok(())), Err(-11)); // pending still asserted
        assert_eq!(owner.enable(&lease, a.key), Err(-16));
        fixture_event_process(false);
        assert_eq!(owner.service(|| panic!("IRQ service entered")), Err(-11));
        fixture_event_process(true);
        assert_eq!(owner.service(|| { fixture_ingress_pending(0); Ok(()) }), Ok(()));
        assert_eq!(owner.confirm_idle(), Ok(()));
        // A successful clear write followed by failed readback is not a
        // masking receipt, even when the fixture's bit really is clear.
        assert_eq!(owner.enable(&lease, a.key), Ok(()));
        fixture_ingress_pending(0x100);
        fixture_ingress_fail(3);
        assert_eq!(owner.capture(), Err(-5));
        assert_eq!(fixture_ingress_enabled(), 0x1000);
        assert!(!owner.progress().masked && owner.progress().pending);
        assert_eq!(owner.service(|| panic!("unconfirmed mask")), Err(-16));
        fixture_ingress_fail(0);
        assert_eq!(owner.capture(), Ok(true));
        fixture_ingress_fail(3); // pre-mask check, post-mask check, pending sample
        assert_eq!(owner.service(|| { fixture_ingress_pending(0); Ok(()) }), Err(-5));
        assert!(owner.progress().masked && owner.progress().pending);
        assert_eq!(owner.confirm_idle(), Err(-16));
        fixture_ingress_fail(0);
        assert_eq!(owner.service(|| Ok(())), Ok(()));
        assert_eq!(owner.confirm_idle(), Ok(()));
        // Failed enable readback preserves uncertainty; explicit mask/service
        // recovery is required even if the source never actually asserted.
        fixture_ingress_ignore(false, true);
        assert_eq!(owner.enable(&lease, a.key), Err(-5));
        assert!(owner.progress().pending);
        fixture_ingress_ignore(false, false);
        assert_eq!(owner.mask(), Ok(()));
        assert_eq!(owner.service(|| Ok(())), Ok(()));
        // A pending source first observed at retirement must not vanish.
        fixture_ingress_pending(0x100);
        assert_eq!(owner.confirm_idle(), Err(-11));
        let owner = match owner.release() {
            Err((-16, retained)) => retained,
            _ => panic!("released unresolved work"),
        };
        assert_eq!(owner.service(|| { fixture_ingress_pending(0); Ok(()) }), Ok(()));
        // An all-ones MMIO value is not a successful hardware sample.
        assert_eq!(owner.enable(&lease, a.key), Ok(()));
        fixture_ingress_pending(u32::MAX);
        assert_eq!(owner.capture(), Err(-19));
        assert!(owner.progress().masked && owner.progress().pending);
        fixture_ingress_pending(0);
        assert_eq!(owner.service(|| Ok(())), Ok(()));
        release(owner);
        drop(lease);
        a.remove();
        assert_eq!(a.destroyed.load(Ordering::SeqCst), 1);
        assert_eq!(fixture_module_pins(), 0);
    }
}
