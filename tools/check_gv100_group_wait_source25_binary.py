#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Original source25 queue/status with controlled backing and callback fixtures."""
import argparse
import itertools
import json
from pathlib import Path
import struct

MODULE = 0xe61c054
KINDS = (0, 0xdead0000, 1, 0x10001, 0x20001, 0x30001, 0x40001,
         0x50001, 0x60001, 0x70001, 0x80001, 0xffff0001, 2)
FLAGS = (0x10, 0x40, 0x80, 0x100, 0x200)


def run(e, original):
    gpu, obj, ring, getnode, putnode, info, mirror = [
        e.allocate(size) for size in (0x6e70, 0x300, 102 * 40, 0x80, 0x80, 0x100, 0x80)]
    events, case, registers = [], {}, {}
    marker = 0x12345678

    def rd(a):
        assert a[:3] == [gpu + 0x4120, 0, 0] and a[4] == 0, a
        assert a[3] in registers, a
        events.append(('read', a[3]))
        return registers[a[3]]

    def wr(a):
        assert a[:3] == [gpu + 0x4120, 0, 0] and a[5] == 0, a
        assert a[3] in registers, a
        events.append(('write', a[3], a[4]))
        registers[a[3]] = a[4]
        return 0x55

    def handler(number, a):
        if number == 781:
            assert a[:4] == [gpu, original.BASES['.text'] + 0xe5040, info + 0x90, 0x1001], a
        else:
            assert a[0] == gpu, a
            if number != 325:
                assert a[1] == obj, a
            if number in (500, 502):
                assert a[2] == ring + 40 * e.d(obj + 0x20), a
        events.append(('call', number))
        if case['change_route']:
            e.wb(gpu + 0x4de7, 0x80)
        return case['status']

    def log(a):
        assert a[0] == MODULE and a[1] in (0x2271000, 0x3001000), a
        events.append(('log', a[1] >> 16, a[2] & 0xffffffff))
        return 0

    hooks = [e.install(target, fn) for target, fn in [
        ('_nv053907rm', rd), ('_nv053912rm', wr), ('_nv047869rm', log)]]
    for number, name in [(500, '_nv060500rm'), (502, '_nv060502rm'),
                         (503, '_nv060503rm'), (781, '_nv049781rm'),
                         (499, '_nv060499rm'), (501, '_nv060501rm'),
                         (325, '_nv034325rm')]:
        hooks.append(e.install(name, lambda a, n=number: handler(n, a)))

    def initialise(indexed, route, start, end, kind, status, bits=0, change_route=False):
        case.update(status=status, change_route=change_route)
        for ptr, size in [(gpu, 0x6e70), (obj, 0x300), (ring, 4080),
                          (getnode, 0x80), (putnode, 0x80), (info, 0x100), (mirror, 0x80)]:
            e.write(ptr, bytes(size))
        e.wb(obj + 0x238, 0x80 if indexed else 0)
        e.wq(obj + 8, ring)
        e.wq(obj + 0x118, info)
        e.wq(obj + 0x120, getnode)
        e.wq(obj + 0x128, putnode)
        e.wd(info + 0xac, marker)
        e.wd(getnode + 0x48, start)
        e.wd(putnode + 4, end)
        e.wb(gpu + 0x4de7, 0x80 if route == 1 else 0)
        e.wb(gpu + 0x5400, 0x80 if route in (1, 2, 3) else 0)
        e.wq(gpu + 0x5408, mirror if route in (1, 2, 4) else 0)
        for i in range(102):
            e.wd(ring + 40*i + 0xc, kind)
        registers.clear()
        for base in (0xf000, 0x8f000):
            registers.update({base + 0x28: bits, base + 0x38: end * 40, base + 0x3c: start * 40})
        e.wd(mirror + 0x28, bits)
        e.wd(mirror + 0x38, end * 40)
        e.wd(mirror + 0x3c, start * 40)
        events.clear()

    def expected_record(kind, status, expected, state):
        if kind in (0, 0xdead0000):
            expected.append(('call', 500))
        elif kind == 1:
            expected.append(('call', 502))
        elif kind == 0x30001:
            expected.append(('call', 503))
        elif kind == 0x40001:
            expected.append(('call', 781))
            if status:
                expected.append(('log', 0x227, status))
        elif kind == 0x50001:
            expected.append(('call', 499))
        elif kind == 0x60001:
            state['copy'] = True
        elif kind == 0x70001:
            expected.append(('call', 501))
        elif kind == 0x80001:
            expected.append(('call', 325))
        elif kind in (0x10001, 0x20001, 0xffff0001):
            expected.append(('log', 0x300, kind >> 16))
        else:
            assert kind == 2

    def read_event(route, offset, expected):
        if route != 2:
            expected.append(('read', (0xf000 if route == 1 else 0x8f000) + offset))

    def write_event(route, offset, value, expected, state):
        if route == 2:
            state['mirror'][offset] = value
        else:
            address = (0xf000 if route == 1 else 0x8f000) + offset
            expected.append(('write', address, value))
            state['regs'][address] = value

    def expected_drain(indexed, route, start, end, kind, status, expected, state):
        if not indexed:
            read_event(route, 0x3c, expected)
        index = start
        while True:
            if not indexed:
                read_event(route, 0x38, expected)
            if index == end:
                break
            expected_record(kind, status, expected, state)
            index = (index + 1) % 102
            if indexed:
                state['indexed_get'] = index
            else:
                write_event(route, 0x3c, index * 40, expected, state)
        state['get'] = state['put'] = end

    def snapshot():
        return {ptr: bytearray(e.read(ptr, size)) for ptr, size in [
            (gpu, 0x6e70), (obj, 0x300), (ring, 4080), (getnode, 0x80),
            (putnode, 0x80), (info, 0x100), (mirror, 0x80)]}

    def state_for():
        return dict(copy=False, regs=registers.copy(),
                    mirror={off: e.d(mirror + off) for off in (0x28, 0x38, 0x3c)},
                    indexed_get=e.d(getnode + 0x48), get=e.d(obj + 0x20), put=e.d(obj + 0x24),
                    alternate=e.b(gpu + 0x4de7))

    def check(before, state, expected, label):
        if state['copy']:
            struct.pack_into('<I', before[gpu], 0x53b8, marker)
        before[gpu][0x4de7] = state['alternate']
        struct.pack_into('<I', before[obj], 0x20, state['get'])
        struct.pack_into('<I', before[obj], 0x24, state['put'])
        struct.pack_into('<I', before[getnode], 0x48, state['indexed_get'])
        for off, value in state['mirror'].items():
            struct.pack_into('<I', before[mirror], off, value)
        assert events == expected, (label, events, expected)
        assert registers == state['regs'], (label, registers, state['regs'])
        for ptr, data in before.items():
            assert e.read(ptr, len(data)) == data, (label, hex(ptr))

    ring_count = 0
    for indexed, route, kind, status in itertools.product(
            (False, True), range(5), KINDS, (0, 0x55)):
        initialise(indexed, route, 101, 0, kind, status)
        before, state, expected = snapshot(), state_for(), []
        expected_drain(indexed, route, 101, 0, kind, status, expected, state)
        e.call('_nv060504rm', gpu, obj)
        check(before, state, expected, ('ring', indexed, route, kind, status))
        ring_count += 1
    assert ring_count == 260

    multi_count = 0
    for indexed, route in itertools.product((False, True), range(5)):
        initialise(indexed, route, 100, 2, 0x30001, 0)
        before, state, expected = snapshot(), state_for(), []
        expected_drain(indexed, route, 100, 2, 0x30001, 0, expected, state)
        e.call('_nv060504rm', gpu, obj)
        check(before, state, expected, ('multi', indexed, route))
        multi_count += 1
    assert multi_count == 10

    status_count = 0
    for route, selection, status in itertools.product(range(5), range(32), (0, 0x55)):
        bits = 0x80000001 | sum(bit for i, bit in enumerate(FLAGS) if selection & (1 << i))
        initialise(False, route, 101, 0, 0x50001, status, bits)
        before, state, expected = snapshot(), state_for(), []
        read_event(route, 0x28, expected)
        for bit in FLAGS:
            if not bits & bit:
                continue
            if bit == 0x10:
                expected_drain(False, route, 101, 0, 0x50001, status, expected, state)
            elif bit == 0x40:
                expected.append(('call', 503))
            elif bit == 0x80:
                expected_record(0x40001, status, expected, state)
            elif bit == 0x100:
                expected.append(('call', 499))
            else:
                state['copy'] = True
            write_event(route, 0x28, bit, expected, state)
        e.call('_nv060505rm', gpu, obj)
        check(before, state, expected, ('status', route, selection, status))
        status_count += 1
    assert status_count == 320

    initialise(False, 2, 0, 0, 2, 0, 0x40 | 0x80, change_route=True)
    before, state = snapshot(), state_for()
    expected = [('call', 503)]
    state['alternate'] = 0x80
    write_event(1, 0x28, 0x40, expected, state)
    expected.append(('call', 781))
    write_event(1, 0x28, 0x80, expected, state)
    e.call('_nv060505rm', gpu, obj)
    check(before, state, expected, 'route re-read')
    for hook in hooks:
        e.cpu.hook_del(hook)
    e.handlers.clear()
    return ring_count, multi_count, status_count, 1


def leaf_cases(e, original):
    group = e.allocate(0x100)
    for mask in (0, 1, 0x80000001, 0xffffffff):
        e.write(group, b'\xa5' * 0x100)
        e.wd(group + 0x48, mask)
        before = e.read(group, 0x100)
        assert e.call('_nv031338rm', group) == mask
        assert e.read(group, 0x100) == before

    gpu, wrapper, lock = [e.allocate(size) for size in (0x6e70, 0x20, 0x40)]
    table = original.BASES['.bss'] + 0x120
    events, case = [], {}
    def acquire(a):
        assert a[0] == lock, a
        events.append(('acquire', a[0]))
        return case['flags']
    def release(a):
        assert a[:2] == [lock, case['flags']], a
        events.append(('release', a[0], a[1]))
        return 0
    hooks = [e.install('os_acquire_spinlock', acquire), e.install('os_release_spinlock', release)]
    count = 0
    for instance, flags in itertools.product((0, 31), (0, 0x200, 0x123456789abcdef0)):
        e.write(table, bytes(32 * 8))
        e.wq(table + 8*instance, wrapper)
        e.wd(gpu + 0xc9c, instance)
        e.write(wrapper, b'\xa5' * 0x20)
        e.wq(wrapper, lock)
        case['flags'] = flags
        events.clear()
        assert e.call('_nv054118rm', gpu) == 0
        assert e.q(wrapper + 8) == flags
        e.call('_nv054119rm', gpu, 0xdeadbeef)
        assert events == [('acquire', lock), ('release', lock, flags)]
        assert e.q(wrapper + 8) == flags and e.q(wrapper) == lock
        assert e.read(wrapper + 16, 16) == b'\xa5' * 16
        count += 1
    for hook in hooks:
        e.cpu.hook_del(hook)
    e.handlers.clear()
    return 4, count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--object', type=Path, required=True)
    args = parser.parse_args()
    if not __debug__:
        parser.error('assertions must be enabled')
    import rmapi_binary_emulator as original
    original.ORIGINAL = args.object.resolve(strict=True)
    e = original.Emulator()
    ring, multi, status, reroute = run(e, original)
    e.reset()
    masks, locks = leaf_cases(e, original)
    print(json.dumps({'passed': True, 'original_sha256': original.DIGEST,
                      'queue_record_cases': ring, 'queue_wrap_cases': multi,
                      'status_cases': status, 'route_resample_cases': reroute,
                      'group_mask_field_cases': masks, 'spinlock_pair_cases': locks,
                      'scope': 'Original queue/status and lock/mask instructions; fixture callbacks, register IO and OS spinlocks, no DMA, actual lock or GPU proof'}, indent=2))


if __name__ == '__main__':
    main()
