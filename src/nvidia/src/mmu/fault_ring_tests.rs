extern crate std;
use super::*;
use std::{vec, vec::Vec};
#[derive(Debug)]
struct Memory {
    packets: [Packet; 3],
    log: Vec<(u8, u32)>,
    fail: Option<u8>,
    hw_get: u32,
    hw_put: u32,
}
impl Memory {
    fn new() -> Self {
        Self {
            packets: [Packet([1, 2, 3, 4, 5, 6, 7, 0x8000_0000]); 3],
            log: Vec::new(),
            fail: None,
            hw_get: 0,
            hw_put: 0,
        }
    }
    fn event(&mut self, kind: u8, index: u32) -> Result<(), NvStatus> {
        self.log.push((kind, index));
        if self.fail == Some(kind) {
            Err(NvStatus(0x55))
        } else {
            Ok(())
        }
    }
}
impl Backing for Memory {
    fn entries(&self) -> u32 {
        3
    }
    fn clear_nonreplayable_interrupt(&mut self) -> Result<(), NvStatus> {
        self.event(0, 0)
    }
    fn header(&mut self, i: u32) -> Result<u32, NvStatus> {
        self.event(1, i)?;
        Ok(self.packets[i as usize].0[7])
    }
    fn acquire_payload(&mut self) -> Result<(), NvStatus> {
        self.event(2, 0)
    }
    fn packet(&mut self, i: u32) -> Result<Packet, NvStatus> {
        self.event(3, i)?;
        Ok(self.packets[i as usize])
    }
    fn clear_packet(&mut self, i: u32) -> Result<(), NvStatus> {
        self.event(4, i)?;
        self.packets[i as usize] = Packet::default();
        Ok(())
    }
    fn release_writes(&mut self) -> Result<(), NvStatus> {
        self.event(5, 0)
    }
    fn publish_get(&mut self, i: u32) -> Result<(), NvStatus> {
        self.event(6, i)
    }
}
impl FaultPointers for Memory {
    fn read_hw_get(&mut self) -> Result<u32, NvStatus> {
        self.event(7, self.hw_get)?;
        Ok(self.hw_get)
    }

    fn read_hw_put(&mut self) -> Result<u32, NvStatus> {
        self.event(8, self.hw_put)?;
        Ok(self.hw_put)
    }
}
struct Handler {
    packets: Vec<Packet>,
    notify: Vec<bool>,
    fail: bool,
    notify_fail: Option<NvStatus>,
}
impl Handler {
    fn new() -> Self {
        Self {
            packets: Vec::new(),
            notify: Vec::new(),
            fail: false,
            notify_fail: None,
        }
    }
}
impl Deferred for Handler {
    fn handle(&mut self, p: &Packet) -> Result<(), NvStatus> {
        self.packets.push(*p);
        if self.fail {
            Err(NvStatus(0x40))
        } else {
            Ok(())
        }
    }
    fn notify(&mut self, b: bool) -> Result<(), NvStatus> {
        self.notify.push(b);
        self.notify_fail.map_or(Ok(()), Err)
    }
}
fn ring<const N: usize>(memory: Memory, get: u32) -> Ring<Memory, N> {
    Ring::new(memory, RuntimeVariant::PfMonolithic, false, get, 17).unwrap()
}
#[test]
fn wrapped_transfer_orders_copy_clear_fences_pending_and_get() {
    let mut memory = Memory::new();
    memory.packets[1] = Packet::default();
    let mut r = ring::<4>(memory, 2);
    assert_eq!(r.copy_nonpolling(), Ok(2));
    assert_eq!(r.cached_get(), 1);
    assert_eq!(r.epoch.load(Ordering::Acquire), 18);
    assert!(r.pending());
    assert_eq!(
        r.backing.log,
        vec![
            (0, 0),
            (1, 2),
            (2, 0),
            (3, 2),
            (1, 0),
            (2, 0),
            (3, 0),
            (1, 1),
            (4, 2),
            (4, 0),
            (5, 0),
            (5, 0),
            (6, 1)
        ]
    );
    let mut handler = Handler::new();
    assert_eq!(r.process(&mut handler), Ok(()));
    assert_eq!(handler.packets.len(), 2);
    assert_eq!(handler.notify, vec![true]);
    assert_eq!(r.queued(), 0);
    assert_eq!(r.copy_nonpolling(), Ok(0));
    assert_eq!(r.backing.log.last(), Some(&(6, 1)));
    assert_eq!(r.process(&mut handler), Ok(()));
    assert_eq!(handler.notify, vec![true, false]);
}
#[test]
fn copy_failure_retains_shadow_and_hw_without_restarting() {
    let mut r = ring::<1>(Memory::new(), 0);
    assert_eq!(r.copy_nonpolling(), Err(Error::ShadowFull));
    assert_eq!(r.queued(), 1);
    assert_eq!(r.cached_get(), 0);
    assert_eq!(r.phase(), Phase::Failed);
    assert!(r.backing.packets.iter().all(Packet::valid));
    assert!(!r.pending());
    assert_eq!(r.copy_nonpolling(), Err(Error::Busy));
    assert_eq!(r.process(&mut Handler::new()), Err(Error::Busy));
}
#[test]
fn backend_errors_never_publish_success_or_release_owned_packet_state() {
    for fail in 0..=6 {
        let mut memory = Memory::new();
        memory.packets[1] = Packet::default();
        memory.fail = Some(fail);
        let mut r = ring::<4>(memory, 0);
        assert_eq!(r.copy_nonpolling(), Err(Error::Backend(NvStatus(0x55))));
        assert_eq!(r.cached_get(), 0);
        assert_eq!(r.phase(), Phase::Failed);
        assert_eq!(r.process(&mut Handler::new()), Err(Error::Busy));
        if fail >= 4 {
            assert_eq!(r.queued(), 1);
        }
        if fail == 6 {
            assert!(r.pending());
            assert!(!r.backing.packets[0].valid());
        }
    }
}
#[test]
fn handler_error_retains_failed_packet_and_does_not_notify_or_claim_drain() {
    let mut r = ring::<4>(Memory::new(), 0);
    assert_eq!(r.copy_nonpolling(), Ok(3));
    let mut handler = Handler::new();
    handler.fail = true;
    assert_eq!(r.process(&mut handler), Err(Error::Backend(NvStatus(0x40))));
    assert!(r.failed_packet().unwrap().valid());
    assert_eq!(r.queued(), 2);
    assert!(handler.notify.is_empty());
    handler.fail = false;
    assert_eq!(r.process(&mut handler), Err(Error::FailedPacket));
    assert_eq!(handler.packets.len(), 1);
}
#[test]
fn unsupported_route_returns_backing_without_claiming_an_empty_ring() {
    for (variant, client) in [
        (RuntimeVariant::PfMonolithic, true),
        (RuntimeVariant::PfKernelOnly, false),
    ] {
        let (error, memory) = match Ring::<_, 4>::new(Memory::new(), variant, client, 0, 0) {
            Err(e) => e,
            Ok(_) => panic!("unsupported route admitted"),
        };
        assert_eq!(error, Error::Unsupported);
        assert!(memory.log.is_empty());
    }
}

#[path = "fault_deferred_vectors.rs"]
mod original;
#[test]
fn original_deferred_status_remaining_queue_and_notification_vectors() {
    struct OracleHandler {
        calls: usize,
        fail_at: usize,
        notify_error: u32,
        notifications: usize,
    }
    impl Deferred for OracleHandler {
        fn handle(&mut self, _: &Packet) -> Result<(), NvStatus> {
            self.calls += 1;
            if self.calls == self.fail_at {
                Err(NvStatus(0x40))
            } else {
                Ok(())
            }
        }
        fn notify(&mut self, _: bool) -> Result<(), NvStatus> {
            self.notifications += 1;
            if self.notify_error == 0 {
                Ok(())
            } else {
                Err(NvStatus(self.notify_error))
            }
        }
    }
    for &(count, fail_at, notify_error, status, remaining, notified) in original::VECTORS {
        let mut memory = Memory::new();
        for packet in &mut memory.packets[count..] {
            *packet = Packet::default();
        }
        let mut r = ring::<4>(memory, 0);
        assert_eq!(r.copy_nonpolling(), Ok(count as u32));
        let mut handler = OracleHandler {
            calls: 0,
            fail_at,
            notify_error,
            notifications: 0,
        };
        let actual = r.process(&mut handler);
        assert_eq!(
            actual,
            if status == 0 {
                Ok(())
            } else {
                Err(Error::Backend(NvStatus(status)))
            }
        );
        assert_eq!(r.queued(), remaining);
        assert_eq!(handler.notifications != 0, notified);
        assert_eq!(r.failed_packet().is_some(), fail_at != 0);
    }
}

#[test]
fn group_wait_owned_ring_uses_live_pointers_and_actual_wrap_counter() {
    use crate::fifo::group_wait::{fault_buffer_idle, FaultBufferReader};
    let mut memory = Memory::new();
    memory.packets[1] = Packet::default();
    // Cached GET is 2, live fixture GET and PUT are 0 and 1.
    memory.hw_get = 0;
    memory.hw_put = 1;
    let mut r = ring::<4>(memory, 2);
    assert_eq!(r.counter(), Ok(17));
    assert_eq!(fault_buffer_idle(&mut r), Ok(false));
    assert_eq!(r.backing.log.as_slice(), &[(7, 0), (8, 1), (7, 0)]);
    assert_eq!(r.copy_nonpolling(), Ok(2));
    assert_eq!(r.cached_get(), 1);
    assert_eq!(r.counter(), Ok(18));
    r.backing.hw_get = 1;
    r.backing.hw_put = 1;
    r.backing.log.clear();
    assert_eq!(fault_buffer_idle(&mut r), Ok(true));
    assert_eq!(r.backing.log.as_slice(), &[(7, 1), (8, 1), (7, 1)]);
    // Empty hardware observation does NOT imply empty deferred queue.
    assert_eq!(r.queued(), 2);
    assert!(r.pending());
    assert_eq!(r.counter(), Ok(18));
}

#[test]
fn group_wait_owned_ring_rejects_failed_transfer_and_deferred_packet() {
    use crate::fifo::group_wait::{fault_buffer_idle, FaultBufferReader};
    let mut r = ring::<1>(Memory::new(), 0);
    assert_eq!(r.copy_nonpolling(), Err(Error::ShadowFull));
    let before = r.backing.log.len();
    assert_eq!(fault_buffer_idle(&mut r), Err(NvStatus(0x40)));
    assert_eq!(r.get(), Err(NvStatus(0x40)));
    assert_eq!(r.put(), Err(NvStatus(0x40)));
    assert_eq!(r.backing.log.len(), before);
    assert_eq!(r.queued(), 1);

    let mut r = ring::<4>(Memory::new(), 0);
    assert_eq!(r.copy_nonpolling(), Ok(3));
    let mut handler = Handler::new();
    handler.fail = true;
    assert_eq!(r.process(&mut handler), Err(Error::Backend(NvStatus(0x40))));
    let before = r.backing.log.len();
    assert_eq!(fault_buffer_idle(&mut r), Err(NvStatus(0x40)));
    assert_eq!(r.backing.log.len(), before);
    assert!(r.failed_packet().is_some());
    assert_eq!(r.queued(), 2);
}

#[test]
fn group_wait_owned_ring_rejects_invalid_pointers_and_read_errors() {
    use crate::fifo::group_wait::fault_buffer_idle;
    for (get, put, fail, expected, reads) in [
        (3, 0, None, NvStatus(0x40), 1),
        (0, 3, None, NvStatus(0x40), 2),
        (0, 0, Some(7), NvStatus(0x55), 1),
        (0, 0, Some(8), NvStatus(0x55), 2),
    ] {
        let mut memory = Memory::new();
        memory.hw_get = get;
        memory.hw_put = put;
        memory.fail = fail;
        let mut r = ring::<4>(memory, 0);
        assert_eq!(fault_buffer_idle(&mut r), Err(expected));
        assert_eq!(r.backing.log.len(), reads);
        assert_eq!(r.phase(), Phase::Idle);
        assert_eq!(r.queued(), 0);
    }
}

#[test]
fn group_wait_deferred_irq_requires_processed_packets_and_actual_confirmation() {
    use crate::fifo::group_wait::fault_buffer_idle;
    let mut memory = Memory::new();
    memory.packets[1] = Packet::default();
    memory.packets[2] = Packet::default();
    let mut r = ring::<4>(memory, 0);
    assert_eq!(r.copy_nonpolling(), Ok(1));
    r.backing.hw_get = 1;
    r.backing.hw_put = 1;
    assert_eq!(fault_buffer_idle(&mut r), Ok(true));
    assert!(r.pending());
    assert_eq!(r.confirm_deferred_irq(|| panic!("queued work")), Err(NvStatus(0x40)));
    let mut handler = Handler::new();
    assert_eq!(r.process(&mut handler), Ok(()));
    assert_eq!(handler.notify, vec![true]);
    assert!(r.pending());
    assert_eq!(r.confirm_deferred_irq(|| Err(NvStatus(0x55))), Err(NvStatus(0x55)));
    assert!(r.pending());
    let mut confirmed = 0;
    assert_eq!(r.confirm_deferred_irq(|| {
        confirmed += 1;
        Ok(())
    }), Ok(()));
    assert!(!r.pending());
    // An empty software ring must not bypass the external check.
    assert_eq!(r.confirm_deferred_irq(|| {
        confirmed += 1;
        Ok(())
    }), Ok(()));
    assert_eq!(confirmed, 2);
    assert_eq!(handler.notify, vec![true]);
    assert_eq!(r.queued(), 0);
}

#[test]
fn group_wait_deferred_irq_latches_notification_failure_even_without_packets() {
    use crate::fifo::group_wait::fault_buffer_idle;
    for had_packets in [false, true] {
        let mut memory = Memory::new();
        if !had_packets {
            memory.packets.fill(Packet::default());
        }
        let mut r = ring::<4>(memory, 0);
        assert_eq!(r.copy_nonpolling(), Ok(if had_packets { 3 } else { 0 }));
        let mut handler = Handler::new();
        handler.notify_fail = Some(NvStatus(0x55));
        assert_eq!(r.process(&mut handler), Err(Error::Backend(NvStatus(0x55))));
        assert_eq!(handler.notify, vec![had_packets]);
        assert_eq!(r.queued(), 0);
        assert_eq!(r.pending(), had_packets);
        handler.notify_fail = None;
        let before = r.backing.log.len();
        assert_eq!(r.process(&mut handler), Err(Error::Backend(NvStatus(0x55))));
        assert_eq!(r.copy_nonpolling(), Err(Error::Backend(NvStatus(0x55))));
        assert_eq!(fault_buffer_idle(&mut r), Err(NvStatus(0x55)));
        assert_eq!(r.confirm_deferred_irq(|| panic!("uncertain notification")), Err(NvStatus(0x55)));
        assert_eq!(r.backing.log.len(), before);
        assert_eq!(handler.notify, vec![had_packets]);
        let (_, retained) = r.into_retained_parts();
        assert_eq!(retained.notification_failure, Some(NvStatus(0x55)));
        assert_eq!(retained.pending, had_packets);
        assert_eq!(retained.notified_work, had_packets);
    }
}

#[test]
fn group_wait_deferred_irq_rejects_failed_transfer_and_handler() {
    let mut r = ring::<1>(Memory::new(), 0);
    assert_eq!(r.copy_nonpolling(), Err(Error::ShadowFull));
    assert_eq!(r.confirm_deferred_irq(|| panic!("failed transfer")), Err(NvStatus(0x40)));
    assert_eq!(r.queued(), 1);
    let mut r = ring::<4>(Memory::new(), 0);
    assert_eq!(r.copy_nonpolling(), Ok(3));
    let mut handler = Handler::new();
    handler.fail = true;
    assert_eq!(r.process(&mut handler), Err(Error::Backend(NvStatus(0x40))));
    assert_eq!(r.confirm_deferred_irq(|| panic!("failed packet")), Err(NvStatus(0x40)));
    assert!(r.pending());
    assert!(r.failed_packet().is_some());
    assert_eq!(r.queued(), 2);
}

use crate::fifo::group_wait::{BindError, BoundWait, GroupTopology, WaitError,
    WaitPhase, WaitPlatform, WaitProgress};
use crate::gpu::{registers::RegisterIo, timeout};
use crate::mmu::{engine_cache::EngineCache, engine_discovery::Topology};
use core::num::NonZeroU32;

#[derive(Default)]
struct BoundFixture {
    reads: Vec<u32>,
    now: u64,
    tick_reads: usize,
    clock_reads: usize,
    interrupts: usize,
    yields: usize,
    journal: Vec<u32>,
    fault_services: usize,
    finishes: usize,
    confirms: usize,
    busy_once: bool,
    irq_error: bool,
}

impl RegisterIo for BoundFixture {
    fn read32(&mut self, address: u32) -> Result<u32, NvStatus> {
        let first = !self.reads.contains(&address);
        self.reads.push(address);
        assert!(matches!(address, 0x3080 | 0x2640));
        Ok(if self.busy_once && first { 0x3020 } else { 0 })
    }
    fn write32(&mut self, _: u32, _: u32) -> Result<(), NvStatus> {
        panic!("wait must not issue preempt")
    }
}

impl timeout::Io for BoundFixture {
    fn monotonic_ns(&mut self) -> Result<u64, NvStatus> {
        self.clock_reads += 1;
        Ok(self.now)
    }
    fn tick_resolution_ns(&mut self) -> Result<u64, NvStatus> {
        self.tick_reads += 1;
        Ok(0)
    }
    fn gpu_state(&mut self, gpu: timeout::GpuId) -> Result<timeout::GpuState, NvStatus> {
        assert_eq!(gpu, timeout::GpuId(7));
        Ok(timeout::GpuState {
            attached_915: true, reset_917: false, reset_918: 0,
            reset_926: false, emulation_90e: false, timer_present: true,
        })
    }
    fn timer_candidates(&mut self, _: timeout::GpuId) -> Result<timeout::TimerCandidates, NvStatus> {
        panic!("unexpected GPU timer")
    }
    fn gpu_time_ns(&mut self, _: timeout::GpuId) -> Result<u64, NvStatus> {
        panic!("unexpected GPU clock")
    }
    fn gpu_delay_ns(&mut self, _: timeout::GpuId, _: u64) -> Result<(), NvStatus> {
        panic!("unexpected GPU delay")
    }
    fn os_delay_us(&mut self, _: u32) -> Result<(), NvStatus> {
        panic!("unexpected OS delay")
    }
    fn yield_cpu(&mut self, _: Option<timeout::GpuId>, _: bool) -> Result<(), NvStatus> {
        panic!("timeout flags bypass implicit yield")
    }
    fn thread_timeout(&mut self, _: Option<timeout::GpuId>) -> Result<NvStatus, NvStatus> {
        panic!("timeout flags bypass thread state")
    }
    fn journal_timeout(&mut self, gpu: Option<timeout::GpuId>, line: u32) -> Result<(), NvStatus> {
        assert_eq!(gpu, Some(timeout::GpuId(7)));
        self.journal.push(line);
        Ok(())
    }
    fn log_gpu_deadline(&mut self, _: u64, _: u64) -> Result<(), NvStatus> {
        panic!("unexpected GPU deadline")
    }
}

impl WaitPlatform<Memory, 4> for BoundFixture {
    fn service_interrupts(&mut self, _: &mut Ring<Memory, 4>) -> Result<(), NvStatus> {
        self.interrupts += 1;
        Ok(())
    }
    fn yield_now(&mut self) -> Result<(), NvStatus> {
        self.yields += 1;
        self.now += 400;
        Ok(())
    }
    fn recover_engine_timeout(&mut self, _: u32) -> Result<(), NvStatus> {
        panic!("unexpected recovery")
    }
    fn service_fault_buffer(&mut self, r: &mut Ring<Memory, 4>) -> Result<(), NvStatus> {
        self.fault_services += 1;
        // Real Ring transfer; only the hardware packet/register fixture is simulated.
        assert_eq!(r.copy_nonpolling(), Ok(1));
        r.backing.hw_get = 1;
        Ok(())
    }
    fn finish_fault_buffer(&mut self, r: &mut Ring<Memory, 4>) -> Result<(), NvStatus> {
        self.finishes += 1;
        let mut handler = Handler::new();
        r.process(&mut handler).map_err(|_| NvStatus(0x40))?;
        assert_eq!(handler.packets.len(), 1);
        Ok(())
    }
    fn confirm_fault_irq(&mut self) -> Result<(), NvStatus> {
        self.confirms += 1;
        if self.irq_error { Err(NvStatus(0x55)) } else { Ok(()) }
    }
}

fn bound_cache() -> EngineCache<4> {
    // Existing constructor's GR row encoding; selected runlist 2, tag 0.
    let mut t = Topology::EMPTY;
    t.pbdma_count = 1;
    t.fault_id_base = 0x20;
    t.runlist_masks[0] = 1 << 2;
    t.device_words[..3].copy_from_slice(&[2151744062, 2147483651, 133]);
    let mut cache = EngineCache::<4>::new(timeout::GpuId(7)).unwrap();
    cache.construct(cache.owner(), &t).unwrap();
    cache
}

fn bound_timeout(gpu: u32) -> timeout::Session {
    timeout::Session::new(timeout::Data {
        default_us: 1,
        default_flags: timeout::OS_TIMER,
        gpu: Some(timeout::GpuId(gpu)),
    }, NonZeroU32::new(1).unwrap())
}
fn bound_start(session: &mut timeout::Session, f: &mut BoundFixture) {
    session.begin_with(f, 1, timeout::OS_TIMER | timeout::BYPASS_THREAD_STATE
        | timeout::BYPASS_CPU_YIELD).unwrap();
}
fn bound_ring() -> Ring<Memory, 4> {
    let mut m = Memory::new();
    m.packets[1] = Packet::default();
    m.packets[2] = Packet::default();
    m.hw_put = 1;
    ring::<4>(m, 0)
}
fn budget(n: u32) -> NonZeroU32 { NonZeroU32::new(n).unwrap() }

#[test]
fn group_wait_bound_shared_timeout_across_all_three_phases() {
    let cache = bound_cache();
    let view = cache.published(cache.owner()).unwrap();
    let mut scratch = [0; 1];
    let topology = GroupTopology::from_cache(&view, cache.owner(), 2, &mut scratch).unwrap();
    let mut session = bound_timeout(7);
    let mut f = BoundFixture { busy_once: true, ..BoundFixture::default() };
    let mut r = bound_ring();
    bound_start(&mut session, &mut f);
    let mut op = BoundWait::new(&topology, 32, 64, &mut session, &mut r, &mut f).unwrap();
    for phase in [WaitPhase::Pbdma(0), WaitPhase::Engine(0),
        WaitPhase::Engine(0), WaitPhase::Fault] {
        assert_eq!(op.poll(budget(1)), Ok(WaitProgress::Pending(phase)));
    }
    // Yield +400ns in each busy phase. One 1us deadline, not three timers.
    let error = Err(WaitError::TimedOut(WaitPhase::Fault));
    assert_eq!(op.poll(budget(1)), error);
    assert_eq!(op.poll(budget(8)), error);
    drop(op);
    assert_eq!(f.tick_reads, 1);
    assert_eq!(f.clock_reads, 4);
    assert_eq!(f.journal, vec![0x53d]);
    assert_eq!(f.interrupts, 2);
    assert_eq!(f.yields, 3);
    assert_eq!(f.fault_services, 1);
    assert_eq!(f.finishes, 0);
    assert_eq!(f.confirms, 0);
    assert_eq!(f.reads, vec![0x3080, 0x3080, 0x2640, 0x2640]);
    assert!(r.pending());
    assert_eq!(r.queued(), 1);
}

#[test]
fn group_wait_bound_admission_and_checked_completion() {
    let cache = bound_cache();
    let view = cache.published(cache.owner()).unwrap();
    let mut scratch = [0; 1];
    let topology = GroupTopology::from_cache(&view, cache.owner(), 2, &mut scratch).unwrap();
    let mut f = BoundFixture::default();
    let mut r = bound_ring();
    let mut foreign = bound_timeout(8);
    assert_eq!(BoundWait::new(&topology, 32, 64, &mut foreign, &mut r, &mut f).err(),
        Some(BindError::TimeoutGpuMismatch));
    let mut session = bound_timeout(7);
    assert_eq!(BoundWait::new(&topology, 32, 64, &mut session, &mut r, &mut f).err(),
        Some(BindError::TimeoutNotStarted));
    assert!(f.reads.is_empty());
    bound_start(&mut session, &mut f);
    let mut op = BoundWait::new(&topology, 32, 64, &mut session, &mut r, &mut f).unwrap();
    assert_eq!(op.poll(budget(4)), Ok(WaitProgress::Complete));
    assert_eq!(op.poll(budget(1)), Ok(WaitProgress::Complete));
    drop(op);
    assert_eq!(f.fault_services, 1);
    assert_eq!(f.finishes, 1);
    assert_eq!(f.confirms, 1);
    assert_eq!(f.tick_reads, 1);
    assert_eq!(r.queued(), 0);
    assert!(!r.pending());
}

#[test]
fn group_wait_bound_old_deferred_work_and_irq_error_block_completion() {
    let cache = bound_cache();
    let view = cache.published(cache.owner()).unwrap();
    let mut scratch = [0; 1];
    let topology = GroupTopology::from_cache(&view, cache.owner(), 2, &mut scratch).unwrap();
    for queued in [true, false] {
        let mut f = BoundFixture { irq_error: true, ..BoundFixture::default() };
        let mut r = bound_ring();
        assert_eq!(r.copy_nonpolling(), Ok(1));
        r.backing.hw_get = 1;
        if !queued {
            r.process(&mut Handler::new()).unwrap();
        }
        let mut session = bound_timeout(7);
        bound_start(&mut session, &mut f);
        let mut op = BoundWait::new(&topology, 32, 64, &mut session, &mut r, &mut f).unwrap();
        let error = Err(WaitError::Provider {
            phase: WaitPhase::Fault,
            status: NvStatus(if queued { 0x40 } else { 0x55 }),
        });
        assert_eq!(op.poll(budget(3)), error);
        assert_eq!(op.poll(budget(1)), error);
        drop(op);
        assert_eq!(f.confirms, usize::from(!queued));
        assert_eq!(f.finishes, 0);
        assert_eq!(f.fault_services, 0);
        assert!(r.pending());
        assert_eq!(r.queued(), usize::from(queued));
    }
}
