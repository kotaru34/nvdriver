#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Execute selected original IRQ wrappers with explicit fixture callees only."""
import argparse
import itertools
import json
from pathlib import Path

MODULE = 0xea40399
MASK64 = (1 << 64) - 1


def wrapper(e, text):
    gpu = e.allocate(0x5400)
    intr = e.allocate(0x3000)
    supplied = e.allocate(24)
    token = 0x123456789abcdef0
    events = []
    case = {}
    scratch = 0
    phase = 0
    # A fixture marker, not a reconstruction of the pending mask helpers.
    pending = bytes(range(24))
    restricted = bytes(range(24, 48))
    default = bytes(range(48, 72))

    def enter(a):
        assert a[0] == gpu and e.q(a[1]) == 0, a
        events.append(('enter',))
        if not case['entry']:
            e.wq(a[1], token)
        return case['entry']

    def sample(a):
        nonlocal scratch, phase
        assert a[:2] == [gpu, intr] and a[3] == 0, a
        phase += 1
        assert phase <= 2, 'unexpected extra wrapper traversal'
        scratch = a[2]
        e.write(scratch, pending)
        events.append(('sample',))
        return case['sample']

    def scope(a):
        assert a == [scratch, 0xb3, scratch, 0xb3, supplied, 0xb3], a
        assert e.read(scratch, 24) == pending
        events.append(('scope',))
        e.write(scratch, restricted)
        return 0

    def default_scope(a):
        assert a[:3] == [scratch, 0xb3, 0x25], a
        assert e.read(scratch, 24) == pending
        events.append(('default_scope',))
        e.write(scratch, default)
        return 0

    def traverse(a):
        assert a[:3] == [gpu, intr, scratch], a
        assert e.read(scratch, 24) == (restricted if case['mask'] else default)
        events.append(('traverse',))
        return case['again'] if phase == 1 else 0

    def cleanup(a):
        assert a[0] == intr, a
        events.append(('cleanup',))
        return 0

    def restore(a):
        assert a[0] == token, a
        events.append(('restore',))
        return case['restore']

    def log(a):
        assert a[0] == MODULE and a[1] in (0x6f01000, 0x6f41000, 0x6cd1000), a
        events.append(('log', a[1], a[2] & 0xffffffff))
        return 0

    def status(a):
        events.append(('status', a[0] & 0xffffffff, a[1] & 0xffffffff))
        return 0

    # Assert local entry addresses from the private listing's ELF offsets.
    assert e.by_name['_nv037739rm'] == text + 0x79bae0
    assert e.by_name['_nv013843rm'] == text + 0x799b60
    assert e.by_name['_nv013844rm'] == text + 0x79af00
    hooks = []
    for target, fn in [
        ('_nv013843rm', enter), ('_nv037630rm', sample),
        ('_nv017882rm', scope), ('_nv017885rm', default_scope),
        ('_nv013844rm', traverse), (text + 0x799a20, cleanup),
        ('_nv054075rm', restore), ('_nv047869rm', log),
        ('_nv046747rm', status),
    ]:
        hooks.append(e.install(target, fn))

    count = 0
    for entry, sample_status, repeat, mask, again, restore_status in itertools.product(
            (0, 0xf), (0, 0x55), (0, 1, 0x100, 0x101),
            (False, True), (0, 0x80), (0, 0x40)):
        case.update(entry=entry, sample=sample_status, mask=mask,
                    again=again, restore=restore_status)
        events.clear()
        phase = 0
        e.call('_nv037739rm', gpu, intr, supplied if mask else 0, repeat)
        # The original caller does not consume EAX; compare ordered effects.
        expected = [('enter',)]
        if entry:
            expected += [('log', 0x6f01000, entry), ('status', entry, 0x6f0)]
        else:
            passes = 2 if again and (repeat & 0xff) else 1
            for _ in range(passes):
                expected.append(('sample',))
                if sample_status:
                    expected += [('log', 0x6f41000, sample_status),
                                 ('status', sample_status, 0x6f4)]
                expected += [('scope' if mask else 'default_scope',), ('traverse',)]
            expected += [('cleanup',), ('restore',)]
            if restore_status:
                expected += [('log', 0x6cd1000, restore_status),
                             ('status', restore_status, 0x6cd)]
        assert events == expected, (case, repeat, events, expected)
        count += 1
    assert count == 128
    for hook in hooks:
        e.cpu.hook_del(hook)
    e.handlers.clear()
    return count


def source(e, text, stop):
    gpu = e.allocate(0x5400)
    intr = e.allocate(0x3000)
    handler = e.allocate(0x40)
    vtable = e.allocate(0x40)
    out = e.allocate(8)
    e.wq(handler, vtable)
    e.wq(vtable + 0x20, stop + 0x200)
    e.wq(vtable + 0x28, stop + 0x210)
    events = []
    case = {}

    def admit(a):
        assert a[:2] == [gpu, handler], a
        assert e.read(a[2], 2) == case['id'].to_bytes(2, 'little')
        events.append(('admit',))
        # Mutate the first local ID to prove that service uses the separate copy.
        e.write(a[2], b'\xff\xff')
        return case['admit']

    def service(a):
        assert a[:2] == [gpu, handler], a
        assert e.read(a[2], 2) == case['id'].to_bytes(2, 'little')
        events.append(('service',))
        return case['status']

    def clock(a):
        first = not any(event == ('clock',) for event in events)
        events.append(('clock',))
        e.wq(a[0], case['start'] if first else (case['start'] + case['elapsed']) & MASK64)
        return 0

    def log(a):
        assert a[0] == MODULE and a[1] in (0x48e1000, 0x48f0000), a
        if a[1] == 0x48e1000:
            assert a[2] == case['id'], a
        events.append(('log', a[1]))
        return 0

    def assertion(a):
        assert a[0] == 0x48f, a
        events.append(('assert',))
        return 0

    assert e.by_name['_nv037731rm'] == text + 0x79ade0
    for target, fn in [(stop + 0x200, admit), (stop + 0x210, service),
                       ('_nv049674rm', clock), ('_nv047869rm', log),
                       ('_nv046745rm', assertion)]:
        e.install(target, fn)
    count = 0
    # Two distinct seeds test ordinary/wrapped counters and maximum retention.
    for index, present, admission, status, output, elapsed, seed in itertools.product(
            (0, 4, 178), (False, True), (0, 0x80), (0, 0x55),
            (False, True), (0, 1000000, 1000001, 2000001), (0, 1)):
        start = 100 if seed == 0 else MASK64 - 500000
        initial_count = 7 if seed == 0 else 0xffffffff
        initial_max = 0 if seed == 0 else 1500000
        case.update(id=index, admit=admission, status=status, elapsed=elapsed, start=start)
        # Full controller snapshot detects changes outside the selected row.
        e.write(intr, bytes(0x3000))
        slot = intr + 0x450 + index * 24
        stats = intr + 0x16d8 + index * 24
        e.wq(slot, handler if present else 0)
        e.wd(stats, initial_count)
        e.wq(stats + 8, initial_max)
        e.write(out, b'\xa5' * 8)
        before = bytearray(e.read(intr, 0x3000))
        events.clear()
        actual = e.call('_nv037731rm', gpu, intr, index, out if output else 0)
        expected = []
        executed = present and admission != 0
        if not present:
            expected += [('log', 0x48e1000), ('log', 0x48f0000), ('assert',)]
        else:
            expected.append(('admit',))
            if executed:
                expected += [('clock',), ('service',), ('clock',)]
        assert events == expected, (case, present, events)
        assert actual == (status if executed else 0), (case, actual)
        expected_out = (admission if present else 0) if output else 0xa5
        assert e.read(out, 8) == bytes([expected_out]) + b'\xa5' * 7
        if executed and elapsed > 1000000:
            relative = stats - intr
            before[relative:relative + 4] = ((initial_count + 1) & 0xffffffff).to_bytes(4, 'little')
            before[relative + 8:relative + 16] = max(initial_max, elapsed).to_bytes(8, 'little')
        assert e.read(intr, 0x3000) == before, (case, present, output)
        count += 1
    assert count == 384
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
    a = wrapper(e, original.BASES['.text'])
    e.reset()
    b = source(e, original.BASES['.text'], original.STOP)
    print(json.dumps({'passed': True, 'original_sha256': original.DIGEST,
                      'wrapper_cases': a, 'source_cases': b,
                      'scope': 'Original dispatcher wrapper and source leaf; explicit fixture callees, no full traversal or GPU proof'}, indent=2))


if __name__ == '__main__':
    main()
