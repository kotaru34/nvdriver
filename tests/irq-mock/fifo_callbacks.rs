//! Actual C IRQ adapter -> stable Rust FIFO callbacks -> C053 ingress.
//! The provider is a fixture, not original FIFO dispatch or real hardware.
use super::{fifo_irq_callbacks::{Allocation, FifoService}, fifo_irq_ingress::FifoIngress,
    gpu, registry, Prepared, TEST_LOCK};
use core::{ffi::c_void, ptr::NonNull, sync::atomic::{AtomicI32, AtomicU32, Ordering}};
use nv_rs_core::gpu::{gv100::stall_routes::{Engine, Engines, StallRoutes}, RuntimeVariant};
use std::sync::Arc;
extern "C" {
    fn fixture_irq_register(pci: *mut c_void, out: *mut *mut c_void) -> i32;
    fn fixture_irq_register_legacy(pci: *mut c_void, out: *mut *mut c_void) -> i32;
    fn nv_rs_irq_close(raw: *mut c_void) -> i32;
    fn fixture_irq_dispatch(threaded: bool) -> i32;
    fn fixture_irq_handlers() -> u32;
    fn fixture_irq_module_refs() -> u32;
    fn fixture_ingress_config(pci: *mut c_void, enabled: u32, pending: u32);
    fn fixture_ingress_pending(pending: u32);
    fn fixture_ingress_fail(at: u32);
    fn fixture_ingress_enabled() -> u32;
    fn fixture_ingress_locked() -> bool;
    fn fixture_fault_cpu_fail_alloc(fail: bool);
    fn fixture_fault_cpu_fail_free(count: u32);
    fn fixture_fault_cpu_live() -> u32;
    fn fixture_module_pins() -> u32;
}
#[derive(Default)]
struct Calls {
    enables: AtomicU32,
    services: AtomicU32,
    drains: AtomicU32,
    enable_error: AtomicI32,
    service_error: AtomicI32,
    drain_error: AtomicI32,
}
struct Provider(Arc<Calls>);
unsafe impl FifoService for Provider {
    fn before_enable(&self) -> Result<(), i32> {
        assert!(!unsafe { fixture_ingress_locked() });
        self.0.enables.fetch_add(1, Ordering::SeqCst);
        match self.0.enable_error.load(Ordering::SeqCst) { 0 => Ok(()), code => Err(code) }
    }
    fn service(&self) -> Result<(), i32> {
        assert!(!unsafe { fixture_ingress_locked() });
        self.0.services.fetch_add(1, Ordering::SeqCst);
        match self.0.service_error.load(Ordering::SeqCst) {
            0 => { unsafe { fixture_ingress_pending(0) }; Ok(()) }
            code => Err(code),
        }
    }
    fn drain(&self) -> Result<(), i32> {
        assert!(!unsafe { fixture_ingress_locked() });
        self.0.drains.fetch_add(1, Ordering::SeqCst);
        match self.0.drain_error.load(Ordering::SeqCst) { 0 => Ok(()), code => Err(code) }
    }
}
unsafe fn ingress(lease: gpu::GpuLease, key: registry::Key) -> FifoIngress {
    let mut engines = Engines::default();
    engines.insert(Engine::new(4).unwrap());
    match FifoIngress::prepare(lease, key, RuntimeVariant::PfMonolithic,
        &StallRoutes::new(&[]), &engines) {
        Ok(value) => value, Err((code, _)) => panic!("ingress: {code}"),
    }
}
unsafe fn allocate(value: FifoIngress, provider: Provider) -> Allocation<Provider> {
    match Allocation::allocate(value, provider) {
        Ok(value) => value, Err((code, _, _)) => panic!("allocate: {code}"),
    }
}
unsafe fn register(p: &Prepared) -> NonNull<c_void> {
    let mut raw = core::ptr::null_mut();
    assert_eq!(fixture_irq_register(p.pci, &mut raw), 0);
    NonNull::new(raw).unwrap()
}
unsafe fn reclaim(allocation: Allocation<Provider>) {
    let (ingress, provider) = match allocation.reclaim() {
        Ok(value) => value, Err((code, _)) => panic!("reclaim: {code}"),
    };
    drop(provider);
    match ingress.release() {
        Ok(lease) => drop(lease), Err((code, _)) => panic!("release: {code}"),
    }
}

#[test]
fn fifo_irq_callbacks_dispatch_retry_and_retirement() {
    let _lock = TEST_LOCK.lock().unwrap();
    unsafe {
        let mut a = Prepared::new();
        assert_eq!(a.publish(), 0);
        let lease = registry::acquire(a.key).unwrap();
        fixture_ingress_config(a.pci, 0, 0);
        let calls = Arc::new(Calls::default());
        let value = ingress(lease.try_clone().unwrap(), a.key);
        let allocation = allocate(value, Provider(calls.clone()));
        let raw = register(&a);
        let mut owner = match allocation.bind(raw, lease.try_clone().unwrap(), a.key) {
            Ok(owner) => owner, Err((code, _, _)) => panic!("bind: {code}"),
        };
        assert_eq!(fixture_fault_cpu_live(), 1);
        assert!(owner.fifo_progress().unwrap().masked);
        assert_eq!(owner.arm(&lease, a.key), Ok(()));
        assert_eq!(calls.enables.load(Ordering::SeqCst), 1);
        assert_eq!(fixture_irq_dispatch(false), 0);
        fixture_ingress_pending(0x100);
        assert_eq!(fixture_irq_dispatch(false), 2);
        assert_eq!(fixture_ingress_enabled(), 0);
        calls.service_error.store(-5, Ordering::SeqCst);
        assert_eq!(fixture_irq_dispatch(true), 1); // void ABI, not completion
        assert_eq!(owner.fifo_progress().unwrap().error, -5);
        assert!(owner.fifo_progress().unwrap().pending);
        calls.service_error.store(0, Ordering::SeqCst);
        assert_eq!(owner.retry_fifo(), Ok(()));
        assert_eq!(calls.services.load(Ordering::SeqCst), 2);
        assert!(!owner.fifo_progress().unwrap().pending);
        assert_eq!(fixture_ingress_enabled(), 0);
        assert_eq!(owner.quiesce(), Ok(()));
        assert_eq!(owner.arm(&lease, a.key), Ok(()));
        fixture_ingress_fail(1);
        assert_eq!(fixture_irq_dispatch(false), 2);
        assert_eq!(owner.fifo_progress().unwrap().error, -5);
        fixture_ingress_fail(0);
        assert_eq!(fixture_irq_dispatch(true), 1);
        assert!(!owner.fifo_progress().unwrap().pending);
        assert_eq!(fixture_ingress_enabled(), 0);
        assert!(matches!(owner.finish_fifo(), Err(-16)));
        assert_eq!(calls.drains.load(Ordering::SeqCst), 0);
        assert_eq!(owner.close_irq(), Ok(()));
        assert_eq!(fixture_irq_handlers(), 0);
        calls.drain_error.store(-11, Ordering::SeqCst);
        assert!(matches!(owner.finish_fifo(), Err(-11)));
        assert_eq!(fixture_fault_cpu_live(), 1);
        calls.drain_error.store(0, Ordering::SeqCst);
        fixture_ingress_pending(0x100);
        assert!(matches!(owner.finish_fifo(), Err(-11)));
        assert!(owner.fifo_progress().unwrap().pending);
        assert_eq!(owner.retry_fifo(), Ok(()));
        let (held, allocation) = owner.finish_fifo().unwrap();
        assert_eq!(calls.drains.load(Ordering::SeqCst), 3);
        assert_eq!(fixture_irq_module_refs(), 0);
        fixture_fault_cpu_fail_free(1);
        let allocation = match allocation.reclaim() {
            Err((-11, retained)) => retained, _ => panic!("lost allocation on free error"),
        };
        assert_eq!(fixture_fault_cpu_live(), 1);
        reclaim(allocation);
        assert_eq!(fixture_fault_cpu_live(), 0);
        drop(held);
        drop(lease);
        a.remove();
        assert_eq!(a.destroyed.load(Ordering::SeqCst), 1);
        assert_eq!(fixture_module_pins(), 0);
    }
}

#[test]
fn fifo_irq_callbacks_allocation_binding_and_close_failures() {
    let _lock = TEST_LOCK.lock().unwrap();
    unsafe {
        let mut a = Prepared::new();
        let mut b = Prepared::new();
        assert_eq!(a.publish(), 0);
        assert_eq!(b.publish(), 0);
        let lease = registry::acquire(a.key).unwrap();
        let foreign = registry::acquire(b.key).unwrap();
        fixture_ingress_config(a.pci, 0, 0);
        let calls = Arc::new(Calls::default());
        let value = ingress(lease.try_clone().unwrap(), a.key);
        fixture_fault_cpu_fail_alloc(true);
        let (value, provider) = match Allocation::allocate(value, Provider(calls.clone())) {
            Err((-12, value, provider)) => (value, provider), _ => panic!("allocation failure"),
        };
        fixture_fault_cpu_fail_alloc(false);
        let allocation = allocate(value, provider);
        let mut legacy = core::ptr::null_mut();
        assert_eq!(fixture_irq_register_legacy(a.pci, &mut legacy), 0);
        let allocation = match allocation.bind(NonNull::new(legacy).unwrap(),
                                               lease.try_clone().unwrap(), a.key) {
            Err((-95, returned, allocation)) => { drop(returned); allocation }
            _ => panic!("shared INTx binding"),
        };
        assert_eq!(fixture_ingress_enabled(), 0);
        assert_eq!(nv_rs_irq_close(legacy), 0);
        let raw = register(&a);
        let allocation = match allocation.bind(raw, foreign.try_clone().unwrap(), b.key) {
            Err((-19, returned, allocation)) => { drop(returned); allocation }
            _ => panic!("foreign binding"),
        };
        fixture_ingress_fail(1);
        let allocation = match allocation.bind(raw, lease.try_clone().unwrap(), a.key) {
            Err((-5, returned, allocation)) => { drop(returned); allocation }
            _ => panic!("failed mask binding"),
        };
        fixture_ingress_fail(0);
        let mut owner = match allocation.bind(raw, lease.try_clone().unwrap(), a.key) {
            Ok(owner) => owner, Err((code, _, _)) => panic!("retry bind: {code}"),
        };
        assert!(owner.fifo_progress().unwrap().pending);
        assert_eq!(owner.retry_fifo(), Ok(()));
        calls.enable_error.store(-5, Ordering::SeqCst);
        assert_eq!(owner.arm(&lease, a.key), Err(-5));
        assert_eq!(fixture_irq_dispatch(false), 0);
        calls.enable_error.store(0, Ordering::SeqCst);
        assert_eq!(owner.arm(&lease, a.key), Ok(()));
        fixture_ingress_fail(1);
        assert_eq!(owner.close_irq(), Err(-5));
        assert_eq!(fixture_irq_handlers(), 2);
        assert!(owner.fifo_progress().unwrap().pending);
        assert_eq!(owner.arm(&lease, a.key), Err(-16));
        assert!(matches!(owner.finish_fifo(), Err(-16)));
        fixture_ingress_fail(0);
        assert_eq!(owner.close_irq(), Ok(()));
        assert_eq!(owner.retry_fifo(), Ok(()));
        let (held, allocation) = owner.finish_fifo().unwrap();
        reclaim(allocation);
        drop(held);
        drop(foreign);
        drop(lease);
        a.remove();
        b.remove();
        assert_eq!(fixture_fault_cpu_live(), 0);
        assert_eq!(fixture_module_pins(), 0);
    }
}
