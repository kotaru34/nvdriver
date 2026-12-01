use super::*;

extern crate std;
use std::vec::Vec;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Event {
    Empty, Before, Pre, Query, Publish(u32), Len, Dispatch(u16),
    Finish25, After, Thermal, Print(u32, Option<u32>), Assert(u32),
    Status(u32, u32),
}
const ROWS: [u16; 6] = [4, 3, 4, 0x25, 2, 0xb1];

fn mask(kind: u8) -> Engines {
    let mut result = Engines::default();
    let ids: &[u16] = match kind {
        0 => &[],
        1 => &[4],
        _ => &[4, 0x25, 2, 0xb1],
    };
    for &id in ids { result.insert(Engine::new(id).unwrap()); }
    result
}
struct Fixture {
    events: Vec<Event>,
    empty: bool,
    before: bool,
    flag: bool,
    node: bool,
    extra: bool,
    thermal: bool,
    limit: u32,
    after_status: u32,
    first: (u8, u32),
    second: (u8, u32),
    first_calls: usize,
    connections: usize,
    disconnect_at: Option<usize>,
    reset: u16,
    change_post: bool,
}
impl Default for Fixture {
    fn default() -> Self {
        Self {
            events: Vec::new(), empty: false, before: false, flag: false,
            node: false, extra: false, thermal: false, limit: 1,
            after_status: 0x66, first: (0x80, 0x55), second: (0x80, 0x55),
            first_calls: 0, connections: 0, disconnect_at: None, reset: 0,
            change_post: false,
        }
    }
}
impl Diagnostics for Fixture {
    fn print(&mut self, module: u32, line: u32, value: Option<u32>) {
        assert_eq!(module, MODULE);
        self.events.push(Event::Print(line, value));
    }
    fn assert_failed(&mut self, line: u32) { self.events.push(Event::Assert(line)); }
    fn assert_status(&mut self, status: NvStatus, line: u32) {
        self.events.push(Event::Status(status.0, line));
    }
}
impl Owner for Fixture {
    fn table_empty(&mut self) -> Result<bool, NvStatus> {
        self.events.push(Event::Empty); Ok(self.empty)
    }
    fn before_388(&mut self, _: &Engines) -> Result<u8, NvStatus> {
        self.events.push(Event::Before); Ok(if self.before { 0x80 } else { 0 })
    }
    fn flag_97b(&mut self) -> Result<bool, NvStatus> { Ok(self.flag) }
    fn has_4370(&mut self) -> Result<bool, NvStatus> { Ok(self.node) }
    fn before_3d0(&mut self) -> Result<(), NvStatus> {
        self.events.push(Event::Pre); Ok(())
    }
    fn query_390(&mut self) -> Result<u32, NvStatus> {
        self.events.push(Event::Query); Ok(0x12345678)
    }
    fn publish_node_28(&mut self, value: u32) -> Result<(), NvStatus> {
        self.events.push(Event::Publish(value)); Ok(())
    }
    fn table_len(&mut self) -> Result<usize, NvStatus> {
        self.events.push(Event::Len); Ok(ROWS.len())
    }
    fn connection(&mut self) -> Result<Connection, NvStatus> {
        self.connections += 1;
        Ok(Connection {
            attached_915: if self.disconnect_at == Some(self.connections) { 0 } else { 0x80 },
            reset_917: 0, reset_918: self.reset, reset_926: 0,
        })
    }
    fn table_engine(&mut self, index: usize) -> Result<Engine, NvStatus> {
        Engine::new(ROWS[index])
    }
    fn dispatch(&mut self, engine: Engine, admitted: &mut u8) -> Result<ExecutedStatus, NvStatus> {
        let id = engine.index();
        self.events.push(Event::Dispatch(id));
        let (byte, code) = if id == 4 {
            self.first_calls += 1;
            if self.first_calls == 1 { self.first } else { self.second }
        } else if id == 0x25 {
            (0, 0x77)
        } else {
            (0x80, 0)
        };
        if self.change_post { self.flag = false; self.node = true; }
        *admitted = byte;
        Ok(ExecutedStatus::completed(NvStatus(code)))
    }
    fn error_limit(&mut self) -> Result<u32, NvStatus> { Ok(self.limit) }
    fn flag_e00(&mut self) -> Result<bool, NvStatus> { Ok(self.extra) }
    fn finish_25(&mut self) -> Result<(), NvStatus> { self.events.push(Event::Finish25); Ok(()) }
    fn after_1c8(&mut self) -> Result<ExecutedStatus, NvStatus> {
        self.events.push(Event::After);
        Ok(ExecutedStatus::completed(NvStatus(self.after_status)))
    }
    fn flag_3f6(&mut self) -> Result<bool, NvStatus> { Ok(self.thermal) }
    fn finish_thermal(&mut self) -> Result<(), NvStatus> { self.events.push(Event::Thermal); Ok(()) }
}

fn seed() -> Ledger {
    let mut ledger = Ledger::new(7);
    ledger.rows[4] = ErrorRow { count: 9, status: 0x55, generation: 6 };
    ledger.rows[2] = ErrorRow { count: 12, status: 0x55, generation: 7 };
    ledger.rows[0x25] = ErrorRow { count: 8, status: 0x55, generation: 7 };
    ledger
}
fn add_pre(events: &mut Vec<Event>, flag: bool, node: bool) {
    if flag { events.push(Event::Pre); }
    else if node { events.extend([Event::Query, Event::Publish(0x12345678)]); }
}
fn add_post(events: &mut Vec<Event>, flag: bool, node: bool) {
    if flag {
        events.extend([Event::After, Event::Print(0x671, Some(0x66)), Event::Status(0x66, 0x671)]);
    } else if node { events.extend([Event::Query, Event::Publish(0x12345678)]); }
}
#[test]
fn original_irq_traversal_lifecycle_matrix() {
    let mut cases = 0;
    for kind in 0..3 {
        for empty in [false, true] {
            for before in [false, true] {
                for flag in [false, true] {
                    for node in [false, true] {
                        for extra in [false, true] {
                            for thermal in [false, true] {
                                let mut f = Fixture { empty, before, flag, node, extra, thermal, ..Fixture::default() };
                                let mut ledger = seed();
                                let mut expected = seed();
                                let mut events = Vec::new();
                                let result = if kind == 0 { 0 } else {
                                    events.push(Event::Empty);
                                    if empty {
                                        events.extend([Event::Print(0x539, None), Event::Assert(0x539),
                                            Event::Print(0x600, Some(0x40)), Event::Status(0x40, 0x600)]);
                                        0
                                    } else {
                                        events.push(Event::Before);
                                        if before { add_pre(&mut events, flag, node); }
                                        events.extend([Event::Len, Event::Dispatch(4), Event::Dispatch(4)]);
                                        expected.rows[4] = ErrorRow { count: 1, status: 0x55, generation: 7 };
                                        if kind == 2 {
                                            events.extend([Event::Dispatch(0x25), Event::Dispatch(2), Event::Dispatch(0xb1)]);
                                            expected.rows[2].status = 0;
                                            if extra { events.push(Event::Finish25); }
                                        }
                                        if before { add_post(&mut events, flag, node); }
                                        if kind == 2 && thermal { events.push(Event::Thermal); }
                                        1
                                    }
                                };
                                assert_eq!(traverse(&mut f, &mask(kind), &mut ledger), Ok(result));
                                assert_eq!(f.events, events);
                                assert_eq!(ledger.rows, expected.rows);
                                assert_eq!(f.connections, if kind != 0 && !empty { ROWS.len() } else { 0 });
                                cases += 1;
                            }
                        }
                    }
                }
            }
        }
    }
    assert_eq!(cases, 192);
}

// Focus on exact shared diagnostic fields, repeated keys, raw admission,
// strict threshold and wrap. All six registered rows are still visited.
#[test]
fn original_irq_traversal_error_ledger_matrix() {
    let mut cases = 0;
    for generation in [6, 7] {
        for count in [0, 1, u32::MAX] {
            for first in [(0, 0x55), (0x80, 0), (0x80, 0x55), (0x80, 0x66)] {
                for second in [(0, 0x55), (0x80, 0), (0x80, 0x55), (0x80, 0x66)] {
                    let mut f = Fixture { first, second, before: true, flag: true, ..Fixture::default() };
                    let mut ledger = seed();
                    let mut row = ErrorRow { count, status: 0x55, generation };
                    ledger.rows[4] = row;
                    let mut expected = std::vec![Event::Empty, Event::Before, Event::Pre, Event::Len];
                    let mut error = false;
                    let mut limit = false;
                    for (admission, status) in [first, second] {
                        expected.push(Event::Dispatch(4));
                        if admission == 0 { continue; }
                        if status != 0 {
                            error = true;
                            if row.generation != 7 {
                                row.generation = 7; row.count = 0;
                            } else if row.status == status {
                                row.count = row.count.wrapping_add(1);
                                if row.count > 1 {
                                    expected.extend([Event::Print(0x650, Some(4)), Event::Print(0x654, None), Event::Assert(0x654)]);
                                    limit = true;
                                }
                            }
                        }
                        row.status = status;
                    }
                    add_post(&mut expected, true, false);
                    if limit { expected.push(Event::Print(0x687, Some(1))); }
                    let mut all = seed();
                    all.rows[4] = row;
                    assert_eq!(traverse(&mut f, &mask(1), &mut ledger), Ok(u8::from(error && !limit)));
                    assert_eq!(f.events, expected);
                    assert_eq!(ledger.rows, all.rows);
                    assert_eq!(f.connections, ROWS.len());
                    cases += 1;
                }
            }
        }
    }
    assert_eq!(cases, 96);
}

#[test]
fn original_irq_traversal_disconnect_and_post_resample() {
    // First selected source executes, then the next unselected row still
    // rechecks connectivity. Original skips ALL post callbacks on this exit.
    let mut f = Fixture { before: true, flag: true, disconnect_at: Some(2), ..Fixture::default() };
    let mut ledger = seed();
    assert_eq!(traverse(&mut f, &mask(2), &mut ledger), Ok(0));
    assert_eq!(f.events, [Event::Empty, Event::Before, Event::Pre, Event::Len, Event::Dispatch(4)]);
    assert_eq!(ledger.rows[4], ErrorRow { count: 0, status: 0x55, generation: 7 });
    assert_eq!(f.connections, 2);

    // High byte alone blocks the traversal (unlike the pending leaf).
    let mut f = Fixture { reset: 0x100, ..Fixture::default() };
    let mut ledger = seed();
    assert_eq!(traverse(&mut f, &mask(2), &mut ledger), Ok(0));
    assert_eq!(f.events, [Event::Empty, Event::Before, Event::Len]);
    assert_eq!(ledger.rows, seed().rows);
    assert_eq!(f.connections, 1);

    // Post flags are read again, rather than replaying the pre callback.
    let mut f = Fixture { before: true, flag: true, change_post: true, ..Fixture::default() };
    let mut ledger = seed();
    assert_eq!(traverse(&mut f, &mask(1), &mut ledger), Ok(1));
    assert_eq!(f.events, [Event::Empty, Event::Before, Event::Pre, Event::Len,
        Event::Dispatch(4), Event::Dispatch(4), Event::Query, Event::Publish(0x12345678)]);
}
