use super::*;

extern crate std;
use std::vec::Vec;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
enum Event {
    Lock, Instance, Allowed(u32), Master, Connection, Enter,
    Print(u32, Option<u32>), Assert(u32), Status(u32, u32),
}
struct Fixture {
    events: Vec<Event>,
    locked: u8,
    allowed: u8,
    master: u32,
    flags: Connection,
    status: u32,
    transport_fail: bool,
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
    type Context = u64;
    fn lock_state(&mut self) -> Result<u8, NvStatus> {
        self.events.push(Event::Lock); Ok(self.locked)
    }
    fn instance(&mut self) -> Result<u32, NvStatus> {
        self.events.push(Event::Instance); Ok(0x1234)
    }
    fn context_allowed(&mut self, instance: u32) -> Result<u8, NvStatus> {
        self.events.push(Event::Allowed(instance)); Ok(self.allowed)
    }
    fn master_register(&mut self) -> Result<u32, NvStatus> {
        self.events.push(Event::Master);
        if self.transport_fail { Err(NvStatus(0x51)) } else { Ok(self.master) }
    }
    fn connection(&mut self) -> Result<Connection, NvStatus> {
        self.events.push(Event::Connection); Ok(self.flags)
    }
    fn enter_null_context(&mut self) -> Result<Result<u64, NvStatus>, NvStatus> {
        self.events.push(Event::Enter);
        Ok(if self.status == 0 { Ok(0x12345678) } else { Err(NvStatus(self.status)) })
    }
}
const CONNECTED: Connection = Connection { attached_915: 0x80, reset_917: 0, reset_918: 0, reset_926: 0 };
const SEED: ErrorRow = ErrorRow { count: 0xa5a5a5a5, status: 0xa5a5a5a5, generation: 0xa5a5a5a5 };

fn fixture() -> Fixture {
    Fixture { events: Vec::new(), locked: 0, allowed: 0, master: 0x140000a1,
        flags: CONNECTED, status: 0, transport_fail: false }
}
fn seeded(generation: u32) -> Ledger {
    let mut ledger = Ledger::new(generation);
    ledger.rows.fill(SEED);
    ledger
}
#[test]
fn original_irq_entry_admission_matrix() {
    // Corresponds to 112 original cases, including ignored upper 16 bits
    // of the reset dword; the typed core stores only the consumed word.
    let flags = [CONNECTED, Connection { attached_915: 0, ..CONNECTED },
        Connection { reset_917: 0x80, ..CONNECTED },
        Connection { reset_918: 1, ..CONNECTED },
        Connection { reset_918: 0x100, ..CONNECTED },
        Connection { reset_926: 0x80, ..CONNECTED },
        CONNECTED];
    let mut count = 0;
    for locked in [0, 0x80] {
        for allowed in [0, 0x80] {
            for master in [0x140000a1, u32::MAX] {
                for (index, &flags) in flags.iter().enumerate() {
                    for status in [0, 0x55] {
                        let mut f = Fixture { locked, allowed, master, flags, status, ..fixture() };
                        let mut ledger = seeded(7);
                        let mut expected = std::vec![Event::Lock];
                        if locked != 0 {
                            expected.extend([Event::Instance, Event::Allowed(0x1234)]);
                            if allowed == 0 { expected.extend([Event::Print(0x69b, None), Event::Assert(0x69b)]); }
                        }
                        expected.push(Event::Master);
                        if master == u32::MAX { expected.push(Event::Print(0x6af, Some(master))); }
                        expected.push(Event::Connection);
                        let result = if index != 0 && index != 6 {
                            Err(NvStatus(0xf))
                        } else {
                            expected.push(Event::Enter);
                            if status != 0 {
                                expected.extend([Event::Print(0x6bb, Some(status)), Event::Status(status, 0x6bb)]);
                                Err(NvStatus(status))
                            } else { Ok(0x12345678) }
                        };
                        assert_eq!(enter(&mut f, &mut ledger), Ok(result));
                        assert_eq!(f.events, expected);
                        assert_eq!(ledger.generation, if result.is_ok() { 8 } else { 7 });
                        assert!(ledger.rows.iter().all(|row| *row == SEED));
                        count += 1;
                    }
                }
            }
        }
    }
    assert_eq!(count, 112);
}
#[test]
fn original_irq_entry_generation_and_transport() {
    for generation in [0, u32::MAX - 1, u32::MAX] {
        for status in [0, 0x55] {
            let mut f = Fixture { status, ..fixture() };
            let mut ledger = seeded(generation);
            let result = enter(&mut f, &mut ledger).unwrap();
            assert_eq!(result, if status == 0 { Ok(0x12345678) } else { Err(NvStatus(status)) });
            assert_eq!(ledger.generation, if status == 0 { generation.wrapping_add(1) } else { generation });
            let expected = if status == 0 && generation == u32::MAX { ErrorRow::default() } else { SEED };
            assert!(ledger.rows.iter().all(|row| *row == expected));
        }
    }
    let mut f = Fixture { transport_fail: true, ..fixture() };
    let mut ledger = seeded(u32::MAX);
    assert_eq!(enter(&mut f, &mut ledger), Err(NvStatus(0x51)));
    assert_eq!(f.events, [Event::Lock, Event::Master]);
    assert_eq!(ledger.generation, u32::MAX);
    assert!(ledger.rows.iter().all(|row| *row == SEED));
}
