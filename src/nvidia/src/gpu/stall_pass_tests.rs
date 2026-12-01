use super::*;
use super::super::{gv100::stall_routes::Engine, stall_traversal::Connection};

extern crate std;
use std::vec::Vec;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
enum Event {
    Lock, Master, EntryConnection, Enter, Mode, Sample, PendingConnection,
    Augment, Empty, Before, Len, Connection, Row(usize),
    Handler(u16), Admit(u16), Clock(u64), Service(u16), Extra,
    Report(u16,u32,u64), Restore(u64), Print(u32,u32,Option<u32>), Assert(u32,u32),
}
#[derive(Default)]
struct Fixture {
    events: Vec<Event>,
    entry_status: u32,
    sample_status: u32,
    service_status: u32,
    service_failure: bool,
    restore_status: u32,
    restore_failure: bool,
    restore_calls: u32,
    clock_calls: u32,
    entered: bool,
}
fn ok(status: u32) -> Result<ExecutedStatus, NvStatus> {
    Ok(ExecutedStatus::completed(NvStatus(status)))
}
fn connected() -> Connection {
    Connection { attached_915: 1, reset_917: 0, reset_918: 0, reset_926: 0 }
}
impl Diagnostics for Fixture {
    fn print(&mut self, module:u32, line:u32, value:Option<u32>) {
        self.events.push(Event::Print(module,line,value));
    }
    fn assert_failed(&mut self,line:u32) { self.events.push(Event::Assert(line,0)); }
    fn assert_status(&mut self,status:NvStatus,line:u32) { self.events.push(Event::Assert(line,status.0)); }
}
impl stall_entry::Owner for Fixture {
    type Context = u64;
    fn lock_state(&mut self)->Result<u8,NvStatus> { self.events.push(Event::Lock); Ok(0) }
    fn instance(&mut self)->Result<u32,NvStatus> { panic!("no lock-state branch") }
    fn context_allowed(&mut self,_:u32)->Result<u8,NvStatus> { panic!("no lock-state branch") }
    fn master_register(&mut self)->Result<u32,NvStatus> {self.events.push(Event::Master);Ok(0x140000a1)}
    fn connection(&mut self)->Result<Connection,NvStatus> { self.events.push(Event::EntryConnection);Ok(connected()) }
    fn enter_null_context(&mut self)->Result<Result<u64,NvStatus>,NvStatus> {
        self.events.push(Event::Enter);
        assert!(!self.entered);
        if self.entry_status!=0 {return Ok(Err(NvStatus(self.entry_status)));}
        self.entered=true;Ok(Ok(0x123456789abcdef0))
    }
}
impl PendingOwner for Fixture {
    fn mode(&mut self)->Result<u32,NvStatus> { self.events.push(Event::Mode);Ok(0) }
    fn sample_3b0(&mut self,out:&mut Engines)->Result<ExecutedStatus,NvStatus>{
        assert!(self.entered && out.is_empty());
        self.events.push(Event::Sample);
        out.insert(Engine::new(4).unwrap());out.insert(Engine::new(0x25).unwrap());
        ok(self.sample_status)
    }
    fn connection(&mut self)->Result<(u8,u32),NvStatus>{self.events.push(Event::PendingConnection);Ok((1,0))}
    fn augment_3a8(&mut self,_:&mut Engines)->Result<ExecutedStatus,NvStatus>{self.events.push(Event::Augment);ok(0)}
}
impl stall_traversal::Owner for Fixture {
    fn table_empty(&mut self)->Result<bool,NvStatus>{self.events.push(Event::Empty);Ok(false)}
    fn before_388(&mut self,selected:&Engines)->Result<u8,NvStatus>{
        assert!(selected.contains(Engine::new(4).unwrap()));
        assert!(!selected.contains(Engine::new(0x25).unwrap()));
        self.events.push(Event::Before);Ok(0)
    }
    fn flag_97b(&mut self)->Result<bool,NvStatus>{panic!("no pre/post gate")}
    fn has_4370(&mut self)->Result<bool,NvStatus>{panic!("no pre/post gate")}
    fn before_3d0(&mut self)->Result<(),NvStatus>{panic!("no pre/post gate")}
    fn query_390(&mut self)->Result<u32,NvStatus>{panic!("no pre/post gate")}
    fn publish_node_28(&mut self,_:u32)->Result<(),NvStatus>{panic!("no pre/post gate")}
    fn table_len(&mut self)->Result<usize,NvStatus>{self.events.push(Event::Len);Ok(3)}
    fn connection(&mut self)->Result<Connection,NvStatus>{self.events.push(Event::Connection);Ok(connected())}
    fn table_engine(&mut self,index:usize)->Result<Engine,NvStatus>{
        self.events.push(Event::Row(index));Engine::new([4,0x25,4][index])
    }
    fn dispatch(&mut self,_:Engine,_:&mut u8)->Result<ExecutedStatus,NvStatus>{panic!("composition must call actual source leaf")}
    fn error_limit(&mut self)->Result<u32,NvStatus>{Ok(10)}
    fn flag_e00(&mut self)->Result<bool,NvStatus>{self.events.push(Event::Extra);Ok(true)}
    fn finish_25(&mut self)->Result<(),NvStatus>{panic!("default mask excludes 0x25")}
    fn after_1c8(&mut self)->Result<ExecutedStatus,NvStatus>{panic!("no post gate")}
    fn flag_3f6(&mut self)->Result<bool,NvStatus>{panic!("no thermal mask")}
    fn finish_thermal(&mut self)->Result<(),NvStatus>{panic!("no thermal mask")}
}
impl Fixture {
    fn time(&mut self)->Result<u64,NvStatus> {
        let values=[0,1_000_001,2_000_000,3_000_002,11_000_000_000];
        let value=values[(self.clock_calls as usize).min(values.len()-1)];
        self.clock_calls+=1;self.events.push(Event::Clock(value));Ok(value)
    }
}
impl SourceOwner for Fixture {
    type Handler=u16;
    fn handler(&mut self,engine:Engine)->Result<Option<u16>,NvStatus>{
        self.events.push(Event::Handler(engine.index()));Ok(Some(engine.index()))
    }
    fn admit(&mut self,handler:u16,id:&mut u16)->Result<u8,NvStatus>{
        assert_eq!(*id,handler);self.events.push(Event::Admit(*id));*id=0xffff;Ok(0x80)
    }
    fn service(&mut self,handler:u16,id:&mut u16)->Result<ExecutedStatus,NvStatus>{
        assert_eq!(*id,handler);self.events.push(Event::Service(*id));
        if self.service_failure {return Err(NvStatus(0x51));}ok(self.service_status)
    }
    fn clock(&mut self)->Result<u64,NvStatus>{self.time()}
}
impl TimingOwner for Fixture {
    fn clock(&mut self)->Result<u64,NvStatus>{self.time()}
    fn report_slow(&mut self,engine:Engine,count:u32,limit:u64,max:u64)->Result<(),NvStatus>{
        assert_eq!(limit,1_000_000);self.events.push(Event::Report(engine.index(),count,max));Ok(())
    }
}
impl Owner for Fixture {
    fn restore_context(&mut self,context:u64)->Result<ExecutedStatus,NvStatus>{
        assert!(self.entered);assert_eq!(context,0x123456789abcdef0);
        self.events.push(Event::Restore(context));self.restore_calls+=1;
        if self.restore_calls==1 {
            if self.restore_failure{return Err(NvStatus(0x51));}
            if self.restore_status!=0{return ok(self.restore_status);}
        }
        self.entered=false;ok(0)
    }
}
#[test]
fn original_irq_composed_pass_exact_order() {
    for sample_status in [0,0x55] {for service_status in [0,0x66] {
        let mut f=Fixture{sample_status,service_status,..Fixture::default()};
        let mut ledger=Ledger::new(7);
        let mut rows=[SourceStats::default();SOURCE_COUNT];
        let mut pass=Pass::new(&mut f,&mut ledger,&mut rows);
        let r=pass.run().unwrap();
        assert_eq!(r,PassReport{entry:NvStatus::OK,sample:Some(NvStatus(sample_status)),
            traversal:Some(u8::from(service_status!=0)),restore:Some(NvStatus::OK)});
        assert!(!pass.restoration_pending());assert_eq!(pass.blocked(),sample_status!=0 || service_status!=0);
        drop(pass);
        let mut expected=std::vec![Event::Lock,Event::Master,Event::EntryConnection,
            Event::Enter,Event::Mode,Event::Sample];
        if sample_status==0 {expected.extend([Event::PendingConnection,Event::Augment]);}
        else {expected.extend([Event::Print(stall_dispatch::SAMPLE_MODULE,0x44,Some(sample_status)),
            Event::Assert(0x44,sample_status),Event::Print(stall_dispatch::MODULE,0x6f4,Some(sample_status)),
            Event::Assert(0x6f4,sample_status)]);}
        expected.extend([Event::Empty,Event::Before,Event::Len,
            Event::Connection,Event::Row(0),Event::Handler(4),Event::Admit(4),Event::Clock(0),
            Event::Service(4),Event::Clock(1_000_001),Event::Connection,Event::Row(1),
            Event::Connection,Event::Row(2),Event::Handler(4),Event::Admit(4),Event::Clock(2_000_000),
            Event::Service(4),Event::Clock(3_000_002),Event::Extra,Event::Clock(11_000_000_000),
            Event::Report(4,2,1_000_002),Event::Restore(0x123456789abcdef0)]);
        assert_eq!(f.events,expected);assert!(!f.entered);
        assert_eq!(ledger.generation,8);assert_eq!(ledger.rows[4].status,service_status);
        assert_eq!(ledger.rows[4].count,u32::from(service_status!=0));
        assert_eq!(rows[4],SourceStats{count:0,maximum:0,last_report:11_000_000_000});
        assert_eq!(rows[0x25],SourceStats::default());
    }}
}
#[test]
fn original_irq_composed_pass_failure_retention() {
    for outer in [false,true] {for service_failure in [false,true] {
        let mut f=Fixture{restore_failure:outer,restore_status:0x55,service_failure,..Fixture::default()};
        let mut ledger=Ledger::new(7);
        let mut rows=[SourceStats::default();SOURCE_COUNT];
        let mut pass=Pass::new(&mut f,&mut ledger,&mut rows);
        let result=pass.run();
        if service_failure || outer {assert_eq!(result,Err(NvStatus(0x51)));}
        else {assert_eq!(result.unwrap().restore,Some(NvStatus(0x55)));}
        assert!(pass.blocked() && pass.restoration_pending());
        assert_eq!(pass.run(),Err(INVALID));
        assert_eq!(pass.retry_restore().unwrap().status(),NvStatus::OK);
        assert!(pass.blocked() && !pass.restoration_pending());
        assert_eq!(pass.retry_restore(),Err(INVALID));
        assert_eq!(pass.run(),Err(INVALID));drop(pass);
        assert_eq!(f.restore_calls,2);assert!(!f.entered);assert_eq!(ledger.generation,8);
        assert_eq!(f.events.iter().filter(|e|matches!(e,Event::Enter)).count(),1);
    }}
    let mut f=Fixture{entry_status:0xf,..Fixture::default()};
    let mut ledger=Ledger::new(7);
    let mut rows=[SourceStats::default();SOURCE_COUNT];
    let mut pass=Pass::new(&mut f,&mut ledger,&mut rows);
    let r=pass.run().unwrap();assert_eq!(r.entry,NvStatus(0xf));assert!(pass.blocked());
    assert!(!pass.restoration_pending());assert_eq!(pass.retry_restore(),Err(INVALID));
    drop(pass);assert_eq!(ledger.generation,7);assert_eq!(f.restore_calls,0);
    assert!(!f.events.iter().any(|e|matches!(e,Event::Sample)));
}

#[test]
fn original_irq_composed_pass_retained_failure_across_scopes() {
    for outer in [false, true] {
        let f = Fixture { restore_failure: outer, restore_status: 0x55,
            ..Fixture::default() };
        let mut ledger = Ledger::new(7);
        let mut rows = [SourceStats::default(); SOURCE_COUNT];
        let mut retained = Retained::new(f, &mut rows);
        {
            let r = retained.run(&mut ledger);
            if outer { assert_eq!(r, Err(NvStatus(0x51))); }
            else { assert_eq!(r.unwrap().restore, Some(NvStatus(0x55))); }
        }
        // No Pass borrow remains. The next call still sees the same failure.
        assert!(retained.blocked() && retained.restoration_pending());
        assert_eq!(retained.run(&mut ledger), Err(INVALID));
        assert_eq!(ledger.generation, 8);
        assert_eq!(retained.retry_restore(&mut ledger).unwrap().status(), NvStatus::OK);
        assert!(retained.blocked() && !retained.restoration_pending());
        assert_eq!(retained.retry_restore(&mut ledger), Err(INVALID));
        assert_eq!(retained.run(&mut ledger), Err(INVALID));
        assert_eq!(retained.owner.restore_calls, 2);
        assert!(!retained.owner.entered);
        assert_eq!(retained.owner.events.iter().filter(|e| matches!(e, Event::Enter)).count(), 1);
        assert_eq!(retained.owner.events.iter().filter(|e| matches!(e, Event::Service(_))).count(), 2);
        assert_eq!(ledger.generation, 8);
    }
}

#[test]
fn original_irq_composed_pass_retained_success_and_body_failure() {
    let mut ledger = Ledger::new(7);
    let mut rows = [SourceStats::default(); SOURCE_COUNT];
    let mut retained = Retained::new(Fixture::default(), &mut rows);
    for generation in [8, 9] {
        let report = retained.run(&mut ledger).unwrap();
        assert_eq!(report.restore, Some(NvStatus::OK));
        assert!(!retained.blocked() && !retained.restoration_pending());
        assert_eq!(ledger.generation, generation);
    }
    // Fixture-only fault injection, inaccessible through public owner API.
    retained.owner.service_failure = true;
    assert_eq!(retained.run(&mut ledger), Err(NvStatus(0x51)));
    assert!(retained.blocked() && !retained.restoration_pending());
    assert_eq!(retained.run(&mut ledger), Err(INVALID));
    assert_eq!(retained.retry_restore(&mut ledger), Err(INVALID));
    assert_eq!(retained.owner.restore_calls, 3);
    assert_eq!(ledger.generation, 10);
}
