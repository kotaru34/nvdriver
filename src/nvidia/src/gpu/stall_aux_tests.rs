use super::*;

extern crate std;
use std::vec::Vec;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
enum Event {
    Flags, Group, Mask(u32), State(u32), Thread,
    Print(u32, u32), Assert(u32),
    Instance(u32), Identity, Owner(u8),
    Enter, Clear, Flag, Call250, Call348, Repeat, Value, Call398(u32), Restore(u64),
}
#[derive(Default)]
struct Fixture {
    events: Vec<Event>,
    flags: u32,
    group: u32,
    mask: u32,
    state: Option<u8>,
    context: u32,
    context_status: u32,
    identity: u64,
    owners: [u64; 32],
    state_1680: u32,
    flag: u8,
    repeat: u8,
    value: u32,
    fail: bool,
    mutate: bool,
    aux_word_1688: u32,
}
impl Diagnostics for Fixture {
    fn print(&mut self, module: u32, line: u32, value: Option<u32>) {
        assert_eq!(value, None);
        self.events.push(Event::Print(module, line));
    }
    fn assert_failed(&mut self, line: u32) { self.events.push(Event::Assert(line)); }
    fn assert_status(&mut self, _: NvStatus, _: u32) { panic!("unexpected status diagnostic"); }
}
impl GroupOwner for Fixture {
    fn setup_flags(&mut self) -> Result<u32, NvStatus> { self.events.push(Event::Flags); Ok(self.flags) }
    fn group_id(&mut self) -> Result<u32, NvStatus> { self.events.push(Event::Group); Ok(self.group) }
    fn member_mask(&mut self, group: u32) -> Result<u32, NvStatus> { self.events.push(Event::Mask(group)); Ok(self.mask) }
    fn group_state(&mut self, group: u32) -> Result<Option<u8>, NvStatus> { self.events.push(Event::State(group)); Ok(self.state) }
    fn thread_mask(&mut self) -> Result<Result<u32, NvStatus>, NvStatus> {
        self.events.push(Event::Thread);
        Ok(if self.context_status == 0 { Ok(self.context) } else { Err(NvStatus(self.context_status)) })
    }
}
#[test]
fn original_irq_aux_group_lock_matrix() {
    let mut cases = 0;
    for group in [0, 31, 32] {
        for mask in [0, 1, 0x80000001, u32::MAX] {
            for state in [None, Some(0), Some(0x80)] {
                for flags in [0, 4] {
                    for supplied in [None, Some(0), Some(u32::MAX)] {
                        for context_status in [0, 0x55] {
                            let mut f = Fixture { group, mask, state, flags, context_status,
                                context: 0x80000000, ..Fixture::default() };
                            let mut expected = std::vec![Event::Flags, Event::Group, Event::Group];
                            if group > 31 { expected.extend([Event::Print(GROUP_MODULE, 0x87c), Event::Assert(0x87c)]); }
                            expected.push(Event::Mask(group));
                            if mask == 0 { expected.extend([Event::Print(GROUP_MODULE, 0x8a3), Event::Assert(0x8a3)]); }
                            let mut result = 0;
                            if mask.count_ones() > 1 {
                                if group > 31 { expected.extend([Event::Print(GROUP_MODULE, 0xe5e), Event::Assert(0xe5e)]); }
                                else { expected.push(Event::State(group)); }
                                match state.filter(|_| group <= 31) {
                                    None => expected.extend([Event::Print(LOCK_MODULE, 0xc92), Event::Assert(0xc92)]),
                                    Some(byte) => {
                                        result = byte;
                                        if flags & 4 != 0 {
                                            let bits = if let Some(bits) = supplied { Some(bits) }
                                            else { expected.push(Event::Thread); (context_status == 0).then_some(0x80000000) };
                                            if let Some(bits) = bits { result = u8::from(bits & (1 << (group & 31)) != 0); }
                                        }
                                    }
                                }
                            }
                            assert_eq!(lock_state(&mut f, supplied), Ok(result));
                            assert_eq!(f.events, expected);
                            cases += 1;
                        }
                    }
                }
            }
        }
    }
    assert_eq!(cases, 432);
}

impl LockMaskOwner for Fixture {
    fn instance_mask(&mut self, instance: u32) -> Result<u32, NvStatus> { self.events.push(Event::Instance(instance)); Ok(self.mask) }
    fn identity(&mut self) -> Result<(ExecutedStatus, u64), NvStatus> {
        self.events.push(Event::Identity);
        Ok((ExecutedStatus::completed(NvStatus(self.context_status)), self.identity))
    }
    fn owner_id(&mut self, index: u8) -> Result<u64, NvStatus> {
        self.events.push(Event::Owner(index)); Ok(self.owners[index as usize])
    }
}
#[test]
fn original_irq_aux_lock_mask_order() {
    for bits in [0, 1, 0x80000000, 0x80000001, 0x55555555, u32::MAX] {
        for wrong in [None, Some(0), Some(31)] {
            for status in [0, 0x55] {
                let identity = 0x123456789abcdef0;
                let actual = if status == 0 { identity } else { 0 };
                let mut f = Fixture { mask: bits, identity, context_status: status, owners: [actual; 32], ..Fixture::default() };
                if let Some(index) = wrong { f.owners[index] ^= 1; }
                let instance = if status == 0 { 0 } else { 31 };
                let mut expected = std::vec![Event::Instance(instance)];
                let mut result = u8::from(bits != 0);
                if bits != 0 {
                    expected.push(Event::Identity);
                    for i in 0..32 {
                        if bits & (1 << i) == 0 { continue; }
                        expected.push(Event::Owner(i as u8));
                        if wrong == Some(i) { result = 0; break; }
                    }
                }
                assert_eq!(context_allowed(&mut f, instance), Ok(result));
                assert_eq!(f.events, expected);
            }
        }
    }
    for instance in [32, u32::MAX] {
        let mut f = Fixture { mask: u32::MAX, ..Fixture::default() };
        assert_eq!(context_allowed(&mut f, instance), Ok(0));
        assert_eq!(f.events, [Event::Print(GROUP_MODULE, 0xf41), Event::Assert(0xf41)]);
    }
}

impl ThermalOwner for Fixture {
    type Context = u64;
    fn enter_054118(&mut self) -> Result<u64, NvStatus> { self.events.push(Event::Enter); Ok(0x123456789abcdef0) }
    fn clear_1680_bit0(&mut self) -> Result<(), NvStatus> { self.events.push(Event::Clear); self.state_1680 &= !1; Ok(()) }
    fn flag_3f4(&mut self) -> Result<u8, NvStatus> { self.events.push(Event::Flag); Ok(self.flag) }
    fn call_250(&mut self) -> Result<ExecutedStatus, NvStatus> { self.events.push(Event::Call250); Ok(ExecutedStatus::completed(NvStatus(0x55))) }
    fn call_348(&mut self) -> Result<ExecutedStatus, NvStatus> {
        self.events.push(Event::Call348);
        if self.fail { return Err(NvStatus(0x51)); }
        self.aux_word_1688 = 0xabcdef01;
        if self.mutate {
            self.repeat = if self.repeat != 0 { 0 } else { 0x80 };
            self.value ^= u32::MAX;
        }
        Ok(ExecutedStatus::completed(NvStatus(0x66)))
    }
    fn flag_16cc(&mut self) -> Result<u8, NvStatus> { self.events.push(Event::Repeat); Ok(self.repeat) }
    fn value_16b8(&mut self) -> Result<u32, NvStatus> { self.events.push(Event::Value); Ok(self.value) }
    fn call_398(&mut self, value: u32) -> Result<ExecutedStatus, NvStatus> { self.events.push(Event::Call398(value)); Ok(ExecutedStatus::completed(NvStatus(0x77))) }
    fn restore_054119(&mut self, token: u64) -> Result<(), NvStatus> { self.events.push(Event::Restore(token)); Ok(()) }
}
#[test]
fn original_irq_aux_thermal_finish_matrix() {
    for initial in [0, 1, u32::MAX] {
        for flag in [0, 0x80] {
            for repeat in [0, 0x80] {
                for value in [0, 0x12345678] {
                    for mutate in [false, true] {
                        let mut f = Fixture { state_1680: initial, flag, repeat, value, mutate, ..Fixture::default() };
                        let mut expected = std::vec![Event::Enter, Event::Clear, Event::Flag];
                        if flag != 0 { expected.push(Event::Call250); }
                        expected.extend([Event::Call348, Event::Repeat]);
                        let post_repeat = if mutate { if repeat != 0 { 0 } else { 0x80 } } else { repeat };
                        let post_value = if mutate { value ^ u32::MAX } else { value };
                        if post_repeat != 0 { expected.push(Event::Value); }
                        expected.extend([Event::Call398(if post_repeat != 0 { post_value } else { 0 }), Event::Restore(0x123456789abcdef0)]);
                        assert_eq!(finish_thermal(&mut f), Ok(()));
                        assert_eq!(f.state_1680, initial & !1);
                        assert_eq!(f.aux_word_1688, 0xabcdef01);
                        assert_eq!((f.repeat, f.value), (post_repeat, post_value));
                        assert_eq!(f.events, expected);
                    }
                }
            }
        }
    }
    let mut f = Fixture { state_1680: 0x55, fail: true, ..Fixture::default() };
    assert_eq!(finish_thermal(&mut f), Err(NvStatus(0x51)));
    assert_eq!(f.state_1680, 0x54);
    assert_eq!(f.events, [Event::Enter, Event::Clear, Event::Flag, Event::Call348, Event::Restore(0x123456789abcdef0)]);
}
