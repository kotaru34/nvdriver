#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Original selected child, augment, thermal update and constant HAL leaves."""
import argparse
import itertools
import json
from pathlib import Path
import struct

COUNT = 179
CLASS = 0x2271cc
FULL = (1 << COUNT) - 1
MODULE = 0xeb7b467


def observe(e, original, name, check):
    """Check arguments at entry but execute the actual original body."""
    address = e.address_of(name)
    def visit(cpu, _pc, _size, _unused):
        check([cpu.reg_read(reg) for reg in original.ARGS])
    return e.cpu.hook_add(original.UC_HOOK_CODE, visit, begin=address, end=address)


def child_cases(e):
    gpu, cursor, child, last, adjusted = [e.allocate(size) for size in (0x6e70, 8, 64, 64, 64)]
    events, case = [], {}
    def cast(a):
        assert a[1] == CLASS
        index = e.d(cursor)
        assert a[0] == e.q(gpu + 0x1e68 + 8*index)
        events.append(index)
        return adjusted + 8 if index == case['cast'] else 0
    hook = e.install('_nv049082rm', cast)
    count = 0
    for start, at, match in itertools.product((0,1,0xb9,0xba,0xbb,0xffffffff),
                                             (1,2,0xba,0xbb), (0,1,2)):
        chosen = (0,at,0xbb)[match]
        case['cast'] = chosen
        e.write(gpu, bytes(0x6e70))
        e.wq(gpu + 0x1e68 + 8*at, child)
        e.wq(gpu + 0x1e68 + 8*0xbb, last)
        e.wd(cursor, start)
        e.wd(cursor+4, 0xabcdef01)
        before = e.read(gpu, 0x6e70)
        end, result, expected = start, 0, []
        while end <= 0xba:
            end += 1
            if end in (at,0xbb):
                expected.append(end)
                if end == chosen:
                    result = adjusted+8
                    break
        events.clear()
        assert e.call('_nv030645rm', gpu, cursor, CLASS) == result
        assert e.d(cursor) == end and e.d(cursor+4) == 0xabcdef01
        assert events == expected, (start,at,chosen,events,expected)
        assert e.read(gpu,0x6e70) == before
        count += 1
    e.cpu.hook_del(hook)
    e.handlers.clear()
    return count


def augment_cases(e, original):
    gpu, intr, mask, timer, replacement, context = [
        e.allocate(size) for size in (0x6e70,0x27a0,24,0x200,0x200,64)]
    stop = original.STOP
    case, events = {}, []
    def add(key):
        bits = int.from_bytes(e.read(mask,24),'little') | (1 << key)
        e.write(mask,bits.to_bytes(24,'little'))
    def common(a):
        assert a == [gpu,intr,mask,case['flag'],case['key'],case['context']], a
        events.append('common')
        add(4)
        e.wq(gpu+0x1f60,replacement)
        return 0x55
    def tick(a):
        assert a[:2] == [gpu,timer] and a[3] == case['context'], a
        events.append('tick')
        e.wd(a[2],case['tick'])
        return 0x66
    def setbit(a):
        assert a[:3] == [mask,COUNT,1], a
        events.append('set1')
    def thermal(a):
        assert a[:4] == [gpu,intr,mask,case['context']], a
        events.append('thermal')
        add(2)
        return 0x77
    hooks=[e.install(n,f) for n,f in [('_nv037552rm',common),
        (stop+0x200,tick),('_nv037568rm',thermal)]]
    hooks.append(observe(e, original, '_nv017897rm', setbit))
    e.wq(timer+0x1b0,stop+0x200)
    count=0
    for flag,key,present,value,ctx in itertools.product((0,1,0x80),(0,1,0x2e,0xffff),
                                                       (False,True),(0,0x80000000),(0,context)):
        case.update(flag=flag,key=key,context=ctx,tick=value)
        e.write(gpu,bytes(0x6e70))
        e.wq(gpu+0x1f60,timer if present else 0)
        e.write(mask,(1<<178).to_bytes(24,'little'))
        before=bytearray(e.read(gpu,0x6e70))
        struct.pack_into('<Q',before,0x1f60,replacement)
        events.clear()
        # High bits intentionally differ: selected helper truncates CL/R8W.
        e.call('_nv037553rm',gpu,intr,mask,0xdead0000|flag,0xface0000|key,ctx)
        expected=['common'];bits=(1<<178)|(1<<4)
        if present and (flag or key==1):
            expected.append('tick')
            if value:
                expected.append('set1');bits|=1<<1
        if flag or key==0x2e:
            expected.append('thermal');bits|=1<<2
        assert events==expected,(case,present,events,expected)
        assert int.from_bytes(e.read(mask,24),'little')==bits
        assert e.read(gpu,0x6e70)==before
        count+=1
    for hook in hooks:e.cpu.hook_del(hook)
    e.handlers.clear()
    return count


def thermal_cases(e, original):
    gpu,intr,mask,context=[e.allocate(size) for size in (0x6e70,0x27a0,24,64)]
    stop=original.STOP
    events,case=[],{}
    def all_bits(a):
        assert a[:2]==[mask,COUNT],a
        events.append('all')
    def empty(a):
        assert a[:2]==[mask,COUNT],a
        events.append('empty')
    def encode(a):
        assert a[:3]==[gpu,intr,mask],a
        events.append('encode')
        return 0x100
    def slot(a):
        assert a[:5]==[gpu,intr,case['value'],intr+0x16c0,intr+0x16c4],a
        assert e.d(intr+0x16bc)==case['value']
        events.append('slot')
        e.wd(a[3],0x12345678);e.wd(a[4],0x87654321)
        return 0x55
    def update(a):
        assert a[:3]==[gpu,intr,case['context']],a
        events.append('update')
        return 0x66
    def log(a):
        assert a[:2]==[MODULE,0x630000],a
        events.append('log')
        return 0
    def assertion(a):
        assert a[0]==0x63,a
        events.append('assert')
        return 0
    hooks=[e.install(n,f) for n,f in [
        ('_nv037523rm',encode),(stop+0x200,slot),
        (original.BASES['.text']+0x7a07f0,update),
        ('_nv047869rm',log),('_nv046745rm',assertion)]]
    hooks.extend([observe(e,original,'_nv017899rm',all_bits),
                  observe(e,original,'_nv017898rm',empty)])
    def init():
        e.write(intr,b'\xa5'*0x27a0)
        e.wq(intr+0x148,stop+0x200)
        e.wq(intr+0x398,e.by_name['_nv037753rm'])
        events.clear()
    masks=0
    for bits,ctx in itertools.product((0,1<<4,FULL),(0,context)):
        case.update(bits=bits,context=ctx)
        init()
        e.write(mask,bits.to_bytes(24,'little'))
        before=bytearray(e.read(intr,0x27a0))
        result=0xffffffff if bits==FULL else 0x100 if bits else 0
        struct.pack_into('<I',before,0x1684,result)
        expected=['all'] if bits==FULL else ['all','empty']+(['encode'] if bits else [])
        assert e.call('_nv037760rm',gpu,intr,mask,ctx)==0
        assert events==expected+['update']
        assert e.read(intr,0x27a0)==before and int.from_bytes(e.read(mask,24),'little')==bits
        masks+=1
    modes=resets=0
    for value in (0,1,2,3,4,0xffffffff):
        for ctx in (0,context):
            case.update(value=value,context=ctx)
            init()
            before=bytearray(e.read(intr,0x27a0))
            struct.pack_into('<III',before,0x16bc,value,0x12345678,0x87654321)
            expected=(['log','assert'] if value>3 else [])+['slot','update']
            e.call('_nv037753rm',gpu,intr,value,ctx)
            assert events==expected and e.read(intr,0x27a0)==before
            modes+=1
        case.update(value=value,context=0)
        init();e.wd(intr+0x16d0,value)
        before=bytearray(e.read(intr,0x27a0))
        struct.pack_into('<III',before,0x16bc,value,0x12345678,0x87654321)
        before[0x3f8:0x3fa]=b'\0\0'
        assert e.call('_nv037770rm',gpu,intr)==0
        assert events==expected and e.read(intr,0x27a0)==before
        resets+=1
    for hook in hooks:e.cpu.hook_del(hook)
    e.handlers.clear()
    return masks,modes,resets


def leaf_cases(e):
    gpu,intr,mask=[e.allocate(size) for size in (0x6e70,0x27a0,24)]
    count=0
    for fill,bits in itertools.product((0,0xa5),(0,FULL)):
        e.write(gpu,bytes([fill])*0x6e70)
        e.write(intr,bytes([fill])*0x27a0)
        e.write(mask,bits.to_bytes(24,'little'))
        before=e.read(gpu,0x6e70),e.read(intr,0x27a0),e.read(mask,24)
        for name,value in [('_nv037700rm',0),('_nv037683rm',0),
            ('_nv037698rm',0x56),('_nv037761rm',0x56),('_nv037744rm',None),
            ('_nv037726rm',None),('_nv037723rm',None)]:
            actual=e.call(name,gpu,intr,mask,0,0,0)
            if value is not None:assert actual==value,(name,actual)
            assert before==(e.read(gpu,0x6e70),e.read(intr,0x27a0),e.read(mask,24))
            count+=1
    return count


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--object',type=Path,required=True)
    args=parser.parse_args()
    if not __debug__:parser.error('assertions must be enabled')
    import rmapi_binary_emulator as original
    original.ORIGINAL=args.object.resolve(strict=True)
    e=original.Emulator()
    children=child_cases(e);e.reset()
    augment=augment_cases(e,original);e.reset()
    masks,modes,resets=thermal_cases(e,original);e.reset()
    leaves=leaf_cases(e)
    assert (children,augment,masks,modes,resets,leaves)==(72,96,6,12,6,28)
    print(json.dumps({'passed':True,'original_sha256':original.DIGEST,
        'child_cursor_cases':children,'augment_cases':augment,
        'thermal_mask_cases':masks,'thermal_mode_cases':modes,
        'table_reset_cases':resets,'constant_leaf_cases':leaves,
        'scope':'Original selected Intr child/augment/update/constant instructions; fixture casts and lower callbacks, no initialized graph or GPU proof'},indent=2))


if __name__=='__main__':main()
