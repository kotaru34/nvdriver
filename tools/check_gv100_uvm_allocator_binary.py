#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Execute selected original 580.178.04 allocator helpers in the existing emulator.

Only wrapper control flow is tested. Physical/virtual/map/free callees are
explicit fixtures; no real memory ownership, GPU or scheduler is emulated.
"""
import argparse
import itertools
import json
from pathlib import Path


def check_predicate(e):
    gpu, dev, vas, tsg, ch = (e.allocate(n) for n in (0x58, 0x128, 0x90, 0x10, 0x90))
    e.wq(dev, gpu)
    e.wq(vas + 8, dev)
    e.wq(tsg + 8, vas)
    e.wq(ch, tsg)
    count = 0
    for arch, link, zero_fb, fifo, put in itertools.product(
            (0x140, 0x17f, 0x180, 0x190, 0x191, 0x200), range(4), range(2), range(3), range(3)):
        e.wd(gpu + 0x54, arch)
        e.wd(dev + 0x124, link)
        e.wb(dev + 0x58, zero_fb)
        e.wd(ch + 0x78, fifo)
        e.wd(ch + 0x7c, put)
        expected = link <= 2 and zero_fb == 0 and put == 1 and (
            arch <= 0x17f or arch == 0x190 or fifo == 2)
        actual = e.call('_nv019353rm', ch) & 0xff  # NvBool, not all of EAX
        assert actual == expected, ('predicate', arch, link, zero_fb, fifo, put, actual)
        count += 1
    return count


def check_release(e):
    dev, vas = e.allocate(0x128), e.allocate(0x90)
    e.wq(vas + 8, dev)
    e.wd(dev + 0x124, 2)
    e.wb(dev + 0x58, 0)
    calls = []

    def record(name):
        def hook(a):
            assert a[0] == vas
            calls.append((name, a[1]))
            return 0
        return hook

    hooks = [e.install('_nv046837rm', record('cpu_unmap')),
             e.install('_nv046838rm', record('memory_free'))]
    try:
        count = 0
        # Include partial pointer states to exercise branches, not as valid retain states.
        for refs, cpu, gpu in itertools.product((1, 2), (0, 0x71000000), (0, 0x200000)):
            calls.clear()
            e.wq(vas + 0x78, refs)
            e.wq(vas + 0x80, gpu)
            e.wq(vas + 0x88, cpu)
            e.call('_nv046868rm', vas)
            expected = []
            if refs == 1:
                if cpu:
                    expected.append(('cpu_unmap', cpu))
                if gpu:
                    expected.append(('memory_free', gpu))
            assert calls == expected, ('release calls', refs, cpu, gpu, calls)
            assert e.q(vas + 0x78) == refs - 1
            assert e.q(vas + 0x80) == (gpu if refs > 1 else 0)
            assert e.q(vas + 0x88) == (cpu if refs > 1 else 0)
            count += 1
        return count
    finally:
        for hook in hooks:
            e.cpu.hook_del(hook)
        for name in ('_nv046837rm', '_nv046838rm'):
            e.handlers.pop(name)


def check_allocator(e, text_base, stop):
    vas, dev, session, api, info, out = (e.allocate(n) for n in (0x90, 0x128, 8, 0x20, 0x80, 8))
    e.wq(vas + 8, dev)
    e.wq(dev + 0x40, session)
    e.wd(session, 0xcafe)
    e.wq(api + 0x18, stop + 0x200)
    calls = []
    case = {}
    length, page, align, handle, va = 0x4000, 0x1000, 0x2000, 0x1234, 0x400000
    sentinel = 0xdeadbeef

    def interface(a):
        assert a[0] & 0xffffffff == 1
        return api

    def physical(a):
        assert (a[0], a[1] & 0xff, a[2], a[4]) == (dev, case['sys'], length, info)
        calls.append('physical')
        if case['fail'] == 'physical':
            return 0x51
        e.wq(a[3], 0x800000)
        e.wq(info + 8, page)
        e.wq(info + 0x10, align)
        e.wd(info + 0x1c, handle)
        return 0

    def virtual(a):
        assert (a[0], a[1], a[3] & 0xffffffff) == (vas, length, handle)
        assert (e.q(a[4]), e.q(a[4] + 8)) == (page, align)
        calls.append('virtual')
        if case['fail'] == 'virtual':
            return 0x51
        e.wq(a[2], va)
        return 0

    def mapping(a):
        assert tuple(a[:5]) == (vas, va, length, page, out)
        assert a[5] & 0xff == case['flags']
        calls.append('map')
        if case['fail'] == 'map':
            return 0x51
        e.wq(out, va)
        return 0

    def free_virtual(a):
        assert tuple(a[:2]) == (vas, va)
        calls.append('free_virtual')
        return 0

    def free_physical(a):
        assert (a[0], a[1] & 0xffffffff, a[2] & 0xffffffff) == (api, 0xcafe, handle)
        calls.append('free_physical')
        return 0

    hooks = [e.install('_nv054239rm', interface),
             e.install(text_base + 0xae3a0, physical),
             e.install('_nv046774rm', virtual),
             e.install('_nv046831rm', mapping),
             e.install('_nv046809rm', free_virtual),
             e.install(stop + 0x200, free_physical)]
    paths = {None: ['physical', 'virtual', 'map'],
             'physical': ['physical'],
             'virtual': ['physical', 'virtual', 'free_physical'],
             'map': ['physical', 'virtual', 'map', 'free_virtual', 'free_physical']}
    try:
        count = 0
        for system, flags, failure in itertools.product((0, 1), (0, 1), paths):
            case.update(sys=system, flags=flags, fail=failure)
            calls.clear()
            e.write(info, bytes(0x80))
            e.wq(out, sentinel)
            status = e.call('_nv046824rm', vas, system, length, out, flags, info) & 0xffffffff
            assert status == (0 if failure is None else 0x51), (case, status)
            assert calls == paths[failure], (case, calls)
            assert e.q(out) == (va if failure is None else sentinel), (case, 'output')
            count += 1
        return count
    finally:
        for hook in hooks:
            e.cpu.hook_del(hook)
        for name in ('_nv054239rm', '_nv046774rm', '_nv046831rm', '_nv046809rm'):
            e.handlers.pop(name)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--object', type=Path, required=True)
    args = p.parse_args()
    if not __debug__:
        p.error('assertions must be enabled')
    import rmapi_binary_emulator as original
    original.ORIGINAL = args.object.resolve(strict=True)
    e = original.Emulator()  # existing loader verifies pinned original SHA256
    base = original.BASES['.text']
    for name, offset in (('_nv019353rm', 0xb2870), ('_nv046868rm', 0xb73a0),
                         ('_nv046824rm', 0xb1f30), ('_nv046774rm', 0xb0b50),
                         ('_nv046831rm', 0xb1d30), ('_nv046809rm', 0xb1040)):
        assert e.by_name[name] == base + offset, (name, 'symbol mismatch')
    result = {'predicate_cases': check_predicate(e), 'release_cases': check_release(e),
              'allocator_cases': check_allocator(e, base, original.STOP)}
    print(json.dumps({'passed': True, 'original_sha256': original.DIGEST, **result,
                      'scope': 'Original wrapper instruction emulation; fixture callees, no GPU or memory ownership proof'}, indent=2))


if __name__ == '__main__':
    main()
