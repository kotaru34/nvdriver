//! Actual per-device CPU factory and scoped, pinned timeout identity.
//! Invoked at the software adapter factory boundary, never from PCI preparation.
//! No engine, timer, IRQ, DMA activation or CUDA readiness follows from this graph.
use crate::{
    gpu::{GpuLease, LockedGpuRegisters, PciIdentity, SoftwareOperations, SoftwareOwner},
    pf_software::PfSoftware,
    registry::LinuxRegistry,
    software_manager,
    system_platform::PlatformReference,
    timeout_runtime::{Identity as TimeoutIdentity, Record},
};
use core::{
    cell::{Cell, UnsafeCell},
    ffi::c_void,
    mem::{self, ManuallyDrop, MaybeUninit},
    num::NonZeroU64,
    ptr::{self, NonNull},
};
use nv_rs_abi::NvStatus;
use nv_rs_core::gpu::{
    gpu_arch,
    instances::{Instance, PendingInstance},
    pf_construct::{Identity, PciSelection, Profile},
    timeout::GpuId,
};
use nv_rs_core::{
    gpu::RuntimeVariant,
    hardware::BootRegisters,
    mmu::{
        engine_cache::{EngineCache, Published, State as CacheState},
        engine_discovery::Topology,
    },
};
extern "C" {
    fn nv_rs_clock_store_process_context() -> bool;
    fn nv_rs_clock_store_alloc(bytes: usize) -> *mut c_void;
    fn nv_rs_clock_store_free(pointer: *mut c_void) -> i32;
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Phase {
    Constructing,
    Constructed,
    Failed,
    Closing,
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Error {
    pub kernel: i32,
    pub executed: Option<NvStatus>,
}
impl Error {
    fn kernel(kernel: i32) -> Self {
        Self {
            kernel,
            executed: None,
        }
    }
    fn executed(status: NvStatus) -> Self {
        Self {
            kernel: -95,
            executed: Some(status),
        }
    }
}
enum HeldInstance {
    Committed(Instance),
    Pending(PendingInstance),
}
/// This typed Rust device context is the actual9d8 association. Its immutable
/// PCI facts and real registry ownership are distinct from global OBJOS1e60.
struct DeviceContext {
    logical: NonZeroU64,
    pci: PciIdentity,
    registry: Option<ManuallyDrop<LinuxRegistry>>,
}
impl DeviceContext {
    fn close(&mut self) -> Result<(), i32> {
        if let Some(registry) = &mut self.registry {
            registry.close().map_err(registry_error)?;
        }
        if let Some(mut registry) = self.registry.take() {
            unsafe { ManuallyDrop::drop(&mut registry) };
        }
        Ok(())
    }
}
// Separate allocation, owned by Stored, because FIFO Between callbacks
// reenter the other fields of the canonical software graph. No borrow of
// Stored survives those callbacks. The actual operation mutex serializes
// this Cell, and the scoped busy flag rejects same-task nested cache access.
// All-zero is valid for both core types and the Cell/UnsafeCell wrappers.
struct RetainedTopology {
    busy: Cell<bool>,
    cache: UnsafeCell<EngineCache<22>>,
    scratch: UnsafeCell<Topology>,
}
struct TopologyBorrow<'a>(&'a Cell<bool>);
impl Drop for TopologyBorrow<'_> {
    fn drop(&mut self) {
        self.0.set(false);
    }
}
impl RetainedTopology {
    fn borrow(&self) -> Result<TopologyBorrow<'_>, i32> {
        if self.busy.replace(true) {
            return Err(-16);
        }
        Ok(TopologyBorrow(&self.busy))
    }
}
struct Stored {
    phase: Phase,
    logical: Option<NonZeroU64>,
    key: Option<GpuId>,
    instance: Option<HeldInstance>,
    // Construct directly into retained storage, including the failed owner.
    parent: MaybeUninit<PfSoftware>,
    parent_initialized: bool,
    context: Option<DeviceContext>,
    platform: Option<PlatformReference>,
    record: Record,
    topology: Option<NonNull<c_void>>,
    last: Option<Error>,
}
static OPERATIONS: SoftwareOperations = SoftwareOperations {
    close_children,
    finish,
};
fn registry_error(error: crate::registry::Error) -> i32 {
    match error {
        crate::registry::Error::Parent(e) | crate::registry::Error::Backend(e) => e,
        _ => -22,
    }
}
impl Stored {
    unsafe fn allocate() -> Result<NonNull<Self>, Error> {
        if !nv_rs_clock_store_process_context() {
            return Err(Error::kernel(-11));
        }
        let raw = NonNull::new(nv_rs_clock_store_alloc(mem::size_of::<Self>()).cast::<Self>())
            .ok_or(Error::kernel(-12))?;
        let p = raw.as_ptr();
        ptr::addr_of_mut!((*p).phase).write(Phase::Constructing);
        ptr::addr_of_mut!((*p).logical).write(None);
        ptr::addr_of_mut!((*p).key).write(None);
        ptr::addr_of_mut!((*p).instance).write(None);
        ptr::addr_of_mut!((*p).parent).write(MaybeUninit::uninit());
        ptr::addr_of_mut!((*p).parent_initialized).write(false);
        ptr::addr_of_mut!((*p).context).write(None);
        ptr::addr_of_mut!((*p).platform).write(None);
        ptr::addr_of_mut!((*p).record).write(Record::new());
        ptr::addr_of_mut!((*p).topology).write(None);
        ptr::addr_of_mut!((*p).last).write(None);
        Ok(raw)
    }
    fn parent(&mut self) -> Result<&mut PfSoftware, Error> {
        if !self.parent_initialized {
            return Err(Error::kernel(-19));
        }
        Ok(unsafe { self.parent.assume_init_mut() })
    }
    unsafe fn construct(
        &mut self,
        gpu: &GpuLease,
        guard: &mut LockedGpuRegisters,
        profile: Profile,
        boot: BootRegisters,
    ) -> Result<(), Error> {
        let pci = gpu.pci_identity().map_err(Error::kernel)?;
        let mut detail = None;
        let result = software_manager::with(|manager| {
            self.key = Some(manager.allocate_timeout_key()?);
            let logical = manager.reserve_device_range()?;
            self.logical = Some(logical);
            self.platform = Some(manager.platform.reference()?);
            let architecture = manager.architectures.get_or_create(gpu_arch::Key {
                architecture: profile.architecture,
                implementation: profile.implementation,
                hidrev: profile.hidrev,
                tegra_type: profile.tegra_type,
            })?;
            let reservation = manager.instances.reserve().map_err(|s| {
                detail = Some(s);
                -28
            })?;
            let identity = Identity {
                word_c9c: reservation.index(),
                word_ca8: pci.gpu_id(),
                owner_9d0: architecture.logical_base()?.get(),
                uuid: None,
            };
            let constructed = PfSoftware::construct_in_place(
                self.parent.as_mut_ptr(),
                profile,
                &identity,
                logical,
                architecture,
            );
            self.parent_initialized = true;
            let build = (|| {
                if let Err((error, status)) = constructed {
                    detail = status;
                    return Err(error);
                }
                let parent = self.parent().map_err(|e| e.kernel)?;
                let status = parent.bind_legacy_boot(boot.boot0, boot.boot42, 0)?;
                if status != NvStatus::OK {
                    detail = Some(status);
                    return Err(-95);
                }
                let mapping = gpu.bar0_mapping()?;
                parent.attach_primary_mapping(
                    mapping.kernel_base,
                    mapping.physical,
                    mapping.bytes,
                )?;
                let status = parent.construct_primary_register_access()?;
                if status != NvStatus::OK {
                    detail = Some(status);
                    return Err(-95);
                }
                let reference = manager.system_os.reference()?;
                parent.attach_system_os(reference.logical_base())?;
                let context_logical =
                    NonZeroU64::new(logical.get().checked_add(0x30000).ok_or(-75)?).ok_or(-75)?;
                let opened = LinuxRegistry::open(parent, reference);
                let (registry, error) = match opened {
                    Ok(registry) => (registry, None),
                    Err(failure) => (failure.owner, Some(failure.error)),
                };
                self.context = Some(DeviceContext {
                    logical: context_logical,
                    pci,
                    registry: Some(ManuallyDrop::new(registry)),
                });
                if let Some(error) = error {
                    return Err(registry_error(error));
                }
                let parent = self.parent.assume_init_mut();
                parent.attach_device_context(context_logical)?;
                self.context
                    .as_mut()
                    .unwrap()
                    .registry
                    .as_mut()
                    .unwrap()
                    .bind_device_context(parent, context_logical)
                    .map_err(registry_error)?;
                // Mapping is retained by this exact GPU; no register programming
                // or timer/default initialization is moved into this factory.
                if !guard.matches_gpu(gpu) {
                    return Err(-19);
                }
                Ok(())
            })();
            self.instance = Some(match build {
                Ok(()) => HeldInstance::Committed(reservation.commit()),
                Err(_) => HeldInstance::Pending(reservation.retain_for_cleanup()),
            });
            build
        });
        result.map_err(|kernel| Error {
            kernel,
            executed: detail,
        })
    }
}
unsafe fn close_children(allocation: NonNull<c_void>) -> Result<(), i32> {
    let stored = &mut *allocation.cast::<Stored>().as_ptr();
    stored.phase = Phase::Closing;
    // Final GPU cleanup has no live lease/operation borrow. A failed free
    // retains the exact allocation in the normal owner retry path.
    if let Some(raw) = stored.topology {
        let code = nv_rs_clock_store_free(raw.as_ptr());
        if code != 0 {
            return Err(code);
        }
        stored.topology = None;
    }
    if let Some(context) = &mut stored.context {
        context.close()?;
    }
    stored.context = None;
    if stored.parent_initialized {
        stored.parent().map_err(|e| e.kernel)?.close()?;
        ptr::drop_in_place(stored.parent.as_mut_ptr());
        stored.parent_initialized = false;
    }
    stored.platform = None;
    Ok(())
}
unsafe fn finish(allocation: NonNull<c_void>) -> Result<(), i32> {
    let stored = &mut *allocation.cast::<Stored>().as_ptr();
    if stored.parent_initialized
        || stored.context.is_some()
        || stored.platform.is_some()
        || stored.topology.is_some()
    {
        return Err(-16);
    }
    if stored.instance.is_some() {
        software_manager::with(|manager| {
            match stored.instance.take().unwrap() {
                HeldInstance::Committed(instance) => {
                    if let Err(failure) = manager.instances.release(instance) {
                        stored.instance = Some(HeldInstance::Committed(failure.instance));
                        return Err(-22);
                    }
                }
                HeldInstance::Pending(pending) => {
                    if let Err(failure) = manager.instances.release_pending(pending) {
                        stored.instance = Some(HeldInstance::Pending(failure.pending));
                        return Err(-22);
                    }
                }
            }
            Ok(())
        })?;
    }
    // Every field with a destructor is now empty. A failed free keeps the
    // allocation intact for another finalizer attempt, with no double-release.
    let code = nv_rs_clock_store_free(allocation.as_ptr());
    if code != 0 {
        return Err(code);
    }
    Ok(())
}
/// Construct once at the actual adapter software factory boundary. Failures
/// stay installed in the GPU's retained cleanup path; never create a fresh graph
/// to erase a failed constructor or free its reserved instance prematurely.
/// # Safety
/// Actual same-owner operation/HAL admission is held; this is not PCI probe.
/// Current physical profile/BOOT values and mapping belong to this GPU.
pub unsafe fn prepare(gpu: &GpuLease, guard: &mut LockedGpuRegisters) -> Result<(), Error> {
    prepare_with_boot(gpu, guard, read_live_boot)
}

fn read_live_boot(guard: &mut LockedGpuRegisters) -> Result<BootRegisters, i32> {
    Ok(BootRegisters {
        boot0: guard.read(0)?,
        boot42: guard.read(0xa00)?,
        boot1: guard.read(4)?,
    })
}

// EDU has no NVIDIA BOOT registers. Use the explicitly seeded profile in the
// guest exercise while keeping the real constructor and ownership path.
#[cfg(nv_rs_edu_guest)]
pub unsafe fn prepare_edu(gpu: &GpuLease, guard: &mut LockedGpuRegisters) -> Result<(), Error> {
    prepare_with_boot(gpu, guard, |_| gpu.boot())
}

fn select_profile(
    gpu: &GpuLease,
    guard: &mut LockedGpuRegisters,
    boot: BootRegisters,
) -> Result<Profile, Error> {
    if boot.boot0 & boot.boot42 == u32::MAX {
        return Err(Error::kernel(-19));
    }
    let pci = gpu.pci_identity().map_err(Error::kernel)?;
    let value = if (boot.boot1 >> 16) & 3 == 1 {
        Some(guard.read(0x8f020).map_err(Error::kernel)?)
    } else {
        None
    };
    let profile = Profile::from_normal_pci(&PciSelection {
        boot42: boot.boot42,
        boot4: boot.boot1,
        virtualization_8f020: value,
        linux_is_virtfn: pci.is_virtfn,
    })
    .map_err(Error::executed)?;
    if gpu.identity().map_err(Error::kernel)? != (profile.architecture, profile.implementation) {
        return Err(Error::kernel(-19));
    }
    Ok(profile)
}

/// Select the same GV100 physical register path as the CPU factory before
/// touching PMC or requesting Linux IRQ handlers.
pub(crate) fn admit_cold_irq(gpu: &GpuLease, guard: &mut LockedGpuRegisters) -> Result<(), i32> {
    if !guard.matches_gpu(gpu) {
        return Err(-19);
    }
    #[cfg(nv_rs_edu_guest)]
    let boot = gpu.boot()?;
    #[cfg(not(nv_rs_edu_guest))]
    let boot = read_live_boot(guard)?;
    select_profile(gpu, guard, boot)
        .map(|_| ())
        .map_err(|error| error.kernel)
}

unsafe fn prepare_with_boot(
    gpu: &GpuLease,
    guard: &mut LockedGpuRegisters,
    read_boot: impl FnOnce(&mut LockedGpuRegisters) -> Result<BootRegisters, i32>,
) -> Result<(), Error> {
    if !guard.matches_gpu(gpu) {
        return Err(Error::kernel(-19));
    }
    gpu.identity().map_err(Error::kernel)?;
    match gpu.software_allocation(guard, &OPERATIONS) {
        Ok(raw) => {
            let stored = &*raw.cast::<Stored>().as_ptr();
            return if stored.phase == Phase::Constructed {
                Ok(())
            } else {
                Err(stored.last.unwrap_or(Error::kernel(-16)))
            };
        }
        Err(-2) => (),
        Err(error) => return Err(Error::kernel(error)),
    }
    let boot = read_boot(guard).map_err(Error::kernel)?;
    let profile = select_profile(gpu, guard, boot)?;
    let raw = Stored::allocate()?;
    // The operation guard made the empty-slot check and installation exclusive.
    let descriptor = SoftwareOwner {
        allocation: raw.cast(),
        operations: &OPERATIONS,
    };
    if let Err((error, _descriptor)) = gpu.install_software(guard, descriptor) {
        // No manager/instance/child exists yet; allocation free is the only
        // resource. Retain on a failed free rather than freeing live storage.
        let _ = nv_rs_clock_store_free(raw.as_ptr().cast());
        return Err(Error::kernel(error));
    }
    let stored = &mut *raw.as_ptr();
    if let Err(error) = gpu.identity() {
        let error = Error::kernel(error);
        stored.phase = Phase::Failed;
        stored.last = Some(error);
        return Err(error);
    }
    match stored.construct(gpu, guard, profile, boot) {
        Ok(()) => {
            stored.phase = Phase::Constructed;
            Ok(())
        }
        Err(error) => {
            stored.phase = Phase::Failed;
            stored.last = Some(error);
            Err(error)
        }
    }
}
/// Real external pin: it contains no borrow into mutable graph storage and is
/// created only from the installed association under the same operation mutex.
struct PinnedIdentity {
    gpu: GpuLease,
    logical: NonZeroU64,
    key: GpuId,
}
unsafe impl TimeoutIdentity for PinnedIdentity {
    fn resolve(&self, logical: NonZeroU64) -> Result<GpuId, NvStatus> {
        self.gpu.identity().map_err(|_| NvStatus(0x40))?;
        if logical != self.logical {
            return Err(NvStatus(0x40));
        }
        Ok(self.key)
    }
}
pub struct View<'a> {
    pub parent: &'a mut PfSoftware,
    pub registry: &'a mut LinuxRegistry,
    pub record: &'a mut Record,
    pub platform: &'a mut PlatformReference,
    identity: &'a PinnedIdentity,
    topology: &'a mut Option<NonNull<c_void>>,
    pub context_logical: NonZeroU64,
}
impl View<'_> {
    pub fn timeout_key(&self) -> GpuId {
        self.identity.key
    }
    pub fn initialize_timeout<
        H: nv_rs_core::gpu::timeout::config::Hypervisor,
        S: nv_rs_core::gpu::thread_timeout::Services,
    >(
        &mut self,
        current: &mut crate::thread_state::Entry<'_>,
        hypervisor: &mut H,
        services: &mut S,
    ) -> Result<(), crate::timeout_runtime::Error> {
        unsafe {
            self.record
                .bind(self.identity)
                .initialize(self.parent, current, hypervisor, services)
        }
    }
    pub fn with_timeout_data<R>(
        &mut self,
        read: impl FnOnce(&nv_rs_core::gpu::timeout::Data) -> R,
    ) -> Result<R, crate::timeout_runtime::Error> {
        self.record.bind(self.identity).with_data(self.parent, read)
    }
}

/// Canonical timeout metadata from the actual installed software graph, not
/// from the PCI minor, BOOT ID, or a duplicate cache. The journal remains a
/// mandatory same-owner service; this adapter does not invent a journal.
pub struct TimeoutGpuView<'a, 'v, J> {
    view: &'a mut View<'v>,
    journal: J,
}

impl<'v> View<'v> {
    /// Bind while the caller retains this exact GPU operation guard. The
    /// callback must route to the actual same-owner journal without recursively
    /// entering the software graph. No engine readiness or IRQ lease follows.
    pub fn timeout_gpu_provider<J>(
        &mut self,
        journal: J,
    ) -> Result<TimeoutGpuView<'_, 'v, J>, NvStatus>
    where
        J: FnMut(GpuId, u32) -> Result<(), NvStatus>,
    {
        let gpu = self.timeout_key();
        let mut provider = TimeoutGpuView { view: self, journal };
        provider.validate(gpu)?;
        Ok(provider)
    }
}

impl<J> TimeoutGpuView<'_, '_, J> {
    fn validate(&mut self, gpu: GpuId) -> Result<(), NvStatus> {
        use crate::timeout_runtime::Error;
        use nv_rs_core::gpu::timeout::INVALID_STATE;
        if gpu != self.view.timeout_key() {
            return Err(INVALID_STATE);
        }
        let data_gpu = self.view.record.bind(self.view.identity)
            .with_data(self.view.parent, |data| data.gpu)
            .map_err(|error| match error {
                Error::Identity(status) | Error::Service(status) => status,
                _ => INVALID_STATE,
            })?;
        if data_gpu != Some(gpu) {
            return Err(INVALID_STATE);
        }
        Ok(())
    }
}

impl<J: FnMut(GpuId, u32) -> Result<(), NvStatus>> crate::scheduling::TimeoutGpu
    for TimeoutGpuView<'_, '_, J>
{
    fn state(&mut self, gpu: GpuId) -> Result<nv_rs_core::gpu::timeout::GpuState, NvStatus> {
        self.validate(gpu)?;
        self.view.parent.timeout_gpu_state()
            .map_err(|_| nv_rs_core::gpu::timeout::INVALID_STATE)
    }

    fn thread_gpu(&mut self, gpu: GpuId) -> Result<nv_rs_core::gpu::thread_timeout::Gpu, NvStatus> {
        use nv_rs_core::gpu::timeout::INVALID_STATE;
        self.validate(gpu)?;
        let fields = self.view.parent.timeout_fields().map_err(|_| INVALID_STATE)?;
        let state = self.view.parent.timeout_gpu_state().map_err(|_| INVALID_STATE)?;
        if fields.instance >= 32 {
            return Err(INVALID_STATE);
        }
        Ok(nv_rs_core::gpu::thread_timeout::Gpu {
            id: gpu,
            instance: fields.instance,
            attached_915: state.attached_915,
            // The thread-node predicate consumes byte918; timeoutCheck itself
            // still consumes the full word through state().
            reset_918: state.reset_918 as u8,
        })
    }

    fn journal(&mut self, gpu: GpuId, source_line: u32) -> Result<(), NvStatus> {
        self.validate(gpu)?;
        (self.journal)(gpu, source_line)
    }
}

// This pointer never escapes the owner-scoped accessors below. In particular,
// no reference into Stored (including its slot) survives into a Between call.
unsafe fn topology_pointer(
    gpu: &GpuLease,
    guard: &mut LockedGpuRegisters,
    expected: GpuId,
    create: bool,
) -> Result<NonNull<RetainedTopology>, i32> {
    with(gpu, guard, |view| {
        if view.timeout_key() != expected {
            return Err(-19);
        }
        let raw = match *view.topology {
            Some(raw) => raw,
            None if create => {
                if !nv_rs_clock_store_process_context() {
                    return Err(-11);
                }
                let raw = NonNull::new(nv_rs_clock_store_alloc(
                    mem::size_of::<RetainedTopology>(),
                )).ok_or(-12)?;
                // Retain even on an allocator alignment failure.
                *view.topology = Some(raw);
                raw
            }
            None => return Err(-2),
        };
        if !(raw.as_ptr() as usize).is_multiple_of(mem::align_of::<RetainedTopology>()) {
            return Err(-22);
        }
        Ok(raw.cast())
    }).map_err(|error| error.kernel)?
}

/// Fresh discovery for the existing early FIFO load/Between/unload stage.
/// Exactly one cache allocation stays with this GPU after the stage. Preserve
/// the previous fresh-read behavior on each invocation, with a new cache
/// owner token; no old publication may survive across an epoch. A failed
/// discovery leaves private staging and passes None, as the previous path
/// did. It does not publish a previous successful table instead.
/// # Safety
/// Caller holds the actual same-GPU operation guard, power and selected PF
/// HAL admission. Only the early bring-up stage (no live cache/engine users)
/// may request a new epoch. Callbacks may reuse guard and reenter other
/// software fields but must not release the guard or violate lock order.
/// Publication is CPU metadata, NOT a GPU/TSG/IRQ readiness or release token.
pub(crate) unsafe fn with_bringup_topology<R>(
    gpu: &GpuLease,
    guard: &mut LockedGpuRegisters,
    expected: GpuId,
    body: impl for<'a> FnOnce(&mut LockedGpuRegisters, Option<(Published<'a>, u8)>) -> R,
) -> Result<R, i32> {
    let raw = topology_pointer(gpu, guard, expected, true)?;
    let storage = raw.as_ref();
    let _borrow = storage.borrow()?;
    // Separate owned allocation. No other access to either UnsafeCell is
    // possible while busy; nested accessors reject before touching them.
    let cache = &mut *storage.cache.get();
    if cache.state() != CacheState::Empty {
        cache.clear(cache.owner()).map_err(|_| -95)?;
    }
    let owner = cache.adopt(expected).map_err(|_| -95)?;
    // Discovery overwrites every active mask, all 64 device words and
    // both counts before publication. Inactive masks are never consumed.
    // Avoid a redundant bulk-zero of the retained CPU scratch.
    let scratch = &mut *storage.scratch.get();
    let discovered = cache.discover(owner, guard, RuntimeVariant::PfMonolithic, scratch);
    gpu.identity()?;
    let table = if discovered.is_ok() {
        Some((cache.published(owner).map_err(|_| -95)?, scratch.pbdma_count))
    } else {
        None
    };
    Ok(body(guard, table))
}

/// Read the exact last successful discovery, without MMIO or rediscovery.
/// This can also describe an early stage whose later load/unload failed.
/// # Safety
/// Same actual owner and operation-lock contract; not yet a live runtime
/// provider. The caller must independently establish generation/readiness,
/// reset and retirement policy before using it for hardware operations.
pub(crate) unsafe fn with_published_topology<R>(
    gpu: &GpuLease,
    guard: &mut LockedGpuRegisters,
    expected: GpuId,
    body: impl for<'a> FnOnce(Published<'a>, u8) -> R,
) -> Result<R, i32> {
    let raw = topology_pointer(gpu, guard, expected, false)?;
    let storage = raw.as_ref();
    let _borrow = storage.borrow()?;
    let cache = &*storage.cache.get();
    let owner = cache.owner();
    if owner.gpu() != expected {
        return Err(-19);
    }
    let published = cache.published(owner).map_err(|_| -95)?;
    let count = (&*storage.scratch.get()).pbdma_count;
    gpu.identity()?;
    Ok(body(published, count))
}

/// Scoped access rejects removal/partial graphs. Neither parent, record nor
/// identity can escape this higher-ranked callback or outlive its actual lease.
/// # Safety
/// Preserve the actual parent operation/HAL lock order; callbacks must reuse
/// this guard and must not recursively acquire the same GPU operation mutex.
pub unsafe fn with<R>(
    gpu: &GpuLease,
    guard: &mut LockedGpuRegisters,
    body: impl for<'a> FnOnce(View<'a>) -> R,
) -> Result<R, Error> {
    let raw = gpu
        .software_allocation(guard, &OPERATIONS)
        .map_err(Error::kernel)?
        .cast::<Stored>();
    let stored = &mut *raw.as_ptr();
    if stored.phase != Phase::Constructed {
        return Err(stored.last.unwrap_or(Error::kernel(-16)));
    }
    let logical = stored.logical.ok_or(Error::kernel(-19))?;
    let identity = PinnedIdentity {
        gpu: gpu.try_clone().map_err(Error::kernel)?,
        logical,
        key: stored.key.ok_or(Error::kernel(-19))?,
    };
    let context = stored.context.as_mut().ok_or(Error::kernel(-19))?;
    if context.pci != gpu.pci_identity().map_err(Error::kernel)? {
        return Err(Error::kernel(-19));
    }
    let parent = stored.parent.assume_init_mut();
    context
        .registry
        .as_ref()
        .ok_or(Error::kernel(-19))?
        .validate_parent(parent)
        .map_err(|e| Error::kernel(registry_error(e)))?;
    Ok(body(View {
        parent,
        registry: context.registry.as_mut().unwrap(),
        record: &mut stored.record,
        platform: stored.platform.as_mut().ok_or(Error::kernel(-19))?,
        identity: &identity,
        topology: &mut stored.topology,
        context_logical: context.logical,
    }))
}
