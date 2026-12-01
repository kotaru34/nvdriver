#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Discover IntrService cast/registration candidates from original class metadata.

Uses the pinned ELF, original cast instructions and the existing GV100
first-open spine. Objects are small CPU fixtures containing the actual
primary class table pointer, not original constructed GPU children.
No registration callback is executed. No raw image or GPU access.
"""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import tarfile

from collect_gv100_allocator_evidence import DIGEST, collect, digest, select, symbols

SERVICE = 0x2271cc
MAX_CLASSES = 128
MAX_INTERFACES = 128
MAX_BODIES = 32
MAX_CODE = 65536
MAX_LISTINGS = 1024 * 1024
LOWER = ('_nv060463rm', '_nv027520rm', '_nv027613rm', '_nv040792rm',
         '_nv037569rm', '_nv037747rm', '_nv060515rm', '_nv037550rm')


def survey(e, original, obj, spine, records):
    from elftools.elf.elffile import ELFFile
    with obj.open('rb') as f:
        elf = ELFFile(f)
        regions = [(base, base + int(elf.get_section_by_name(name)['sh_size']))
                   for name, base in original.BASES.items() if name in ('.rodata', '.data')]
    def data(ptr, size):
        if not any(start <= ptr and ptr + size <= end for start, end in regions):
            raise ValueError(f'not a bounded relocated data pointer: {ptr:#x}, {size:#x}')
        return ptr
    def klass(table):
        return data(e.q(data(table, 0x18)), 0x20)
    def matches(table, cls):
        root = klass(table)
        if e.d(root + 4) == cls:
            return [(table, 0)]
        entries = data(e.q(root + 0x18), 8)
        count = e.d(entries)
        if count > MAX_INTERFACES:
            raise ValueError('class interface count exceeds bound')
        data(entries, 8 + 8*count)
        found = []
        for i in range(count):
            child = e.q(entries + 8 + 8*i)
            if e.d(klass(child) + 4) == cls:
                found.append((child, e.d(child + 0x10)))
        return found

    def identity(address):
        offset = address - original.BASES['.text']
        found = sorted(set((name, at, size) for name, at, size in records if at == offset))
        if len(found) == 1:
            return {'symbol': found[0][0], 'offset': hex(offset), 'size': found[0][2]}
        return {'offset_candidate': hex(offset), 'exact_function': False}

    children = [c for c in spine['children'] if c['gv100_instances'] > 0]
    if len(children) > MAX_CLASSES or not children:
        raise ValueError('unexpected declared child count')
    result, registrations = [], set()
    for c in children:
        row = dict(class_id=hex(c['class_id']), class_name=c['name'],
                   gpu_offset=hex(c['gpu_offset']), declared_instances=c['gv100_instances'],
                   metadata_rodata=c.get('metadata_rodata'))
        # Do not silently classify mismatched/unknown metadata as an absent interface.
        try:
            root_table = data(original.BASES['.rodata'] + int(c['metadata_rodata'],16),0x18)
            root_class = klass(root_table)
            row['metadata_class_id'] = hex(e.d(root_class+4))
            if e.d(root_table+0x10) != 0:
                raise ValueError('metadata is not a primary table')
            # Some nominal classes have a derived implementation. Establish
            # that the actual metadata is at least castable to the nominal class.
            nominal = matches(root_table,c['class_id'])
            if not nominal:
                raise ValueError('metadata not castable to declared class')
            found = matches(root_table,SERVICE)
            root = e.allocate(0x20)
            e.wq(root,root_table)
            # Original cast walks these exact relocated tables. Only the
            # fixture root word is dereferenced; no returned interface is called.
            cast = e.call('_nv049082rm',root,SERVICE)
            expected = root + found[0][1] if found else 0
            if cast != expected:
                raise ValueError('original cast differs from metadata walk')
            row['cast_verified'] = True
            if not found:
                row['state'] = 'absent_in_declared_metadata'
            else:
                table,adjust = found[0]
                data(table,0x30)
                row.update(state='registration_candidate',interface_adjustment=hex(adjust),
                           interface_table=next({'section':name,'offset':hex(table-base)}
                                                for name,base in original.BASES.items()
                                                if name in ('.rodata','.data') and any(start==base and start<=table<end for start,end in regions)),
                           multiple_matches=len(found),
                           register=identity(e.q(table+0x18)),
                           admit_candidate=identity(e.q(table+0x20)),
                           service_candidate=identity(e.q(table+0x28)))
                reg=row['register']
                if reg.get('symbol'):
                    registrations.add((reg['symbol'],int(reg['offset'],16),reg['size']))
        except (ValueError,TypeError,KeyError) as error:
            row.update(state='unresolved_metadata',reason=str(error))
        result.append(row)
    return result,registrations


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--object',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--registration-only', action='store_true',
                        help='collect exact registration targets separately; fail rather than omit any')
    args=parser.parse_args()
    if not __debug__:parser.error('assertions must be enabled')
    obj=args.object.resolve(strict=True)
    if digest(obj)!=DIGEST:parser.error('original object SHA256 mismatch')
    import rmapi_binary_emulator as original
    original.ORIGINAL=obj
    source=original.ROOT/'analysis/closed-driver-580/first-open-spine.json'
    blob=source.read_bytes()
    spine=json.loads(blob)
    records=symbols(obj)
    e=original.Emulator()
    rows,registration=survey(e,original,obj,spine,records)
    mandatory=[select(records,name,None) for name in LOWER]
    def bounded(entries):
        return (len(entries)<=MAX_BODIES and sum(size for _,_,size in entries)<=MAX_CODE
                and len({name for name,_,_ in entries})==len(entries))
    if not bounded(mandatory):parser.error('mandatory lower body limit exceeded')
    if args.registration_only:
        candidates=[row for row in rows if row['state']=='registration_candidate']
        if (not candidates or any(row['state']=='unresolved_metadata' for row in rows)
                or any(not row['register'].get('symbol') for row in candidates)):
            parser.error('registration-only requires resolved metadata and exact registration symbols')
        combined=sorted(registration,key=lambda x:(x[1],x[0]))
        if not combined or not bounded(combined):
            parser.error('registration-only body limit exceeded; partition targets explicitly')
        selection='registration bodies only; all exact declared registration targets'
    else:
        combined=sorted(set(mandatory)|registration,key=lambda x:(x[1],x[0]))
        selection='lower and registration bodies'
    if not bounded(combined):
        combined=mandatory
        selection='lower bodies only; registration body limits exceeded'
    output,listings=collect(obj,[(name,offset) for name,offset,_ in combined])
    if sum(map(len,output.values()))>MAX_LISTINGS:
        if args.registration_only:parser.error('registration-only listing limit exceeded')
        output,listings=collect(obj,[(name,offset) for name,offset,_ in mandatory])
        if sum(map(len,output.values()))>MAX_LISTINGS:parser.error('mandatory listing limit exceeded')
        selection='lower bodies only; combined listing limit exceeded'
    if digest(obj)!=DIGEST:parser.error('original object changed during collection')
    counts={state:sum(row['state']==state for row in rows) for state in
            ('registration_candidate','absent_in_declared_metadata','unresolved_metadata')}
    metadata={'original_sha256':DIGEST,'profile':('group-wait-intr-registration-bodies' if args.registration_only else 'group-wait-intr-service-casts'),
              'spine_sha256':hashlib.sha256(blob).hexdigest(),
              'declared_classes':len(rows),'counts':counts,
              'registration_targets':len(registration),'rows':rows,
              'mandatory_targets':([] if args.registration_only else list(LOWER)),
              'body_selection':selection,'functions':listings,
              'scope':'Original cast on metadata-backed fixture roots; declared class registration candidates and bounded static listings, no constructed GPU children, registration execution or GPU access'}
    output['manifest.json']=(json.dumps(metadata,indent=2)+'\n').encode()
    fd=os.open(args.output,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
    try:
        with os.fdopen(fd,'wb') as f,tarfile.open(fileobj=f,mode='w:gz') as archive:
            for name,data in output.items():
                info=tarfile.TarInfo(name);info.size=len(data);info.mode=0o600
                archive.addfile(info,io.BytesIO(data))
    except BaseException:
        args.output.unlink()
        raise
    print(json.dumps({key:value for key,value in metadata.items() if key!='rows'},indent=2))


if __name__=='__main__':main()
