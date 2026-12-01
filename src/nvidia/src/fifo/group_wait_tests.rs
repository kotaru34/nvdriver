use super::*;

#[test]
fn group_wait_pbdma_predicate_and_diagnostics_matrix() {
    let mut cases = 0;
    for id in [0u32, 1, 0x321, 0xfff] {
        let other = (id + 1) & 0xfff;
        for state in 0u32..8 {
            for current_type in 0u32..2 {
                for next_type in 0u32..2 {
                    for current in [id, other] {
                        for next in [id, other] {
                            let raw = current | (current_type << 12) | (state << 13)
                                | (next << 16) | (next_type << 28);
                            let active = state != 0;
                            let expect = PbdmaObservation {
                                busy: active && ((current_type == 1 && current == id)
                                    || (state >= 4 && next_type == 1 && next == id)),
                                unexpected_current_type: active && current_type == 0,
                                unexpected_next_type: state >= 4 && next_type == 0,
                            };
                            assert_eq!(pbdma_observation(raw, id), expect, "{raw:#x}, {id}");
                            cases += 1;
                        }
                    }
                }
            }
        }
    }
    assert_eq!(cases, 512);
    // Compare IDs without masking the supplied group identity.
    assert!(!pbdma_observation(0x3000, 0x1000).busy);
}

#[test]
fn group_wait_engine_predicate_matrix() {
    // (current field enabled, next field enabled), indexed by context.
    let fields = [(false, false), (true, false), (false, false), (false, false),
                  (false, false), (false, true), (true, false), (true, true)];
    let mut cases = 0;
    for (tsg, chid) in [(0u32, 1u32), (1, 0xfff), (0xfff, 0), (0x321, 0x123), (17, 17)] {
        let mut other = (tsg + 1) & 0xfff;
        if other == chid {
            other = (other + 1) & 0xfff;
        }
        for (context, (current_enabled, next_enabled)) in fields.into_iter().enumerate() {
            for current_type in 0u32..2 {
                for next_type in 0u32..2 {
                    for current in [tsg, chid, other] {
                        for next in [tsg, chid, other] {
                            let raw = current | (current_type << 12) | ((context as u32) << 13)
                                | (next << 16) | (next_type << 28);
                            let selected = if current_type == 1 { tsg } else { chid };
                            let expect = (current_enabled && current == selected)
                                || (next_enabled && next == selected);
                            assert_eq!(engine_busy(raw, tsg, chid), expect, "{raw:#x}");
                            cases += 1;
                        }
                    }
                }
            }
        }
    }
    assert_eq!(cases, 1440);
    assert!(!engine_busy(0x3000, 0x1000, 0));
}

struct FaultSample {
    before: u64,
    after: u64,
    first: u32,
    put: u32,
    last: u32,
    calls: usize,
    fail_at: Option<usize>,
}

impl FaultSample {
    fn new() -> Self {
        Self {
            before: 0x1_0000_0000,
            after: 0x1_0000_0000,
            first: 7,
            put: 7,
            last: 7,
            calls: 0,
            fail_at: None,
        }
    }

    fn record(&mut self, kind: u8) -> Result<(), NvStatus> {
        // C, G, P, G, C. Any reordered or extra call fails the test.
        assert_eq!(b"CGPGC"[self.calls], kind);
        let at = self.calls;
        self.calls += 1;
        if self.fail_at == Some(at) {
            Err(NvStatus(0x65))
        } else {
            Ok(())
        }
    }
}

impl FaultBufferReader for FaultSample {
    fn counter(&mut self) -> Result<u64, NvStatus> {
        let value = if self.calls == 0 { self.before } else { self.after };
        self.record(b'C')?;
        Ok(value)
    }

    fn get(&mut self) -> Result<u32, NvStatus> {
        let value = if self.calls == 1 { self.first } else { self.last };
        self.record(b'G')?;
        Ok(value)
    }

    fn put(&mut self) -> Result<u32, NvStatus> {
        self.record(b'P')?;
        Ok(self.put)
    }
}

#[test]
fn group_wait_fault_observation_order_and_short_circuit() {
    let mut sample = FaultSample::new();
    assert_eq!(fault_buffer_idle(&mut sample), Ok(true));
    assert_eq!(sample.calls, 5);

    let mut sample = FaultSample::new();
    sample.put = 8;
    assert_eq!(fault_buffer_idle(&mut sample), Ok(false));
    assert_eq!(sample.calls, 4);

    let mut sample = FaultSample::new();
    sample.last = 8;
    assert_eq!(fault_buffer_idle(&mut sample), Ok(false));
    assert_eq!(sample.calls, 4);

    let mut sample = FaultSample::new();
    sample.after = 0x2_0000_0000;
    assert_eq!(fault_buffer_idle(&mut sample), Ok(false));
    assert_eq!(sample.calls, 5);
}

#[test]
fn group_wait_fault_observation_propagates_each_provider_error() {
    for fail_at in 0..5 {
        let mut sample = FaultSample::new();
        sample.fail_at = Some(fail_at);
        assert_eq!(fault_buffer_idle(&mut sample), Err(NvStatus(0x65)));
        assert_eq!(sample.calls, fail_at + 1);
    }
}

extern crate std;
use std::collections::VecDeque;
use std::vec::Vec;
use core::num::NonZeroU32;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
enum Event {
    Pbdma(u32),
    Engine(u32),
    Interrupt,
    Yield,
    Timeout(u32),
    Recover(u32),
    Counter,
    Get,
    Put,
    ServiceFault,
    FinishFault,
    ConfirmFault,
}

#[derive(Default)]
struct WaitFixture {
    pbdma: VecDeque<u32>,
    engine: VecDeque<u32>,
    counters: VecDeque<u64>,
    gets: VecDeque<u32>,
    puts: VecDeque<u32>,
    timeouts: VecDeque<NvStatus>,
    events: Vec<Event>,
    fail: Option<Event>,
}

impl WaitFixture {
    fn record(&mut self, event: Event) -> Result<(), NvStatus> {
        self.events.push(event);
        if self.fail == Some(event) {
            Err(NvStatus(0x40))
        } else {
            Ok(())
        }
    }

    fn stable_fault(&mut self) {
        self.counters.extend([9, 9]);
        self.gets.extend([7, 7]);
        self.puts.push_back(7);
    }

    fn unstable_fault(&mut self) {
        self.counters.push_back(8);
        self.gets.extend([6, 6]);
        self.puts.push_back(7);
    }
}

impl FaultBufferReader for WaitFixture {
    fn counter(&mut self) -> Result<u64, NvStatus> {
        self.record(Event::Counter)?;
        Ok(self.counters.pop_front().unwrap())
    }
    fn get(&mut self) -> Result<u32, NvStatus> {
        self.record(Event::Get)?;
        Ok(self.gets.pop_front().unwrap())
    }
    fn put(&mut self) -> Result<u32, NvStatus> {
        self.record(Event::Put)?;
        Ok(self.puts.pop_front().unwrap())
    }
}

impl WaitServices for WaitFixture {
    fn pbdma_status(&mut self, id: u32) -> Result<u32, NvStatus> {
        self.record(Event::Pbdma(id))?;
        Ok(self.pbdma.pop_front().unwrap())
    }
    fn engine_status(&mut self, descriptor: u32) -> Result<u32, NvStatus> {
        self.record(Event::Engine(descriptor))?;
        Ok(self.engine.pop_front().unwrap())
    }
    fn service_interrupts(&mut self) -> Result<(), NvStatus> {
        self.record(Event::Interrupt)
    }
    fn yield_now(&mut self) -> Result<(), NvStatus> {
        self.record(Event::Yield)
    }
    fn check_timeout(&mut self, line: u32) -> Result<NvStatus, NvStatus> {
        self.record(Event::Timeout(line))?;
        Ok(self.timeouts.pop_front().unwrap())
    }
    fn recover_engine_timeout(&mut self, descriptor: u32) -> Result<(), NvStatus> {
        self.record(Event::Recover(descriptor))
    }
    fn service_fault_buffer(&mut self) -> Result<(), NvStatus> {
        self.record(Event::ServiceFault)
    }
    fn finish_fault_buffer(&mut self) -> Result<(), NvStatus> {
        self.record(Event::FinishFault)
    }
    fn confirm_fault_completion(&mut self) -> Result<(), NvStatus> {
        self.record(Event::ConfirmFault)
    }
}

fn one_sample() -> NonZeroU32 {
    NonZeroU32::new(1).unwrap()
}

const BUSY: u32 = 0x3000 | 32;
const ENGINES: [u32; 2] = [0x1234, 0x5678];
const PBDMAS: [u32; 2] = [2, 5];

#[test]
fn group_wait_loop_bounded_resume_and_original_order() {
    let mut wait = GroupWait::new(32, 64, &PBDMAS, &ENGINES).unwrap();
    let mut f = WaitFixture::default();
    f.pbdma.extend([BUSY, 0, 0]);
    f.engine.extend([BUSY, 0, 0]);
    f.timeouts.extend([NvStatus(0x65), NvStatus(0x65), NvStatus::OK]);
    f.unstable_fault();
    f.stable_fault();
    use Event::*;
    let stages = [
        WaitPhase::Pbdma(0), WaitPhase::Pbdma(1), WaitPhase::Engine(0),
        WaitPhase::Engine(0), WaitPhase::Engine(1), WaitPhase::Fault,
        WaitPhase::Fault,
    ];
    for phase in stages {
        assert_eq!(wait.poll(&mut f, one_sample()), Ok(WaitProgress::Pending(phase)));
    }
    assert_eq!(wait.poll(&mut f, one_sample()), Ok(WaitProgress::Complete));
    assert_eq!(f.events.as_slice(), &[
        Pbdma(2), Interrupt, Yield, Timeout(0x4b6), Pbdma(2), Pbdma(5),
        Engine(0x1234), Interrupt, Yield, Timeout(0x4f7), Engine(0x1234), Engine(0x5678),
        Counter, Get, Put, Get, ServiceFault, Yield, Timeout(0x53d),
        Counter, Get, Put, Get, Counter, FinishFault, ConfirmFault,
    ]);
    let n = f.events.len();
    assert_eq!(wait.poll(&mut f, one_sample()), Ok(WaitProgress::Complete));
    assert_eq!(f.events.len(), n);
}

#[test]
fn group_wait_loop_timeout_is_terminal_and_engine_recovers_once() {
    for engine in [false, true] {
        let mut wait = GroupWait::new(32, 64, &[2], &[0x1234]).unwrap();
        let mut f = WaitFixture::default();
        if engine {
            f.pbdma.push_back(0);
            f.engine.extend([BUSY, BUSY]);
        } else {
            f.pbdma.extend([BUSY, BUSY]);
        }
        f.timeouts.push_back(NvStatus(0x65));
        let phase = if engine { WaitPhase::Engine(0) } else { WaitPhase::Pbdma(0) };
        let expected = Err(WaitError::TimedOut(phase));
        assert_eq!(wait.poll(&mut f, NonZeroU32::new(8).unwrap()), expected);
        use Event::*;
        if engine {
            assert_eq!(f.events.as_slice(), &[Pbdma(2), Engine(0x1234), Interrupt,
                Yield, Timeout(0x4f7), Engine(0x1234), Recover(0x1234)]);
        } else {
            assert_eq!(f.events.as_slice(), &[Pbdma(2), Interrupt, Yield, Timeout(0x4b6), Pbdma(2)]);
        }
        let n = f.events.len();
        assert_eq!(wait.poll(&mut f, one_sample()), expected);
        assert_eq!(f.events.len(), n);
    }
}

#[test]
fn group_wait_loop_fault_timeout_does_not_resample() {
    let mut wait = GroupWait::new(32, 64, &[2], &[0x1234]).unwrap();
    let mut f = WaitFixture::default();
    f.pbdma.push_back(0);
    f.engine.push_back(0);
    f.unstable_fault();
    f.timeouts.push_back(NvStatus(0x65));
    assert_eq!(wait.poll(&mut f, NonZeroU32::new(8).unwrap()),
        Err(WaitError::TimedOut(WaitPhase::Fault)));
    use Event::*;
    assert_eq!(f.events.as_slice(), &[Pbdma(2), Engine(0x1234),
        Counter, Get, Put, Get, ServiceFault, Yield, Timeout(0x53d)]);
}

#[test]
fn group_wait_loop_failure_and_invalid_sample_fail_closed() {
    for fail in [Event::Pbdma(2), Event::Engine(0x1234), Event::Interrupt,
        Event::Yield, Event::Timeout(0x4b6), Event::Recover(0x1234),
        Event::Counter, Event::Get, Event::Put, Event::ServiceFault, Event::FinishFault,
        Event::ConfirmFault] {
        let mut wait = GroupWait::new(32, 64, &[2], &[0x1234]).unwrap();
        let mut f = WaitFixture::default();
        f.pbdma.extend([BUSY, 0]);
        f.engine.extend(if fail == Event::Recover(0x1234) { [BUSY, BUSY] } else { [BUSY, 0] });
        f.timeouts.extend([NvStatus::OK,
            if fail == Event::Recover(0x1234) { NvStatus(0x65) } else { NvStatus::OK },
            NvStatus::OK]);
        f.unstable_fault();
        f.stable_fault();
        f.fail = Some(fail);
        let error = wait.poll(&mut f, NonZeroU32::new(16).unwrap()).unwrap_err();
        assert!(matches!(error, WaitError::Provider { status: NvStatus(0x40), .. }));
        assert_eq!(f.events.last(), Some(&fail));
        let n = f.events.len();
        assert_eq!(wait.poll(&mut f, one_sample()), Err(error));
        assert_eq!(f.events.len(), n);
    }

    let mut wait = GroupWait::new(32, 64, &[2], &[0x1234]).unwrap();
    let mut f = WaitFixture::default();
    f.pbdma.push_back(0x2000 | 32);
    assert!(matches!(wait.poll(&mut f, one_sample()),
        Err(WaitError::InvalidPbdma { id: 2, .. })));
    assert_eq!(f.events.as_slice(), &[Event::Pbdma(2)]);
}

#[test]
fn group_wait_loop_admission_and_idle_path() {
    for (p, e) in [(&[][..], &[1][..]), (&[1][..], &[][..]),
        (&[1, 1][..], &[2][..]), (&[1][..], &[2, 2][..])] {
        assert!(matches!(GroupWait::new(32, 64, p, e), Err(WaitError::UnsupportedTopology)));
    }
    assert!(matches!(GroupWait::new(4096, 64, &[1], &[2]), Err(WaitError::UnsupportedTopology)));
    let mut wait = GroupWait::new(32, 64, &[2], &[0x1234]).unwrap();
    let mut f = WaitFixture::default();
    f.pbdma.push_back(0);
    f.engine.push_back(0);
    f.stable_fault();
    assert_eq!(wait.poll(&mut f, NonZeroU32::new(3).unwrap()), Ok(WaitProgress::Complete));
    use Event::*;
    assert_eq!(f.events.as_slice(), &[Pbdma(2), Engine(0x1234), Counter, Get, Put, Get, Counter, ConfirmFault]);

    let mut wait = GroupWait::new(32, 64, &[2], &[0x1234]).unwrap();
    let mut f = WaitFixture::default();
    f.pbdma.push_back(BUSY);
    f.timeouts.push_back(NvStatus(0x40));
    assert_eq!(wait.poll(&mut f, one_sample()), Err(WaitError::Provider {
        phase: WaitPhase::Pbdma(0), status: NvStatus(0x40)
    }));
}

#[test]
fn group_wait_loop_idle_hardware_still_requires_deferred_completion() {
    let mut wait = GroupWait::new(32, 64, &[2], &[0x1234]).unwrap();
    let mut f = WaitFixture::default();
    f.pbdma.push_back(0);
    f.engine.push_back(0);
    f.stable_fault();
    f.fail = Some(Event::ConfirmFault);
    let error = Err(WaitError::Provider {
        phase: WaitPhase::Fault,
        status: NvStatus(0x40),
    });
    assert_eq!(wait.poll(&mut f, NonZeroU32::new(3).unwrap()), error);
    use Event::*;
    assert_eq!(f.events.as_slice(), &[Pbdma(2), Engine(0x1234),
        Counter, Get, Put, Get, Counter, ConfirmFault]);
    // No original post-drain callback was needed; the checked gate still ran.
    let n = f.events.len();
    assert_eq!(wait.poll(&mut f, one_sample()), error);
    assert_eq!(f.events.len(), n);
}
