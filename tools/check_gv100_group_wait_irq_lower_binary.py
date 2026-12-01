#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Selected original GV100 pending, mask and slow-source expiry instructions."""
import argparse
import itertools
import json
from pathlib import Path
import struct

MASK64 = (1 << 64) - 1
COUNT = 179
INTERVAL = 10_000_000_000


def mask_cases(e):
    left, right = e.allocate(32), e.allocate(32)
    values = [(0, 0, 0), (MASK64, MASK64, MASK64),
              (0x123456789abcdef0, 0x55, 1 << 50),
              (1 << 37, 1 << 63, 1 << 49)]
    count = 0
    for a, b in itertools.product(values, repeat=2):
        e.write(left, struct.pack('<QQQQ', *a, 0xa5))
        e.write(right, struct.pack('<QQQQ', *b, 0x5a))
        assert e.call('_nv017882rm', left, COUNT, left, COUNT, right, COUNT) == 0
        expected = [x & y for x, y in zip(a, b)]
        expected[2] &= (1 << 51) - 1
        assert e.read(left, 32) == struct.pack('<QQQQ', *expected, 0xa5)
        assert e.read(right, 32) == struct.pack('<QQQQ', *b, 0x5a)
        count += 1
    for a, index in itertools.product(values, (0, 37, 63, 64, 128, 178)):
        e.write(left, struct.pack('<QQQQ', *a, 0xa5))
        assert e.call('_nv017885rm', left, COUNT, index) == 0
        expected = list(a)
        expected[index // 64] &= ~(1 << (index % 64))
        assert e.read(left, 32) == struct.pack('<QQQQ', *expected, 0xa5)
        count += 1
    assert count == 40
    return count


def pending_cases(e, stop):
    gpu, intr, out = e.allocate(0x6a00), e.allocate(0x400), e.allocate(32)
    events, case = [], {}
    primary = struct.pack('<QQQ', 1 << 4, 0, 1 << 50)
    augmented = struct.pack('<QQQ', (1 << 4) | (1 << 37), 0, 1 << 50)
    e.wq(intr + 0x3b0, stop + 0x200)
    e.wq(intr + 0x3a8, stop + 0x210)

    def clear(a):
        assert a[:2] == [out, COUNT], a
        e.write(out, bytes(24))
        events.append(('clear',))
        return 0

    def sample(a):
        assert a[:4] == [gpu, intr, out, 0], a
        assert e.read(out, 24) == bytes(24)
        events.append(('primary',))
        e.write(out, primary)
        return case['primary']

    def augment(a):
        assert a == [gpu, intr, out, 1, 0, 0], a
        assert e.read(out, 24) == primary
        events.append(('augment',))
        e.write(out, augmented)
        return case['augment']

    def log(a):
        assert a[:3] == [0xe24b5b2, 0x441000, case['primary']], a
        events.append(('log',))
        return 0

    def status(a):
        assert a[:2] == [case['primary'], 0x44], a
        events.append(('status',))
        return 0

    hooks = [e.install(target, fn) for target, fn in [
        ('_nv017883rm', clear), (stop + 0x200, sample), (stop + 0x210, augment),
        ('_nv047869rm', log), ('_nv046747rm', status)]]
    count = 0
    for mode, sample_status, attached, reset, augment_status in itertools.product(
            (0, 3), (0, 0x55), (0, 0x80), (0, 0x100, 1), (0, 0x66)):
        e.wd(gpu + 0x69e4, mode)
        e.wb(gpu + 0x915, attached)
        e.wd(gpu + 0x918, reset)
        e.write(out, b'\xa5' * 32)
        case.update(primary=sample_status, augment=augment_status)
        events.clear()
        actual = e.call('_nv037630rm', gpu, intr, out, 0)
        expected = [('clear',)]
        if mode == 3:
            code, bits = 0x11, bytes(24)
        else:
            expected += [('primary',)]
            if sample_status:
                code, bits = sample_status, primary
                expected += [('log',), ('status',)]
            elif not attached or reset & 0xff:
                code, bits = 0xf, primary
            else:
                code, bits = 0, augmented
                expected += [('augment',)]
        assert actual == code and events == expected, (case, mode, attached, reset, actual, events)
        assert e.read(out, 32) == bits + b'\xa5' * 8
        count += 1
    for hook in hooks:
        e.cpu.hook_del(hook)
    e.handlers.clear()
    assert count == 48
    return count


def expiry_cases(e):
    intr = e.allocate(0x3000)
    events, case = [], {}
    start = 0x16d8
    stride = 24

    def clock(a):
        events.append(('clock',))
        e.wq(a[0], case['now'])
        return 0

    def report(a):
        assert a[:3] == [0xea40399, 0x5dc1212, 0], a
        assert a[4] == 1000000, a
        events.append(('slow', a[5], a[3], e.stack_argument(0)))
        return 0

    e.install('_nv049674rm', clock)
    e.install('_nv047868rm', report)
    count = 0
    for now in (INTERVAL + 100, 50):
        for age, n in itertools.product((0, INTERVAL, INTERVAL + 1), (0, 3)):
            case['now'] = now
            before = bytearray(0x3000)
            rows = [(0, n, 2000001, age), (4, 3, 3000000, INTERVAL + 1),
                    (5, 0, 99, INTERVAL + 1), (178, 5, 4000000, INTERVAL + 5)]
            for index, n, maximum, delta in rows:
                struct.pack_into('<IIQQ', before, start + stride * index, n,
                                 0xa5a5a5a5, maximum, (now - delta) & MASK64)
            e.write(intr, bytes(before))
            events.clear()
            e.call('_nv013841rm', intr)
            expected = [('clock',)]
            for index, n, maximum, delta in rows:
                if n and delta > INTERVAL:
                    expected.append(('slow', index, n, maximum))
                    struct.pack_into('<IIQQ', before, start + stride * index, 0,
                                     0xa5a5a5a5, 0, now)
            assert events == expected, (now, age, events, expected)
            assert e.read(intr, len(before)) == before
            count += 1
    assert count == 12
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
    masks = mask_cases(e)
    pending = pending_cases(e, original.STOP)
    expiry = expiry_cases(e)
    print(json.dumps({'passed': True, 'original_sha256': original.DIGEST,
                      'mask_cases': masks, 'pending_cases': pending, 'expiry_cases': expiry,
                      'scope': 'Original mask/pending/expiry leaves; fixture clear/HAL/clock/diagnostics, no full traversal or GPU proof'}, indent=2))


if __name__ == '__main__':
    main()
