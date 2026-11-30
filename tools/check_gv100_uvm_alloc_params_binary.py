#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Original lower UVM allocation wrappers, with explicit RM and bookkeeping fixtures."""
import argparse
import itertools
import json
from pathlib import Path
import struct

PAGES = (0, 0x1000, 0x10000, 0x20000, 0x200000, 0x20000000, 0x4000000000)
PAGE_ATTR = {0: (0, 0), 0x1000: (0x800000, 0), 0x10000: (0x1000000, 0),
             0x20000: (0x1000000, 0), 0x200000: (0x1800000, 0x100000),
             0x20000000: (0x1800000, 0x200000), 0x4000000000: (0x1800000, 0x300000)}
LENGTH, PA, VA, INITIAL = 0x4000, 0x800000, 0x400000, 0xdeadbeef
CLIENT, DEVICE, SUBDEVICE, VAS, PHYSICAL, VIRTUAL = 0xcafe, 0x100, 0x101, 0x102, 0x1234, 0x5678
FAIL = 0x51


def params(page, *, system=None, contiguous=False, down=False, persistent=False,
           unprotected=False, alignment=0):
    """Expected complete input block; offsets/constants from C030 disassembly."""
    block = bytearray(128)
    attr, attr2 = PAGE_ATTR[page]
    struct.pack_into('<Q', block, 0, 0xdeaf0004)
    struct.pack_into('<Q', block, 0x40, LENGTH)
    if system is None:
        flags = 0x8080100
        struct.pack_into('<Q', block, 0x48, alignment or 0x1000)
        struct.pack_into('<I', block, 0x6c, VAS)
    else:
        attr |= 0x22000000 if system else 0
        attr |= 0x10000000 if contiguous else 0
        attr2 |= 0x4000000 if unprotected else 0
        flags = (4 if down else 0) | (0x10000 if persistent and not system else 0)
    struct.pack_into('<I', block, 8, flags)
    struct.pack_into('<II', block, 0x18, attr, attr2)
    return bytes(block)


def run(e, base, stop):
    dev, session, vas, api, info, out = (e.allocate(n) for n in (0x128, 8, 0x90, 0x20, 0x30, 8))
    e.wq(dev + 0x40, session)
    e.wd(session, CLIENT)
    e.wd(dev + 0x10, DEVICE)
    e.wd(dev + 0x14, SUBDEVICE)
    e.wd(vas, VAS)
    e.wq(vas + 8, dev)
    e.wq(vas + 0x18, 0x1111)
    e.wq(vas + 0x70, 0x2222)
    e.wq(api, stop + 0x200)
    e.wq(api + 0x18, stop + 0x208)
    case, calls = {}, []

    def interface(a):
        assert a[0] == 1
        return api

    def alloc(a):
        assert a[0] == api and a[1] == CLIENT and e.d(a[3]) == 0
        assert e.stack_argument(0) == 128
        assert e.read(a[5], 128) == case['block'], ('parameter bytes', case, e.read(a[5], 128).hex())
        assert (a[2], a[4]) == case['parent_class']
        calls.append('alloc')
        e.wd(a[3], case['handle'])
        e.wq(a[5] + 0x50, case['address'])
        return FAIL if case['failure'] == 'alloc' else 0

    def free(a):
        assert tuple(a[:3]) == (api, CLIENT, case['handle'])
        calls.append('free')
        return 0

    def descriptor(a):
        assert a[0] == 0x58
        calls.append('descriptor')
        if case['failure'] == 'descriptor':
            return 0
        case['descriptor'] = e.allocate(0x58)
        return case['descriptor']

    def dispose(a):
        assert a[0] == case['descriptor']
        calls.append('dispose')
        return 0

    def lock(op):
        def hook(a):
            assert a[0] in (0x1111, 0x2222)
            calls.append((op, a[0]))
            return 0
        return hook

    def track(a):
        d = case['descriptor']
        assert tuple(a[:3]) == (vas + 0x10, VA, d)
        assert (e.q(d + 0x38), e.d(d + 0x40), e.q(d + 0x48), e.d(d + 0x50)) == (VA, VIRTUAL, LENGTH, PHYSICAL)
        calls.append('track')
        return FAIL if case['failure'] == 'track' else 0

    def record(a):
        assert tuple(a[:2]) == (vas + 0x50, PHYSICAL)
        assert (e.d(a[2]), e.d(a[2] + 4), e.b(a[2] + 8)) == (PHYSICAL, DEVICE, 0)
        calls.append('record')
        return 0

    hooks = {'_nv054239rm': interface, stop + 0x200: alloc, stop + 0x208: free,
             '_nv052687rm': descriptor, '_nv052701rm': dispose,
             '_nv052729rm': lock('lock'), '_nv052735rm': lock('unlock'),
             base + 0xae340: track, '_nv043260rm': record,
             '_nv047869rm': lambda a: 0, '_nv046747rm': lambda a: 0}
    installed = [e.install(k, v) for k, v in hooks.items()]
    try:
        physical_cases = virtual_cases = 0
        for system, page, contiguous, down, persistent, unprotected, failure in itertools.product(
                (0, 1), PAGES, (0, 1), (0, 1), (0, 1), (0, 1), (None, 'alloc')):
            case.clear()
            case.update(block=params(page, system=system, contiguous=contiguous, down=down,
                                     persistent=persistent, unprotected=unprotected),
                        parent_class=(DEVICE, 0x3e) if system else (SUBDEVICE, 0x40),
                        handle=PHYSICAL, address=PA, failure=failure)
            calls.clear()
            e.write(info, bytes(0x30))
            e.wq(info, INITIAL)
            e.wq(info + 8, page)
            e.wq(info + 0x10, 0x2000)
            e.wb(info + 0x18, contiguous)
            e.wb(info + 0x19, down)
            e.wb(info + 0x1a, persistent)
            e.wb(info + 0x20, unprotected)
            e.wq(out, INITIAL)
            status = e.call('_nv046773rm', dev, system, LENGTH, out, info) & 0xffffffff
            assert status == (FAIL if failure else 0), (case, status)
            assert calls == (['alloc', 'free'] if failure else ['alloc']), calls
            assert e.d(info + 0x1c) == (0 if failure else PHYSICAL)
            expected = PA if contiguous and not failure else INITIAL
            assert e.q(out) == expected and e.q(info) == expected
            physical_cases += 1
        for page, alignment, failure in itertools.product(PAGES, (0, 0x2000), (None, 'descriptor', 'alloc', 'track')):
            case.clear()
            case.update(block=params(page, alignment=alignment), parent_class=(DEVICE, 0x50a0),
                        handle=VIRTUAL, address=VA, failure=failure)
            calls.clear()
            e.write(info, bytes(0x30))
            e.wq(info, page)
            e.wq(info + 8, alignment)
            e.wq(out, INITIAL)
            status = e.call('_nv046774rm', vas, LENGTH, out, PHYSICAL, info) & 0xffffffff
            assert status == (FAIL if failure else 0), (case, status)
            expected = ['descriptor']
            if failure != 'descriptor':
                expected += ['alloc']
                if failure != 'alloc':
                    expected += [('lock', 0x1111), 'track', ('unlock', 0x1111),
                                 ('lock', 0x2222), 'record', ('unlock', 0x2222)]
                if failure:
                    expected += ['free', 'dispose']
            assert calls == expected, (case, calls)
            assert e.q(out) == (INITIAL if failure else VA)
            virtual_cases += 1
        return physical_cases, virtual_cases
    finally:
        for h in installed:
            e.cpu.hook_del(h)
        for k in hooks:
            if isinstance(k, str):
                e.handlers.pop(k)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--object', type=Path, required=True)
    a = p.parse_args()
    if not __debug__:
        p.error('assertions must be enabled')
    import rmapi_binary_emulator as original
    original.ORIGINAL = a.object.resolve(strict=True)
    e = original.Emulator()
    base = original.BASES['.text']
    for name, offset in (('_nv046773rm', 0xae3a0), ('_nv046774rm', 0xb0b50)):
        assert e.by_name[name] == base + offset
    physical, virtual = run(e, base, original.STOP)
    print(json.dumps({'passed': True, 'original_sha256': original.DIGEST,
                      'physical_cases': physical, 'virtual_cases': virtual,
                      'scope': 'Original lower wrapper instructions; RM/descriptor/lock fixtures, no GPU ownership proof'}, indent=2))


if __name__ == '__main__':
    main()
