use super::*;
extern crate std;
use std::vec::Vec;
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
enum E { Display, Manager, E00, AlternatePending, D304, D21b, Count, Graphics(u8),
    GFlag(u8), GPending(u8), Flag967, Gmmu, Hub, Counter, Mode, Fields, Adjust(u32,u32,u32),
    Owned, Flag4de7, Alternate(u32), Write(u32,u32) }
#[derive(Default)]
struct Fixture {
    events: Vec<E>, display: bool, manager: bool, e00: u8, alternate: u8,
    display_pending: u32, display_flag: u8, count: u16, graphics: u8,
    flag967: u8, gmmu: bool, hub_sets: bool, counter: AtomicU32,
    mode: u32, mask: u32, owned: u32, flag4de7: u8, fail_write: bool,
}
impl CommonOwner for Fixture {
    type Display=u8; type Manager=u8; type Graphics=u8; type Context=u8;
    fn display_1f58(&mut self)->Result<Option<u8>,NvStatus>{self.events.push(E::Display);Ok(self.display.then_some(1))}
    fn manager_1fd0(&mut self)->Result<Option<u8>,NvStatus>{self.events.push(E::Manager);Ok(self.manager.then_some(2))}
    fn flag_e00(&mut self)->Result<u8,NvStatus>{self.events.push(E::E00);Ok(self.e00)}
    fn pending_060463(&mut self,_:Option<u8>)->Result<u8,NvStatus>{
        self.events.push(E::AlternatePending);self.display=false;self.manager=false;Ok(self.alternate)
    }
    fn display_304(&mut self,d:u8)->Result<u32,NvStatus>{assert_eq!(d,1);self.events.push(E::D304);Ok(self.display_pending)}
    fn display_21b(&mut self,d:u8)->Result<u8,NvStatus>{assert_eq!(d,1);self.events.push(E::D21b);Ok(self.display_flag)}
    fn graphics_count_027520(&mut self,m:u8)->Result<u16,NvStatus>{assert_eq!(m,2);self.events.push(E::Count);Ok(self.count)}
    fn graphics_2018(&mut self,i:u8)->Result<Option<u8>,NvStatus>{self.events.push(E::Graphics(i));Ok((self.graphics&(1<<i)!=0).then_some(i))}
    fn graphics_1aa(&mut self,i:u8)->Result<u8,NvStatus>{self.events.push(E::GFlag(i));Ok(i%2)}
    fn pending_027613(&mut self,i:u8)->Result<u8,NvStatus>{self.events.push(E::GPending(i));Ok(u8::from(i!=3))}
}
#[test]
fn original_irq_intr_pending_common() {
    for flag in [0,0x80] {for key in [0,0x25] {for e00 in [0,1] {for alternate in [0,0x80] {
        for display in [false,true] {for display_pending in [0,1] {for display_flag in [0,0x80] {
            for manager in [false,true] {for count in [0,1,0x7fff,0x8000,0xffff] {
                let mut f=Fixture{display,manager,e00,alternate,display_pending,display_flag,count,graphics:0xab,..Fixture::default()};
                let mut p=Engines::default();p.insert(Engine::new(178).unwrap());let mut expected=p;
                let mut events=std::vec![E::Display,E::Manager];
                if flag!=0||key==0x25 {events.push(E::E00);if e00!=0 {
                    events.push(E::AlternatePending);if alternate!=0 {expected.insert(Engine::new(0x25).unwrap());}
                }}
                if display {events.push(E::D304);if display_pending!=0 {
                    events.push(E::D21b);expected.insert(Engine::new(if display_flag!=0 {0xb1}else{2}).unwrap());
                }}
                if manager {events.push(E::Count);if (count as i16)>0 {for i in 0..8 {
                    events.push(E::Graphics(i));if 0xab&(1<<i)!=0 {events.push(E::GFlag(i));if i%2!=0 {
                        events.push(E::GPending(i));if i!=3 {expected.insert(Engine::new(0x9c+u16::from(i)).unwrap());}
                    }}
                }}}
                assert_eq!(common(&mut f,&mut p,flag,key,Some(7)),Ok(()));assert_eq!(p,expected);assert_eq!(f.events,events);
            }}
        }}}
    }}}}
}
impl HubOwner for Fixture {
    type Gmmu=u8;type Context=u8;
    fn flag_967(&mut self)->Result<u8,NvStatus>{self.events.push(E::Flag967);Ok(self.flag967)}
    fn gmmu_1f90(&mut self)->Result<Option<u8>,NvStatus>{self.events.push(E::Gmmu);Ok(self.gmmu.then_some(3))}
    fn augment_3c0(&mut self,p:&mut Engines,_:Option<u8>)->Result<ExecutedStatus,NvStatus>{
        self.events.push(E::Hub);self.gmmu=false;
        if self.hub_sets {p.insert(Engine::new(0x2e)?);}
        Ok(ExecutedStatus::completed(NvStatus(0x55)))
    }
    fn counter_040792(&mut self,g:u8)->Result<&AtomicU32,NvStatus>{
        assert_eq!(g,3);self.events.push(E::Counter);Ok(&self.counter)
    }
}
#[test]
fn original_irq_intr_pending_hub() {
    for flag967 in [0,0x80] {for gmmu in [false,true] {for initial in [false,true] {for hub_sets in [false,true] {
        for value in [0,1,u32::MAX] {
            let mut f=Fixture{flag967,gmmu,hub_sets,counter:AtomicU32::new(value),..Fixture::default()};
            let mut p=Engines::default();let engine=Engine::new(0x2e).unwrap();if initial {p.insert(engine);}
            let mut expected=std::vec![E::Flag967,E::Gmmu];let enabled=flag967==0&&gmmu;
            if enabled {expected.push(E::Hub);if !initial&&!hub_sets {expected.push(E::Counter);}}
            assert_eq!(hub(&mut f,&mut p,None),Ok(()));assert_eq!(f.events,expected);
            assert_eq!(p.contains(engine),initial||(enabled&&(hub_sets||value!=0)));
            assert_eq!(f.counter.load(Ordering::SeqCst),value);
        }
    }}}}
}
impl EnableOwner for Fixture {
    type Context=u8;
    fn mode_69e4(&mut self)->Result<u32,NvStatus>{self.events.push(E::Mode);Ok(self.mode)}
    fn enable_fields(&mut self)->Result<(u32,u32,u32,u32),NvStatus>{self.events.push(E::Fields);Ok((self.mask,0xaaaa,0x5555,2))}
    fn adjust_3b8(&mut self,m:u32,c:&mut u32,s:&mut u32,_:Option<u8>)->Result<ExecutedStatus,NvStatus>{
        self.events.push(E::Adjust(m,*c,*s));*c^=0x100;*s|=0x200;Ok(ExecutedStatus::completed(NvStatus(0x55)))
    }
    fn owned_dec(&mut self)->Result<u32,NvStatus>{self.events.push(E::Owned);Ok(self.owned)}
    fn flag_e00(&mut self)->Result<u8,NvStatus>{self.events.push(E::E00);Ok(self.e00)}
    fn flag_4de7(&mut self)->Result<u8,NvStatus>{self.events.push(E::Flag4de7);Ok(self.flag4de7)}
    fn alternate_060515(&mut self,s:u32,_:Option<u8>)->Result<ExecutedStatus,NvStatus>{self.events.push(E::Alternate(s));Ok(ExecutedStatus::completed(NvStatus(0x55)))}
    fn write_enable(&mut self,o:u32,v:u32,_:Option<u8>)->Result<(),NvStatus>{
        self.events.push(E::Write(o,v));if self.fail_write {Err(NvStatus(0x51))}else{Ok(())}
    }
}
#[test]
fn original_irq_intr_pending_enable() {
    for mode in [0,3] {for owned in [0,0x100,u32::MAX] {for e00 in [0,0x80] {for flag4de7 in [0,1] {for mask in [0,0x1234,u32::MAX] {
        let mut f=Fixture{mode,owned,e00,flag4de7,mask,..Fixture::default()};
        let set=0xaaaa&mask;let clear=0x5555|!mask;
        let mut expected=std::vec![E::Mode];
        if mode!=3 {
            expected.extend([E::Fields,E::Adjust(2,clear,set),E::Owned,E::E00]);
            if e00!=0 {expected.push(E::Flag4de7);}
            let c=(clear^0x100)&owned;let s=(set|0x200)&owned;
            if e00!=0&&flag4de7==0 {expected.push(E::Alternate(s));}
            else {expected.extend([E::Write(0x180,c),E::Write(0x160,s)]);}
        }
        assert_eq!(update_enables(&mut f,Some(7)),Ok(()));assert_eq!(f.events,expected);
    }}}}}
    let mut f=Fixture{fail_write:true,..Fixture::default()};
    assert_eq!(update_enables(&mut f,None),Err(NvStatus(0x51)));
    assert_eq!(f.events.last(),Some(&E::Write(0x180,0)));
}
