//! Owned selected-GV100 non-replayable fault transfer and deferred processing.
//! This path supports an RM-owned ring with no registered client shadow. It
//! does not implement fault decoding, channel recovery or client notifications.
use crate::gpu::RuntimeVariant;
use core::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use nv_rs_abi::NvStatus;

#[repr(C)]
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Packet(pub [u32; 8]);
impl Packet {
    pub fn valid(&self) -> bool {
        self.0[7] & 0x8000_0000 != 0
    }
}
/// Owns the actual mapped hardware fault ring and its access authority. All
/// calls require the integrating owner's GPU/FIFO/shadow-ring serialization.
/// Headers must use device/coherent reads, acquire_payload must issue the actual
/// DMA load barrier, and release_writes the actual DMA store barrier. Returning
/// success from publish_get means the MMIO write was issued, not GPU completion.
/// No implementation is provided for ordinary initialized CPU arrays in production.
pub trait Backing {
    fn entries(&self) -> u32;
    fn clear_nonreplayable_interrupt(&mut self) -> Result<(), NvStatus>;
    fn header(&mut self, index: u32) -> Result<u32, NvStatus>;
    fn acquire_payload(&mut self) -> Result<(), NvStatus>;
    fn packet(&mut self, index: u32) -> Result<Packet, NvStatus>;
    fn clear_packet(&mut self, index: u32) -> Result<(), NvStatus>;
    fn release_writes(&mut self) -> Result<(), NvStatus>;
    fn publish_get(&mut self, index: u32) -> Result<(), NvStatus>;
}
/// Optional read-side capability of the SAME retained hardware backing.
/// Return decoded live non-replayable GET/PUT pointer fields, never cached GET,
/// a different ring, or an unrelated register owner. No default success.
/// The implementing owner must serialize against fault transfer and removal.
pub trait FaultPointers: Backing {
    fn read_hw_get(&mut self) -> Result<u32, NvStatus>;
    fn read_hw_put(&mut self) -> Result<u32, NvStatus>;
}
/// These are the real selected +0x410/+0x418 operations, not optional callbacks.
/// A handler error can have partial channel/reset side effects. The owner retains
/// that packet and does not retry it automatically or notify a successful drain.
pub trait Deferred {
    fn handle(&mut self, packet: &Packet) -> Result<(), NvStatus>;
    fn notify(&mut self, handled_any: bool) -> Result<(), NvStatus>;
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Error {
    Unsupported,
    Invalid,
    Busy,
    ShadowFull,
    Backend(NvStatus),
    FailedPacket,
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Phase {
    Idle,
    Scanning,
    Clearing,
    BeforePending,
    BeforeGet,
    PublishingGet,
    Failed,
}
/// One owner retains both the mapped hardware backing and bounded shadow queue.
/// No mutable backing escape is supplied: errors cannot silently free the ring.
/// Construction is not evidence the ring was allocated/programmed or is idle.
pub struct Ring<B, const N: usize> {
    backing: B,
    entries: u32,
    get: u32,
    epoch: AtomicU64,
    pending: AtomicBool,
    queue: [Packet; N],
    head: usize,
    count: usize,
    failed: Option<Packet>,
    notified_work: bool,
    notification_failure: Option<NvStatus>,
    phase: Phase,
    start: u32,
    scanned: u32,
    cleared: u32,
}
/// Packet and transfer evidence retained when handing the hardware backing to
/// explicit teardown. This is not a successful drain or reset acknowledgement.
pub struct RetainedPackets<const N: usize> {
    pub phase: Phase,
    pub cached_get: u32,
    pub generation: u64,
    pub pending: bool,
    pub failed: Option<Packet>,
    pub transfer_start: u32,
    pub scanned: u32,
    pub cleared: u32,
    pub notified_work: bool,
    pub notification_failure: Option<NvStatus>,
    queue: [Packet; N],
    head: usize,
    count: usize,
}
impl<const N: usize> RetainedPackets<N> {
    pub fn queued(&self) -> usize {
        self.count
    }
    pub fn queued_packet(&self, offset: usize) -> Option<&Packet> {
        if offset < self.count {
            Some(&self.queue[(self.head + offset) % N])
        } else {
            None
        }
    }
}
impl<B: Backing, const N: usize> Ring<B, N> {
    /// cached_get and generation are the actual owned software ring state.
    /// PF monolithic only; client-shadow routing and polling-for-valid are not
    /// implemented, so neither may be enabled at this integration boundary.
    /// The caller must retain hardware quiescence/ownership until this owner is
    /// installed in its real IRQ/fault lifecycle. Dropping an active DMA backend
    /// must itself retain its resources, as required by that backend's contract.
    pub fn new(
        backing: B,
        variant: RuntimeVariant,
        client_shadow: bool,
        cached_get: u32,
        generation: u64,
    ) -> Result<Self, (Error, B)> {
        if variant != RuntimeVariant::PfMonolithic || client_shadow {
            return Err((Error::Unsupported, backing));
        }
        let entries = backing.entries();
        if entries == 0 || cached_get >= entries || N == 0 {
            return Err((Error::Invalid, backing));
        }
        Ok(Self {
            backing,
            entries,
            get: cached_get,
            epoch: AtomicU64::new(generation),
            pending: AtomicBool::new(false),
            queue: [Packet::default(); N],
            head: 0,
            count: 0,
            failed: None,
            notified_work: false,
            notification_failure: None,
            phase: Phase::Idle,
            start: cached_get,
            scanned: 0,
            cleared: 0,
        })
    }
    /// Transfer ownership for explicit hardware teardown without discarding copied
    /// or failed packets. Moving the backing does not establish quiescence: its
    /// backend must still enforce its own activation/free safety requirements.
    pub fn into_retained_parts(self) -> (B, RetainedPackets<N>) {
        (
            self.backing,
            RetainedPackets {
                phase: self.phase,
                cached_get: self.get,
                generation: self.epoch.into_inner(),
                pending: self.pending.into_inner(),
                failed: self.failed,
                transfer_start: self.start,
                scanned: self.scanned,
                cleared: self.cleared,
                notified_work: self.notified_work,
                notification_failure: self.notification_failure,
                queue: self.queue,
                head: self.head,
                count: self.count,
            },
        )
    }
    pub fn phase(&self) -> Phase {
        self.phase
    }
    pub fn cached_get(&self) -> u32 {
        self.get
    }
    pub fn generation(&self) -> &AtomicU64 {
        &self.epoch
    }
    pub fn pending(&self) -> bool {
        self.pending.load(Ordering::Acquire)
    }
    pub fn queued(&self) -> usize {
        self.count
    }
    pub fn failed_packet(&self) -> Option<&Packet> {
        self.failed.as_ref()
    }
    /// Copied packets are retained even if hardware publication failed.
    pub fn queued_packet(&self, offset: usize) -> Option<&Packet> {
        if offset < self.count {
            Some(&self.queue[(self.head + offset) % N])
        } else {
            None
        }
    }
    fn index(&self, distance: u32) -> u32 {
        ((u64::from(self.start) + u64::from(distance)) % u64::from(self.entries)) as u32
    }
    /// Nonpolling _nv040673 transfer. It never assumes GET==PUT means no valid
    /// packet. After any transfer error, stop/quiesce the hardware and inspect
    /// the retained owner; restarting a partial copy can duplicate fault actions.
    pub fn copy_nonpolling(&mut self) -> Result<u32, Error> {
        if let Some(status) = self.notification_failure {
            return Err(Error::Backend(status));
        }
        if self.phase != Phase::Idle {
            return Err(Error::Busy);
        }
        self.phase = Phase::Scanning;
        self.start = self.get;
        self.scanned = 0;
        self.cleared = 0;
        match self.copy_inner() {
            Ok(n) => {
                self.phase = Phase::Idle;
                Ok(n)
            }
            Err(e) => {
                self.phase = Phase::Failed;
                Err(e)
            }
        }
    }
    fn copy_inner(&mut self) -> Result<u32, Error> {
        self.backing
            .clear_nonreplayable_interrupt()
            .map_err(Error::Backend)?;
        while self.scanned < self.entries {
            let index = self.index(self.scanned);
            let header = self.backing.header(index).map_err(Error::Backend)?;
            if header & 0x8000_0000 == 0 {
                break;
            }
            self.backing.acquire_payload().map_err(Error::Backend)?;
            if self.count == N {
                return Err(Error::ShadowFull);
            }
            let packet = self.backing.packet(index).map_err(Error::Backend)?;
            // The valid bit cannot be revoked before GET is advanced by this
            // owner. A changed header indicates lost ownership, never emptiness.
            if !packet.valid() {
                return Err(Error::Invalid);
            }
            self.queue[(self.head + self.count) % N] = packet;
            self.count += 1;
            self.scanned += 1;
            if index + 1 == self.entries {
                self.epoch.fetch_add(1, Ordering::AcqRel);
            }
        }
        let next = self.index(self.scanned);
        if self.scanned == 0 {
            self.phase = Phase::PublishingGet;
            self.backing.publish_get(self.get).map_err(Error::Backend)?;
            return Ok(0);
        }
        self.phase = Phase::Clearing;
        while self.cleared < self.scanned {
            self.backing
                .clear_packet(self.index(self.cleared))
                .map_err(Error::Backend)?;
            self.cleared += 1;
        }
        self.phase = Phase::BeforePending;
        self.backing.release_writes().map_err(Error::Backend)?;
        self.pending.store(true, Ordering::Release);
        self.phase = Phase::BeforeGet;
        self.backing.release_writes().map_err(Error::Backend)?;
        self.phase = Phase::PublishingGet;
        self.backing.publish_get(next).map_err(Error::Backend)?;
        self.get = next;
        Ok(self.scanned)
    }
    /// Only a fully committed transfer can be processed. Original _nv040917
    /// pops before dispatch; this owner additionally retains an errored packet
    /// for diagnosis/reset. It does not imply retry would be safe.
    pub fn process<D: Deferred>(&mut self, deferred: &mut D) -> Result<(), Error> {
        if let Some(status) = self.notification_failure {
            return Err(Error::Backend(status));
        }
        if self.phase != Phase::Idle {
            return Err(Error::Busy);
        }
        if self.failed.is_some() {
            return Err(Error::FailedPacket);
        }
        while self.count != 0 {
            let packet = self.queue[self.head];
            self.head = (self.head + 1) % N;
            self.count -= 1;
            self.failed = Some(packet);
            deferred
                .handle(self.failed.as_ref().unwrap())
                .map_err(Error::Backend)?;
            self.failed = None;
            self.notified_work = true;
        }
        if let Err(status) = deferred.notify(self.notified_work) {
            // Notification may have made partial externally visible changes.
            // Retain the error even for notify(false); do not retry blindly.
            self.notification_failure = Some(status);
            return Err(Error::Backend(status));
        }
        self.notified_work = false;
        // This local flag is not an acknowledgement of real interrupt/fault
        // service completion; the enclosing IRQ state machine owns that step.
        Ok(())
    }
}
/// Reuse the transfer owner's real generation counter for group-preempt
/// observations. The counter advances on non-replayable ring wrap, not on
/// every packet or interrupt. Sampling alone is NOT deferred-work completion.
/// The caller retains the same owner across all samples and must separately
/// prove service of queued/failed work, interrupt drain and hardware lifetime.
impl<B: FaultPointers, const N: usize> crate::fifo::group_wait::FaultBufferReader for Ring<B, N> {
    fn counter(&mut self) -> Result<u64, NvStatus> {
        self.check_observation_state()?;
        Ok(self.epoch.load(Ordering::Acquire))
    }

    fn get(&mut self) -> Result<u32, NvStatus> {
        self.check_observation_state()?;
        let value = self.backing.read_hw_get()?;
        if value >= self.entries {
            return Err(NvStatus(0x40));
        }
        Ok(value)
    }

    fn put(&mut self) -> Result<u32, NvStatus> {
        self.check_observation_state()?;
        let value = self.backing.read_hw_put()?;
        if value >= self.entries {
            return Err(NvStatus(0x40));
        }
        Ok(value)
    }
}

impl<B: Backing, const N: usize> Ring<B, N> {
    /// Verify deferred and IRQ completion separately from hardware GET/PUT.
    /// Queued/failed packets and uncertain notification prevent confirmation.
    /// The callback must check real same-owner deferred/IRQ completion under
    /// serialization that excludes new transfer and concurrent service.
    /// It must not issue operations that can generate new work, and must not
    /// wait on a worker needing a lock held by this caller. Success is only a
    /// local pending-flag acknowledgement, not global hardware quiescence,
    /// producer disable, or authority to free backing. No default provider.
    pub fn confirm_deferred_irq(
        &mut self,
        confirm_irq: impl FnOnce() -> Result<(), NvStatus>,
    ) -> Result<(), NvStatus> {
        self.check_observation_state()?;
        if self.count != 0 || self.notified_work {
            return Err(NvStatus(0x40));
        }
        // Even an initially empty ring requires the real IRQ-side check.
        // Failed confirmation leaves the software pending flag untouched.
        confirm_irq()?;
        self.pending.store(false, Ordering::Release);
        Ok(())
    }

    fn check_observation_state(&self) -> Result<(), NvStatus> {
        if let Some(status) = self.notification_failure {
            return Err(status);
        }
        // A partial copy/publication or failed deferred packet cannot supply
        // a checked observation. This intentionally fails closed rather than
        // treating an equal pointer pair as recovery.
        if self.phase != Phase::Idle || self.failed.is_some() {
            return Err(NvStatus(0x40));
        }
        Ok(())
    }
}

#[cfg(test)]
#[path = "fault_ring_tests.rs"]
mod tests;
