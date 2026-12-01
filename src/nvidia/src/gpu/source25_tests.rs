use super::*;

extern crate std;
use std::vec::Vec;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
enum Event {
    Read(u32), Write(u32,u32), MirrorRead(u32), MirrorWrite(u32,u32),
    IndexedGet, IndexedPut, IndexedPublish(u32),
    Get(u32), Put(u32), Record(u32), Call(u32), Print(u32, Option<u32>),
}
struct Fixture {
    events: Vec<Event>,
    route: u8,
    indexed: bool,
    get: u32,
    put: u32,
    saved_get: u32,
    saved_put: u32,
    bits: u32,
    kind: u32,
    callback_status: u32,
    change_mode: bool,
    fail_publish: bool,
    change_route: bool,
}
impl Default for Fixture {
    fn default() -> Self {
        Self { events: Vec::new(), route: 0, indexed: false,
            get: 0, put: 0, saved_get: 0, saved_put: 0, bits: 0,
            kind: 2, callback_status: 0, change_mode: false,
            fail_publish: false, change_route: false }
    }
}
impl Fixture {
    fn raw(&self, offset: u32) -> u32 {
        match offset { STATUS => self.bits, GET => self.get * 40, PUT => self.put * 40, _ => panic!("offset") }
    }
    fn publish(&mut self, offset: u32, value: u32) -> Result<(), NvStatus> {
        if self.fail_publish { return Err(NvStatus(0x51)); }
        if offset == GET { assert_eq!(value % 40, 0); self.get = value / 40; }
        else { assert_eq!(offset, STATUS); }
        Ok(())
    }
    fn called(&mut self, number: u32) -> Result<ExecutedStatus, NvStatus> {
        self.events.push(Event::Call(number));
        if self.change_mode { self.indexed = !self.indexed; }
        if self.change_route { self.route = 1; }
        Ok(ExecutedStatus::completed(NvStatus(self.callback_status)))
    }
}
impl Diagnostics for Fixture {
    fn print(&mut self, module:u32, line:u32, value:Option<u32>) {
        assert_eq!(module, MODULE); self.events.push(Event::Print(line,value));
    }
    fn assert_failed(&mut self, _:u32) { panic!("unexpected assert"); }
    fn assert_status(&mut self, _:NvStatus,_:u32) { panic!("unexpected assert"); }
}
impl Owner for Fixture {
    type Mirror = u8;
    fn routing(&mut self) -> Result<Routing<u8>,NvStatus> {
        Ok(Routing { alternate_4de7: self.route == 1,
            mirror_5400: matches!(self.route,1|2|3),
            mirror_5408: matches!(self.route,1|2|4).then_some(7) })
    }
    fn reg_read(&mut self, offset:u32)->Result<u32,NvStatus> {
        self.events.push(Event::Read(offset)); Ok(self.raw(offset & 0xfff))
    }
    fn reg_write(&mut self, offset:u32,value:u32)->Result<(),NvStatus> {
        self.events.push(Event::Write(offset,value)); self.publish(offset & 0xfff,value)
    }
    fn mirror_read(&mut self,m:u8,offset:u32)->Result<u32,NvStatus> {
        assert_eq!(m,7); self.events.push(Event::MirrorRead(offset)); Ok(self.raw(offset))
    }
    fn mirror_write(&mut self,m:u8,offset:u32,value:u32)->Result<(),NvStatus> {
        assert_eq!(m,7); self.events.push(Event::MirrorWrite(offset,value)); self.publish(offset,value)
    }
    fn indexed_queue(&mut self)->Result<bool,NvStatus> { Ok(self.indexed) }
    fn indexed_get(&mut self)->Result<u32,NvStatus> { self.events.push(Event::IndexedGet); Ok(self.get) }
    fn indexed_put(&mut self)->Result<u32,NvStatus> { self.events.push(Event::IndexedPut); Ok(self.put) }
    fn publish_indexed_get(&mut self,index:u32)->Result<(),NvStatus> {
        self.events.push(Event::IndexedPublish(index));
        if self.fail_publish { return Err(NvStatus(0x51)); }
        self.get=index; Ok(())
    }
    fn store_get(&mut self,index:u32)->Result<(),NvStatus> { self.saved_get=index; self.events.push(Event::Get(index)); Ok(()) }
    fn load_get(&mut self)->Result<u32,NvStatus> { Ok(self.saved_get) }
    fn store_put(&mut self,index:u32)->Result<(),NvStatus> { self.saved_put=index; self.events.push(Event::Put(index)); Ok(()) }
    fn record_kind(&mut self,index:u32)->Result<u32,NvStatus> { self.events.push(Event::Record(index)); Ok(self.kind) }
    fn call_060500(&mut self,index:u32)->Result<ExecutedStatus,NvStatus> { assert_eq!(index,self.saved_get); self.called(500) }
    fn call_060502(&mut self,index:u32)->Result<ExecutedStatus,NvStatus> { assert_eq!(index,self.saved_get); self.called(502) }
    fn call_060503(&mut self)->Result<ExecutedStatus,NvStatus> { self.called(503) }
    fn call_049781(&mut self)->Result<ExecutedStatus,NvStatus> { self.called(781) }
    fn call_060499(&mut self)->Result<ExecutedStatus,NvStatus> { self.called(499) }
    fn copy_53b8(&mut self)->Result<(),NvStatus> { let _=self.called(6)?; Ok(()) }
    fn call_060501(&mut self)->Result<ExecutedStatus,NvStatus> { self.called(501) }
    fn call_034325(&mut self)->Result<ExecutedStatus,NvStatus> { self.called(325) }
}
fn rd(route:u8,offset:u32)->Event {
    if route==2 { Event::MirrorRead(offset) } else { Event::Read(if route==1 {0xf000+offset} else {0x8f000+offset}) }
}
fn wr(route:u8,offset:u32,value:u32)->Event {
    if route==2 { Event::MirrorWrite(offset,value) } else { Event::Write(if route==1 {0xf000+offset} else {0x8f000+offset},value) }
}
const KINDS:[u32;13]=[0,0xdead0000,1,0x10001,0x20001,0x30001,0x40001,0x50001,0x60001,0x70001,0x80001,0xffff0001,2];
fn expected_record(kind:u32,status:u32,events:&mut Vec<Event>) {
    match kind {
        0|0xdead0000=>events.push(Event::Call(500)),
        1=>events.push(Event::Call(502)),
        0x30001=>events.push(Event::Call(503)),
        0x40001=>{ events.push(Event::Call(781)); if status!=0 {events.push(Event::Print(0x227,Some(status)));} },
        0x50001=>events.push(Event::Call(499)),
        0x60001=>events.push(Event::Call(6)),
        0x70001=>events.push(Event::Call(501)),
        0x80001=>events.push(Event::Call(325)),
        0x10001|0x20001|0xffff0001=>events.push(Event::Print(0x300,Some(kind>>16))),
        2=>{},
        _=>panic!("kind"),
    }
}
fn expect_drain(events:&mut Vec<Event>,indexed:bool,route:u8,start:u32,end:u32,kind:u32,status:u32) {
    events.extend([if indexed {Event::IndexedGet} else {rd(route,GET)},Event::Get(start)]);
    let mut index=start;
    loop {
        events.extend([if indexed {Event::IndexedPut} else {rd(route,PUT)},Event::Put(end)]);
        if index==end {break;}
        events.push(Event::Record(index));
        expected_record(kind,status,events);
        index=(index+1)%102;
        events.extend([Event::Get(index),if indexed {Event::IndexedPublish(index)} else {wr(route,GET,index*40)}]);
    }
}
#[test]
fn original_irq_source25_ring_matrix() {
    let mut count=0;
    for indexed in [false,true] { for route in 0..5 { for kind in KINDS { for status in [0,0x55] {
        let mut f=Fixture { indexed,route,kind,callback_status:status,get:101,put:0,..Fixture::default() };
        let mut expected=Vec::new(); expect_drain(&mut expected,indexed,route,101,0,kind,status);
        assert_eq!(drain(&mut f,1),Ok(()));
        assert_eq!(f.events,expected); assert_eq!((f.get,f.saved_get,f.saved_put),(0,0,0));
        count+=1;
    }}}}
    assert_eq!(count,260);
    for indexed in [false,true] { for route in 0..5 {
        let mut f=Fixture {indexed,route,get:100,put:2,kind:0x30001,..Fixture::default()};
        let mut expected=Vec::new(); expect_drain(&mut expected,indexed,route,100,2,f.kind,0);
        assert_eq!(drain(&mut f,4),Ok(())); assert_eq!(f.events,expected);
    }}
}
#[test]
fn original_irq_source25_status_matrix() {
    let flags=[0x10,0x40,0x80,0x100,0x200];
    for route in 0..5 { for selection in 0..32 { for status in [0,0x55] {
        let bits=flags.iter().enumerate().fold(0x80000001,|bits,(i,&bit)|if selection&(1<<i)!=0 {bits|bit} else {bits});
        let mut f=Fixture {route,bits,get:101,put:0,kind:0x50001,callback_status:status,..Fixture::default()};
        let mut expected=std::vec![rd(route,STATUS)];
        for bit in flags { if bits&bit!=0 {
            match bit {
                0x10=>expect_drain(&mut expected,false,route,101,0,0x50001,status),
                0x40=>expected.push(Event::Call(503)),
                0x80=>expected_record(0x40001,status,&mut expected),
                0x100=>expected.push(Event::Call(499)),
                0x200=>expected.push(Event::Call(6)),
                _=>unreachable!(),
            }
            expected.push(wr(route,STATUS,bit));
        }}
        assert_eq!(service_status(&mut f,1),Ok(())); assert_eq!(f.events,expected);
    }}}
    let mut f=Fixture {route:2,bits:0x40|0x80,change_route:true,..Fixture::default()};
    assert_eq!(service_status(&mut f,0),Ok(()));
    assert_eq!(f.events,[rd(2,STATUS),Event::Call(503),wr(1,STATUS,0x40),Event::Call(781),wr(1,STATUS,0x80)]);
}
#[test]
fn original_irq_source25_checked_failures() {
    let mut f=Fixture {indexed:true,get:0,put:2,..Fixture::default()};
    assert_eq!(drain(&mut f,1),Err(INVALID)); assert_eq!(f.get,1);
    let mut f=Fixture {indexed:true,get:102,put:1,..Fixture::default()};
    assert_eq!(drain(&mut f,1),Err(INVALID)); assert!(!f.events.iter().any(|e|matches!(e,Event::Record(_))));
    let mut f=Fixture {indexed:true,get:0,put:1,kind:0,change_mode:true,..Fixture::default()};
    assert_eq!(drain(&mut f,1),Err(INVALID)); assert_eq!(f.get,0); assert_eq!(f.saved_get,0);
    let mut f=Fixture {bits:0x10|0x40,get:0,put:1,fail_publish:true,..Fixture::default()};
    assert_eq!(service_status(&mut f,1),Err(NvStatus(0x51)));
    assert_eq!(f.saved_get,1); assert_eq!(f.get,0);
    assert!(!f.events.iter().any(|e|matches!(e,Event::Write(0x8f028,_)|Event::Call(503))));
}
