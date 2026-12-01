//! Selected GV100 group-preempt wait observations (_nv028059rm, _nv028037rm,
//! _nv028339rm). No command issue, topology discovery or release.
//! Callers must retain the actual GPU, group and fault-buffer owner.

use nv_rs_abi::NvStatus;

/// Result of the selected PBDMA predicate, including its two assertion sites.
/// A live provider must handle diagnostics, not interpret an invalid sample
/// as a sufficient retirement receipt.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct PbdmaObservation {
    pub busy: bool,
    pub unexpected_current_type: bool,
    pub unexpected_next_type: bool,
}

/// _nv028059rm reads NV_PFIFO_PBDMA_STATUS (0x3080 + 4 * id).
/// Current matching requires type bit 12; next matching requires bits 15/28.
/// The original compares the full group ID to the decoded 12-bit field.
pub fn pbdma_observation(raw: u32, tsg_id: u32) -> PbdmaObservation {
    let active = raw & 0xe000 != 0;
    let current_tsg = raw & 0x1000 != 0;
    let next_valid = raw & 0x8000 != 0;
    let next_tsg = raw & 0x1000_0000 != 0;
    PbdmaObservation {
        busy: active
            && ((current_tsg && raw & 0xfff == tsg_id)
                || (next_valid && next_tsg && (raw >> 16) & 0xfff == tsg_id)),
        unexpected_current_type: active && !current_tsg,
        unexpected_next_type: active && next_valid && !next_tsg,
    }
}

/// _nv028037rm, after successful engine-index lookup and valid channel/group
/// metadata: NV_PFIFO_ENGINE_STATUS (0x2640 + 8 * index).
/// The same type bit 12 selects BOTH IDs; bit 28 is not used by this leaf.
pub fn engine_busy(raw: u32, tsg_id: u32, chid: u32) -> bool {
    let context = (raw >> 13) & 7;
    let id = if raw & 0x1000 != 0 { tsg_id } else { chid };
    (matches!(context, 1 | 6 | 7) && raw & 0xfff == id)
        || (matches!(context, 5 | 7) && (raw >> 16) & 0xfff == id)
}

/// Exact selected fault-buffer type-zero observation services in _nv028339rm.
/// Implementations must resolve the actual HAL and error handling; a cached
/// software counter or a different fault ring is not interchangeable.
pub trait FaultBufferReader {
    fn counter(&mut self) -> Result<u64, NvStatus>;
    fn get(&mut self) -> Result<u32, NvStatus>;
    fn put(&mut self) -> Result<u32, NvStatus>;
}

/// The original samples counter, GET, PUT, GET; only when all three pointers
/// agree does it sample the counter again. This is one observation, not the
/// complete wait: service/yield/timeout and the post-drain callback are separate.
pub fn fault_buffer_idle(reader: &mut impl FaultBufferReader) -> Result<bool, NvStatus> {
    let before = reader.counter()?;
    let first = reader.get()?;
    let put = reader.put()?;
    let last = reader.get()?;
    if first != last || first != put {
        return Ok(false);
    }
    Ok(before == reader.counter()?)
}

/// Checked selection from the existing published engine cache. The borrowed
/// view prevents rebuilding that cache while this topology is retained.
/// This is software publication evidence, not a live GPU/channel lease.
pub struct GroupTopology<'a> {
    owner: crate::mmu::engine_cache::Owner,
    records: &'a [crate::mmu::engine_discovery::EngineRecord],
    pbdmas: &'a [u32],
    engines: &'a [u32],
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum TopologyError {
    ForeignOwner,
    InvalidRunlist,
    MissingTopology,
    InvalidTopology,
    InsufficientCapacity { required: usize },
}

impl<'a> GroupTopology<'a> {
    /// Selected original first-row PBDMA lookup (selector 3) and matching
    /// hardware-only engine enumeration (selector 0x10, columns 3 and 0).
    /// Use the post-normalization cached PBDMA IDs, not fault IDs or raw
    /// runlist masks. The trailing SOFTWARE row is never polled.
    /// No scratch changes on error. The owner token must be taken from the
    /// actual channel GPU's cache, not manufactured from the supplied view.
    pub fn from_cache(
        cache: &'a crate::mmu::engine_cache::Published<'_>,
        expected: crate::mmu::engine_cache::Owner,
        runlist: u8,
        out: &'a mut [u32],
    ) -> Result<Self, TopologyError> {
        use crate::mmu::engine_discovery::{self, Column, Selector};
        if cache.owner() != expected {
            return Err(TopologyError::ForeignOwner);
        }
        if runlist >= 16 {
            return Err(TopologyError::InvalidRunlist);
        }
        let rows = cache.records();
        let hardware = engine_discovery::hardware_engine_count(rows)
            .map_err(|_| TopologyError::InvalidTopology)?;
        let records = &rows[..hardware];
        let pbdmas = engine_discovery::engine_pbdmas(
            records, Selector::Column(Column::RUNLIST, u32::from(runlist)),
        ).map_err(|_| TopologyError::MissingTopology)?;
        if pbdmas.is_empty()
            || pbdmas.iter().enumerate().any(|(i, id)| *id >= 16 || pbdmas[..i].contains(id))
        {
            return Err(TopologyError::InvalidTopology);
        }
        let mut count = 0;
        let mut tags = 0u32;
        // First pass: validate all selected records before touching scratch.
        for (index, row) in records.iter().enumerate() {
            let selector = Selector::Index(index as u32);
            let row_runlist = engine_discovery::translate(records, selector, Column::RUNLIST)
                .map_err(|_| TopologyError::InvalidTopology)?;
            if row_runlist.value != u32::from(runlist) {
                continue;
            }
            let descriptor = row.descriptor();
            let tag = engine_discovery::translate(records, selector, Column::FIFO_TAG)
                .map_err(|_| TopologyError::InvalidTopology)?;
            if row_runlist.non_host_specific || tag.non_host_specific || tag.value >= 16
                || tags & (1 << tag.value) != 0
                || records.iter().filter(|r| r.descriptor() == descriptor).count() != 1
            {
                return Err(TopologyError::InvalidTopology);
            }
            tags |= 1 << tag.value;
            count += 1;
        }
        if count == 0 {
            return Err(TopologyError::MissingTopology);
        }
        if out.len() < count {
            return Err(TopologyError::InsufficientCapacity { required: count });
        }
        let mut index = 0;
        for (row_index, row) in records.iter().enumerate() {
            // The identical indexed translation was validated in the first
            // pass; the immutable publication cannot change between passes.
            let row_runlist = engine_discovery::translate(
                records, Selector::Index(row_index as u32), Column::RUNLIST,
            ).map_err(|_| TopologyError::InvalidTopology)?;
            if row_runlist.value == u32::from(runlist) {
                out[index] = row.descriptor();
                index += 1;
            }
        }
        Ok(Self { owner: expected, records, pbdmas, engines: &out[..count] })
    }

    pub fn pbdmas(&self) -> &[u32] {
        self.pbdmas
    }

    pub fn engines(&self) -> &[u32] {
        self.engines
    }

    pub fn wait(&self, tsg: u32, chid: u32) -> Result<GroupWait<'_>, WaitError> {
        GroupWait::new(tsg, chid, self.pbdmas, self.engines)
    }

    /// The caller must pass the same GPU's retained register owner, under
    /// actual FIFO/removal serialization. No register access for foreign IDs.
    pub fn read_pbdma_status(
        &self, io: &mut impl crate::gpu::registers::RegisterIo, id: u32,
    ) -> Result<u32, NvStatus> {
        if !self.pbdmas.contains(&id) {
            return Err(NvStatus::INVALID_ARGUMENT);
        }
        io.read32(0x3080 + 4 * id)
    }

    /// The selected original descriptor-to-index route is the cached FIFO tag.
    /// The selected tag was range/uniqueness checked at construction.
    /// No proof of hardware lifetime is supplied by the borrowed cache alone.
    pub fn read_engine_status(
        &self, io: &mut impl crate::gpu::registers::RegisterIo, descriptor: u32,
    ) -> Result<u32, NvStatus> {
        use crate::mmu::engine_discovery::{self, Column, Selector};
        if !self.engines.contains(&descriptor) {
            return Err(NvStatus::INVALID_ARGUMENT);
        }
        let tag = engine_discovery::translate(
            self.records, Selector::Column(Column::DESCRIPTOR, descriptor), Column::FIFO_TAG,
        )?;
        io.read32(0x2640 + 8 * tag.value)
    }
}

/// The selected wait operates only after confirmed command issue and with
/// a retained, immutable topology for the same live GPU/group generation.
/// Topology entries are resolved by the actual owner, not inferred from a
/// runlist number. A provider must never turn missing metadata into idle.
pub trait WaitServices: FaultBufferReader {
    fn pbdma_status(&mut self, id: u32) -> Result<u32, NvStatus>;
    fn engine_status(&mut self, descriptor: u32) -> Result<u32, NvStatus>;
    fn service_interrupts(&mut self) -> Result<(), NvStatus>;
    fn yield_now(&mut self) -> Result<(), NvStatus>;
    /// Check the SAME caller-owned timeout record across all wait phases.
    fn check_timeout(&mut self, source_line: u32) -> Result<NvStatus, NvStatus>;
    /// Selected engine timeout recovery; never turns a timeout into success.
    fn recover_engine_timeout(&mut self, descriptor: u32) -> Result<(), NvStatus>;
    fn service_fault_buffer(&mut self) -> Result<(), NvStatus>;
    fn finish_fault_buffer(&mut self) -> Result<(), NvStatus>;
    /// Additional checked retirement gate, not the original conditional HAL.
    /// Confirm same-owner deferred and IRQ work is complete, including work
    /// predating this wait. Must preserve the validity of the stable sample
    /// (no new work or conflicting transfer), under actual owner serialization.
    /// If this cannot be proven, return an error and retain all resources.
    fn confirm_fault_completion(&mut self) -> Result<(), NvStatus>;
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum WaitPhase {
    Pbdma(usize),
    Engine(usize),
    Fault,
    Complete,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum WaitError {
    UnsupportedTopology,
    Provider { phase: WaitPhase, status: NvStatus },
    InvalidPbdma { id: u32, observation: PbdmaObservation },
    TimedOut(WaitPhase),
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum WaitProgress {
    Pending(WaitPhase),
    Complete,
}

/// Bounded, selected ordinary single-channel GV100 wait orchestration.
/// Not a hardware ownership token; no release authority is granted here.
/// On error the wait is terminal and all resources must remain retained.
/// Recovery/restart requires an independently checked owner protocol.
pub struct GroupWait<'a> {
    tsg: u32,
    chid: u32,
    pbdmas: &'a [u32],
    engines: &'a [u32],
    phase: WaitPhase,
    timeout_seen: bool,
    serviced_faults: bool,
    failed: Option<WaitError>,
}

impl<'a> GroupWait<'a> {
    /// Deliberately narrow admission: nonempty, deduplicated PBDMA and
    /// matching-engine lists. Empty/unsupported original paths are not
    /// implemented. The caller must attest complete topology and selection,
    /// not pass an arbitrary subset. This safe core cannot attest hardware.
    pub fn new(
        tsg: u32,
        chid: u32,
        pbdmas: &'a [u32],
        engines: &'a [u32],
    ) -> Result<Self, WaitError> {
        fn valid(ids: &[u32]) -> bool {
            !ids.is_empty()
                && ids.iter().enumerate().all(|(i, id)| !ids[..i].contains(id))
        }
        if tsg >= 4096 || chid >= 4096 || !valid(pbdmas) || !valid(engines) {
            return Err(WaitError::UnsupportedTopology);
        }
        Ok(Self {
            tsg,
            chid,
            pbdmas,
            engines,
            phase: WaitPhase::Pbdma(0),
            timeout_seen: false,
            serviced_faults: false,
            failed: None,
        })
    }

    pub fn phase(&self) -> WaitPhase {
        self.phase
    }

    fn provider_error(&self, status: NvStatus) -> WaitError {
        WaitError::Provider { phase: self.phase, status }
    }

    fn timeout(&self, services: &mut impl WaitServices, line: u32) -> Result<bool, WaitError> {
        let status = services.check_timeout(line).map_err(|s| self.provider_error(s))?;
        match status.0 {
            0 => Ok(false),
            0x65 => Ok(true),
            // Fail closed on other executed errors; do not silently proceed.
            _ => Err(self.provider_error(status)),
        }
    }

    fn sample(&mut self, services: &mut impl WaitServices) -> Result<(), WaitError> {
        match self.phase {
            WaitPhase::Pbdma(index) => {
                let id = self.pbdmas[index];
                let raw = services.pbdma_status(id).map_err(|s| self.provider_error(s))?;
                let observation = pbdma_observation(raw, self.tsg);
                // Original diagnoses invalid type bits; a checked retirement
                // cannot use such a sample to prove completion.
                if observation.unexpected_current_type || observation.unexpected_next_type {
                    return Err(WaitError::InvalidPbdma { id, observation });
                }
                if !observation.busy {
                    self.timeout_seen = false;
                    self.phase = if index + 1 == self.pbdmas.len() {
                        WaitPhase::Engine(0)
                    } else {
                        WaitPhase::Pbdma(index + 1)
                    };
                } else {
                    // Original checks busy again AFTER a timeout result.
                    if self.timeout_seen {
                        return Err(WaitError::TimedOut(self.phase));
                    }
                    services.service_interrupts().map_err(|s| self.provider_error(s))?;
                    services.yield_now().map_err(|s| self.provider_error(s))?;
                    self.timeout_seen = self.timeout(services, 0x4b6)?;
                }
            }
            WaitPhase::Engine(index) => {
                let descriptor = self.engines[index];
                let raw = services.engine_status(descriptor).map_err(|s| self.provider_error(s))?;
                if !engine_busy(raw, self.tsg, self.chid) {
                    self.timeout_seen = false;
                    self.phase = if index + 1 == self.engines.len() {
                        WaitPhase::Fault
                    } else {
                        WaitPhase::Engine(index + 1)
                    };
                } else {
                    if self.timeout_seen {
                        services.recover_engine_timeout(descriptor)
                            .map_err(|s| self.provider_error(s))?;
                        return Err(WaitError::TimedOut(self.phase));
                    }
                    services.service_interrupts().map_err(|s| self.provider_error(s))?;
                    services.yield_now().map_err(|s| self.provider_error(s))?;
                    self.timeout_seen = self.timeout(services, 0x4f7)?;
                }
            }
            WaitPhase::Fault => {
                if fault_buffer_idle(services).map_err(|s| self.provider_error(s))? {
                    if self.serviced_faults {
                        // Original logs an executed error here and returns OK.
                        // A checked retirement must instead preserve failure.
                        services.finish_fault_buffer().map_err(|s| self.provider_error(s))?;
                    }
                    services.confirm_fault_completion().map_err(|s| self.provider_error(s))?;
                    self.phase = WaitPhase::Complete;
                } else {
                    services.service_fault_buffer().map_err(|s| self.provider_error(s))?;
                    self.serviced_faults = true;
                    services.yield_now().map_err(|s| self.provider_error(s))?;
                    // Fault loop exits immediately, without another sample.
                    if self.timeout(services, 0x53d)? {
                        return Err(WaitError::TimedOut(self.phase));
                    }
                }
            }
            WaitPhase::Complete => {}
        }
        Ok(())
    }

    /// Bound observations per call, not the underlying provider's latency.
    /// Pending preserves cursor, timeout observation and service state.
    /// A caller must reuse the same retained owner and shared timeout record,
    /// and exclude conflicting mutation across calls. No command is reissued.
    pub fn poll(
        &mut self,
        services: &mut impl WaitServices,
        budget: core::num::NonZeroU32,
    ) -> Result<WaitProgress, WaitError> {
        if let Some(error) = self.failed {
            return Err(error);
        }
        for _ in 0..budget.get() {
            if self.phase == WaitPhase::Complete {
                break;
            }
            if let Err(error) = self.sample(services) {
                self.failed = Some(error);
                return Err(error);
            }
        }
        if self.phase == WaitPhase::Complete {
            Ok(WaitProgress::Complete)
        } else {
            Ok(WaitProgress::Pending(self.phase))
        }
    }
}

/// Unresolved live operations must be supplied by the actual serialized owner.
/// Register and timeout IO share one platform borrow; this does not establish
/// that the platform itself is a correct GPU/IRQ/clock implementation.
/// The selected fault service and finish hooks receive the same owned Ring,
/// not a separately cached GET/PUT, and must preserve its ownership.
pub trait WaitPlatform<B: crate::mmu::fault_ring::FaultPointers, const N: usize>:
    crate::gpu::registers::RegisterIo + crate::gpu::timeout::Io
{
    fn service_interrupts(
        &mut self, ring: &mut crate::mmu::fault_ring::Ring<B, N>,
    ) -> Result<(), NvStatus>;
    fn yield_now(&mut self) -> Result<(), NvStatus>;
    fn recover_engine_timeout(&mut self, descriptor: u32) -> Result<(), NvStatus>;
    fn service_fault_buffer(
        &mut self, ring: &mut crate::mmu::fault_ring::Ring<B, N>,
    ) -> Result<(), NvStatus>;
    fn finish_fault_buffer(
        &mut self, ring: &mut crate::mmu::fault_ring::Ring<B, N>,
    ) -> Result<(), NvStatus>;
    /// Read-side completion check of actual same-owner IRQ/deferred work.
    /// Must exclude new transfer, not dispatch new work or wait on a worker
    /// blocked by the current operation lock.
    fn confirm_fault_irq(&mut self) -> Result<(), NvStatus>;
}

/// Scoped composition of existing topology, actual Ring and initialized
/// timeout Session. The caller must retain the real GPU/TSG generation and
/// all backing/IRQ leases, and serialize against conflicting operations.
/// This is only usable AFTER confirmed preempt issue. A software GPU ID
/// comparison is not a proof of physical device identity.
/// Keep this operation through bounded polls: dropping it does not cancel
/// or complete the issued request. Do not construct a fresh wait after a
/// failure or partial poll without checked owner-level recovery.
pub struct BoundWait<'a, 't, B, P, const N: usize> {
    wait: GroupWait<'a>,
    services: BoundServices<'a, 't, B, P, N>,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum BindError {
    TimeoutNotStarted,
    TimeoutGpuMismatch,
    Wait(WaitError),
}

impl<'a, 't: 'a, B, P, const N: usize> BoundWait<'a, 't, B, P, N>
where
    B: crate::mmu::fault_ring::FaultPointers,
    P: WaitPlatform<B, N>,
{
    pub fn new(
        topology: &'a GroupTopology<'t>,
        tsg: u32,
        chid: u32,
        timeout: &'a mut crate::gpu::timeout::Session,
        ring: &'a mut crate::mmu::fault_ring::Ring<B, N>,
        platform: &'a mut P,
    ) -> Result<Self, BindError> {
        if timeout.gpu_id() != Some(topology.owner.gpu()) {
            return Err(BindError::TimeoutGpuMismatch);
        }
        if !timeout.is_started() {
            return Err(BindError::TimeoutNotStarted);
        }
        let wait = topology.wait(tsg, chid).map_err(BindError::Wait)?;
        Ok(Self {
            wait,
            services: BoundServices { topology, timeout, ring, platform },
        })
    }

    pub fn poll(&mut self, budget: core::num::NonZeroU32) -> Result<WaitProgress, WaitError> {
        self.wait.poll(&mut self.services, budget)
    }
}

struct BoundServices<'a, 't, B, P, const N: usize> {
    topology: &'a GroupTopology<'t>,
    timeout: &'a mut crate::gpu::timeout::Session,
    ring: &'a mut crate::mmu::fault_ring::Ring<B, N>,
    platform: &'a mut P,
}

impl<B: crate::mmu::fault_ring::FaultPointers, P, const N: usize> FaultBufferReader
    for BoundServices<'_, '_, B, P, N>
{
    fn counter(&mut self) -> Result<u64, NvStatus> {
        self.ring.counter()
    }
    fn get(&mut self) -> Result<u32, NvStatus> {
        self.ring.get()
    }
    fn put(&mut self) -> Result<u32, NvStatus> {
        self.ring.put()
    }
}

impl<B, P, const N: usize> WaitServices for BoundServices<'_, '_, B, P, N>
where
    B: crate::mmu::fault_ring::FaultPointers,
    P: WaitPlatform<B, N>,
{
    fn pbdma_status(&mut self, id: u32) -> Result<u32, NvStatus> {
        self.topology.read_pbdma_status(self.platform, id)
    }
    fn engine_status(&mut self, descriptor: u32) -> Result<u32, NvStatus> {
        self.topology.read_engine_status(self.platform, descriptor)
    }
    fn service_interrupts(&mut self) -> Result<(), NvStatus> {
        self.platform.service_interrupts(self.ring)
    }
    fn yield_now(&mut self) -> Result<(), NvStatus> {
        WaitPlatform::yield_now(self.platform)
    }
    fn check_timeout(&mut self, source_line: u32) -> Result<NvStatus, NvStatus> {
        // Never begin or reset in this adapter; preserve caller's token.
        self.timeout.check(self.platform, source_line)
    }
    fn recover_engine_timeout(&mut self, descriptor: u32) -> Result<(), NvStatus> {
        self.platform.recover_engine_timeout(descriptor)
    }
    fn service_fault_buffer(&mut self) -> Result<(), NvStatus> {
        self.platform.service_fault_buffer(self.ring)
    }
    fn finish_fault_buffer(&mut self) -> Result<(), NvStatus> {
        self.platform.finish_fault_buffer(self.ring)
    }
    fn confirm_fault_completion(&mut self) -> Result<(), NvStatus> {
        let platform = &mut *self.platform;
        self.ring.confirm_deferred_irq(|| platform.confirm_fault_irq())
    }
}

#[cfg(test)]
#[path = "group_wait_tests.rs"]
mod tests;
