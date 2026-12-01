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
