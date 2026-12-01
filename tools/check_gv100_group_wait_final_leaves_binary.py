#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Original group mask, per-instance thermal lock and source25 selection."""
import argparse
import itertools
import json
from pathlib import Path

MODULE = 0xe3bb2f1
MASK32 = (1 << 32) - 1


def group_cases(e):
    root, manager, group_obj, gpu = [
        e.allocate(size) for size in (0x200, 0xb00, 0x100, 0x5400)]
    e.wq(e.by_name['_nv029075rm'], root)
    e.wq(root + 0x1e0, manager)
    events, case = [], {}

    def mask(a):
        assert a[0] == group_obj, a
        events.append(('mask',))
        return case['mask']

    def log(a):
        assert a[0] == MODULE and a[1] in (0xe5e0000, 0x87c0000, 0x8a30000), a
        events.append(('log', a[1] >> 16))
        return 0

    def missing(a):
        assert a[:3] == [MODULE, 0x2cf1000, case['group']], a
        events.append(('missing', a[2]))
        return 0

    def assertion(a):
        events.append(('assert', a[0]))
        return 0

    hooks = [e.install(target, fn) for target, fn in [
        ('_nv031338rm', mask), ('_nv047869rm', log),
        ('_nv047868rm', missing), ('_nv046745rm', assertion)]]
    direct = composed = 0
    for group, present, bits in itertools.product(
            (0, 31, 32, MASK32), (False, True), (0, 1, 0x80000001, MASK32)):
        case.update(group=group, mask=bits)
        e.write(manager + 0x970, bytes(32 * 8))
        if group <= 31 and present:
            e.wq(manager + 0x970 + 8 * group, group_obj)
        e.wd(gpu + 0xcac, group)
        expected = []
        if group > 31:
            expected += [('log', 0xe5e), ('assert', 0xe5e)]
        found = group <= 31 and present
        expected += [('mask',)] if found else [('missing', group)]
        result = bits if found else 0
        events.clear()
        before = e.read(manager, 0xb00), e.read(group_obj, 0x100), e.read(gpu, 0x5400)
        assert e.call('_nv031395rm', group) == result
        assert events == expected, (case, present, events, expected)
        assert before == (e.read(manager, 0xb00), e.read(group_obj, 0x100), e.read(gpu, 0x5400))
        direct += 1
        events.clear()
        expected = ([('log', 0x87c), ('assert', 0x87c)] if group > 31 else []) + expected
        if result == 0:
            expected += [('log', 0x8a3), ('assert', 0x8a3)]
        assert e.call('_nv031447rm', gpu) == result.bit_count()
        assert events == expected, (case, present, events, expected)
        assert before == (e.read(manager, 0xb00), e.read(group_obj, 0x100), e.read(gpu, 0x5400))
        composed += 1
    assert direct == composed == 32
    for hook in hooks:
        e.cpu.hook_del(hook)
    e.handlers.clear()
    return direct, composed


def lock_cases(e, original):
    gpu, first, second = [e.allocate(size) for size in (0x5400, 0x80, 0x80)]
    table = original.BASES['.bss'] + 0x120
    events = []
    def acquire(a):
        events.append(('acquire', a[0]))
        return 0x55
    def release(a):
        events.append(('release', a[0]))
        return 0x66
    hooks = [e.install('_nv052743rm', acquire), e.install('_nv052747rm', release)]
    count = 0
    for present, instance, installed, token in itertools.product(
            (False, True), (0, 31), (False, True), (0, 0x123456789abcdef0)):
        e.write(table, bytes(32 * 8))
        e.wd(gpu + 0xc9c, instance)
        e.wq(table + 8 * instance, first if installed else 0)
        before = e.read(table, 32 * 8), e.read(gpu, 0x5400)
        events.clear()
        arg = gpu if present else 0
        assert e.call('_nv054118rm', arg) == 0
        expected = [('acquire', first)] if present and installed else []
        assert events == expected
        e.call('_nv054119rm', arg, token)
        if present and installed:
            expected.append(('release', first))
        assert events == expected
        assert before == (e.read(table, 32 * 8), e.read(gpu, 0x5400))
        count += 1
    assert count == 16
    # Deliberately change the fixture table between wrappers, not a valid
    # live lock lifetime. This proves the original restore re-reads the
    # pointer and ignores its token; a checked owner must prevent this race.
    changed = 0
    for old, new in itertools.product((0, first), (0, second)):
        e.write(table, bytes(32 * 8))
        e.wd(gpu + 0xc9c, 31)
        e.wq(table + 31 * 8, old)
        events.clear()
        assert e.call('_nv054118rm', gpu) == 0
        e.wq(table + 31 * 8, new)
        e.call('_nv054119rm', gpu, first)
        assert events == ([('acquire', old)] if old else []) + ([('release', new)] if new else [])
        changed += 1
    assert changed == 4
    for hook in hooks:
        e.cpu.hook_del(hook)
    e.handlers.clear()
    return count, changed


def source_cases(e):
    gpu, obj0, obj31 = [e.allocate(size) for size in (0x5400, 0x300, 0x300)]
    table = e.by_name['_nv000672rm']
    e.write(table, bytes(32 * 8))
    e.wq(table, obj0)
    e.wq(table + 31 * 8, obj31)
    events, case = [], {}
    def handler(which, a):
        assert a[:2] == [gpu, case['object']], a
        events.append(which)
        return case['status']
    e.install('_nv060504rm', lambda a: handler(504, a))
    e.install('_nv060505rm', lambda a: handler(505, a))
    count = 0
    for instance, flag, status in itertools.product((0, 31), (0, 1, 0x80, 0xff), (0, 0x55)):
        obj = obj0 if instance == 0 else obj31
        e.wd(gpu + 0xc9c, instance)
        e.wb(obj + 0x238, flag)
        case.update(object=obj, status=status)
        events.clear()
        before = e.read(gpu, 0x5400), e.read(obj0, 0x300), e.read(obj31, 0x300)
        # Tail-call preserves the fixture return register; traversal ignores it.
        assert e.call('_nv060498rm', gpu) == status
        assert events == [504 if flag else 505]
        assert before == (e.read(gpu, 0x5400), e.read(obj0, 0x300), e.read(obj31, 0x300))
        count += 1
    assert count == 16
    return count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--object', type=Path, required=True)
    args = parser.parse_args()
    if not __debug__:
        parser.error('assertions must be enabled')
    import rmapi_binary_emulator as original
    original.ORIGINAL = args.object.resolve(strict=True)
    e = original.Emulator()
    direct, composed = group_cases(e)
    e.reset()
    lock, changed = lock_cases(e, original)
    e.reset()
    source = source_cases(e)
    print(json.dumps({'passed': True, 'original_sha256': original.DIGEST,
                      'member_mask_cases': direct, 'composed_group_size_cases': composed,
                      'thermal_lock_pairs': lock, 'thermal_lock_relookup_cases': changed,
                      'source25_cases': source,
                      'scope': 'Original group mask/size, thermal lock wrappers and source25 selection; fixture lower mask/lock/HAL, no live ownership or GPU proof'}, indent=2))


if __name__ == '__main__':
    main()
