use super::{fault_ring::*, linux_dma::LinuxDma, *};
use nv_rs_abi::NvStatus;
use nv_rs_core::{
    gpu::{registers::RegisterIo, RuntimeVariant},
    mmu::fault_ring::{Backing, FaultPointers, Phase, Ring},
};
use std::{cell::RefCell, rc::Rc};
extern "C" {
    fn fixture_fault_produce(index: u32, packet: *const u32) -> i32;
    fn fixture_fault_word(index: u32, word: u32, value: *mut u32) -> i32;
    fn fixture_dma_acquires() -> u32;
    fn fixture_dma_releases() -> u32;
}
#[derive(Default)]
struct Calls {
    writes: Vec<(u32, u32)>,
    reads: Vec<u32>,
    get_word: u32,
    put_word: u32,
    read_fail: bool,
    drops: usize,
    fail: bool,
}
struct Io(Rc<RefCell<Calls>>);
impl Drop for Io {
    fn drop(&mut self) {
        self.0.borrow_mut().drops += 1;
    }
}
impl RegisterIo for Io {
    fn read32(&mut self, offset: u32) -> Result<u32, NvStatus> {
        let mut calls = self.0.borrow_mut();
        calls.reads.push(offset);
        if calls.read_fail {
            return Err(NvStatus(0x55));
        }
        match offset {
            0x10102c => Ok(calls.get_word),
            0x101030 => Ok(calls.put_word),
            _ => panic!("unexpected read {offset:#x}"),
        }
    }
    fn write32(&mut self, o: u32, v: u32) -> Result<(), NvStatus> {
        let mut calls = self.0.borrow_mut();
        calls.writes.push((o, v));
        if calls.fail {
            Err(NvStatus(0x55))
        } else {
            Ok(())
        }
    }
}
fn owner(pci: *mut c_void, entries: u32) -> LinuxFaultRing<Gv100Registers<Io>> {
    let backend = unsafe { LinuxDma::from_owned_pci(pci, 40) }.unwrap();
    match LinuxFaultRing::prepare(backend, entries) {
        Ok(x) => x,
        Err(_) => panic!("prepare"),
    }
}
fn activate(owner: &mut LinuxFaultRing<Gv100Registers<Io>>, calls: Rc<RefCell<Calls>>) {
    let registers = match Gv100Registers::new(Io(calls), 0x200, RuntimeVariant::PfMonolithic) {
        Ok(x) => x,
        Err(_) => panic!("registers"),
    };
    assert!(unsafe { owner.activate(registers) }.is_ok());
}
fn produce(index: u32, tag: u32) {
    let packet = [tag, 2, 3, 4, 5, 6, 7, 0x80000008];
    assert_eq!(unsafe { fixture_fault_produce(index, packet.as_ptr()) }, 0);
}
#[test]
fn actual_coherent_ring_transfer_wrap_clear_and_explicit_teardown() {
    let _lock = OS_MOCK_LOCK.lock().unwrap();
    let pci = unsafe { fixture_pci_create() };
    let calls = Rc::new(RefCell::new(Calls::default()));
    let mut owner = owner(pci, 4);
    assert_eq!(owner.dma_address().unwrap() & 4095, 0);
    assert!(owner.header(0).is_err());
    produce(3, 0x33);
    produce(0, 0x44);
    activate(&mut owner, calls.clone());
    assert!(owner.packet(3).is_err());
    assert!(owner.acquire_payload().is_err());
    let acquire = unsafe { fixture_dma_acquires() };
    let release = unsafe { fixture_dma_releases() };
    let mut ring = match Ring::<_, 4>::new(owner, RuntimeVariant::PfMonolithic, false, 3, 9) {
        Ok(r) => r,
        Err(_) => panic!("ring"),
    };
    assert_eq!(ring.copy_nonpolling(), Ok(2));
    assert_eq!(ring.cached_get(), 1);
    assert_eq!(calls.borrow().writes, [(0x10102c, 1)]);
    assert!(unsafe { fixture_dma_acquires() } > acquire);
    assert_eq!(unsafe { fixture_dma_releases() }, release + 2);
    for index in [3, 0] {
        for word in 0..8 {
            let mut value = 99;
            assert_eq!(unsafe { fixture_fault_word(index, word, &mut value) }, 0);
            assert_eq!(value, 0);
        }
    }
    let (mut owner, packets) = ring.into_retained_parts();
    assert_eq!(packets.phase, Phase::Idle);
    assert_eq!(packets.generation, 10);
    assert_eq!(packets.queued(), 2);
    assert_eq!(packets.queued_packet(0).unwrap().0[0], 0x33);
    assert_eq!(packets.queued_packet(1).unwrap().0[0], 0x44);
    assert_eq!(
        owner.close_unpublished(),
        Err(super::fault_ring::Error::State)
    );
    let registers = unsafe { owner.close_after_quiescence() }.unwrap().unwrap();
    assert_eq!(unsafe { fixture_live_dma() }, 0);
    assert_eq!(calls.borrow().drops, 0);
    drop(registers.into_io());
    assert_eq!(calls.borrow().drops, 1);
    assert_eq!(unsafe { fixture_pci_close(pci) }, 0);
}
#[test]
fn uncertain_get_and_close_failure_retain_packets_and_register_pins() {
    let _lock = OS_MOCK_LOCK.lock().unwrap();
    let pci = unsafe { fixture_pci_create() };
    let calls = Rc::new(RefCell::new(Calls {
        fail: true,
        ..Calls::default()
    }));
    let mut owner = owner(pci, 2);
    produce(0, 0x77);
    activate(&mut owner, calls.clone());
    let mut ring = match Ring::<_, 2>::new(owner, RuntimeVariant::PfMonolithic, false, 0, 0) {
        Ok(r) => r,
        Err(_) => panic!("ring"),
    };
    assert!(ring.copy_nonpolling().is_err());
    assert_eq!(ring.phase(), Phase::Failed);
    assert_eq!(ring.cached_get(), 0);
    assert_eq!(ring.queued(), 1);
    assert!(ring.copy_nonpolling().is_err());
    let (mut owner, packets) = ring.into_retained_parts();
    unsafe { fixture_fail_context_closes(1) };
    assert!(unsafe { owner.close_after_quiescence() }.is_err());
    assert_eq!(calls.borrow().drops, 0);
    assert_eq!(packets.queued_packet(0).unwrap().0[0], 0x77);
    let registers = unsafe { owner.close_after_quiescence() }.unwrap().unwrap();
    drop(registers);
    assert_eq!(calls.borrow().drops, 1);
    assert_eq!(unsafe { fixture_pci_close(pci) }, 0);
}
#[test]
fn removal_blocks_shared_access_but_allows_quiesced_cleanup() {
    let _lock = OS_MOCK_LOCK.lock().unwrap();
    let pci = unsafe { fixture_pci_create() };
    let calls = Rc::new(RefCell::new(Calls::default()));
    let mut owner = owner(pci, 2);
    produce(0, 0x66);
    activate(&mut owner, calls.clone());
    unsafe { fixture_pci_remove(pci) };
    assert!(owner.header(0).is_err());
    assert!(owner.clear_packet(0).is_err());
    assert!(calls.borrow().writes.is_empty());
    drop(unsafe { owner.close_after_quiescence() }.unwrap());
    assert_eq!(unsafe { fixture_live_dma() }, 0);
    assert_eq!(unsafe { fixture_pci_close(pci) }, 0);
}
#[path = "fault_backing_vectors.rs"]
mod original;
#[test]
fn selected_get_words_match_whole_original_hal_instructions() {
    for &(delta, index, offset, word) in original::GET {
        let calls = Rc::new(RefCell::new(Calls::default()));
        let mut registers =
            match Gv100Registers::new(Io(calls.clone()), delta, RuntimeVariant::PfMonolithic) {
                Ok(r) => r,
                Err(_) => panic!("selected HAL"),
            };
        registers.clear_nonreplayable_interrupt().unwrap();
        assert!(calls.borrow().writes.is_empty());
        registers.publish_get(index).unwrap();
        assert_eq!(calls.borrow().writes, [(offset, word)]);
    }
    let calls = Rc::new(RefCell::new(Calls::default()));
    assert!(
        Gv100Registers::new(Io(calls.clone()), u32::MAX, RuntimeVariant::PfMonolithic).is_err()
    );
    assert!(Gv100Registers::new(Io(calls.clone()), 0, RuntimeVariant::PfKernelOnly).is_err());
    assert!(calls.borrow().writes.is_empty());
}
#[test]
fn unpublished_and_invalid_preparation_keep_explicit_cleanup_available() {
    let _lock = OS_MOCK_LOCK.lock().unwrap();
    let pci = unsafe { fixture_pci_create() };
    let backend = unsafe { LinuxDma::from_owned_pci(pci, 40) }.unwrap();
    let mut rejected = match LinuxFaultRing::<Gv100Registers<Io>>::prepare(backend, 0) {
        Err((super::fault_ring::Error::Invalid, owner)) => owner,
        _ => panic!("zero count accepted"),
    };
    rejected.close_unpublished().unwrap();
    let mut owner = owner(pci, 2);
    owner.close_unpublished().unwrap();
    assert_eq!(unsafe { fixture_live_dma() }, 0);
    assert_eq!(unsafe { fixture_pci_close(pci) }, 0);
}

#[test]
fn group_wait_provider_pf_pointer_fields_and_route() {
    let calls = Rc::new(RefCell::new(Calls {
        get_word: 0xfff0_0003,
        put_word: 0xabc0_0002,
        ..Calls::default()
    }));
    let mut regs = Gv100Registers::new(Io(calls.clone()), 0x200, RuntimeVariant::PfMonolithic)
        .ok().unwrap();
    assert_eq!(regs.read_get(), Ok(3));
    assert_eq!(regs.read_put(), Ok(2));
    assert_eq!(calls.borrow().reads, [0x10102c, 0x101030]);
    assert!(calls.borrow().writes.is_empty());
    calls.borrow_mut().read_fail = true;
    assert_eq!(regs.read_get(), Err(NvStatus(0x55)));
    assert_eq!(regs.read_put(), Err(NvStatus(0x55)));
    let count = calls.borrow().reads.len();
    let mut overflow = Gv100Registers::new(
        Io(calls.clone()), u32::MAX - 3 - 0x100e2c, RuntimeVariant::PfMonolithic,
    ).ok().unwrap();
    assert_eq!(overflow.read_put(), Err(NvStatus::INVALID_ARGUMENT));
    assert_eq!(calls.borrow().reads.len(), count);
}

#[test]
fn group_wait_provider_actual_linux_ring_checks_activation_capacity_and_errors() {
    use nv_rs_core::fifo::group_wait::fault_buffer_idle;
    let _lock = OS_MOCK_LOCK.lock().unwrap();
    let pci = unsafe { fixture_pci_create() };
    let calls = Rc::new(RefCell::new(Calls::default()));
    let mut owner = owner(pci, 4);
    assert_eq!(owner.read_hw_get(), Err(NvStatus(0x40)));
    assert_eq!(owner.read_hw_put(), Err(NvStatus(0x40)));
    assert!(calls.borrow().reads.is_empty());
    activate(&mut owner, calls.clone());
    calls.borrow_mut().put_word = 4;
    assert_eq!(owner.read_hw_put(), Err(NvStatus(0x40)));
    calls.borrow_mut().get_word = u32::MAX;
    assert_eq!(owner.read_hw_get(), Err(NvStatus(0x40)));
    calls.borrow_mut().get_word = 0xfff0_0002;
    calls.borrow_mut().put_word = 0x8000_0002;
    calls.borrow_mut().reads.clear();
    let mut ring = Ring::<_, 4>::new(owner, RuntimeVariant::PfMonolithic, false, 1, 17)
        .ok().unwrap();
    assert_eq!(fault_buffer_idle(&mut ring), Ok(true));
    assert_eq!(ring.cached_get(), 1);
    assert_eq!(calls.borrow().reads, [0x10102c, 0x101030, 0x10102c]);
    assert!(calls.borrow().writes.is_empty());
    calls.borrow_mut().read_fail = true;
    assert_eq!(fault_buffer_idle(&mut ring), Err(NvStatus(0x55)));
    let (mut owner, packets) = ring.into_retained_parts();
    assert_eq!(packets.generation, 17);
    assert_eq!(packets.queued(), 0);
    // Fixture-only explicit quiescence. Never infer it from the sample.
    let regs = unsafe { owner.close_after_quiescence() }.unwrap().unwrap();
    let count = calls.borrow().reads.len();
    assert_eq!(owner.read_hw_get(), Err(NvStatus(0x40)));
    assert_eq!(owner.read_hw_put(), Err(NvStatus(0x40)));
    assert_eq!(calls.borrow().reads.len(), count);
    assert_eq!(unsafe { fixture_live_dma() }, 0);
    drop(regs);
    assert_eq!(unsafe { fixture_pci_close(pci) }, 0);
}

#[test]
fn group_wait_provider_actual_fault_owner_blocks_soft_removal() {
    use core::sync::atomic::{AtomicI32, AtomicU32, Ordering};
    use nv_rs_core::fifo::group_wait::fault_buffer_idle;
    let _lock = OS_MOCK_LOCK.lock().unwrap();
    let destroyed = AtomicU32::new(0);
    let retries = AtomicU32::new(0);
    let closed = AtomicI32::new(-999);
    let calls = Rc::new(RefCell::new(Calls::default()));
    unsafe {
        let (gpu, pci) = prepare_pinned_gpu(&destroyed, &retries, &closed);
        let lease = kernel_gpu::GpuLease::acquire_pinned(gpu).unwrap();
        let mut owner = super::fault_owner::FaultOwner::<Gv100Registers<Io>>::prepare(lease, pci, 32, 4)
            .ok().unwrap();
        let regs = Gv100Registers::new(Io(calls.clone()), 0x200, RuntimeVariant::PfMonolithic)
            .ok().unwrap();
        assert_eq!(owner.read_hw_get(), Err(NvStatus(0x40)));
        assert!(owner.activate(regs).is_ok());
        let mut ring = Ring::<_, 4>::new(owner, RuntimeVariant::PfMonolithic, false, 0, 0)
            .ok().unwrap();
        assert_eq!(fault_buffer_idle(&mut ring), Ok(true));
        assert_eq!(calls.borrow().reads, [0x10102c, 0x101030, 0x10102c]);
        assert_eq!(fixture_module_pins(), 1);
        // The register fixture itself would still answer successfully.
        kernel_gpu::nv_rs_gpu_mark_removed(gpu);
        let count = calls.borrow().reads.len();
        assert_eq!(fault_buffer_idle(&mut ring), Err(NvStatus(0x40)));
        assert_eq!(calls.borrow().reads.len(), count);
        let (mut owner, packets) = ring.into_retained_parts();
        assert_eq!(packets.generation, 0);
        fixture_pci_remove(pci);
        kernel_gpu::nv_rs_gpu_release_driver(gpu);
        assert_eq!(destroyed.load(Ordering::Acquire), 0);
        assert_eq!(fixture_module_pins(), 1);
        let regs = owner.close_after_quiescence().unwrap().unwrap();
        assert_eq!(fixture_live_dma(), 0);
        assert_eq!(fixture_module_pins(), 0);
        assert_eq!(destroyed.load(Ordering::Acquire), 1);
        assert_eq!(closed.load(Ordering::Acquire), 0);
        drop(regs);
    }
}
