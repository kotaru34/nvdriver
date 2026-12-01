#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Original context-record lifecycle with explicit map/allocator fixtures."""
import argparse
import itertools
import json
from pathlib import Path

MODULE = 0xe89599d
MASK32 = (1 << 32) - 1
MASK64 = (1 << 64) - 1


def records(e):
    config = e.by_name['_nv059514rm']
    parent, entry, global_alloc, local_alloc = [e.allocate(0x80) for _ in range(4)]
    lock = e.allocate(8)
    e.wq(config, global_alloc)
    e.wq(config + 0x10, lock)
    key = 1
    events, case = [], {}
    value = 0xabcdef0123456789

    def isr(_a):
        events.append(('isr',))
        return int(case['isr'])

    def find_parent(_a):
        events.append(('parent',))
        return parent

    def allocator():
        return local_alloc if case['explicit'] or (case['isr'] and case['local']) else global_alloc

    def lookup(a):
        assert a[:2] == [parent + 8, key], a
        events.append(('lookup',))
        return entry if case['found'] else 0

    def alloc(a):
        assert a[:2] == [allocator(), 0x38], a
        events.append(('alloc',))
        return entry if case['allocated'] else 0

    def insert(a):
        assert a[:3] == [parent + 8, key, entry], a
        assert e.d(entry) == case['seed'] and e.q(entry + 8) == value
        events.append(('insert',))
        # The return is not consumed by original.
        return 0x55

    def remove(a):
        assert a[:2] == [parent + 8, entry], a
        assert e.d(entry) == 0
        events.append(('remove',))
        return 0

    def free(a):
        if a[1] == entry:
            assert a[0] == allocator() and e.d(entry) == 0, a
            assert e.q(entry + 8) == value
            events.append(('free',))
        else:
            assert a[:2] == [global_alloc, parent], a
            events.append(('free_parent',))
        return 0

    def remaining(a):
        assert a[0] == parent + 8, a
        events.append(('remaining',))
        return case['remaining']

    def allowed(_a):
        events.append(('allowed',))
        return int(case['allowed'])

    def destroy(a):
        assert a[0] == parent + 8, a
        events.append(('destroy',))
        return 0

    def lock_fn(a):
        assert a[0] == lock, a
        events.append(('lock',))
        return 0

    def unlink(a):
        assert a[:2] == [config + 0x18, parent], a
        events.append(('unlink_parent',))
        return 0

    def unlock(a):
        assert a[0] == lock, a
        events.append(('unlock',))
        return 0

    def log(a):
        assert a[0] == MODULE and a[1] & 0xffff == 0, a
        events.append(('log', a[1] >> 16))
        return 0

    def assertion(a):
        events.append(('assert', a[0]))
        return 0

    hooks = [e.install(target, fn) for target, fn in [
        ('_nv052751rm', isr), ('_nv016378rm', find_parent),
        ('_nv043255rm', lookup), ('_nv015312rm', alloc),
        ('_nv043258rm', insert), ('_nv043273rm', lambda a: remove(a) if a[0] == parent + 8 else unlink(a)),
        ('_nv015317rm', free), ('_nv043247rm', remaining),
        ('_nv052698rm', allowed), ('_nv043248rm', destroy),
        ('_nv052743rm', lock_fn), ('_nv052747rm', unlock),
        ('_nv047869rm', log), ('_nv046745rm', assertion)]]

    def prefix(explicit, irq):
        return [] if explicit else [('isr',)] + ([('parent',)] if irq else [])

    acquisitions = 0
    for explicit, irq, local, found, allocated, seed in itertools.product(
            (False, True), (False, True), (False, True),
            (False, True), (False, True), (0, 1, MASK32)):
        case.update(explicit=explicit, isr=irq, local=local,
                    found=found, allocated=allocated, seed=seed)
        e.wq(parent, local_alloc if local else 0)
        e.write(entry, b'\xa5' * 0x38)
        e.wd(entry, seed)
        e.wq(entry + 8, value)
        expected_bytes = bytearray(e.read(entry, 0x38))
        events.clear()
        expected = prefix(explicit, irq) + [('lookup',)]
        if found:
            count, pointer = (seed + 1) & MASK32, value
            result = entry + 8
        else:
            expected.append(('alloc',))
            if allocated:
                expected.append(('insert',))
                count, pointer = 1, 0
                result = entry + 8
            else:
                expected += [('log', 0x1ee), ('assert', 0x1ee)]
                count, pointer, result = seed, value, 0
        import struct
        struct.pack_into('<I', expected_bytes, 0, count)
        struct.pack_into('<Q', expected_bytes, 8, pointer)
        actual = e.call('_nv016376rm', parent, key, local_alloc if explicit else 0)
        assert actual == result and events == expected, (case, actual, events, expected)
        assert e.read(entry, 0x38) == expected_bytes
        acquisitions += 1
    assert acquisitions == 96

    releases = 0
    for explicit, irq, local, seed, rest, permitted in itertools.product(
            (False, True), (False, True), (False, True),
            (0, 1, 2, MASK32), (0, 1), (False, True)):
        case.update(explicit=explicit, isr=irq, local=local,
                    remaining=rest, allowed=permitted)
        e.wq(parent, local_alloc if local else 0)
        e.write(entry, b'\xa5' * 0x38)
        e.wd(entry, seed)
        e.wq(entry + 8, value)
        expected_bytes = bytearray(e.read(entry, 0x38))
        count = (seed - 1) & MASK32
        struct.pack_into('<I', expected_bytes, 0, count)
        events.clear()
        expected = prefix(explicit, irq)
        if count == 0:
            expected += [('remove',), ('free',), ('isr',)]
            if not irq:
                expected.append(('remaining',))
                if not rest:
                    expected.append(('allowed',))
                    if not permitted:
                        expected += [('log', 0x20b), ('assert', 0x20b)]
                    expected += [('destroy',), ('lock',), ('unlink_parent',),
                                 ('unlock',), ('free_parent',)]
        actual = e.call('_nv016377rm', parent, entry, local_alloc if explicit else 0)
        assert actual == count and events == expected, (case, seed, actual, events, expected)
        assert e.read(entry, 0x38) == expected_bytes
        releases += 1
    assert releases == 128
    for hook in hooks:
        e.cpu.hook_del(hook)
    e.handlers.clear()
    return acquisitions, releases


def parents(e):
    config = e.by_name['_nv059514rm']
    parent, allocator, task_lock, isr_lock = [e.allocate(0x80) for _ in range(4)]
    e.wq(config, allocator)
    e.wq(config + 0x10, task_lock)
    e.wq(config + 0x28, isr_lock)
    case, events = {}, {}

    def record(event):
        events.setdefault('calls', []).append(event)

    def isr(_a):
        record('isr')
        return int(case['isr'])

    def thread(_a):
        record('thread')
        return case['thread']

    def lock(a):
        assert a[0] == (isr_lock if case['isr'] else task_lock), a
        record('lock')
        return 0

    def unlock(a):
        assert a[0] == (isr_lock if case['isr'] else task_lock), a
        record('unlock')
        return 0

    def lookup(a):
        assert a[:2] == [config + 0x18, case['thread']], a
        record('lookup')
        return parent if case['found'] else 0

    def first(a):
        assert a[0] == config + 0x30, a
        record('first')
        e.wq(a[1], 0x1234)
        return parent if case['found'] else 0

    def allowed(_a):
        record('allowed')
        return int(case['allowed'])

    def alloc(a):
        assert a[:2] == [allocator, 0x40], a
        record('alloc')
        return parent if case['allocated'] else 0

    def init(a):
        assert a[:2] == [parent + 8, 0x10] and e.q(parent) == case['thread'], a
        record('init')
        return 0

    def insert(a):
        assert a[:3] == [config + 0x18, case['thread'], parent], a
        record('insert')
        return 0x55

    def log(a):
        assert a[:2] == [MODULE, 0x1c90000], a
        record('log')
        return 0

    def assertion(a):
        assert a[0] == 0x1c9, a
        record('assert')
        return 0

    hooks = [e.install(target, fn) for target, fn in [
        ('_nv052751rm', isr), ('_nv052749rm', thread),
        ('_nv052743rm', lock), ('_nv052747rm', unlock),
        ('_nv043255rm', lookup), ('_nv043253rm', first),
        ('_nv052698rm', allowed), ('_nv015312rm', alloc),
        ('_nv043256rm', init), ('_nv043258rm', insert),
        ('_nv047869rm', log), ('_nv046745rm', assertion)]]
    lookups = 0
    for irq, found, thread_id in itertools.product(
            (False, True), (False, True), (1, 0x123456789abcdef0)):
        case.update(isr=irq, found=found, thread=thread_id)
        events['calls'] = []
        expected = ['isr', 'lock', 'first', 'unlock'] if irq else [
            'isr', 'thread', 'lock', 'lookup', 'unlock']
        assert e.call('_nv016378rm') == (parent if found else 0)
        assert events['calls'] == expected, (case, events, expected)
        lookups += 1
    creates = 0
    for permitted, allocated, thread_id in itertools.product(
            (False, True), (False, True), (1, 0x123456789abcdef0)):
        case.update(isr=False, allowed=permitted, allocated=allocated, thread=thread_id)
        events['calls'] = []
        e.write(parent, b'\xa5' * 0x80)
        expected = ['allowed'] + ([] if permitted else ['log', 'assert']) + ['alloc']
        if allocated:
            expected += ['thread', 'init', 'lock', 'insert', 'unlock']
        assert e.call('_nv016379rm') == (parent if allocated else 0)
        assert events['calls'] == expected, (case, events, expected)
        expected_bytes = thread_id.to_bytes(8, 'little') if allocated else b'\xa5' * 8
        assert e.read(parent, 0x80) == expected_bytes + b'\xa5' * 0x78
        creates += 1
    for hook in hooks:
        e.cpu.hook_del(hook)
    e.handlers.clear()
    return lookups, creates


def identity(e):
    out = e.allocate(16)
    sentinel = 0xabcdef0123456789
    events, case = [], {}

    def thread(a):
        assert e.q(a[0]) == 0
        events.append('thread')
        if case['writes']:
            e.wq(a[0], case['pid'])
        return case['status']

    def cpu(_a):
        events.append('cpu')
        return case['cpu']

    e.install('os_get_current_thread', thread)
    e.install('os_get_cpu_number', cpu)
    cases = 0
    for output, writes, pid, status in itertools.product(
            (False, True), (False, True), (0, 0x123456789abcdef0), (0, 0x55)):
        case.update(writes=writes, pid=pid, status=status)
        e.wq(out, sentinel)
        e.wq(out + 8, sentinel)
        events.clear()
        actual = e.call('_nv049648rm', out if output else 0)
        assert actual == (status if output else 0x1f)
        assert events == (['thread'] if output else [])
        assert e.q(out) == (sentinel if not output else pid if writes and status == 0 else 0)
        assert e.q(out + 8) == sentinel
        cases += 1
    for cpu_number in (0, 1, 255, MASK32):
        case['cpu'] = cpu_number
        events.clear()
        assert e.call('_nv049647rm') == cpu_number and events == ['cpu']
    return cases, 4


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--object', type=Path, required=True)
    args = parser.parse_args()
    if not __debug__:
        parser.error('assertions must be enabled')
    import rmapi_binary_emulator as original
    original.ORIGINAL = args.object.resolve(strict=True)
    e = original.Emulator()
    acquire, release = records(e)
    e.reset()
    lookups, creates = parents(e)
    e.reset()
    thread, cpu = identity(e)
    print(json.dumps({'passed': True, 'original_sha256': original.DIGEST,
                      'record_acquire_cases': acquire, 'record_release_cases': release,
                      'parent_lookup_cases': lookups, 'parent_create_cases': creates,
                      'thread_identity_cases': thread, 'cpu_identity_cases': cpu,
                      'scope': 'Original record lifecycle and identity leaves; fixture map/allocator/OS calls, no real map or GPU proof'}, indent=2))


if __name__ == '__main__':
    main()
