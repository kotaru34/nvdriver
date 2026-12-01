#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Collect bounded allocator helper listings from the pinned original ELF."""
import argparse
import hashlib
import io
import json
from pathlib import Path
import re
import subprocess
import tarfile

DIGEST = '5269a23ffba19a17fe16f076463e7ad4151254659441d1711bee6c6221ff6f4b'
TARGETS = ((None, 0xae3a0), ('_nv046774rm', 0xb0b50), ('_nv043272rm', None))
PROFILES = {
    'alloc-params': TARGETS,
    'bookkeeping': ((None, 0xae340), ('_nv043260rm', None), ('_nv043255rm', None),
                    ('_nv043273rm', None), ('_nv015317rm', None)),
    'descriptor-retirement': (('_nv043700rm', None), ('_nv013934rm', None)),
    'group-wait-counter': (('_nv040793rm', None),),
    # Direct group-wait wrapper, separate bring-up wrapper, previously
    # documented scoped dispatcher helpers and the fault-phase context helper.
    # Inclusion does not assert that every candidate is a direct callee.
    'group-wait-irq': (('_nv037739rm', None), ('_nv037737rm', None),
                       ('_nv013843rm', None), ('_nv013844rm', None),
                       ('_nv037731rm', None), ('_nv059477rm', None)),
    'group-wait-irq-lower': (('_nv037630rm', None), ('_nv054076rm', None),
                            ('_nv054075rm', None), ('_nv017882rm', None),
                            ('_nv017885rm', None), ('_nv037738rm', None),
                            (None, 0x799a20)),
    # Actual slot acquisition/release, lock/context predicate, timing
    # source, and the active branch of the fault-context getter.
    'group-wait-context': (('_nv059515rm', None), ('_nv059518rm', None),
                           ('_nv054098rm', None), ('_nv031390rm', None),
                           ('_nv049674rm', None), (None, 0xb680)),
    # Resolved direct callees of the context slot dispatcher, and the
    # actual lock-mask / current identity sources used by admission.
    'group-wait-context-leaves': ((None, 0xaf5a80), (None, 0xaf5c20),
                                  (None, 0xaf5cb0), (None, 0xaf5b10),
                                  ('_nv031391rm', None), ('_nv031420rm', None),
                                  ('_nv049648rm', None), ('_nv049647rm', None)),
    # Direct context/lock-state predicates and unresolved traversal providers.
    'group-wait-context-provider': (('_nv052749rm', None), ('_nv052751rm', None),
                                    ('_nv052698rm', None), ('_nv059479rm', None),
                                    ('_nv031447rm', None), ('_nv031408rm', None),
                                    ('_nv031335rm', None), ('_nv031550rm', None),
                                    ('_nv031549rm', None), (None, 0x799ac0)),
    # Remaining direct group-mask / thermal context / selected source25 helpers.
    'group-wait-aux-leaves': (('_nv031395rm', None), ('_nv054118rm', None),
                             ('_nv054119rm', None), ('_nv060498rm', None)),
    # Direct remaining group mask, thermal lock and source25 bodies.
    'group-wait-final-leaves': (('_nv031338rm', None), ('_nv052743rm', None),
                                ('_nv052747rm', None), ('_nv060504rm', None),
                                ('_nv060505rm', None)),
    # Direct source25 queue/status callback bodies; MMIO access is still
    # fixture-controlled. No raw image or GPU access.
    'group-wait-source25': (('_nv060500rm', None), ('_nv060502rm', None),
                            ('_nv060503rm', None), ('_nv060499rm', None),
                            ('_nv060501rm', None), ('_nv034325rm', None),
                            ('_nv049781rm', None), (None, 0xe5040)),
}


def digest(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def command(*args):
    return subprocess.run(args, check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, timeout=60).stdout


def symbols(obj):
    sections = command('readelf', '-SW', str(obj)).decode('ascii')
    ids = re.findall(r'^\s*\[\s*(\d+)\]\s+\.text\s+PROGBITS\s', sections, re.M)
    if len(ids) != 1:
        raise ValueError('expected one .text section')
    result = []
    for line in command('readelf', '-Ws', str(obj)).decode('ascii').splitlines():
        fields = line.split()
        if len(fields) != 8 or not fields[0].endswith(':') or fields[3] != 'FUNC' or fields[6] != ids[0]:
            continue
        value, size, name = int(fields[1], 16), int(fields[2], 0), fields[7]
        if size and re.fullmatch(r'_nv[0-9]+rm(?:\.cold)?', name):
            result.append((name, value, size))
    return result


def select(records, name, offset):
    found = sorted(set(r for r in records if (name is None or r[0] == name)
                       and (offset is None or r[1] == offset)))
    if len(found) != 1:
        raise ValueError(f'not one exact function for {name}, {offset}: {found}')
    return found[0]


def collect(obj, targets=TARGETS):
    records = symbols(obj)
    output, manifest = {}, []
    for requested, offset in targets:
        name, start, size = select(records, requested, offset)
        if size > 65536:
            raise ValueError(f'unexpectedly large symbol: {name}')
        data = command('objdump', '-drw', '--no-show-raw-insn', '-j', '.text',
                       f'--start-address={start:#x}', f'--stop-address={start + size:#x}', str(obj))
        if len(data) > 1024 * 1024 or not re.search(rb'^\s*' + f'{start:x}'.encode() + rb':', data, re.M):
            raise ValueError(f'missing or oversized disassembly: {name}')
        filename = name + '.txt'
        if filename in output:
            raise ValueError('duplicate output symbol')
        output[filename] = data
        manifest.append({'symbol': name, 'section': '.text', 'offset': hex(start), 'size': size,
                         'lines': len(data.splitlines()), 'sha256': hashlib.sha256(data).hexdigest()})
    return output, manifest


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--object', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--profile', choices=tuple(PROFILES), default='alloc-params')
    a = p.parse_args()
    obj = a.object.resolve(strict=True)
    if digest(obj) != DIGEST:
        p.error('original object SHA256 mismatch')
    try:
        output, records = collect(obj, PROFILES[a.profile])
        if digest(obj) != DIGEST:
            raise ValueError('original object changed during collection')
        manifest = {'original_sha256': DIGEST, 'profile': a.profile, 'functions': records,
                    'scope': 'Private static listings only; no native execution or GPU access'}
        output['manifest.json'] = (json.dumps(manifest, indent=2) + '\n').encode()
        # Exclusive create, private mode even with a permissive caller umask.
        import os
        fd = os.open(a.output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        try:
            with os.fdopen(fd, 'wb') as f, tarfile.open(fileobj=f, mode='w:gz') as t:
                for name, data in output.items():
                    info = tarfile.TarInfo(name)
                    info.size, info.mode = len(data), 0o600
                    t.addfile(info, io.BytesIO(data))
        except BaseException:
            a.output.unlink()
            raise
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        p.exit(2, f'ERROR: {e}\n')
    print(json.dumps(manifest, indent=2))


if __name__ == '__main__':
    main()
