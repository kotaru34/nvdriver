use super::*;
extern crate std;
use std::vec::Vec;
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
enum Event { Child(u32), Cast(u32,u32), Timer, Common(u8,u16,Option<u32>), Tick(u32,Option<u32>),
    Thermal(Option<u32>), Encode, Mask(u32), Mode(u32), Slot(u32), Update(Option<u32>),
    Value, Clear, Print(u32,u32), Assert(u32) }
#[derive(Default)]
struct Fixture {
    events: Vec<Event>, children: u32, cast: u32, timer: Option<u32>,
    tick: u32, fail: bool, value: u32,
}
impl ChildOwner for Fixture {
    type Child=u32; type Interface=u32;
    fn child_at(&mut self,index:u32)->Result<Option<u32>,NvStatus>{
        self.events.push(Event::Child(index));
        if self.fail {return Err(NvStatus(0x51));}
        Ok((index==self.children || index==0xbb).then_some(index+1000))
    }
    fn cast(&mut self,child:u32,class:u32)->Result<Option<u32>,NvStatus>{
        self.events.push(Event::Cast(child,class));
        Ok((child==self.cast+1000).then_some(child+10000))
    }
}
#[test]
fn original_irq_intr_selected_child_cursor() {
    for start in [0,1,0xb9,0xba,0xbb,u32::MAX] {
        for child in [1,2,0xba,0xbb] {
            for cast in [0,child,0xbb] {
                let mut f=Fixture{children:child,cast,..Fixture::default()};
                let mut expected=Vec::new();let mut end=start;let mut result=None;
                while end<=0xba {
                    end+=1;expected.push(Event::Child(end));
                    if end==child || end==0xbb {
                        expected.push(Event::Cast(end+1000,INTR_SERVICE_CLASS));
                        if end==cast {result=Some(end+11000);break;}
                    }
                }
                let mut cursor=start;
                assert_eq!(next_child(&mut f,&mut cursor,INTR_SERVICE_CLASS),Ok(result));
                assert_eq!(cursor,end);assert_eq!(f.events,expected);
            }
        }
    }
    let mut f=Fixture{fail:true,..Fixture::default()};let mut cursor=0;
    assert_eq!(next_child(&mut f,&mut cursor,INTR_SERVICE_CLASS),Err(NvStatus(0x51)));
    assert_eq!(cursor,1);
}
impl AugmentOwner for Fixture {
    type Timer=u32; type Context=u32;
    fn timer_1f60(&mut self)->Result<Option<u32>,NvStatus>{self.events.push(Event::Timer);Ok(self.timer)}
    fn common_037552(&mut self,p:&mut Engines,flag:u8,key:u16,c:Option<u32>)->Result<(),NvStatus>{
        self.events.push(Event::Common(flag,key,c));self.timer=Some(999);p.insert(Engine::new(4)?);Ok(())
    }
    fn timer_1b0(&mut self,t:u32,c:Option<u32>)->Result<u32,NvStatus>{
        self.events.push(Event::Tick(t,c));if self.fail {Err(NvStatus(0x51))} else {Ok(self.tick)}
    }
    fn thermal_037568(&mut self,p:&mut Engines,c:Option<u32>)->Result<(),NvStatus>{
        self.events.push(Event::Thermal(c));p.insert(Engine::new(2)?);Ok(())
    }
}
#[test]
fn original_irq_intr_selected_augment() {
    for flag in [0,1,0x80] {for key in [0,1,0x2e,0xffff] {
        for timer in [None,Some(7)] {for tick in [0,0x80000000] {for context in [None,Some(8)] {
            let mut f=Fixture{timer,tick,..Fixture::default()};
            let mut p=Engines::default();p.insert(Engine::new(178).unwrap());
            let mut expected=std::vec![Event::Timer,Event::Common(flag,key,context)];
            let mut bits=p;bits.insert(Engine::new(4).unwrap());
            if let Some(t)=timer {if flag!=0 || key==1 {
                expected.push(Event::Tick(t,context));if tick!=0 {bits.insert(Engine::new(1).unwrap());}
            }}
            if flag!=0 || key==0x2e {expected.push(Event::Thermal(context));bits.insert(Engine::new(2).unwrap());}
            assert_eq!(augment(&mut f,&mut p,flag,key,context),Ok(()));
            assert_eq!(f.events,expected);assert_eq!(p,bits);
        }}}
    }}
    let mut f=Fixture{timer:Some(7),fail:true,..Fixture::default()};let mut p=Engines::default();
    assert_eq!(augment(&mut f,&mut p,1,0,None),Err(NvStatus(0x51)));
    assert_eq!(f.events,[Event::Timer,Event::Common(1,0,None),Event::Tick(7,None)]);
    assert!(p.contains(Engine::new(4).unwrap()));
}
impl Diagnostics for Fixture {
    fn print(&mut self,module:u32,line:u32,value:Option<u32>){assert_eq!(value,None);self.events.push(Event::Print(module,line))}
    fn assert_failed(&mut self,line:u32){self.events.push(Event::Assert(line))}
    fn assert_status(&mut self,_:NvStatus,_:u32){panic!("unexpected status")}
}
impl ThermalUpdateOwner for Fixture {
    type Context=u32;
    fn encode_037523(&mut self,_:&Engines)->Result<u32,NvStatus>{self.events.push(Event::Encode);Ok(0x100)}
    fn store_1684(&mut self,v:u32)->Result<(),NvStatus>{self.events.push(Event::Mask(v));Ok(())}
    fn store_16bc(&mut self,v:u32)->Result<(),NvStatus>{self.events.push(Event::Mode(v));Ok(())}
    fn slot_148(&mut self,v:u32)->Result<(),NvStatus>{self.events.push(Event::Slot(v));Ok(())}
    fn update_7a07f0(&mut self,c:Option<u32>)->Result<(),NvStatus>{
        self.events.push(Event::Update(c));if self.fail {Err(NvStatus(0x51))} else {Ok(())}
    }
    fn value_16d0(&mut self)->Result<u32,NvStatus>{self.events.push(Event::Value);Ok(self.value)}
    fn clear_3f8_3f9(&mut self)->Result<(),NvStatus>{self.events.push(Event::Clear);Ok(())}
}
#[test]
fn original_irq_intr_selected_thermal_updates() {
    let empty=Engines::default();let mut full=Engines::default();
    for key in 0..0xb3 {full.insert(Engine::new(key).unwrap());}
    let mut partial=empty;partial.insert(Engine::new(4).unwrap());
    for (mask,value) in [(empty,0),(partial,0x100),(full,u32::MAX)] {
        for context in [None,Some(7)] {
            let mut f=Fixture::default();
            let mut expected=Vec::new();if mask==partial {expected.push(Event::Encode);}
            expected.extend([Event::Mask(value),Event::Update(context)]);
            assert_eq!(update_mask(&mut f,&mask,context).unwrap().status(),NvStatus::OK);
            assert_eq!(f.events,expected);
        }
    }
    for value in [0,1,2,3,4,u32::MAX] {
        for context in [None,Some(7)] {
            let mut f=Fixture::default();let mut expected=Vec::new();
            if value>3 {expected.extend([Event::Print(0xeb7b467,0x63),Event::Assert(0x63)]);}
            expected.extend([Event::Mode(value),Event::Slot(value),Event::Update(context)]);
            assert_eq!(update_mode(&mut f,value,context),Ok(()));assert_eq!(f.events,expected);
        }
        let mut f=Fixture{value,..Fixture::default()};let mut expected=std::vec![Event::Value];
        if value>3 {expected.extend([Event::Print(0xeb7b467,0x63),Event::Assert(0x63)]);}
        expected.extend([Event::Mode(value),Event::Slot(value),Event::Update(None),Event::Clear]);
        assert_eq!(reset_table_ready(&mut f).unwrap().status(),NvStatus::OK);
        assert_eq!(f.events,expected);
    }
    let mut f=Fixture{fail:true,..Fixture::default()};
    assert_eq!(reset_table_ready(&mut f),Err(NvStatus(0x51)));
    assert_eq!(f.events,[Event::Value,Event::Mode(0),Event::Slot(0),Event::Update(None)]);
    let profile=Profile::select(0x23,2).unwrap();
    assert!(Profile::select(0x23,1).is_err());
    assert_eq!(profile.before_388(&partial),0);assert_eq!(profile.query_390(),0);
    assert_eq!(profile.after_1c8().status(),NvStatus(0x56));
    assert_eq!(profile.before_3d0().status(),NvStatus(0x56));
    profile.call_250();profile.route_2e0();profile.route_2e8();
}
