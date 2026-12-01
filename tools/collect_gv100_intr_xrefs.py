#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Bounded private ELF cross-references for the selected GV100 Intr graph.

Relocation sites are candidate references, not proof of a HAL assignment.
No native execution, kernel access, whole-object export or GPU access.
"""
import argparse
import bisect
import io
import json
import os
from pathlib import Path
import struct
import subprocess
import tarfile

from collect_gv100_allocator_evidence import DIGEST, collect, digest, select, symbols

ANCHORS = ('_nv037657rm', '_nv037647rm', '_nv037665rm',
           '_nv037672rm', '_nv037628rm', '_nv037659rm')
# C067 recovered selector pair. Prioritize direct selected callbacks and
# actual binder/stage caller references, not the other profiles.
SELECTED_ANCHORS = ('_nv005896rm', '_nv037777rm', '_nv037522rm')
SELECTED_TARGETS = (
    ('_nv037770rm', None), ('_nv030645rm', None),
    ('_nv037553rm', None), (None, 0xc47cf0), (None, 0xc47c40),
    (None, 0xc4aae0), (None, 0xc4a9f0), (None, 0xc47c90),
    ('_nv037760rm', None), ('_nv037753rm', None),
    (None, 0xc47cc0), (None, 0xc4aa10),
)
# Follow actual Intr constructor and its selected property/cast and
# remaining augment/thermal bodies. No repeat of C068 mandatory bodies.
CONSTRUCTOR_ANCHORS = ('_nv006534rm',)
CONSTRUCTOR_TARGETS = (
    ('_nv049082rm', None), ('_nv005245rm', None), ('_nv049086rm', None),
    ('_nv005787rm', None), (None, 0xc4a490),
    ('_nv037552rm', None), ('_nv037568rm', None), (None, 0x7a07f0),
)
MAX_SITES = 512
MAX_BODIES = 32
MAX_CODE = 65536
MAX_LISTINGS = 1024 * 1024


def offsets(kind, value, addend, section):
    """Candidate target offsets; PC-relative bias is explicitly heuristic."""
    if kind in (1, 10, 11):
        return [(value + addend, 0)]
    if kind in (2, 4):
        # x86 RIP following disp32, with possible trailing immediate.
        # Data-relative table expressions may instead have no PC bias.
        return [(value + addend + bias, bias)
                for bias in ((4, 8) if section == '.text' else (0, 4, 8))]
    return []


def enclosing(starts, at_start, site):
    pos = bisect.bisect_right(starts, site) - 1
    if pos < 0:
        return None
    start = starts[pos]
    # Choose a deterministic alias only when their extents agree.
    # Do not invent a function boundary.
    candidates = [(name, size) for name, size in at_start[start]
                  if site < start + size]
    if not candidates or len({size for _, size in candidates}) != 1:
        return None
    name, size = sorted(candidates, key=lambda x: (x[0].endswith('.cold'), x[0]))[0]
    return (name, start, size)


def references(obj, records, anchor_names=ANCHORS, include_direct=False):
    from elftools.elf.elffile import ELFFile

    anchors = {name: select(records, name, None)[1] for name in anchor_names}
    by_offset = {}
    for name, address in anchors.items():
        by_offset.setdefault(address, []).append(name)
    at_start = {}
    for name, address, size in records:
        at_start.setdefault(address, []).append((name, size))
    starts = sorted(at_start)

    sites, address_bodies, direct_bodies = [], set(), set()
    with obj.open('rb') as stream:
        elf = ELFFile(stream)
        if elf.elfclass != 64 or not elf.little_endian or elf['e_type'] != 'ET_REL' or elf['e_machine'] != 'EM_X86_64':
            raise ValueError('unexpected ELF format')
        index = {section.name: i for i, section in enumerate(elf.iter_sections())}
        table = elf.get_section_by_name('.symtab').data()
        strings = elf.get_section_by_name('.strtab').data()
        syms = []
        for off, info, other, sec, value, size in struct.iter_unpack('<IBBHQQ', table):
            end = strings.index(b'\0', off)
            syms.append((strings[off:end].decode('ascii'), sec, value))

        for section in ('.text', '.data', '.rodata'):
            target_section = elf.get_section_by_name(section)
            reloc = elf.get_section_by_name('.rela' + section)
            if int(reloc['sh_info']) != index[section] or int(reloc['sh_link']) != index['.symtab']:
                raise ValueError('unexpected relocation association')
            code = target_section.data() if section == '.text' else None
            extent = int(target_section['sh_size'])
            for site, info, addend in struct.iter_unpack('<QQq', reloc.data()):
                kind, sym_index = info & 0xffffffff, info >> 32
                name, sec, value = syms[sym_index]
                if sec != index['.text']:
                    continue
                matches = {}
                for candidate, bias in offsets(kind, value, addend, section):
                    for anchor in by_offset.get(candidate, ()):
                        matches.setdefault(anchor, []).append(bias)
                # Retain exact named-symbol references even when addends
                # don't resolve to a candidate entry; disclose the ambiguity.
                if name in anchors:
                    matches.setdefault(name, [])
                if not matches:
                    continue
                width = 8 if kind == 1 else 4
                if site + width > extent:
                    raise ValueError('relocation outside section')
                owner = enclosing(starts, at_start, site) if code is not None else None
                direct = (code is not None and kind in (2, 4)
                          and site > 0 and code[site - 1] in (0xe8, 0xe9))
                for anchor, biases in sorted(matches.items()):
                    sites.append({
                        'anchor': anchor, 'section': section, 'site': hex(site),
                        'relocation_type': kind, 'symbol': name,
                        'symbol_offset': hex(value), 'addend': addend,
                        'candidate_pc_biases': biases,
                        'classification': ('direct_branch_candidate' if direct else
                                           'address_or_other_candidate' if code is not None else
                                           'data_reference_candidate'),
                        'enclosing': (dict(symbol=owner[0], offset=hex(owner[1]), size=owner[2])
                                      if owner else None),
                    })
                    if len(sites) > MAX_SITES:
                        raise ValueError('cross-reference limit exceeded; narrow anchors')
                    if owner:
                        (direct_bodies if direct else address_bodies).add(owner)
    # Address-bearing candidates are more relevant to object construction
    # than calls to a wrapper. Keep ALL sites even when bodies are omitted.
    chosen = (address_bodies | direct_bodies) if include_direct else (address_bodies if address_bodies else direct_bodies)
    bodies = sorted(chosen, key=lambda x: (x[1], x[0]))
    selection = ('address and direct candidates' if include_direct else
                 'address candidates' if address_bodies else 'direct candidates (no address candidates)')
    code_bytes = sum(size for _, _, size in bodies)
    if len(bodies) > MAX_BODIES or code_bytes > MAX_CODE:
        return anchors, sites, [], selection + '; body limits exceeded, metadata only'
    if len({name for name, _, _ in bodies}) != len(bodies):
        return anchors, sites, [], selection + '; duplicate body names, metadata only'
    return anchors, sites, bodies, selection


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--object', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--profile', choices=('group-wait-intr-xrefs', 'group-wait-intr-selected', 'group-wait-intr-constructor'),
                        default='group-wait-intr-xrefs')
    a = parser.parse_args()
    obj = a.object.resolve(strict=True)
    if digest(obj) != DIGEST:
        parser.error('original object SHA256 mismatch')
    try:
        records = symbols(obj)
        selected = a.profile == 'group-wait-intr-selected'
        constructor = a.profile == 'group-wait-intr-constructor'
        names = CONSTRUCTOR_ANCHORS if constructor else SELECTED_ANCHORS if selected else ANCHORS
        targets = CONSTRUCTOR_TARGETS if constructor else SELECTED_TARGETS if selected else ()
        anchors, sites, bodies, selection = references(
            obj, records, names, include_direct=selected or constructor)
        mandatory = [select(records, name, offset) for name, offset in targets]
        if len(set(mandatory)) != len(mandatory):
            raise ValueError('duplicate mandatory target')
        def bounded(rows):
            return (len(rows) <= MAX_BODIES and sum(size for _, _, size in rows) <= MAX_CODE
                    and len({name for name, _, _ in rows}) == len(rows))
        if not bounded(mandatory):
            raise ValueError('selected target limits exceeded')
        combined = sorted(set(mandatory) | set(bodies), key=lambda x: (x[1], x[0]))
        if not bounded(combined):
            combined = mandatory
            selection += '; combined limits exceeded, selected bodies only'
        output, listings = collect(obj, [(name, offset) for name, offset, _ in combined]) if combined else ({}, [])
        if sum(map(len, output.values())) > MAX_LISTINGS:
            if mandatory:
                output, listings = collect(obj, [(name, offset) for name, offset, _ in mandatory])
                if sum(map(len, output.values())) > MAX_LISTINGS:
                    raise ValueError('selected listing limit exceeded')
                selection += '; listing limit exceeded, selected bodies only'
            else:
                output, listings = {}, []
                selection += '; listing limit exceeded, metadata only'
        if digest(obj) != DIGEST:
            raise ValueError('original object changed during collection')
        metadata = {
            'original_sha256': DIGEST, 'profile': a.profile,
            'mandatory_targets': [name for name, _, _ in mandatory],
            'anchors': {name: hex(offset) for name, offset in anchors.items()},
            'sites': sites,
            'body_selection': selection,
            'functions': listings,
            'scope': 'Private static relocation candidates and bounded enclosing listings; no verified HAL binding, native execution or GPU access',
        }
        output['manifest.json'] = (json.dumps(metadata, indent=2) + '\n').encode()
        fd = os.open(a.output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        try:
            with os.fdopen(fd, 'wb') as f, tarfile.open(fileobj=f, mode='w:gz') as archive:
                for name, data in output.items():
                    info = tarfile.TarInfo(name)
                    info.size, info.mode = len(data), 0o600
                    archive.addfile(info, io.BytesIO(data))
        except BaseException:
            a.output.unlink()
            raise
    except (OSError, ValueError, ImportError, subprocess.SubprocessError) as error:
        parser.exit(2, f'ERROR: {error}\n')

    # Do not dump every site to the terminal. The private archive contains
    # the complete bounded manifest even when no bodies were collected.
    print(json.dumps({
        'original_sha256': DIGEST, 'profile': metadata['profile'],
        'anchors': metadata['anchors'],
        'site_count': len(sites),
        'sites_per_anchor': {name: sum(site['anchor'] == name for site in sites)
                             for name in anchors},
        'body_selection': selection,
        'mandatory_targets': metadata['mandatory_targets'],
        'functions': listings,
        'scope': metadata['scope'],
    }, indent=2))


if __name__ == '__main__':
    main()
