#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Pinned original memdesc early-free and zero-reference finalizer; fixture callbacks."""
import argparse
import gc
import itertools
import json
from pathlib import Path


SIZE = 0x200
FLAGS, ALLOCATED, DEFERRED, ADDRESS_SPACE = 0x8, 0x6c, 0x6d, 0x70
SUBDEVICES, REFERENCES, CALLBACKS = 0x90, 0x94, 0xc8
PARENT, CHILDREN, STANDBY, IOMMU = 0xd0, 0xd8, 0xe8, 0x110
PREALLOCATED = 8


def early_cases():
    # Exclude the last-allocation release path (requires real backing providers).
    return [(refs, allocated) for refs, allocated in itertools.product(range(4), range(4))
            if allocated != 1 or refs > 1]


def final_cases():
    return itertools.product(('clean', 'deferred', 'unfreed'), (False, True),
                             ('none', 'retained', 'last'), (False, True), (False, True))


def initialize(e, address, refs=0, allocated=0):
    e.write(address, bytes(SIZE))
    e.wd(address + SUBDEVICES, 1)
    e.wd(address + REFERENCES, refs)
    e.wb(address + ALLOCATED, allocated)
    e.wd(address + ADDRESS_SPACE, 2)


def run(e, stop, phase):
    assert phase in ('early', 'final')
    md, parent, node1, node2, cb1, cb2, private, aux1, aux2, aux3 = (
        e.allocate(SIZE) for _ in range(10))
    gpu, obj1, obj2 = 0x1111, 0x2222, 0x3333
    events = []

    def unexpected(a):
        raise AssertionError(('unexpected diagnostic or free', a))

    def install(hooks):
        return [(key, e.install(key, fn)) for key, fn in hooks.items()]

    def remove(hooks):
        for key, hook in hooks:
            e.cpu.hook_del(hook)
            if isinstance(key, str):
                e.handlers.pop(key)

    if phase == 'early':
        hooks = install({'_nv047869rm': unexpected, '_nv046745rm': unexpected,
                         '_nv052701rm': unexpected, '_nv038596rm': unexpected})
        try:
            e.call('_nv043704rm', 0)
            n_early = 1
            for refs, allocated in early_cases():
                initialize(e, md, refs, allocated)
                before = bytearray(e.read(md, SIZE))
                if refs > 1 and allocated == 1:
                    before[DEFERRED] = 1
                elif allocated:
                    before[ALLOCATED] = allocated - 1
                e.call('_nv043704rm', md)
                assert e.read(md, SIZE) == bytes(before), (refs, allocated)
                n_early += 1
        finally:
            remove(hooks)
        return n_early, 0

    # The finalizer is entered with RefCount already zero. Lower backing free,
    # host disposal and IOMMU/callback implementations are explicit fixtures.
    def free(a):
        assert a[0] == md and e.d(md + REFERENCES) == 0
        events.append(('backing', md))
        e.wb(md + ALLOCATED, 0)
        return 0

    def dispose(a):
        if a[0]:
            events.append(('dispose', a[0]))
        return 0

    def iommu(a):
        assert a[0] in (node1, node2)
        events.append(('iommu', a[0]))
        return 0

    def private_release(a):
        assert a[0] == md
        events.append(('private', md))
        return 0

    def callback(a):
        assert a[0] == gpu and a[1] in (obj1, obj2) and a[2] == md
        events.append(('callback', a[1]))
        return 0

    def diagnostic(a):
        # Accept only the two expected unfreed-descriptor log sites.
        assert a[1] in (0x2974000, 0x2980000), ('unexpected diagnostic', a)
        events.append(('diagnostic', a[1]))
        return 0

    hooks = install({'_nv043704rm': free, '_nv052701rm': dispose,
                     '_nv038596rm': iommu, '_nv047869rm': diagnostic,
                     '_nv046745rm': unexpected, stop + 0x200: private_release,
                     stop + 0x208: callback})
    try:
        n_final = 0
        for mode, preallocated, relation, callbacks, mapping in final_cases():
            events.clear()
            initialize(e, md, allocated=int(mode != 'clean'))
            initialize(e, parent, refs=1 if relation == 'last' else 2)
            e.wq(md, gpu)
            e.wb(md + DEFERRED, int(mode == 'deferred'))
            e.wq(md + FLAGS, PREALLOCATED if preallocated else 0)
            if relation != 'none':
                e.wq(md + PARENT, parent)
                e.wd(parent + CHILDREN, int(not preallocated))
            # Always exercise private-data release and all three auxiliary frees.
            e.wq(md + 0x48, private)
            e.wq(md + 0x50, stop + 0x200)
            for offset, value in ((0x148, aux1), (0xf0, aux2), (0x170, aux3)):
                e.wq(md + offset, value)
            if callbacks:
                e.wq(md + CALLBACKS, cb1)
                for cb, obj, nxt in ((cb1, obj1, cb2), (cb2, obj2, 0)):
                    e.wq(cb, stop + 0x208)
                    e.wq(cb + 8, obj)
                    e.wq(cb + 16, nxt)
            if mapping:
                e.wq(md + IOMMU, node1)
                e.wq(node1 + 0x18, node2)
                e.wq(node2 + 0x18, 0)
            expected = [('private', md)]
            if mode == 'unfreed':
                expected += [('diagnostic', 0x2974000), ('diagnostic', 0x2980000)]
            if mode != 'clean':
                expected.append(('backing', md))
            if mapping:
                expected.append(('iommu', node1))
                if relation == 'none':
                    expected.append(('iommu', node2))
            if callbacks:
                expected += [('callback', obj1), ('callback', obj2)]
            expected += [('dispose', a) for a in (aux1, aux2, aux3)]
            if relation == 'last':
                expected.append(('dispose', parent))
            if not preallocated:
                expected.append(('dispose', md))
            case = (mode, preallocated, relation, callbacks, mapping)
            try:
                e.call('_nv043700rm', md)
            except Exception as exc:
                raise AssertionError(('finalizer case', case, 'events', events)) from exc
            assert events == expected, (case, events, expected)
            assert e.d(md + REFERENCES) == 0 and e.q(md + PARENT) == 0, case
            assert all(e.q(md + o) == 0 for o in (0x148, 0xf0, 0x170)), case
            if mapping and relation == 'none':
                assert e.q(md + IOMMU) == 0, case
            if relation != 'none':
                assert e.d(parent + REFERENCES) == (0 if relation == 'last' else 1), case
                assert e.d(parent + CHILDREN) == 0, case
            n_final += 1
        return 0, n_final
    finally:
        remove(hooks)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--object', type=Path, required=True)
    a = p.parse_args()
    if not __debug__:
        p.error('assertions must be enabled')
    import rmapi_binary_emulator as original
    original.ORIGINAL = a.object.resolve(strict=True)
    def execute(phase):
        # Never change an executed original function into a fixture within
        # the same Unicorn CPU. Translated blocks may outlive hook changes.
        e = original.Emulator()
        assert e.by_name['_nv043700rm'] == original.BASES['.text'] + 0x5bf080
        return run(e, original.STOP, phase)

    early, _ = execute('early')
    gc.collect()
    _, final = execute('final')
    print(json.dumps({'passed': True, 'original_sha256': original.DIGEST,
                      'early_free_cases': early, 'finalizer_cases': final,
                      'scope': 'Original early-free and zero-ref finalizer; lower free/IOMMU/callback fixtures, no GPU ownership proof'}, indent=2))


if __name__ == '__main__':
    main()
