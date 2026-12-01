#![allow(dead_code)]
#[path = "../../src/nvidia/kernel/clock.rs"]
mod clock;
#[path = "../../src/nvidia/kernel/scheduling.rs"]
mod scheduling;
#[path = "../../src/nvidia/kernel/device_software.rs"]
mod device_software;
#[path = "../../src/nvidia/kernel/dma.rs"]
mod dma;
#[path = "../../src/nvidia/kernel/gpu.rs"]
mod gpu;
#[path = "../../src/nvidia/kernel/hypervisor.rs"]
mod hypervisor;
#[path = "../../src/nvidia/kernel/pf_software.rs"]
mod pf_software;
#[path = "../../src/nvidia/kernel/registry.rs"]
mod registry;
#[path = "../../src/nvidia/kernel/software_manager.rs"]
mod software_manager;
#[path = "../../src/nvidia/kernel/system_os.rs"]
mod system_os;
#[path = "../../src/nvidia/kernel/system_platform.rs"]
mod system_platform;
#[path = "../../src/nvidia/kernel/thread.rs"]
mod thread;
#[path = "../../src/nvidia/kernel/thread_state.rs"]
mod thread_state;
#[path = "../../src/nvidia/kernel/timeout_runtime.rs"]
mod timeout_runtime;
#[path = "../../src/nvidia/src/mmu/engine_cache_vectors.rs"]
mod topology_vectors;
use core::{
    ffi::c_void,
    mem::MaybeUninit,
    sync::atomic::{AtomicU32, Ordering},
};
use nv_rs_abi::NvStatus;
use nv_rs_core::gpu::thread_timeout::{Database, Node, Services};
use nv_rs_core::hypervisor::HypervisorType;
use std::{
    num::NonZeroU32,
    sync::{Arc, Mutex},
};
static LOCK: Mutex<()> = Mutex::new(());
extern "C" {
    fn fixture_pci_create() -> *mut c_void;
    fn fixture_pci_close(p: *mut c_void) -> i32;
    fn fixture_pci_remove(p: *mut c_void);
    fn fixture_module_pins() -> u32;
    fn fixture_fault_cpu_live() -> u32;
    fn fixture_cpu_alloc_at(n: u32);
    fn fixture_cpu_free_at(n: u32);
    fn fixture_cpu_alloc_calls() -> u32;
    fn fixture_operation_create() -> *mut c_void;
    fn fixture_operation_lock(p: *mut c_void) -> i32;
    fn fixture_operation_unlock(p: *mut c_void);
    fn fixture_operation_destroy(p: *mut c_void);
    fn fixture_context(pid: u64, cpu: u32, context: u32, flags: u32);
    fn fixture_fail_context_closes(n: u32);
    fn fixture_boot_config(boot4: u32, fail_at: u32);
    fn fixture_boot_reads() -> u32;
    fn fixture_boot_offset(index: u32) -> u64;
    fn fixture_topology_config(pci: *mut c_void, cfg: u32, masks: *const u32,
                               words: *const u32, fail_at: u32);
    fn fixture_topology_reads() -> u32;
    fn fixture_topology_offset(index: u32) -> u64;
}
struct Counts {
    destroyed: AtomicU32,
    retries: AtomicU32,
}
struct Owner {
    gpu: *mut MaybeUninit<gpu::KernelGpu>,
    pci: *mut c_void,
    operation: *mut c_void,
    counts: Arc<Counts>,
}
unsafe extern "C" fn destroy(p: *mut c_void) {
    let o = Box::from_raw(p.cast::<Owner>());
    assert_eq!(fixture_pci_close(o.pci), 0);
    fixture_operation_destroy(o.operation);
    o.counts.destroyed.fetch_add(1, Ordering::AcqRel);
    drop(Box::from_raw(o.gpu));
}
unsafe extern "C" fn retry(p: *mut c_void) {
    (&(*p.cast::<Owner>()).counts)
        .retries
        .fetch_add(1, Ordering::AcqRel);
}
unsafe extern "C" fn lock(p: *mut c_void) -> i32 {
    fixture_operation_lock((*p.cast::<Owner>()).operation)
}
unsafe extern "C" fn unlock(p: *mut c_void) {
    fixture_operation_unlock((*p.cast::<Owner>()).operation)
}
unsafe fn make() -> (*mut gpu::KernelGpu, *mut c_void, Arc<Counts>) {
    let pci = fixture_pci_create();
    let raw = Box::into_raw(Box::new(MaybeUninit::<gpu::KernelGpu>::uninit()));
    let counts = Arc::new(Counts {
        destroyed: AtomicU32::new(0),
        retries: AtomicU32::new(0),
    });
    let owner = Box::into_raw(Box::new(Owner {
        gpu: raw,
        pci,
        operation: fixture_operation_create(),
        counts: counts.clone(),
    }));
    let info = gpu::ProbeInfo {
        vendor: 0x10de,
        device: 0x1db5,
        subvendor: 0x10de,
        subdevice: 0,
        boot0: 0x140000a1,
        boot1: 0,
        boot42: 0x14000000,
    };
    assert_eq!(
        gpu::nv_rs_gpu_prepare_owned(
            pci,
            &info,
            raw.cast(),
            owner.cast(),
            Some(destroy),
            Some(retry),
            Some(lock),
            Some(unlock)
        ),
        0
    );
    // Identical PCI tuples deliberately do not collapse distinct storage owners.
    assert_eq!(
        gpu::nv_rs_gpu_set_probe_identity(raw.cast(), 0, 0x1a, 0, 0, 0),
        0
    );
    (raw.cast(), pci, counts)
}
unsafe fn remove(raw: *mut gpu::KernelGpu, pci: *mut c_void) {
    gpu::nv_rs_gpu_mark_removed(raw);
    fixture_pci_remove(pci);
    gpu::nv_rs_gpu_release_driver(raw);
}
struct Clock(u64);
impl Services for Clock {
    fn monotonic_ns(&mut self) -> Result<u64, NvStatus> {
        self.0 += 1;
        Ok(self.0)
    }
    fn delay_us(&mut self, _: u32) -> Result<(), NvStatus> {
        panic!("unexpected delay")
    }
    fn print_node(&mut self, _: &Node) -> Result<(), NvStatus> {
        panic!("unexpected diagnostic")
    }
    fn log_configured_timeout(&mut self, _: u64) -> Result<(), NvStatus> {
        panic!("unexpected expiry")
    }
    fn assert_timeout(&mut self) -> Result<(), NvStatus> {
        panic!("unexpected assert")
    }
    fn schedule_cpu(&mut self) -> Result<NvStatus, NvStatus> {
        panic!("unexpected yield")
    }
    fn log_yield(&mut self) -> Result<(), NvStatus> {
        panic!("unexpected log")
    }
}
fn setup() {
    unsafe {
        fixture_cpu_alloc_at(0);
        fixture_cpu_free_at(0);
        fixture_context(0x9888, 0, 0, 0)
    }
    software_manager::initialize(HypervisorType::Unknown).unwrap();
}
fn teardown() {
    software_manager::shutdown().unwrap();
    assert_eq!(unsafe { fixture_fault_cpu_live() }, 0);
    assert_eq!(unsafe { fixture_module_pins() }, 0);
}
#[test]
fn distinct_installed_graphs_and_real_scoped_timeout_identity() {
    let _lock = LOCK.lock().unwrap();
    setup();
    unsafe {
        let (a, pa, ca) = make();
        let (b, pb, cb) = make();
        let la = gpu::GpuLease::acquire_pinned(a).unwrap();
        let lb = gpu::GpuLease::acquire_pinned(b).unwrap();
        let mut ga = la.lock_register_io().unwrap();
        let mut gb = lb.lock_register_io().unwrap();
        assert!(device_software::prepare(&la, &mut gb).is_err());
        device_software::prepare(&la, &mut ga).unwrap();
        let calls = fixture_cpu_alloc_calls();
        device_software::prepare(&la, &mut ga).unwrap();
        assert_eq!(fixture_cpu_alloc_calls(), calls);
        device_software::prepare(&lb, &mut gb).unwrap();
        let first = device_software::with(&la, &mut ga, |v| {
            (
                v.timeout_key(),
                v.parent.logical_base().unwrap(),
                v.parent.timeout_fields().unwrap().instance,
            )
        })
        .unwrap();
        let second = device_software::with(&lb, &mut gb, |v| {
            (
                v.timeout_key(),
                v.parent.logical_base().unwrap(),
                v.parent.timeout_fields().unwrap().instance,
            )
        })
        .unwrap();
        assert_ne!(first.0, second.0);
        assert_ne!(first.1, second.1);
        assert_ne!(first.2, second.2);
        assert_eq!(software_manager::shutdown(), Err(-16));
        let registry = thread_state::Registry::new(
            Database {
                setup_flags: 0x87,
                timeout_flags: 8,
                compute_ms: 0,
                non_compute_ms: 0,
                compute_gpu_mask: 0,
            },
            NonZeroU32::new(4).unwrap(),
        )
        .unwrap();
        let mut entry = registry.enter(0, 0, &mut Clock(10)).unwrap().unwrap();
        let mut product = hypervisor::BuildProduct::current().unwrap();
        device_software::with(&la, &mut ga, |mut v| {
            let links = v
                .parent
                .with_image(|i| {
                    (
                        u64::from_le_bytes(i[0x9d8..0x9e0].try_into().unwrap()),
                        u64::from_le_bytes(i[0x1e60..0x1e68].try_into().unwrap()),
                    )
                })
                .unwrap();
            assert_eq!(links.0, v.context_logical.get());
            assert_ne!(links.0, links.1);
            v.initialize_timeout(&mut entry, &mut product, &mut Clock(100))
                .unwrap();
            assert_eq!(
                v.with_timeout_data(|d| (d.default_us, d.default_flags, d.gpu))
                    .unwrap(),
                (4_000_000, 8, Some(first.0))
            );
            assert!(!la.hardware_ready());
        })
        .unwrap();
        drop(entry);
        drop(registry);
        drop(gb);
        drop(ga);
        remove(a, pa);
        remove(b, pb);
        drop(la);
        drop(lb);
        assert_eq!(ca.destroyed.load(Ordering::Acquire), 1);
        assert_eq!(cb.destroyed.load(Ordering::Acquire), 1);
    }
    teardown();
}
#[test]
fn every_cpu_allocation_failure_retains_until_original_owner_cleanup() {
    let _lock = LOCK.lock().unwrap();
    for failure in 1..=7 {
        setup();
        unsafe {
            let (raw, pci, counts) = make();
            let lease = gpu::GpuLease::acquire_pinned(raw).unwrap();
            let mut guard = lease.lock_register_io().unwrap();
            fixture_cpu_alloc_at(failure);
            let result = device_software::prepare(&lease, &mut guard);
            let calls = fixture_cpu_alloc_calls();
            fixture_cpu_alloc_at(0);
            if failure <= 6 {
                assert!(result.is_err(), "missing failure {failure}");
                assert_eq!(calls, failure);
            } else {
                assert!(result.is_ok());
                assert_eq!(calls, 6);
            }
            let pending = software_manager::with(|m| Ok(m.instances.pending_count())).unwrap();
            assert_eq!(pending, if (3..=6).contains(&failure) { 1 } else { 0 });
            if result.is_err() {
                assert!(device_software::with(&lease, &mut guard, |_| ()).is_err());
            }
            drop(guard);
            remove(raw, pci);
            drop(lease);
            assert_eq!(counts.destroyed.load(Ordering::Acquire), 1);
            assert_eq!(counts.retries.load(Ordering::Acquire), 0);
        }
        teardown();
    }
}
#[test]
fn cleanup_retries_after_children_and_dma_have_already_closed() {
    let _lock = LOCK.lock().unwrap();
    for fail_at in 1..=5 {
        setup();
        unsafe {
            let (raw, pci, counts) = make();
            let lease = gpu::GpuLease::acquire_pinned(raw).unwrap();
            let mut guard = lease.lock_register_io().unwrap();
            device_software::prepare(&lease, &mut guard).unwrap();
            drop(guard);
            fixture_cpu_free_at(fail_at);
            remove(raw, pci);
            drop(lease);
            fixture_cpu_free_at(0);
            if counts.destroyed.load(Ordering::Acquire) == 0 {
                let occupied = software_manager::with(|m| Ok(m.instances.live_count())).unwrap();
                if occupied != 0 {
                    assert_eq!(software_manager::shutdown(), Err(-16));
                }
                gpu::nv_rs_gpu_retry_cleanup(raw);
            }
            assert_eq!(counts.destroyed.load(Ordering::Acquire), 1);
        }
        teardown();
    }
}

#[test]
fn partial_constructor_keeps_instance_through_repeated_close_failure_and_other_device() {
    let _lock = LOCK.lock().unwrap();
    setup();
    unsafe {
        let (a, pa, ca) = make();
        let la = gpu::GpuLease::acquire_pinned(a).unwrap();
        let mut ga = la.lock_register_io().unwrap();
        fixture_cpu_alloc_at(4);
        assert!(device_software::prepare(&la, &mut ga).is_err());
        fixture_cpu_alloc_at(0);
        assert_eq!(
            software_manager::with(|m| Ok(m.instances.pending_count())).unwrap(),
            1
        );
        assert!(device_software::prepare(&la, &mut ga).is_err());
        assert_eq!(fixture_cpu_alloc_calls(), 0);
        drop(ga);
        fixture_cpu_free_at(1);
        remove(a, pa);
        drop(la);
        assert_eq!(ca.retries.load(Ordering::Acquire), 1);
        fixture_cpu_free_at(1);
        gpu::nv_rs_gpu_retry_cleanup(a);
        assert_eq!(ca.retries.load(Ordering::Acquire), 2);
        assert_eq!(
            software_manager::with(|m| Ok(m.instances.pending_count())).unwrap(),
            1
        );
        fixture_cpu_free_at(0);
        let (b, pb, cb) = make();
        let lb = gpu::GpuLease::acquire_pinned(b).unwrap();
        let mut gb = lb.lock_register_io().unwrap();
        device_software::prepare(&lb, &mut gb).unwrap();
        assert_eq!(
            device_software::with(&lb, &mut gb, |v| v
                .parent
                .timeout_fields()
                .unwrap()
                .instance)
            .unwrap(),
            1
        );
        drop(gb);
        remove(b, pb);
        drop(lb);
        assert_eq!(cb.destroyed.load(Ordering::Acquire), 1);
        gpu::nv_rs_gpu_retry_cleanup(a);
        assert_eq!(ca.destroyed.load(Ordering::Acquire), 1);
    }
    teardown();
}
#[test]
fn dma_close_failure_keeps_instance_after_all_cpu_children_closed() {
    let _lock = LOCK.lock().unwrap();
    setup();
    unsafe {
        let (raw, pci, counts) = make();
        let lease = gpu::GpuLease::acquire_pinned(raw).unwrap();
        let mut guard = lease.lock_register_io().unwrap();
        device_software::prepare(&lease, &mut guard).unwrap();
        drop(guard);
        fixture_fail_context_closes(1);
        remove(raw, pci);
        drop(lease);
        assert_eq!(counts.retries.load(Ordering::Acquire), 1);
        assert_eq!(
            software_manager::with(|m| Ok(m.instances.live_count())).unwrap(),
            1
        );
        gpu::nv_rs_gpu_retry_cleanup(raw);
        assert_eq!(counts.destroyed.load(Ordering::Acquire), 1);
    }
    teardown();
}

#[test]
fn factory_samples_current_boot_registers_before_allocating() {
    let _lock = LOCK.lock().unwrap();
    setup();
    unsafe {
        let (raw, pci, counts) = make();
        let lease = gpu::GpuLease::acquire_pinned(raw).unwrap();
        let mut guard = lease.lock_register_io().unwrap();
        // Probe observed a physical device. The factory must honor the new
        // virtual-device selector and avoid allocating a partial graph.
        fixture_boot_config(2 << 16, 0);
        fixture_cpu_alloc_at(0);
        assert!(device_software::prepare(&lease, &mut guard).is_err());
        assert_eq!(fixture_boot_reads(), 3);
        assert_eq!(fixture_cpu_alloc_calls(), 0);

        fixture_boot_config(1 << 16, 4);
        let error = device_software::prepare(&lease, &mut guard).unwrap_err();
        assert_eq!(error.kernel, -5);
        assert_eq!(fixture_boot_reads(), 4);
        assert_eq!(fixture_cpu_alloc_calls(), 0);
        for (index, offset) in [0, 0xa00, 4, 0x8f020].into_iter().enumerate() {
            assert_eq!(fixture_boot_offset(index as u32), offset);
        }

        fixture_boot_config(1 << 16, 0);
        device_software::prepare(&lease, &mut guard).unwrap();
        assert_eq!(fixture_boot_reads(), 4);
        device_software::prepare(&lease, &mut guard).unwrap();
        assert_eq!(fixture_boot_reads(), 4);
        fixture_boot_config(0, 0);
        drop(guard);
        remove(raw, pci);
        drop(lease);
        assert_eq!(counts.destroyed.load(Ordering::Acquire), 1);
    }
    teardown();
}

#[test]
fn group_wait_canonical_timeout_metadata_and_retained_owner() {
    use nv_rs_core::gpu::timeout::INVALID_STATE;
    use scheduling::TimeoutGpu;
    use std::cell::Cell;
    let _lock = LOCK.lock().unwrap();
    setup();
    unsafe {
        let (a, pa, ca) = make();
        let (b, pb, cb) = make();
        let la = gpu::GpuLease::acquire_pinned(a).unwrap();
        let lb = gpu::GpuLease::acquire_pinned(b).unwrap();
        let mut ga = la.lock_register_io().unwrap();
        let mut gb = lb.lock_register_io().unwrap();
        device_software::prepare(&la, &mut ga).unwrap();
        device_software::prepare(&lb, &mut gb).unwrap();
        let foreign = device_software::with(&lb, &mut gb, |v| v.timeout_key()).unwrap();
        let registry = thread_state::Registry::new(
            Database {
                setup_flags: 0x87,
                timeout_flags: 8,
                compute_ms: 0,
                non_compute_ms: 0,
                compute_gpu_mask: 0,
            },
            NonZeroU32::new(4).unwrap(),
        ).unwrap();
        let mut entry = registry.enter(0, 0, &mut Clock(10)).unwrap().unwrap();
        let mut product = hypervisor::BuildProduct::current().unwrap();
        let journal = Cell::new(None);
        let journal_error = NvStatus::NOT_SUPPORTED;
        device_software::with(&la, &mut ga, |mut v| {
            assert!(matches!(
                v.timeout_gpu_provider(|_, _| panic!("unconfigured journal")),
                Err(INVALID_STATE)
            ));
            v.initialize_timeout(&mut entry, &mut product, &mut Clock(100)).unwrap();
            let id = v.timeout_key();
            assert_ne!(id, foreign);
            let expected = v.parent.timeout_gpu_state().unwrap();
            let instance = v.parent.timeout_fields().unwrap().instance;
            let mut provider = v.timeout_gpu_provider(|gpu, line| {
                journal.set(Some((gpu, line)));
                Err(journal_error)
            }).unwrap();
            let state = provider.state(id).unwrap();
            assert_eq!(
                (state.attached_915, state.reset_917, state.reset_918,
                 state.reset_926, state.emulation_90e, state.timer_present),
                (expected.attached_915, expected.reset_917, expected.reset_918,
                 expected.reset_926, expected.emulation_90e, expected.timer_present)
            );
            let thread = provider.thread_gpu(id).unwrap();
            assert_eq!((thread.id, thread.instance, thread.attached_915, thread.reset_918),
                       (id, instance, expected.attached_915, expected.reset_918 as u8));
            assert!(matches!(provider.state(foreign), Err(INVALID_STATE)));
            assert!(matches!(provider.thread_gpu(foreign), Err(INVALID_STATE)));
            assert_eq!(provider.journal(foreign, 7), Err(INVALID_STATE));
            assert_eq!(journal.get(), None);
            assert_eq!(provider.journal(id, 0x4b6), Err(journal_error));
            assert_eq!(journal.get(), Some((id, 0x4b6)));
            // Removal publishes REMOVED before draining the operation mutex.
            // Retain the driver base and both leases until explicit cleanup.
            gpu::nv_rs_gpu_mark_removed(a);
            assert!(provider.state(id).is_err());
            assert!(provider.thread_gpu(id).is_err());
            assert!(provider.journal(id, 0x53d).is_err());
            assert_eq!(journal.get(), Some((id, 0x4b6)));
        }).unwrap();
        drop(entry);
        drop(registry);
        drop(gb);
        drop(ga);
        remove(a, pa);
        remove(b, pb);
        drop(la);
        drop(lb);
        assert_eq!(ca.destroyed.load(Ordering::Acquire), 1);
        assert_eq!(cb.destroyed.load(Ordering::Acquire), 1);
    }
    teardown();
}

unsafe fn select_topology(pci: *mut c_void, fail_at: u32) {
    let (cfg, masks, words, _, _) = topology_vectors::V100;
    fixture_topology_config(pci, cfg, masks.as_ptr(), words.as_ptr(), fail_at);
}

/// Two distinct contracts: match the audited original count-valid fields,
/// AND match all 100 bytes of an independent fresh Rust cache construction.
/// Original inactive lanes can contain stale staging values (see
/// engine-cache-binary.json); they are not a full-byte original oracle.
/// The full-byte fresh comparison still detects stale retained Rust state,
/// including inactive lanes, across different discovery epochs.
fn assert_retained_records(
    published: &nv_rs_core::mmu::engine_cache::Published<'_>,
    cfg: u32,
    masks: &[u32; 16],
    words: &[u32; 64],
    expected: &[u8],
    source: u32,
) {
    use nv_rs_core::mmu::{engine_cache::EngineCache, engine_discovery::Topology};
    let count = (cfg & 0xff) as usize;
    assert!(count <= 16);
    let mut topology = Topology {
        pbdma_count: count as u8,
        fault_id_base: ((cfg >> 16) & 0xff) as u8,
        runlist_masks: [0; 16],
        device_words: *words,
        skip_unknown_devices: true,
    };
    topology.runlist_masks[..count].copy_from_slice(&masks[..count]);
    // No retained allocation, Linux register adapter, or shared scratch.
    // Reuses the existing core constructor, not a second algorithm oracle.
    let mut fresh = EngineCache::<22>::new(published.owner().gpu()).unwrap();
    let owner = fresh.owner();
    fresh.construct(owner, &topology).unwrap();
    let reference = fresh.published(owner).unwrap();
    assert_eq!(published.software_source(), source);
    assert_eq!(reference.software_source(), source);
    assert_eq!(published.records().len() * 100, expected.len());
    assert_eq!(published.records().len(), reference.records().len());
    for (index, ((record, fresh_row), original)) in published
        .records()
        .iter()
        .zip(reference.records())
        .zip(expected.chunks_exact(100))
        .enumerate()
    {
        let actual = record.to_bytes();
        assert_eq!(actual, fresh_row.to_bytes(), "retained vs fresh row {index}");
        let active = u32::from_le_bytes(original[80..84].try_into().unwrap()) as usize;
        assert!(active <= 2);
        // Same contract as physical_gv100_topology_matches_original_constructor
        // and original_constructor_count_valid_fields_and_software_source_match.
        assert_eq!(&actual[..64], &original[..64], "header row {index}");
        assert_eq!(&actual[80..], &original[80..], "count/name row {index}");
        assert_eq!(&actual[64..64 + active * 4], &original[64..64 + active * 4],
                   "active PBDMA IDs row {index}");
        assert_eq!(&actual[72..72 + active * 4], &original[72..72 + active * 4],
                   "active fault IDs row {index}");
    }
}

#[test]
fn group_wait_retained_topology_epoch_and_scoped_between() {
    let _lock = LOCK.lock().unwrap();
    setup();
    unsafe {
        let (a, pa, ca) = make();
        let (b, pb, cb) = make();
        let la = gpu::GpuLease::acquire_pinned(a).unwrap();
        let lb = gpu::GpuLease::acquire_pinned(b).unwrap();
        let mut ga = la.lock_register_io().unwrap();
        let mut gb = lb.lock_register_io().unwrap();
        device_software::prepare(&la, &mut ga).unwrap();
        device_software::prepare(&lb, &mut gb).unwrap();
        let ka = device_software::with(&la, &mut ga, |v| v.timeout_key()).unwrap();
        let kb = device_software::with(&lb, &mut gb, |v| v.timeout_key()).unwrap();
        assert_ne!(ka, kb);
        let before = fixture_fault_cpu_live();
        select_topology(pa, 0);
        assert!(device_software::with_bringup_topology(&la, &mut gb, ka, |_, _| ()).is_err());
        assert_eq!(device_software::with_bringup_topology(&la, &mut ga, kb, |_, _| ()), Err(-19));
        assert_eq!(device_software::with_published_topology(&la, &mut ga, ka, |_, _| ()), Err(-2));
        assert_eq!(fixture_topology_reads(), 0);
        let first = device_software::with_bringup_topology(&la, &mut ga, ka, |guard, table| {
            let (published, count) = table.unwrap();
            let (cfg, masks, words, expected, software_source) = topology_vectors::V100;
            assert_eq!(count, 14);
            assert_eq!(published.owner().gpu(), ka);
            assert_retained_records(&published, cfg, masks, words, expected, software_source);
            // The observed C048 divergence: runlist 6 has only PBDMA 7.
            // Rust's freshly built inactive ID/fault-ID lane is zero.
            let ce2 = published.records().iter()
                .find(|row| row.descriptor() == 0x793ceb02).unwrap();
            assert_eq!(ce2.pbdmas(), &[7]);
            assert_eq!(ce2.fault_ids(), &[39]);
            let raw = ce2.to_bytes();
            assert_eq!(&raw[68..72], &[0; 4]);
            assert_eq!(&raw[76..80], &[0; 4]);
            // Real GR/PMU Between callbacks reenter the other graph fields.
            assert_eq!(device_software::with(&la, guard, |v| v.timeout_key()).unwrap(), ka);
            assert_eq!(device_software::with_bringup_topology(&la, guard, ka, |_, _| ()), Err(-16));
            assert_eq!(device_software::with_published_topology(&la, guard, ka, |_, _| ()), Err(-16));
            published.owner()
        }).unwrap();
        assert_eq!(fixture_topology_reads(), 80);
        assert_eq!(fixture_topology_offset(0), 0x2004);
        for i in 0..14 {
            assert_eq!(fixture_topology_offset(1 + i), 0x2390 + u64::from(i) * 4);
        }
        assert_eq!(fixture_topology_offset(15), 0x2004);
        for i in 0..64 {
            assert_eq!(fixture_topology_offset(16 + i), 0x22700 + u64::from(i) * 4);
        }
        assert_eq!(fixture_fault_cpu_live(), before + 1);
        assert_eq!(device_software::with_published_topology(&la, &mut ga, ka, |p, n| (p.owner(), n)),
                   Ok((first, 14)));
        assert_eq!(fixture_topology_reads(), 80);
        // Replace the physical vector with a smaller original constructor
        // vector; inactive old masks must never affect published rows.
        let (words, expected, software_source) = topology_vectors::VECTORS[0];
        let mut masks = [0u32; 16];
        masks[0] = (1 << 2) | (1 << 3) | (1 << 4);
        masks[1] = 1 << 3;
        fixture_topology_config(pa, 0x200002, masks.as_ptr(), words.as_ptr(), 0);
        let second = device_software::with_bringup_topology(&la, &mut ga, ka, |_, p| {
            let (published, count) = p.unwrap();
            assert_eq!(count, 2);
            assert_retained_records(&published, 0x200002, &masks, words, expected, software_source);
            published.owner()
        }).unwrap();
        assert_ne!(first, second);
        assert_eq!(fixture_topology_reads(), 68);
        assert_eq!(fixture_fault_cpu_live(), before + 1);
        select_topology(pb, 0);
        let other = device_software::with_bringup_topology(&lb, &mut gb, kb, |_, p| p.unwrap().0.owner()).unwrap();
        assert_ne!(second, other);
        assert_eq!(fixture_fault_cpu_live(), before + 2);
        assert_eq!(device_software::with_published_topology(&la, &mut ga, ka, |p, _| p.owner()), Ok(second));
        gpu::nv_rs_gpu_mark_removed(a);
        assert!(device_software::with_published_topology(&la, &mut ga, ka, |_, _| ()).is_err());
        select_topology(core::ptr::null_mut(), 0);
        drop(gb);
        drop(ga);
        remove(a, pa);
        remove(b, pb);
        drop(la);
        drop(lb);
        assert_eq!(ca.destroyed.load(Ordering::Acquire), 1);
        assert_eq!(cb.destroyed.load(Ordering::Acquire), 1);
    }
    teardown();
}

#[test]
fn group_wait_retained_topology_failure_and_cleanup_retry() {
    let _lock = LOCK.lock().unwrap();
    setup();
    unsafe {
        let (raw, pci, counts) = make();
        let lease = gpu::GpuLease::acquire_pinned(raw).unwrap();
        let mut guard = lease.lock_register_io().unwrap();
        device_software::prepare(&lease, &mut guard).unwrap();
        let key = device_software::with(&lease, &mut guard, |v| v.timeout_key()).unwrap();
        let before = fixture_fault_cpu_live();
        select_topology(pci, 0);
        fixture_cpu_alloc_at(1);
        assert_eq!(device_software::with_bringup_topology(&lease, &mut guard, key, |_, _| ()), Err(-12));
        fixture_cpu_alloc_at(0);
        assert_eq!(fixture_topology_reads(), 0);
        assert_eq!(fixture_fault_cpu_live(), before);
        let first = device_software::with_bringup_topology(&lease, &mut guard, key, |_, table| table.unwrap().0.owner()).unwrap();
        select_topology(pci, 3);
        assert_eq!(device_software::with_bringup_topology(&lease, &mut guard, key, |_, table| table.is_none()), Ok(true));
        assert_eq!(fixture_topology_reads(), 3);
        assert_eq!(device_software::with_published_topology(&lease, &mut guard, key, |_, _| ()), Err(-95));
        assert_eq!(fixture_fault_cpu_live(), before + 1);
        select_topology(pci, 0);
        let recovered = device_software::with_bringup_topology(&lease, &mut guard, key, |_, table| table.unwrap().0.owner()).unwrap();
        assert_ne!(first, recovered);
        assert_eq!(fixture_fault_cpu_live(), before + 1);
        assert_eq!(fixture_topology_reads(), 80);
        select_topology(core::ptr::null_mut(), 0);
        drop(guard);
        fixture_cpu_free_at(1);
        remove(raw, pci);
        drop(lease);
        assert_eq!(counts.destroyed.load(Ordering::Acquire), 0);
        assert_eq!(counts.retries.load(Ordering::Acquire), 1);
        assert_eq!(fixture_fault_cpu_live(), before + 1);
        fixture_cpu_free_at(0);
        gpu::nv_rs_gpu_retry_cleanup(raw);
        assert_eq!(counts.destroyed.load(Ordering::Acquire), 1);
    }
    teardown();
}
