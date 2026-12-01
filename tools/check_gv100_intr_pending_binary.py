#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Original common/hub pending, owned enable update and selected properties."""
import argparse
import itertools
import json
from pathlib import Path
import struct

COUNT = 179

def put(e, mask, key):
    bits = int.from_bytes(e.read(mask,24),'little') | (1 << key)
    e.write(mask,bits.to_bytes(24,'little'))

def common(e):
    gpu,intr,mask,display,manager,context = [e.allocate(n) for n in (0x6e70,0x27a0,24,0x400,0x100,64)]
    graphics=[e.allocate(0x200) for _ in range(8)]
    events,case=[],{}
    def alternate(a):
        assert a[:2]==[gpu,context],a
        events.append('alternate')
        # Original snapshots both objects before invoking this callback.
        e.wq(gpu+0x1f58,0);e.wq(gpu+0x1fd0,0)
        return 0xdead0000|case['alternate']
    def count(a):
        assert a[:2]==[gpu,manager],a
        events.append('count')
        return 0xdead0000|case['count']
    def pending(a):
        assert a[0]==gpu and a[1] in graphics,a
        i=graphics.index(a[1]);events.append(('pending',i))
        return 0xdead0000|int(i!=3)
    hooks=[e.install(n,f) for n,f in [('_nv060463rm',alternate),('_nv027520rm',count),
                                     ('_nv027613rm',pending)]]
    cases=0
    for flag,key,e00,alt,disp,dp,df,mgr,n in itertools.product(
            (0,0x80),(0,0x25),(0,1),(0,0x80),(False,True),(0,1),(0,0x80),
            (False,True),(0,1,0x7fff,0x8000,0xffff)):
        e.write(gpu,bytes(0x6e70))
        e.wq(gpu+0x1f58,display if disp else 0)
        e.wq(gpu+0x1fd0,manager if mgr else 0)
        e.wb(gpu+0xe00,e00);e.wd(display+0x304,dp);e.wb(display+0x21b,df)
        for i,p in enumerate(graphics):
            e.wq(gpu+0x2018+8*i,p if 0xab&(1<<i) else 0)
            e.wb(p+0x1aa,i%2)
        case.update(alternate=alt,count=n)
        e.write(mask,(1<<178).to_bytes(24,'little'))
        before=bytearray(e.read(gpu,0x6e70))
        expected=[];bits=1<<178
        if (flag or key==0x25) and e00:
            expected.append('alternate')
            struct.pack_into('<Q',before,0x1f58,0)
            struct.pack_into('<Q',before,0x1fd0,0)
            if alt:bits|=1<<0x25
        if disp and dp:bits|=1<<(0xb1 if df else 2)
        if mgr:
            expected.append('count')
            if 0<n<0x8000:
                for i in range(8):
                    if 0xab&(1<<i) and i%2:
                        expected.append(('pending',i))
                        if i!=3:bits|=1<<(0x9c+i)
        events.clear()
        e.call('_nv037552rm',gpu,intr,mask,0xcafe0000|flag,0xface0000|key,context)
        assert events==expected,(flag,key,e00,alt,disp,dp,df,mgr,n,events,expected)
        assert int.from_bytes(e.read(mask,24),'little')==bits
        assert e.read(gpu,0x6e70)==before
        cases+=1
    for hook in hooks:e.cpu.hook_del(hook)
    e.handlers.clear()
    return cases

def hub(e, original):
    gpu,intr,mask,gmmu,counter,context=[e.allocate(n) for n in (0x6e70,0x27a0,24,64,16,64)]
    events,case=[],{}
    def augment(a):
        assert a[:4]==[gpu,intr,mask,context],a
        events.append('augment')
        e.wq(gpu+0x1f90,0)
        if case['sets']:put(e,mask,0x2e)
        return 0x55
    def counter_ptr(a):
        assert a[:2]==[gmmu,0],a
        events.append('counter')
        return counter
    hooks=[e.install(original.STOP+0x200,augment),e.install('_nv040792rm',counter_ptr)]
    e.wq(intr+0x3c0,original.STOP+0x200)
    cases=0
    for flag,present,initial,sets,value in itertools.product(
            (0,0x80),(False,True),(False,True),(False,True),(0,1,0xffffffff)):
        e.write(gpu,bytes(0x6e70));e.wb(gpu+0x967,flag)
        e.wq(gpu+0x1f90,gmmu if present else 0)
        e.write(counter,b'\xa5'*16);e.wd(counter,value)
        counter_before=e.read(counter,16)
        bits=(1<<178)|((1<<0x2e) if initial else 0)
        e.write(mask,bits.to_bytes(24,'little'))
        before=bytearray(e.read(gpu,0x6e70))
        case['sets']=sets;expected=[]
        if not flag and present:
            expected.append('augment')
            struct.pack_into('<Q',before,0x1f90,0)
            if sets:bits|=1<<0x2e
            if not (bits&(1<<0x2e)):
                expected.append('counter')
                if value:bits|=1<<0x2e
        events.clear()
        e.call('_nv037568rm',gpu,intr,mask,context)
        assert events==expected,(flag,present,initial,sets,value,events,expected)
        assert int.from_bytes(e.read(mask,24),'little')==bits
        assert e.read(counter,16)==counter_before and e.read(gpu,0x6e70)==before
        cases+=1
    for hook in hooks:e.cpu.hook_del(hook)
    e.handlers.clear()
    return cases

def enable(e, original):
    gpu,intr,context=[e.allocate(n) for n in (0x6e70,0x27a0,64)]
    events,case=[],{}
    def adjust(a):
        assert a[:3]==[gpu,intr,2] and a[5]==context,a
        assert e.d(a[3])==case['clear'] and e.d(a[4])==case['set'],a
        events.append('adjust')
        e.wd(a[3],case['clear']^0x100)
        e.wd(a[4],case['set']|0x200)
        # Ownership is sampled AFTER this slot.
        e.wd(gpu+0xdec,case['owned'])
        return 0x55
    def write(a):
        assert a[:3]==[gpu+0x4120,0,0] and a[5]==context,a
        events.append(('write',a[3],a[4]))
        return 0x55
    def alternate(a):
        assert a[:2]==[gpu,0x60] and a[3]==context,a
        events.append(('alternate',a[2]))
        return 0x55
    hooks=[e.install(original.STOP+0x200,adjust),e.install('_nv053912rm',write),
           e.install('_nv060515rm',alternate)]
    e.wq(intr+0x3b8,original.STOP+0x200)
    cases=0
    for mode,owned,e00,flag,mask in itertools.product(
            (0,3),(0,0x100,0xffffffff),(0,0x80),(0,1),(0,0x1234,0xffffffff)):
        e.write(gpu,bytes(0x6e70));e.wd(gpu+0x69e4,mode);e.wd(gpu+0xdec,~owned)
        e.wb(gpu+0xe00,e00);e.wb(gpu+0x4de7,flag)
        for off,val in ((0x1684,mask),(0x16c0,0xaaaa),(0x16c4,0x5555),(0x16bc,2)):
            e.wd(intr+off,val)
        intr_before=e.read(intr,0x27a0);before=bytearray(e.read(gpu,0x6e70))
        s=0xaaaa&mask;c=0x5555|(~mask&0xffffffff)
        case.update(set=s,clear=c,owned=owned)
        expected=[]
        if mode!=3:
            expected.append('adjust');struct.pack_into('<I',before,0xdec,owned)
            s=(s|0x200)&owned;c=(c^0x100)&owned
            if e00 and not flag:expected.append(('alternate',s))
            else:expected.extend([('write',0x180,c),('write',0x160,s)])
        events.clear()
        e.call('_nv013845rm',gpu,intr,context)
        assert events==expected,(mode,owned,e00,flag,mask,events,expected)
        assert e.read(gpu,0x6e70)==before and e.read(intr,0x27a0)==intr_before
        cases+=1
    for hook in hooks:e.cpu.hook_del(hook)
    e.handlers.clear()
    return cases

def properties(e,original):
    intr,chip,rm=[e.allocate(n) for n in (0x27a0,64,64)]
    e.write(chip+0x10,struct.pack('<H',0x23));e.write(rm+0x10,struct.pack('<H',2))
    values={0x50:0,0x3f1:0,0x3f2:0,0x3f3:0,0x3f4:0,0x3f7:1,0x1568:0,0x1569:1}
    cases=0
    for fill in (0,0xa5):
        e.write(intr,bytes([fill])*0x27a0)
        expected=bytearray(e.read(intr,0x27a0))
        for off,v in values.items():expected[off]=v
        struct.pack_into('<Q',expected,0x418,0xffffffffffffffff)
        e.call('_nv005787rm',intr,chip,rm)
        assert e.read(intr,0x27a0)==expected
        cases+=1
        e.write(intr,bytes([fill])*0x27a0);expected=bytearray(e.read(intr,0x27a0))
        for off,target in ((0x3d8,0xc47d40),(0x3e0,0xc4a9e0),(0x3e8,0xc4a9c0)):
            struct.pack_into('<Q',expected,off,original.BASES['.text']+target)
        e.call('_nv005897rm',intr,chip,rm)
        assert e.read(intr,0x27a0)==expected
        cases+=1
    return cases

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--object',type=Path,required=True)
    args=parser.parse_args()
    if not __debug__:parser.error('assertions must be enabled')
    import rmapi_binary_emulator as original
    original.ORIGINAL=args.object.resolve(strict=True)
    e=original.Emulator()
    a=common(e);e.reset()
    b=hub(e,original);e.reset()
    c=enable(e,original);e.reset()
    d=properties(e,original)
    assert (a,b,c,d)==(1280,48,72,4)
    print(json.dumps({'passed':True,'original_sha256':original.DIGEST,
        'common_pending_cases':a,'hub_pending_cases':b,'enable_update_cases':c,'property_cases':d,
        'scope':'Original common/hub pending, enable update and property instructions; fixture lower callbacks and register IO, no actual graph, concurrency or GPU proof'},indent=2))
if __name__=='__main__':main()
