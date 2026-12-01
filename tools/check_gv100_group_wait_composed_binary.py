#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Original direct group-wait wrapper with actual selected core callees."""
import argparse
import itertools
import json
from pathlib import Path
import struct

MODULE = 0xea40399
SAMPLE_MODULE = 0xe24b5b2
COUNT = 179
LEDGER = 0x18b80
GENERATION = 0x193e4
ROWS = (4, 0x25, 4)
TIMES = (0, 1000001, 2000000, 3000002, 11000000000)


def composed(e, original):
    gpu, intr, records, handler, vtable, slot = [
        e.allocate(size) for size in (0x6a00, 0x3000, 48, 0x40, 0x40, 16)]
    bss, stop = original.BASES['.bss'], original.STOP
    table = intr + 0x430
    stats = 0x16d8 + 4 * 24
    events, case = [], {}
    scratch = cursor = clock_index = references = acquisitions = 0

    def lock_state(a):
        assert a[0] == gpu, a
        events.append(('lock',))
        return 0

    def master(a):
        assert a[:5] == [gpu + 0x4120, 0, 0, 0, 0], a
        events.append(('master',))
        return 0x140000a1

    def acquire(a):
        nonlocal references, acquisitions
        assert a[0] == 1, a
        acquisitions += 1
        events.append(('acquire', acquisitions))
        if (acquisitions == 1 and case['entry_failure']) or (
                acquisitions == 2 and case['restore_failure']):
            return 0
        assert acquisitions <= 2 and e.q(slot) == (case['old'] if acquisitions == 1 else 0)
        references += 1
        return slot

    def release(a):
        nonlocal references
        assert a[0] == 1 and references in (1, 2), a
        assert e.q(slot) == case['old']
        events.append(('release', references))
        references -= 1
        return references

    def clear(a):
        nonlocal scratch
        assert a[1] == COUNT, a
        scratch = a[0]
        e.write(scratch, bytes(24))
        return 0

    def sample(a):
        assert a[:4] == [gpu, intr, scratch, 0], a
        assert e.q(slot) == 0 and references == 1
        assert e.read(scratch, 24) == bytes(24)
        events.append(('sample',))
        e.write(scratch, struct.pack('<QQQ', (1 << 4) | (1 << 0x25), 0, 0))
        return case['sample']

    def augment(a):
        assert a == [gpu, intr, scratch, 1, 0, 0], a
        events.append(('augment',))
        return 0

    def empty_mask(a):
        assert a[:2] == [scratch, COUNT], a
        assert e.read(scratch, 24) == struct.pack('<QQQ', 1 << 4, 0, 0)
        return 0

    def contains(a):
        assert a[:2] == [scratch, COUNT] and a[2] < COUNT, a
        assert e.read(scratch, 24) == struct.pack('<QQQ', 1 << 4, 0, 0)
        return int(a[2] == 4)

    def empty_table(a):
        assert a[0] == table, a
        events.append(('empty',))
        return 0

    def before(a):
        assert a[:3] == [gpu, intr, scratch], a
        assert e.q(slot) == 0 and references == 1
        assert e.read(scratch, 24) == struct.pack('<QQQ', 1 << 4, 0, 0)
        events.append(('before',))
        return 0

    def length(a):
        assert a[0] == table, a
        events.append(('len',))
        return len(ROWS)

    def at(a):
        assert a[0] == table and a[1] in (0, len(ROWS) - 1), a
        return records + a[1] * 16

    def iterator(a):
        nonlocal cursor
        assert a[1:4] == [table, records, records + (len(ROWS) - 1) * 16], a
        e.write(a[0], bytes(40))
        cursor = 0
        return a[0]

    def advance(a):
        nonlocal cursor
        if cursor == len(ROWS):
            return 0
        e.wq(a[0], records + 16 * cursor)
        cursor += 1
        return 1

    def admit(a):
        assert a[:2] == [gpu, handler] and ROWS[cursor - 1] == 4, a
        assert e.read(a[2], 2) == b'\x04\x00'
        events.append(('admit',))
        e.write(a[2], b'\xff\xff')
        return 0x80

    def service(a):
        assert a[:2] == [gpu, handler] and e.read(a[2], 2) == b'\x04\x00', a
        assert references == 1 and e.q(slot) == 0
        events.append(('service',))
        return case['service']

    def clock(_a):
        nonlocal clock_index
        value = TIMES[clock_index]
        clock_index += 1
        events.append(('clock', value))
        return value

    def report(a):
        assert a == [MODULE, 0x5dc1212, 0, 2, 1000000, 4], a
        assert e.stack_argument(0) == 1000002
        events.append(('slow',))
        return 0

    def log(a):
        assert a[0] in (MODULE, SAMPLE_MODULE) and a[1] & 0x1000, a
        events.append(('log', a[0], a[1] >> 16, a[2] & 0xffffffff))
        return 0

    def status(a):
        events.append(('status', a[0], a[1]))
        return 0

    def forbidden(_a):
        raise AssertionError('source25 must be excluded in selected direct mask')

    targets = [
        ('_nv031390rm', lock_state), ('_nv053907rm', master),
        ('_nv059515rm', acquire), ('_nv059518rm', release),
        ('_nv017883rm', clear), (stop + 0x200, sample), (stop + 0x210, augment),
        ('_nv017898rm', empty_mask), ('_nv017901rm', contains),
        ('_nv060224rm', empty_table), (stop + 0x220, before),
        ('_nv060220rm', length), ('_nv060218rm', at),
        ('_nv060226rm', iterator), ('_nv060225rm', advance),
        (stop + 0x230, admit), (stop + 0x240, service),
        ('os_get_monotonic_time_ns_hr', clock), ('_nv047868rm', report),
        ('_nv047869rm', log), ('_nv046747rm', status), ('_nv060498rm', forbidden),
    ]
    hooks = [e.install(target, fn) for target, fn in targets]
    for i, index in enumerate(ROWS):
        e.write(records + i * 16, struct.pack('<H', index) + bytes(14))
    e.wq(handler, vtable)
    e.wq(vtable + 0x20, stop + 0x230)
    e.wq(vtable + 0x28, stop + 0x240)

    count = 0
    for entry_failure, sample_status, service_status, restore_failure, old in itertools.product(
            (False, True), (0, 0x55), (0, 0x66), (False, True), (0, 0x123456789abcdef0)):
        case.update(entry_failure=entry_failure, sample=sample_status, service=service_status,
                    restore_failure=restore_failure, old=old)
        e.write(gpu, bytes(0x6a00))
        e.write(intr, bytes(0x3000))
        e.wb(gpu + 0x915, 0x80)
        e.wb(gpu + 0xe00, 0x80)
        for offset, target in [(0x3b0, 0x200), (0x3a8, 0x210), (0x388, 0x220)]:
            e.wq(intr + offset, stop + target)
        e.wq(intr + 0x450 + 4 * 24, handler)
        e.wd(intr + 0x1678, 10)
        e.wq(slot, old)
        e.wq(slot + 8, 0xa5a5a5a5a5a5a5a5)
        e.write(bss + LEDGER, bytes(COUNT * 12))
        e.wd(bss + GENERATION, 7)
        expected_intr = bytearray(e.read(intr, 0x3000))
        expected_ledger = bytearray(COUNT * 12)
        events.clear()
        scratch = cursor = clock_index = references = acquisitions = 0
        # The actual direct call shape is NULL scope / repeat low byte 0.
        e.call('_nv037739rm', gpu, intr, 0, 0)
        expected = [('lock',), ('master',), ('acquire', 1)]
        if entry_failure:
            expected += [('log', MODULE, 0x6bb, 0x40), ('status', 0x40, 0x6bb),
                         ('log', MODULE, 0x6f0, 0x40), ('status', 0x40, 0x6f0)]
            expected_generation, expected_refs, expected_slot = 7, 0, old
            assert cursor == clock_index == 0
        else:
            expected += [('sample',)]
            if sample_status:
                expected += [('log', SAMPLE_MODULE, 0x44, sample_status),
                             ('status', sample_status, 0x44),
                             ('log', MODULE, 0x6f4, sample_status),
                             ('status', sample_status, 0x6f4)]
            else:
                expected += [('augment',)]
            expected += [('empty',), ('before',), ('len',),
                         ('admit',), ('clock', TIMES[0]), ('service',), ('clock', TIMES[1]),
                         ('admit',), ('clock', TIMES[2]), ('service',), ('clock', TIMES[3]),
                         ('clock', TIMES[4]), ('slow',), ('acquire', 2)]
            if restore_failure:
                expected += [('log', MODULE, 0x6cd, 0x1f), ('status', 0x1f, 0x6cd)]
                expected_refs, expected_slot = 1, 0
            else:
                expected += [('release', 2), ('release', 1)]
                expected_refs, expected_slot = 0, old
            expected_generation = 8
            struct.pack_into('<Q', expected_intr, stats + 16, TIMES[4])
            if service_status:
                struct.pack_into('<III', expected_ledger, 4 * 12, 1, service_status, 8)
            assert cursor == len(ROWS) and clock_index == len(TIMES)
        assert events == expected, (case, events, expected)
        assert references == expected_refs and e.q(slot) == expected_slot, case
        assert e.q(slot + 8) == 0xa5a5a5a5a5a5a5a5
        assert e.read(intr, 0x3000) == expected_intr, case
        assert e.read(bss + LEDGER, COUNT * 12) == expected_ledger, case
        assert e.d(bss + GENERATION) == expected_generation, case
        count += 1
    assert count == 32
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
    count = composed(e, original)
    print(json.dumps({'passed': True, 'original_sha256': original.DIGEST,
                      'composed_pass_cases': count,
                      'scope': 'Original direct wrapper through entry, context exchange, pending, selection, ordered traversal, source, expiry and restore; lower fixtures, no actual HAL or GPU proof'}, indent=2))


if __name__ == '__main__':
    main()
