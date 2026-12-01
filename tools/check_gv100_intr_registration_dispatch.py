#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Resolve C071 IntrService registration dispatch, without running registration bodies."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import tarfile

from collect_gv100_allocator_evidence import DIGEST, collect, digest, select, symbols
from collect_gv100_intr_services import survey, MAX_BODIES, MAX_CODE, MAX_LISTINGS

SPINE_DIGEST = '1bb08d8530410faed1732070f78673c8cad80eed3765cd5e821ecdb3578d51d6'
# class, original thunk, interface displacement, receiver-relative slot.
# object_slot=True means a function pointer in the receiver, not its vtable.
# Pmu is the exception: the thunk subtracts 0x1e0 from interface+0x1e8.
RECEIVER_OFFSETS = {'Pmu': 0x8}
ROWS = (
    ('KernelGmmu','_nv003834rm',0xe8,0x128,False),
    ('OBJGMMU','_nv004217rm',0x148,0x170,False),
    ('OBJFIFO','_nv004200rm',0xe8,0xf0,False),
    ('OBJUVM','_nv004490rm',0xe8,0x100,False),
    ('KernelCE','_nv003778rm',0xe8,0x110,False),
    ('OBJCE','_nv004103rm',0x160,0x178,False),
    ('KernelGraphics','_nv003851rm',0xe8,0x130,False),
    ('Graphics','_nv003653rm',0x160,0x1e0,False),
    ('OBJBIF','_nv004049rm',0x160,0x180,False),
    ('OBJBSP','_nv004077rm',0x180,0x310,False),
    ('OBJBUS','_nv004088rm',0x148,0x160,False),
    ('KernelDisplay','_nv003811rm',0xe8,0x120,False),
    ('OBJDISP','_nv004138rm',0x170,0x1d8,False),
    ('MemorySystem','_nv003987rm',0x160,0x1e0,False),
    ('SwIntr','_nv004772rm',0xe8,0x148,False),
    ('PrivRing','_nv004702rm',0x148,0x150,False),
    ('OBJMSENC','_nv004336rm',0x180,0x318,False),
    ('Nvlink','_nv004032rm',0x148,0x180,False),
    ('Pmgr','_nv004563rm',0x178,0x218,False),
    ('OBJDPAUX','_nv004150rm',0x148,0x188,True),
    ('OBJGPIO','_nv004223rm',0x160,0x1a8,True),
    ('Pmu','_nv004693rm',0x1e8,0x400,False),
    ('OBJHDACODEC','_nv004263rm',0x148,0x158,False),
    ('OBJSEC2','_nv004465rm',0x198,0x370,False),
    ('OBJTMR','_nv004486rm',0x148,0x148,False),
)
# DPAUX report candidate + binder, GPIO constructor entry + ConstructEngine
# body. The latter two are evidence targets, NOT claimed registration targets.
EXTRA = ('_nv005967rm','_nv006267rm','_nv029904rm')


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--object', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    a = p.parse_args()
    if not __debug__: p.error('assertions must be enabled')
    obj = a.object.resolve(strict=True)
    if digest(obj) != DIGEST: p.error('original object SHA256 mismatch')
    import rmapi_binary_emulator as original
    from elftools.elf.elffile import ELFFile
    original.ORIGINAL = obj
    blob = (original.ROOT/'analysis/closed-driver-580/first-open-spine.json').read_bytes()
    assert hashlib.sha256(blob).hexdigest() == SPINE_DIGEST
    report_blob = (original.ROOT/'reports/gv100-engine-hal-bindings.json').read_bytes()
    report = json.loads(report_blob)
    assert report['original_sha256'] == DIGEST
    assert report['chip_hal'] == '0x23' and report['rm_hal'] == 2
    assert report['selectors']['display_ip_index_at_creation'] == 20
    dp, = [c for c in report['classes'] if c['class_label'] == 'OBJDPAUX']
    assert dp['engine_object_offset_in_allocation'] == '0x0'
    assert dp['hal_slots']['0x188'] == {'function':'_nv026367rm','binder':'_nv005967rm'}
    spine = json.loads(blob)
    records = symbols(obj)
    e = original.Emulator()
    rows, _ = survey(e, original, obj, spine, records)
    candidates = [r for r in rows if r['state']=='registration_candidate']
    assert len(rows)==75 and len(candidates)==25
    assert not any(r['state']=='unresolved_metadata' for r in rows)
    by_name = {r['class_name']:r for r in candidates}
    assert len(by_name)==25 and set(by_name)=={r[0] for r in ROWS}
    with obj.open('rb') as f:
        elf = ELFFile(f)
        regions = [(base, base+int(elf.get_section_by_name(name)['sh_size']))
                   for name,base in original.BASES.items() if name in ('.rodata','.data')]
    def data(ptr, size):
        assert any(lo <= ptr and ptr+size <= hi for lo,hi in regions), (hex(ptr),size)
        return ptr

    def receiver_table(primary, row, displacement):
        if displacement == 0:
            return primary
        # Walk the original class list. Do not copy the primary table into
        # a non-primary subobject or choose a convenient fixture callback.
        klass = data(e.q(data(primary,0x18)),0x20)
        entries = data(e.q(klass+0x18),8)
        count = e.d(entries)
        assert count <= 128
        data(entries,8+8*count)
        candidates = set()
        for i in range(count):
            child = data(e.q(entries+8+8*i),0x18)
            if e.d(child+0x10) != displacement:
                continue
            child_class = data(e.q(child),0x20)
            if e.d(child_class+4) == int(row['class_id'],16):
                candidates.add(child)
        assert len(candidates)==1, (row['class_name'],hex(displacement),[hex(c) for c in sorted(candidates)])
        return next(iter(candidates))

    pmu_report, = [c for c in report['classes'] if c['class_vtable_rodata_offset']=='0x4dc8a20']
    assert pmu_report['engine_object_offset_in_allocation']=='0x8'
    targets = [select(records,n,None) for n in EXTRA]
    resolved = []
    counts = {'vtable':0,'report_seeded_object':0,'fixture_only_object':0}
    for name, thunk, adjustment, slot, object_slot in ROWS:
        row=by_name[name]
        assert row['register']['symbol']==thunk and int(row['interface_adjustment'],16)==adjustment
        assert row['multiple_matches']==1
        primary = data(original.BASES['.rodata']+int(row['metadata_rodata'],16),0x18)
        displacement=RECEIVER_OFFSETS.get(name,0)
        table=receiver_table(primary,row,displacement)
        root=e.allocate(0x800,fill=0xa5)
        receiver=root+displacement
        e.wq(root,primary)
        if displacement:
            assert e.call('_nv049082rm',root,int(row['class_id'],16))==receiver, name
            e.wq(receiver,table)
        interface=row['interface_table']
        interface_table=data(original.BASES[interface['section']]+int(interface['offset'],16),0x30)
        e.wq(root+adjustment,interface_table)
        assert e.call('_nv049082rm',root,0x2271cc)==root+adjustment, name
        entry=None
        if not object_slot:
            address=e.q(data(table+slot,8))
            entry=select(records,None,address-original.BASES['.text'])
            kind='vtable'
        elif name=='OBJDPAUX':
            assert row['metadata_rodata']==dp['class_vtable_rodata_offset']
            entry=select(records,dp['hal_slots']['0x188']['function'],None)
            address=original.BASES['.text']+entry[1]
            e.wq(receiver+slot,address)
            kind='report_seeded_object'
        else:
            # Unknown real GPIO pointer; exact original thunk still exercised
            # with a hooked fixture function, never treated as actual binding.
            address=e.address_of('_nv037835rm')
            e.wq(receiver+slot,address)
            kind='fixture_only_object'
        if entry is not None:
            targets.append(entry)
        assert address != e.address_of(thunk)
        # Verify forwarding of every integer register and two stack words,
        # exact return preservation, one lower call, and no fixture mutation.
        for pattern in (0x1234567800000000,0x8765432100000000):
            for result in (0,0x56,0xfedcba9876543210):
                args=[pattern+i for i in range(6)]
                args[1]=root+adjustment
                stack=(pattern+6,pattern+7)
                expected=list(args)
                expected[1]=expected[4]=receiver
                before=e.read(root,0x800)
                calls=[]
                def lower(values):
                    assert list(values)==expected, (name,values,expected)
                    assert (e.stack_argument(0),e.stack_argument(1))==stack
                    calls.append(1)
                    return result
                hook=e.install(address,lower)
                try:
                    assert e.call(thunk,*args,stack=stack)==result
                    assert calls==[1] and e.read(root,0x800)==before
                except Exception as error:
                    raise RuntimeError(f'{name} {thunk}: interface={adjustment:#x}, receiver={displacement:#x}, slot={slot:#x}, target={address:#x}, pattern={pattern:#x}, result={result:#x}') from error
                finally:
                    e.cpu.hook_del(hook)
                counts[kind]+=1
        resolved.append({'class':name,'thunk':thunk,'adjustment':hex(adjustment),
                         'receiver_offset':hex(displacement),'thunk_subtraction':hex(adjustment-displacement),
                         'receiver_table':{'section':next(n for n in ('.rodata','.data') if any(lo==original.BASES[n] and lo<=table<hi for lo,hi in regions)),
                                           'offset':hex(table-next(lo for lo,hi in regions if lo<=table<hi))},
                         'receiver_slot':hex(slot),'kind':kind,
                         'target':None if entry is None else
                         {'symbol':entry[0],'offset':hex(entry[1]),'size':entry[2]}})
    # Prioritize core registration bodies, keep discovery entries and report
    # every omission. Never silently loosen existing collection caps.
    chosen=[]; omitted=[]; seen=set(); code=0
    for target in targets:
        if target in seen: continue
        seen.add(target)
        if (len(chosen)>=MAX_BODIES or code+target[2]>MAX_CODE
                or any(x[0]==target[0] for x in chosen)):
            omitted.append({'symbol':target[0],'offset':hex(target[1]),'reason':'body bound'})
        else:
            chosen.append(target);code+=target[2]
    output,listings=collect(obj,[(name,offset) for name,offset,_ in chosen])
    kept=[];used=0
    for item in listings:
        filename=item['symbol']+'.txt'
        size=len(output[filename])
        if used+size>MAX_LISTINGS:
            del output[filename]
            omitted.append({'symbol':item['symbol'],'offset':item['offset'],'reason':'listing bound'})
        else:
            used+=size;kept.append(item)
    assert digest(obj)==DIGEST
    assert counts=={'vtable':138,'report_seeded_object':6,'fixture_only_object':6}
    meta={'passed':True,'original_sha256':DIGEST,'profile':'group-wait-intr-registration-dispatch',
          'spine_sha256':SPINE_DIGEST,'hal_report_sha256':hashlib.sha256(report_blob).hexdigest(),
          'cases':counts,'total_cases':sum(counts.values()),'rows':resolved,
          'functions':kept,'omitted':omitted,'extra_targets':list(EXTRA),
          'scope':'Original registration thunks on metadata/fixture roots; 23 static vtable targets (one Pmu subobject), DPAUX report-seeded candidate, GPIO unknown real slot; all lower calls intercepted, no registration execution, initialized graph, or GPU proof'}
    output['manifest.json']=(json.dumps(meta,indent=2)+'\n').encode()
    fd=os.open(a.output,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
    try:
        with os.fdopen(fd,'wb') as f,tarfile.open(fileobj=f,mode='w:gz') as archive:
            for name,data in output.items():
                info=tarfile.TarInfo(name);info.size=len(data);info.mode=0o600
                archive.addfile(info,io.BytesIO(data))
    except BaseException:
        a.output.unlink()
        raise
    print(json.dumps({k:v for k,v in meta.items() if k!='rows'},indent=2))


if __name__=='__main__':main()
