#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Original group admission, thermal finish and auxiliary counter probes."""
import argparse
import itertools
import json
from pathlib import Path
import struct

GROUP_MODULE = 0xe3bb2f1
LOCK_MODULE = 0xe0977a7
AUX_MODULE = 0xe5a11b4
MASK32 = (1 << 32) - 1
MASK64 = (1 << 64) - 1
HIGH = 0xff00000000000000


def group_cases(e, original):
    gpu, root, manager, group_obj, thread, supplied_node = [
        e.allocate(size) for size in (0x5400, 0x200, 0xb00, 0x100, 0x80, 0x80)]
    config = e.by_name['_nv059471rm']
    e.wq(e.by_name['_nv029075rm'], root)
    e.wq(root + 0x1e0, manager)
    case, events = {}, []

    def member_mask(a):
        assert a[0] == case['group'], a
        events.append(('mask', a[0]))
        return case['mask']

    def thread_lookup(a):
        assert a[1] == gpu and e.q(a[0]) == 0, a
        events.append(('thread',))
        if case['status'] == 0:
            e.wq(a[0], thread)
        return case['status']

    def log(a):
        assert a[0] in (GROUP_MODULE, LOCK_MODULE) and a[1] & 0xffff == 0, a
        events.append(('log', a[0], a[1] >> 16))
        return 0

    def assertion(a):
        events.append(('assert', a[0]))
        return 0

    hooks = [e.install(target, fn) for target, fn in [
        ('_nv031395rm', member_mask), ('_nv059477rm', thread_lookup),
        ('_nv047869rm', log), ('_nv046745rm', assertion)]]

    def diag(expected, module, line):
        expected.extend([('log', module, line), ('assert', line)])

    cases = 0
    for group, mask, state, flags, supplied, status in itertools.product(
            (0, 31, 32), (0, 1, 0x80000001, MASK32),
            (None, 0, 0x80), (0, 4), (None, 0, MASK32), (0, 0x55)):
        case.update(group=group, mask=mask, status=status)
        e.wd(config, flags)
        e.wd(gpu + 0xcac, group)
        e.wd(thread + 0x38, 0x80000000)
        e.wd(supplied_node + 0x38, supplied if supplied is not None else 0)
        e.write(manager + 0x970, bytes(32 * 8))
        if group <= 31 and state is not None:
            e.wq(manager + 0x970 + 8 * group, group_obj)
            e.wb(group_obj + 0xc4, state)
        before = e.read(gpu, 0x5400), e.read(manager, 0xb00), e.read(thread, 0x80)
        events.clear()
        expected = []
        if group > 31:
            diag(expected, GROUP_MODULE, 0x87c)
        expected.append(('mask', group))
        if mask == 0:
            diag(expected, GROUP_MODULE, 0x8a3)
        result = 0
        if mask.bit_count() > 1:
            if group > 31:
                diag(expected, GROUP_MODULE, 0xe5e)
            if group > 31 or state is None:
                diag(expected, LOCK_MODULE, 0xc92)
            else:
                result = state
                if flags & 4:
                    bits = supplied
                    if supplied is None:
                        expected.append(('thread',))
                        bits = 0x80000000 if status == 0 else None
                    if bits is not None:
                        result = int(bool(bits & (1 << (group & 31))))
        actual = e.call('_nv031391rm', gpu, supplied_node if supplied is not None else 0)
        assert actual == result and events == expected, (case, state, flags, supplied, actual, events, expected)
        assert before == (e.read(gpu, 0x5400), e.read(manager, 0xb00), e.read(thread, 0x80))
        cases += 1
    assert cases == 432
    for hook in hooks:
        e.cpu.hook_del(hook)
    e.handlers.clear()
    return cases


def mask_cases(e, original):
    # Execute both real _nv031420rm and _nv049648rm rather than C061's
    # fixture versions. Only the OS identity and diagnostics are fixtures.
    root, manager = e.allocate(0x200), e.allocate(0xb00)
    e.wq(e.by_name['_nv029075rm'], root)
    e.wq(root + 0x1e0, manager)
    owners = original.BASES['.bss'] + 0x250
    thread_id = 0x123456789abcdef0
    events, case = [], []

    def identity(a):
        assert e.q(a[0]) == 0
        events.append(('identity',))
        e.wq(a[0], thread_id)
        return case[0]

    def log(a):
        assert a[:2] == [GROUP_MODULE, 0xf410000], a
        events.append(('log',))
        return 0

    def assertion(a):
        assert a[0] == 0xf41, a
        events.append(('assert',))
        return 0

    hooks = [e.install(target, fn) for target, fn in [
        ('os_get_current_thread', identity), ('_nv047869rm', log),
        ('_nv046745rm', assertion)]]
    count = 0
    for bits, wrong, status in itertools.product(
            (0, 1, 0x80000000, 0x80000001, 0x55555555, MASK32),
            (None, 0, 31), (0, 0x55)):
        case[:] = [status]
        expected_id = thread_id if status == 0 else 0
        for index in range(32):
            e.wq(owners + index * 40, expected_id ^ int(index == wrong))
        # Two boundary instances are populated with the same test mask.
        e.wd(manager + 0xa70, bits)
        e.wd(manager + 0xa70 + 31 * 4, bits)
        events.clear()
        actual = e.call('_nv054098rm', 31 if count % 2 else 0)
        expected = int(bits != 0 and (wrong is None or not bits & (1 << wrong)))
        assert actual == expected and events == ([('identity',)] if bits else []), (bits, wrong, status, actual, events)
        count += 1
    assert count == 36
    for instance in (32, MASK32):
        events.clear()
        assert e.call('_nv054098rm', instance) == 0
        assert events == [('log',), ('assert',)]
    for hook in hooks:
        e.cpu.hook_del(hook)
    e.handlers.clear()
    return count, 2


def counter_cases(e):
    gpu, external = e.allocate(0x5400), e.allocate(0x80)
    events = []
    def log(a):
        assert a[0] == AUX_MODULE and a[1] in (0x960000, 0xa70000), a
        events.append(('log', a[1] >> 16))
        return 0
    def assertion(a):
        events.append(('assert', a[0]))
        return 0

    hooks = [e.install('_nv047869rm', log), e.install('_nv046745rm', assertion)]
    seeds = (0, 1, 2, HIGH - 2, HIGH - 1, HIGH, HIGH + 1,
             HIGH + 2, MASK64 - 1, MASK64)
    count = 0
    for ext, seed, acquire in itertools.product((False, True), seeds, (False, True)):
        e.write(external, b'\xa5' * 0x80)
        e.write(gpu, bytes(0x5400))
        e.wq(gpu + 0x4370, external if ext else 0)
        local = gpu + 0x4398
        target = external if ext else local
        e.wq(target + 0x28, seed)
        gpu_before, ext_before = bytearray(e.read(gpu, 0x5400)), bytearray(e.read(external, 0x80))
        expected = HIGH + 1 if acquire and seed == 0 else (seed + 1) & MASK64
        if ext:
            struct.pack_into('<Q', ext_before, 0x28, expected)
        else:
            struct.pack_into('<Q', gpu_before, 0x4398 + 0x28, expected)
        # Exact sequential diagnostic predicate from the original branches.
        if acquire:
            invalid = 0 < expected < HIGH or (expected >= HIGH and expected & 1 == 0)
            line = 0x96
        else:
            invalid = expected == 0 or (expected >= HIGH and expected & 1 != 0)
            line = 0xa7
        events.clear()
        actual = e.call('_nv031550rm' if acquire else '_nv031549rm', gpu, 0x28)
        if acquire:
            assert actual == target, (ext, seed, actual)
        # Release EAX is not consumed by original caller.
        assert events == ([('log', line), ('assert', line)] if invalid else []), (ext, seed, acquire, events)
        assert e.read(gpu, 0x5400) == gpu_before
        assert e.read(external, 0x80) == ext_before
        count += 1
    assert count == 40
    for hook in hooks:
        e.cpu.hook_del(hook)
    e.handlers.clear()
    return count


def thermal_cases(e, original):
    gpu, intr = e.allocate(0x5400), e.allocate(0x3000)
    saved = 0x123456789abcdef0
    events, case = [], {}
    stop = original.STOP

    def enter(a):
        assert a[:2] == [gpu, intr], a
        assert e.d(intr + 0x1680) == case['initial']
        events.append(('enter',))
        return saved

    def call250(a):
        assert a[:4] == [gpu, intr, 1, 0], a
        assert e.d(intr + 0x1680) == case['initial'] & ~1
        events.append(('250',))
        return 0x55

    def call348(a):
        assert a[:4] == [gpu, intr, intr + 0x1688, 0], a
        assert e.d(intr + 0x1680) == case['initial'] & ~1
        events.append(('348',))
        e.wd(a[2], 0xabcdef01)
        if case['mutate']:
            e.wb(intr + 0x16cc, 0 if case['repeat'] else 0x80)
            e.wd(intr + 0x16b8, case['value'] ^ MASK32)
        return 0x66

    def call398(a):
        assert a[:2] == [gpu, intr] and a[3] == 0, a
        events.append(('398', a[2]))
        return 0x77

    def restore(a):
        assert a[:2] == [gpu, saved], a
        events.append(('restore',))
        return 0x88

    hooks = [e.install(target, fn) for target, fn in [
        ('_nv054118rm', enter), ('_nv054119rm', restore),
        (stop + 0x200, call250), (stop + 0x210, call348), (stop + 0x220, call398)]]
    count = 0
    for initial, flag, repeat, value, mutate in itertools.product(
            (0, 1, MASK32), (0, 0x80), (0, 0x80), (0, 0x12345678), (False, True)):
        e.write(intr, bytes(0x3000))
        for offset, target in [(0x250, 0x200), (0x348, 0x210), (0x398, 0x220)]:
            e.wq(intr + offset, stop + target)
        e.wd(intr + 0x1680, initial)
        e.wb(intr + 0x3f4, flag)
        e.wb(intr + 0x16cc, repeat)
        e.wd(intr + 0x16b8, value)
        case.update(initial=initial, repeat=repeat, value=value, mutate=mutate)
        before = bytearray(e.read(intr, 0x3000))
        events.clear()
        e.call('_nv037695rm', gpu, intr)
        struct.pack_into('<I', before, 0x1680, initial & ~1)
        struct.pack_into('<I', before, 0x1688, 0xabcdef01)
        post_repeat = (0 if repeat else 0x80) if mutate else repeat
        post_value = value ^ MASK32 if mutate else value
        before[0x16cc] = post_repeat
        struct.pack_into('<I', before, 0x16b8, post_value)
        expected = [('enter',)] + ([('250',)] if flag else [])
        expected += [('348',), ('398', post_value if post_repeat else 0), ('restore',)]
        assert events == expected, (case, events, expected)
        assert e.read(intr, 0x3000) == before
        count += 1
    assert count == 48
    for hook in hooks:
        e.cpu.hook_del(hook)
    e.handlers.clear()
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
    group = group_cases(e, original)
    e.reset()
    lock, invalid = mask_cases(e, original)
    e.reset()
    counters = counter_cases(e)
    e.reset()
    thermal = thermal_cases(e, original)
    print(json.dumps({'passed': True, 'original_sha256': original.DIGEST,
                      'group_lock_cases': group, 'lock_mask_cases': lock,
                      'invalid_instance_cases': invalid, 'aux_counter_cases': counters,
                      'thermal_finish_cases': thermal,
                      'scope': 'Original group/identity/counter/thermal instructions; fixture member mask, context, OS and HAL calls, no concurrent counter or GPU proof'}, indent=2))


if __name__ == '__main__':
    main()
