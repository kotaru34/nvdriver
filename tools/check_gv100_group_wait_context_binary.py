#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Original context exchange/restore wrappers with explicit slot fixtures."""
import argparse
import itertools
import json
from pathlib import Path


def run(e, original):
    slot, out = e.allocate(16), e.allocate(16)
    old, new = e.allocate(0x80), e.allocate(0x80)
    old_child, new_child = e.allocate(0x80), e.allocate(0x80)
    sentinel = 0x123456789abcdef0
    events, case = [], {}
    text = original.BASES['.text']
    assert e.by_name['_nv054076rm'] == text + 0xafbaa0
    assert e.by_name['_nv054075rm'] == text + 0xafd0d0

    def acquire(a):
        assert a[0] == 1, a
        events.append(('acquire', a[0]))
        return slot if case['available'] else 0

    def release(a):
        assert a[0] == 1, a
        assert e.q(slot) == case['restore'], 'restore must precede both releases'
        events.append(('release', a[0]))
        # Neither return value is consumed by the wrapper.
        return 0x55 if len(events) == 2 else 0x66

    e.install('_nv059515rm', acquire)
    e.install('_nv059518rm', release)

    def exchange(output, available, previous, replacement, prev_child, repl_child,
                 old_flags, new_flags):
        case['available'] = available
        # All unrelated bytes are canaries, including the qword after
        # the slot, the output qword, and the bytes adjacent to flags.
        for ptr in (old, new, old_child, new_child):
            e.write(ptr, b'\xa5' * 0x80)
        e.wq(old + 0x48, prev_child)
        e.wq(new + 0x48, repl_child)
        e.wb(old_child + 0x69, old_flags)
        e.wb(new_child + 0x69, new_flags)
        e.wq(slot, previous)
        e.wq(slot + 8, sentinel)
        e.wq(out, sentinel)
        e.wq(out + 8, sentinel ^ 1)
        pointers = (old, new, old_child, new_child)
        snapshots = {ptr: bytearray(e.read(ptr, 0x80)) for ptr in pointers}
        events.clear()
        actual = e.call('_nv054076rm', out if output else 0, replacement)
        expected_events = [('acquire', 1)] if output else []
        if not output:
            code, expected_slot, expected_out = 0x1f, previous, sentinel
        elif not available:
            code, expected_slot, expected_out = 0x40, previous, sentinel
        else:
            code, expected_slot, expected_out = 0, replacement, previous
            if previous and replacement:
                # The original reads the child of the replacement first,
                # then the child of the saved old context, and ORs the flags.
                children = {old: prev_child, new: repl_child}
                dst, src = children[replacement], children[previous]
                if dst and src:
                    snapshots[dst][0x69] |= snapshots[src][0x69]
        assert actual == code and events == expected_events, (actual, code, events)
        assert e.q(slot) == expected_slot and e.q(slot + 8) == sentinel
        assert e.q(out) == expected_out and e.q(out + 8) == sentinel ^ 1
        for ptr, expected in snapshots.items():
            assert e.read(ptr, 0x80) == expected, (hex(ptr), previous, replacement)

    cases = 0
    for output, available, previous, replacement, prev_child, repl_child, flags in itertools.product(
            (False, True), (False, True), (0, old), (0, new),
            (0, old_child), (0, new_child), ((0, 0), (0x81, 0x46))):
        exchange(output, available, previous, replacement, prev_child, repl_child, *flags)
        cases += 1
    assert cases == 128
    # Pointer aliases: same context, distinct contexts sharing a child, and
    # each direction for shared-child flags. These do not imply that the
    # real slot allocator admits any particular alias topology.
    exchange(True, True, old, old, old_child, new_child, 0x81, 0x46)
    exchange(True, True, new, new, old_child, new_child, 0x81, 0x46)
    exchange(True, True, old, new, old_child, old_child, 0x81, 0x46)
    exchange(True, True, old, new, new_child, new_child, 0x81, 0x46)
    alias_cases = 4

    restore_cases = 0
    for available, current, previous in itertools.product(
            (False, True), (0, old), (0, old, new)):
        e.wq(slot, current)
        e.wq(slot + 8, sentinel)
        e.wq(out, sentinel)
        e.wq(out + 8, sentinel ^ 1)
        before = {ptr: e.read(ptr, 0x80) for ptr in (old, new, old_child, new_child)}
        case.update(available=available, restore=previous)
        events.clear()
        actual = e.call('_nv054075rm', previous)
        expected = [('acquire', 1)]
        if available:
            expected += [('release', 1), ('release', 1)]
        assert actual == (0 if available else 0x1f), (available, current, previous, actual)
        assert events == expected, (available, events)
        assert e.q(slot) == (previous if available else current)
        assert e.q(slot + 8) == sentinel
        assert e.q(out) == sentinel and e.q(out + 8) == sentinel ^ 1
        for ptr, data in before.items():
            assert e.read(ptr, 0x80) == data
        restore_cases += 1
    assert restore_cases == 12

    # Selected group-wait pair: null replacement, exact saved context,
    # acquisition once on entry, again on restore, then two releases.
    pair_cases = 0
    for previous in (0, old):
        case.update(available=True, restore=previous)
        e.wq(slot, previous)
        e.wq(slot + 8, sentinel)
        e.wq(out, sentinel)
        e.wq(out + 8, sentinel ^ 1)
        events.clear()
        assert e.call('_nv054076rm', out, 0) == 0
        assert e.q(slot) == 0 and e.q(out) == previous
        assert events == [('acquire', 1)]
        assert e.call('_nv054075rm', e.q(out)) == 0
        assert e.q(slot) == previous and e.q(out) == previous
        assert e.q(slot + 8) == sentinel and e.q(out + 8) == sentinel ^ 1
        assert events == [('acquire', 1), ('acquire', 1), ('release', 1), ('release', 1)]
        pair_cases += 1
    return cases, alias_cases, restore_cases, pair_cases


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--object', type=Path, required=True)
    args = parser.parse_args()
    if not __debug__:
        parser.error('assertions must be enabled')
    import rmapi_binary_emulator as original
    original.ORIGINAL = args.object.resolve(strict=True)
    e = original.Emulator()
    exchange, aliases, restore, pairs = run(e, original)
    print(json.dumps({'passed': True, 'original_sha256': original.DIGEST,
                      'exchange_cases': exchange, 'alias_cases': aliases,
                      'restore_cases': restore, 'selected_pair_cases': pairs,
                      'scope': 'Original context exchange/restore wrappers; fixture slot acquisition/release, no actual slot ownership or GPU proof'}, indent=2))


if __name__ == '__main__':
    main()
