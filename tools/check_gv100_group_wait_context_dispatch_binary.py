#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Original context slot dispatch and lock-mask/clock leaf oracles."""
import argparse
import itertools
import json
from pathlib import Path

MODULE = 0xe89599d
MAX64 = (1 << 64) - 1


def slots(e, original):
    text = original.BASES['.text']
    config = e.by_name['_nv059514rm']
    assert e.by_name['_nv059515rm'] == text + 0xaf6120
    assert e.by_name['_nv059518rm'] == text + 0xaf61d0
    primary, fallback, slot, node = [e.allocate(0x80) for _ in range(4)]
    case, events = {}, []

    def find_primary(a):
        events.append(('primary',))
        return primary if case['primary'] else 0

    def find_fallback(a):
        events.append(('fallback',))
        return fallback if case['fallback'] else 0

    def acquire(a):
        assert a[:3] == [primary if case['primary'] else fallback,
                        case['key'], 0], a
        events.append(('acquire', a[0], a[1]))
        return slot

    def lookup(a):
        assert a[:2] == [primary + 8, case['key']], a
        events.append(('lookup', a[1]))
        return node if case['found'] else 0

    def release(a):
        assert a[:3] == [primary, node, 0], a
        events.append(('release',))
        return 0x1234

    def log(a):
        assert a[0] == MODULE and a[1] & 0xffff == 0, a
        events.append(('log', a[1] >> 16))
        return 0

    def assertion(a):
        events.append(('assert', a[0]))
        return 0

    hooks = [e.install(target, fn) for target, fn in [
        (text + 0xaf5a80, find_primary), (text + 0xaf5c20, find_fallback),
        (text + 0xaf5cb0, acquire), ('_nv043255rm', lookup),
        (text + 0xaf5b10, release), ('_nv047869rm', log),
        ('_nv046745rm', assertion)]]
    count = 0
    for enabled, bound, key, have_primary, have_fallback in itertools.product(
            (0, 1), (0, 1, 0xfffff, 0x100000),
            (0, 1, 2, 0xfffff, 0x100000, 0x100001, MAX64),
            (False, True), (False, True)):
        e.wd(config + 0x40, enabled)
        e.wq(config + 8, bound)
        case.update(key=key, primary=have_primary, fallback=have_fallback)
        events.clear()
        expected, code = [], 0
        if not enabled:
            line = 0x145
        elif bound < key <= 0xfffff:
            line = 0x148
        else:
            expected.append(('primary',))
            if not have_primary:
                expected.append(('fallback',))
            if have_primary or have_fallback:
                expected.append(('acquire', primary if have_primary else fallback, key))
                code, line = slot, None
            else:
                line = 0x14c
        if line is not None:
            expected += [('log', line), ('assert', line)]
        actual = e.call('_nv059515rm', key)
        assert actual == code and events == expected, (case, enabled, bound, actual, events, expected)
        count += 1
    assert count == 224

    releases = 0
    for enabled, have_primary, found, key in itertools.product(
            (0, 1), (False, True), (False, True), (1, 0x100000, MAX64)):
        e.wd(config + 0x40, enabled)
        case.update(key=key, primary=have_primary, found=found)
        events.clear()
        expected, code = [], 0xffffffff
        if not enabled:
            line = 0x165
        else:
            expected.append(('primary',))
            if not have_primary:
                line = 0x168
            else:
                expected.append(('lookup', key))
                if not found:
                    line = 0x16b
                else:
                    expected.append(('release',))
                    code, line = 0x1234, None
        if line is not None:
            expected += [('log', line), ('assert', line)]
        actual = e.call('_nv059518rm', key)
        assert actual == code and events == expected, (case, enabled, actual, events, expected)
        releases += 1
    assert releases == 24
    for hook in hooks:
        e.cpu.hook_del(hook)
    e.handlers.clear()
    return count, releases


def lock_mask(e, original):
    owners = original.BASES['.bss'] + 0x250
    thread_id = 0x123456789abcdef0
    case, events = {}, []
    instance = 0x1234

    def mask(a):
        assert a[0] == instance, a
        events.append('mask')
        return case['mask']

    def thread(a):
        events.append('thread')
        e.wq(a[0], thread_id)
        # Original does not consume EAX here. This is a fixture with output
        # written even for nonzero status, not proof of actual failure output.
        return case['status']

    hooks = [e.install('_nv031420rm', mask), e.install('_nv049648rm', thread)]
    count = 0
    for bits, wrong, status in itertools.product(
            (0, 1, 1 << 31, 0x80000001, 0x55555555, 0xffffffff),
            (None, 0, 31), (0, 0x55)):
        case.update(mask=bits, status=status)
        for index in range(32):
            e.wq(owners + index * 40, thread_id ^ int(index == wrong))
        events.clear()
        actual = e.call('_nv054098rm', instance)
        expected = int(bits != 0 and (wrong is None or not bits & (1 << wrong)))
        assert actual == expected and events == (['mask', 'thread'] if bits else ['mask']), (case, wrong, actual, events)
        count += 1
    assert count == 36
    for hook in hooks:
        e.cpu.hook_del(hook)
    e.handlers.clear()
    return count


def simple_leaves(e):
    gpu, out = e.allocate(0x5400), e.allocate(16)
    events, case = [], {}
    sentinel = 0xabcdef0123456789

    def state(a):
        assert a[:2] == [gpu, 0], a
        events.append('state')
        return case['state']

    def raw(_a):
        events.append('raw')
        return case['raw']

    e.install('_nv031391rm', state)
    e.install('os_get_monotonic_time_ns_hr', raw)
    for value in (0, 1, 0x80, 0x55):
        case['state'] = value
        events.clear()
        assert e.call('_nv031390rm', gpu) == value and events == ['state']
    for value in (0, 1000001, 0x123456789abcdef0, MAX64):
        case['raw'] = value
        events.clear()
        e.wq(out, sentinel)
        e.wq(out + 8, sentinel)
        assert e.call('_nv049674rm', out) == 0 and events == ['raw']
        assert e.q(out) == value and e.q(out + 8) == sentinel
    return 4, 4


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--object', type=Path, required=True)
    args = parser.parse_args()
    if not __debug__:
        parser.error('assertions must be enabled')
    import rmapi_binary_emulator as original
    original.ORIGINAL = args.object.resolve(strict=True)
    e = original.Emulator()
    acquire, release = slots(e, original)
    e.reset()
    lock = lock_mask(e, original)
    e.reset()
    state, clock = simple_leaves(e)
    print(json.dumps({'passed': True, 'original_sha256': original.DIGEST,
                      'acquire_cases': acquire, 'release_cases': release,
                      'lock_mask_cases': lock, 'lock_state_cases': state,
                      'raw_clock_cases': clock,
                      'scope': 'Original slot dispatch, lock-mask and clock leaves; fixture lower map/identity/clock calls, no actual slot ownership or GPU proof'}, indent=2))


if __name__ == '__main__':
    main()
