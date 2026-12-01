use super::*;

extern crate std;
use std::vec::Vec;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Event {
    Print(u32, u32, Option<u32>), Assert(u32), Status(NvStatus, u32),
    Handler(u16), Admit(u16), Service(u16), Clock,
    Mode, Primary, Connected, Augment,
    Enter, Pending, Traverse(Engines), Expire, Restore(u64),
    Slow(u16, u32, u64, u64),
}
#[derive(Default)]
struct Fixture {
    events: Vec<Event>,
    present: bool,
    admission: u8,
    service_status: u32,
    start: u64,
    elapsed: u64,
    clocks: u32,
    mode: u32,
    primary_status: u32,
    attached: u8,
    reset: u32,
    augment_status: u32,
    entry_status: u32,
    restore_status: u32,
    again: u8,
    provider_fail: bool,
    report_fail: bool,
}
impl Diagnostics for Fixture {
    fn print(&mut self, module: u32, line: u32, value: Option<u32>) {
        self.events.push(Event::Print(module, line, value));
    }
    fn assert_failed(&mut self, line: u32) { self.events.push(Event::Assert(line)); }
    fn assert_status(&mut self, status: NvStatus, line: u32) {
        self.events.push(Event::Status(status, line));
    }
}
fn engine(index: u16) -> Engine { Engine::new(index).unwrap() }
fn mask(ids: &[u16]) -> Engines {
    let mut bits = Engines::default();
    for &id in ids { bits.insert(engine(id)); }
    bits
}
fn status(value: u32) -> ExecutedStatus { ExecutedStatus::completed(NvStatus(value)) }
impl SourceOwner for Fixture {
    type Handler = u16;
    fn handler(&mut self, id: Engine) -> Result<Option<u16>, NvStatus> {
        self.events.push(Event::Handler(id.index()));
        Ok(self.present.then_some(id.index()))
    }
    fn admit(&mut self, handler: u16, id: &mut u16) -> Result<u8, NvStatus> {
        assert_eq!(handler, *id);
        self.events.push(Event::Admit(*id));
        *id = u16::MAX;
        Ok(self.admission)
    }
    fn service(&mut self, handler: u16, id: &mut u16) -> Result<ExecutedStatus, NvStatus> {
        assert_eq!(handler, *id);
        self.events.push(Event::Service(*id));
        Ok(status(self.service_status))
    }
    fn clock(&mut self) -> Result<u64, NvStatus> {
        self.events.push(Event::Clock);
        self.clocks += 1;
        Ok(if self.clocks == 1 { self.start } else { self.start.wrapping_add(self.elapsed) })
    }
}

/// Same 384-case matrix and independent expected outcomes as the accepted
/// C056 original source oracle (Rust lookup event is additionally explicit).
#[test]
fn original_irq_dispatch_source_matrix() {
    let mut cases = 0;
    for id in [0, 4, 178] {
        for present in [false, true] {
            for admission in [0, 0x80] {
                for service_status in [0, 0x55] {
                    for output in [false, true] {
                        for elapsed in [0, 1_000_000, 1_000_001, 2_000_001] {
                            for seed in [0, 1] {
                                let start = if seed == 0 { 100 } else { u64::MAX - 500_000 };
                                let initial = SourceStats {
                                    count: if seed == 0 { 7 } else { u32::MAX },
                                    maximum: if seed == 0 { 0 } else { 1_500_000 },
                                    last_report: 0xabcdef,
                                };
                                let mut stats = initial;
                                let mut out = 0xa5;
                                let mut f = Fixture { present, admission, service_status,
                                    start, elapsed, ..Fixture::default() };
                                let result = dispatch_source(&mut f, engine(id), &mut stats,
                                    output.then_some(&mut out)).unwrap();
                                let executed = present && admission != 0;
                                let mut expected = std::vec![Event::Handler(id)];
                                if !present {
                                    expected.extend([Event::Print(MODULE, 0x48e, Some(u32::from(id))),
                                        Event::Print(MODULE, 0x48f, None), Event::Assert(0x48f)]);
                                } else {
                                    expected.push(Event::Admit(id));
                                    if executed { expected.extend([Event::Clock, Event::Service(id), Event::Clock]); }
                                }
                                assert_eq!(f.events, expected);
                                assert_eq!(result.status(), NvStatus(if executed { service_status } else { 0 }));
                                assert_eq!(out, if !output { 0xa5 } else if present { admission } else { 0 });
                                let expected_stats = if executed && elapsed > 1_000_000 {
                                    SourceStats { count: initial.count.wrapping_add(1),
                                        maximum: initial.maximum.max(elapsed), ..initial }
                                } else { initial };
                                assert_eq!(stats, expected_stats);
                                cases += 1;
                            }
                        }
                    }
                }
            }
        }
    }
    assert_eq!(cases, 384);
}

impl PassOwner for Fixture {
    type Context = u64;
    fn enter(&mut self) -> Result<Result<u64, NvStatus>, NvStatus> {
        self.events.push(Event::Enter);
        Ok(if self.entry_status == 0 { Ok(0x123456789abcdef0) } else { Err(NvStatus(self.entry_status)) })
    }
    fn pending(&mut self, out: &mut Engines) -> Result<ExecutedStatus, NvStatus> {
        self.events.push(Event::Pending);
        *out = mask(&[0, 4, 0x25, 64, 178]);
        if self.provider_fail { return Err(NvStatus(0x51)); }
        Ok(status(self.primary_status))
    }
    fn traverse(&mut self, selected: &Engines) -> Result<u8, NvStatus> {
        self.events.push(Event::Traverse(*selected));
        Ok(self.again)
    }
    fn expire(&mut self) -> Result<(), NvStatus> {
        self.events.push(Event::Expire);
        Ok(())
    }
    fn restore(&mut self, context: u64) -> Result<ExecutedStatus, NvStatus> {
        self.events.push(Event::Restore(context));
        Ok(status(self.restore_status))
    }
}

/// The distinct single-pass combinations from C056 (repeat low byte zero).
/// Mask selection is now real, not the oracle's marker-mask fixture.
#[test]
fn original_irq_dispatch_single_pass_matrix() {
    let mut cases = 0;
    let scope = mask(&[4, 0x25, 178, 177]);
    for entry in [0, 0xf] {
        for sample in [0, 0x55] {
            for restricted in [false, true] {
                for again in [0, 0x80] {
                    for restore in [0, 0x40] {
                        let mut f = Fixture { entry_status: entry, primary_status: sample,
                            again, restore_status: restore, ..Fixture::default() };
                        let actual = one_pass(&mut f, restricted.then_some(&scope)).unwrap();
                        let mut expected = std::vec![Event::Enter];
                        let mut report = PassReport { entry: NvStatus(entry), sample: None,
                            traversal: None, restore: None };
                        if entry != 0 {
                            expected.extend([Event::Print(MODULE, 0x6f0, Some(entry)), Event::Status(NvStatus(entry), 0x6f0)]);
                        } else {
                            expected.push(Event::Pending);
                            if sample != 0 {
                                expected.extend([Event::Print(MODULE, 0x6f4, Some(sample)), Event::Status(NvStatus(sample), 0x6f4)]);
                            }
                            let selected = if restricted { mask(&[4, 0x25, 178]) } else { mask(&[0, 4, 64, 178]) };
                            expected.extend([Event::Traverse(selected), Event::Expire, Event::Restore(0x123456789abcdef0)]);
                            if restore != 0 {
                                expected.extend([Event::Print(MODULE, 0x6cd, Some(restore)), Event::Status(NvStatus(restore), 0x6cd)]);
                            }
                            report.sample = Some(NvStatus(sample));
                            report.traversal = Some(again);
                            report.restore = Some(NvStatus(restore));
                        }
                        assert_eq!(f.events, expected);
                        assert_eq!(actual, report);
                        cases += 1;
                    }
                }
            }
        }
    }
    assert_eq!(cases, 32);
    let mut f = Fixture { provider_fail: true, restore_status: 0x40, ..Fixture::default() };
    assert_eq!(one_pass(&mut f, None), Err(NvStatus(0x51)));
    assert_eq!(f.events, [Event::Enter, Event::Pending, Event::Expire, Event::Restore(0x123456789abcdef0),
        Event::Print(MODULE, 0x6cd, Some(0x40)), Event::Status(NvStatus(0x40), 0x6cd)]);
}

impl PendingOwner for Fixture {
    fn mode(&mut self) -> Result<u32, NvStatus> {
        self.events.push(Event::Mode);
        Ok(self.mode)
    }
    fn sample_3b0(&mut self, bits: &mut Engines) -> Result<ExecutedStatus, NvStatus> {
        assert!(bits.is_empty());
        self.events.push(Event::Primary);
        *bits = mask(&[4, 178]);
        Ok(status(self.primary_status))
    }
    fn connection(&mut self) -> Result<(u8, u32), NvStatus> {
        self.events.push(Event::Connected);
        Ok((self.attached, self.reset))
    }
    fn augment_3a8(&mut self, bits: &mut Engines) -> Result<ExecutedStatus, NvStatus> {
        self.events.push(Event::Augment);
        bits.insert(engine(0x25));
        Ok(status(self.augment_status))
    }
}

#[test]
fn original_irq_dispatch_pending_order_and_partial_result() {
    let mut cases = 0;
    for mode in [0, 3] {
        for primary_status in [0, 0x55] {
            for attached in [0, 0x80] {
                for reset in [0, 0x100, 1] {
                    for augment_status in [0, 0x66] {
                        let mut f = Fixture { mode, primary_status, attached, reset,
                            augment_status, ..Fixture::default() };
                        let mut bits = mask(&[1, 2, 3]);
                        let actual = sample_pending(&mut f, &mut bits).unwrap().status();
                        let mut expected = std::vec![Event::Mode];
                        let (code, ids): (u32, &[u16]) = if mode == 3 {
                            (0x11, &[])
                        } else {
                            expected.push(Event::Primary);
                            if primary_status != 0 {
                                expected.extend([Event::Print(SAMPLE_MODULE, 0x44, Some(primary_status)),
                                    Event::Status(NvStatus(primary_status), 0x44)]);
                                (primary_status, &[4, 178])
                            } else {
                                expected.push(Event::Connected);
                                if attached != 0 && reset & 0xff == 0 {
                                    expected.push(Event::Augment);
                                    (0, &[4, 0x25, 178])
                                } else { (0xf, &[4, 178]) }
                            }
                        };
                        assert_eq!(f.events, expected);
                        assert_eq!(actual, NvStatus(code));
                        assert_eq!(bits, mask(ids));
                        cases += 1;
                    }
                }
            }
        }
    }
    assert_eq!(cases, 48);
}

impl TimingOwner for Fixture {
    fn clock(&mut self) -> Result<u64, NvStatus> {
        self.events.push(Event::Clock);
        Ok(self.start)
    }
    fn report_slow(&mut self, engine: Engine, count: u32, limit: u64, max: u64) -> Result<(), NvStatus> {
        self.events.push(Event::Slow(engine.index(), count, limit, max));
        if self.report_fail { Err(NvStatus(0x55)) } else { Ok(()) }
    }
}

#[test]
fn original_irq_dispatch_expiry_strict_order_and_retry() {
    // Same 12 expiry cases as the lower instruction oracle. ABI padding
    // remains outside the semantic Rust row; original checks it separately.
    for now in [REPORT_INTERVAL + 100, 50] {
        for age in [0, REPORT_INTERVAL, REPORT_INTERVAL + 1] {
            for n in [0, 3] {
                let mut rows = [SourceStats::default(); SOURCE_COUNT];
                let entries = [(0usize, n, 2_000_001, age),
                    (4, 3, 3_000_000, REPORT_INTERVAL + 1),
                    (5, 0, 99, REPORT_INTERVAL + 1),
                    (178, 5, 4_000_000, REPORT_INTERVAL + 5)];
                for (id, count, maximum, delta) in entries {
                    rows[id] = SourceStats { count, maximum, last_report: now.wrapping_sub(delta) };
                }
                let mut expected = rows;
                let mut events = std::vec![Event::Clock];
                for (id, count, maximum, delta) in entries {
                    if count != 0 && delta > REPORT_INTERVAL {
                        events.push(Event::Slow(id as u16, count, SLOW_LIMIT, maximum));
                        expected[id] = SourceStats { last_report: now, ..SourceStats::default() };
                    }
                }
                let mut f = Fixture { start: now, ..Fixture::default() };
                assert_eq!(expire_sources(&mut f, &mut rows), Ok(()));
                assert_eq!(f.events, events);
                assert_eq!(rows, expected);
            }
        }
    }
    for now in [REPORT_INTERVAL + 100, 50] {
        let mut rows = [SourceStats::default(); SOURCE_COUNT];
        rows[0] = SourceStats { count: 1, maximum: 999, last_report: now.wrapping_sub(REPORT_INTERVAL) };
        rows[4] = SourceStats { count: 3, maximum: 2_000_001, last_report: now.wrapping_sub(REPORT_INTERVAL + 1) };
        rows[5] = SourceStats { count: 0, maximum: 99, last_report: now.wrapping_sub(REPORT_INTERVAL + 1) };
        rows[178] = SourceStats { count: 5, maximum: 3_000_000, last_report: now.wrapping_sub(REPORT_INTERVAL + 5) };
        let initial = rows;
        let mut f = Fixture { start: now, report_fail: true, ..Fixture::default() };
        assert_eq!(expire_sources(&mut f, &mut rows), Err(NvStatus(0x55)));
        assert_eq!(rows, initial);
        assert_eq!(f.events, [Event::Clock, Event::Slow(4, 3, SLOW_LIMIT, 2_000_001)]);
        f.events.clear();
        f.report_fail = false;
        assert_eq!(expire_sources(&mut f, &mut rows), Ok(()));
        assert_eq!(f.events, [Event::Clock, Event::Slow(4, 3, SLOW_LIMIT, 2_000_001),
            Event::Slow(178, 5, SLOW_LIMIT, 3_000_000)]);
        let mut expected = initial;
        for id in [4, 178] { expected[id] = SourceStats { last_report: now, ..SourceStats::default() }; }
        assert_eq!(rows, expected);
    }
}

#[test]
fn original_irq_dispatch_selection_valid_engine_domain() {
    let mut all = Engines::default();
    for index in 0..SOURCE_COUNT as u16 { all.insert(engine(index)); }
    let default = select(all, None);
    for index in 0..SOURCE_COUNT as u16 {
        assert_eq!(default.contains(engine(index)), index != 0x25);
        let one = mask(&[index]);
        assert_eq!(select(all, Some(&one)), one);
        assert!(select(Engines::default(), Some(&one)).is_empty());
    }
}
