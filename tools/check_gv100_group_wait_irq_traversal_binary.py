#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Original ordered stall traversal and entry-generation probes, no GPU."""
import argparse
import itertools
import json
from pathlib import Path
import struct

MODULE = 0xea40399
ROWS = (4, 3, 4, 0x25, 2, 0xb1)
SELECTED = ((), (4,), (4, 0x25, 2, 0xb1))
COUNT = 179
LEDGER = 0x18b80
GENERATION = 0x193e4  # PC32 addend 0x193e0 plus 4
MASK32 = (1 << 32) - 1


def seed():
    rows = bytearray(COUNT * 12)
    for index, count, status, gen in [(4, 9, 0x55, 6), (2, 12, 0x55, 7), (0x25, 8, 0x55, 7)]:
        struct.pack_into('<III', rows, index * 12, count, status, gen)
    return rows


def traversal(e, original):
    gpu, intr = e.allocate(0x5400), e.allocate(0x3000)
    selected, rows, node = e.allocate(24), e.allocate(16 * len(ROWS)), e.allocate(0x80)
    table = intr + 0x430
    bss = original.BASES['.bss']
    stop = original.STOP
    for i, index in enumerate(ROWS):
        e.write(rows + i * 16, struct.pack('<H', index) + bytes(14))
    for offset, target in [(0x388, 0x200), (0x3d0, 0x210), (0x390, 0x220), (0x1c8, 0x230)]:
        e.wq(intr + offset, stop + target)
    events = []
    cfg = {}
    cursor = 0
    source4 = 0

    def empty_mask(a):
        assert a[:2] == [selected, COUNT], a
        return int(not cfg['ids'])

    def contains(a):
        assert a[:2] == [selected, COUNT], a
        assert a[2] < COUNT
        return int(a[2] in cfg['ids'])

    def empty_table(a):
        assert a[0] == table, a
        events.append(('empty',))
        return int(cfg['empty'])

    def before(a):
        assert a[:3] == [gpu, intr, selected], a
        events.append(('before',))
        return 0x80 if cfg['before'] else 0

    def pre(a):
        assert a[:3] == [gpu, intr, 1], a
        events.append(('pre',))
        return 0

    def query(a):
        assert a[:2] == [gpu, intr], a
        events.append(('query',))
        return 0x12345678

    def acquire_node(a):
        assert a[:2] == [gpu, 0x28], a
        e.wd(node + 0x30, 0xa5a5a5a5)
        return node

    def release_node(a):
        assert a[:2] == [gpu, 0x28], a
        assert e.d(node + 0x30) == 0x12345678
        events.append(('publish', 0x12345678))
        return 0

    def length(a):
        assert a[0] == table, a
        events.append(('len',))
        return len(ROWS)

    def at(a):
        assert a[0] == table and a[1] in (0, len(ROWS) - 1), a
        return rows + 16 * a[1]

    def iterator(a):
        nonlocal cursor
        assert a[1:4] == [table, rows, rows + 16 * (len(ROWS) - 1)], a
        e.write(a[0], bytes(40))
        cursor = 0
        return a[0]

    def advance(a):
        nonlocal cursor
        if cursor == len(ROWS):
            return 0
        e.wq(a[0], rows + cursor * 16)
        cursor += 1
        return 1

    def dispatch(a):
        nonlocal source4
        index = a[2]
        assert a[:2] == [gpu, intr] and index == ROWS[cursor - 1], a
        assert index in cfg['ids'] and e.b(a[3]) == 0, a
        events.append(('dispatch', index))
        if index == 4:
            admitted, status = cfg['pair'][source4]
            source4 += 1
        elif index == 0x25:
            admitted, status = 0, 0x77
        else:
            admitted, status = 0x80, 0
        e.wb(a[3], admitted)
        if cfg['disconnect'] and source4 == 1:
            e.wb(gpu + 0x915, 0)
        if cfg['change_post']:
            e.wb(gpu + 0x97b, 0)
            e.wq(gpu + 0x4370, node)
        return status

    def finish25(a):
        assert a[0] == gpu, a
        events.append(('finish25',))
        return 0

    def after(a):
        assert a[:2] == [gpu, intr], a
        events.append(('after',))
        return 0x66

    def thermal(a):
        assert a[:2] == [gpu, intr], a
        events.append(('thermal',))
        return 0

    def log(a):
        assert a[0] == MODULE, a
        line = a[1] >> 16
        events.append(('log', line, (a[2] & MASK32) if a[1] & 0x1000 else None))
        return 0

    def assertion(a):
        events.append(('assert', a[0]))
        return 0

    def status(a):
        events.append(('status', a[0], a[1]))
        return 0

    assert e.by_name['_nv013844rm'] == original.BASES['.text'] + 0x79af00
    targets = [
        ('_nv017898rm', empty_mask), ('_nv017901rm', contains),
        ('_nv060224rm', empty_table), ('_nv060220rm', length),
        ('_nv060218rm', at), ('_nv060226rm', iterator), ('_nv060225rm', advance),
        (stop + 0x200, before), (stop + 0x210, pre),
        (stop + 0x220, query), (stop + 0x230, after),
        ('_nv031550rm', acquire_node), ('_nv031549rm', release_node),
        ('_nv037731rm', dispatch), ('_nv060498rm', finish25),
        (original.BASES['.text'] + 0x799ac0, thermal),
        ('_nv047869rm', log), ('_nv046745rm', assertion), ('_nv046747rm', status),
    ]
    hooks = [e.install(target, fn) for target, fn in targets]

    def run(kind=1, empty=False, before=False, flag=False, has_node=False,
            extra=False, therm=False, pair=((0x80, 0x55), (0x80, 0x55)),
            initial=(9, 0x55, 6), disconnect=False, reset=0, change_post=False):
        nonlocal source4, cursor
        ids = SELECTED[kind]
        cfg.update(ids=ids, empty=empty, before=before, pair=pair,
                   disconnect=disconnect, change_post=change_post)
        bitwords = [0, 0, 0]
        for index in ids:
            bitwords[index // 64] |= 1 << (index % 64)
        e.write(selected, struct.pack('<QQQ', *bitwords))
        e.wb(gpu + 0x915, 0x80)
        e.wd(gpu + 0x918, reset)
        e.wb(gpu + 0x97b, 0x80 if flag else 0)
        e.wq(gpu + 0x4370, node if has_node else 0)
        e.wb(gpu + 0xe00, 0x80 if extra else 0)
        e.wb(intr + 0x3f6, 0x80 if therm else 0)
        e.wd(intr + 0x1678, 1)
        expected_rows = seed()
        struct.pack_into('<III', expected_rows, 4 * 12, *initial)
        e.write(bss + LEDGER, bytes(expected_rows))
        e.wd(bss + GENERATION, 7)
        events.clear()
        source4 = cursor = 0
        actual = e.call('_nv013844rm', gpu, intr, selected) & 0xff

        expected = []
        any_error = over = False
        expected_cursor = 0
        if ids:
            expected.append(('empty',))
            if empty:
                expected += [('log', 0x539, None), ('assert', 0x539),
                             ('log', 0x600, 0x40), ('status', 0x40, 0x600)]
            else:
                expected.append(('before',))
                if before and flag:
                    expected.append(('pre',))
                elif before and has_node:
                    expected += [('query',), ('publish', 0x12345678)]
                expected.append(('len',))
                selected4 = 0
                for index in ROWS:
                    expected_cursor += 1
                    if reset or (disconnect and selected4):
                        any_error = False
                        break
                    if index not in ids:
                        continue
                    expected.append(('dispatch', index))
                    if index == 4:
                        admitted, code = pair[selected4]
                        selected4 += 1
                    elif index == 0x25:
                        admitted, code = 0, 0x77
                    else:
                        admitted, code = 0x80, 0
                    if not admitted:
                        continue
                    count, old, gen = struct.unpack_from('<III', expected_rows, 12 * index)
                    if code:
                        any_error = True
                        if gen != 7:
                            count, gen = 0, 7
                        elif old == code:
                            count = (count + 1) & MASK32
                            if count > 1:
                                over = True
                                expected += [('log', 0x650, index),
                                             ('log', 0x654, None), ('assert', 0x654)]
                    struct.pack_into('<III', expected_rows, index * 12, count, code, gen)
                else:
                    if extra and 0x25 in ids:
                        expected.append(('finish25',))
                    if before and flag and not change_post:
                        expected += [('after',), ('log', 0x671, 0x66), ('status', 0x66, 0x671)]
                    elif before and (has_node or change_post):
                        expected += [('query',), ('publish', 0x12345678)]
                    if therm and (2 in ids or 0xb1 in ids):
                        expected.append(('thermal',))
                    if over:
                        expected.append(('log', 0x687, 1))
        assert events == expected, (cfg, events, expected)
        assert actual == int(any_error and not over), (cfg, actual)
        assert cursor == expected_cursor, (cfg, cursor, expected_cursor)
        assert e.read(bss + LEDGER, len(expected_rows)) == expected_rows, cfg
        assert e.d(bss + GENERATION) == 7

    count = 0
    for params in itertools.product(range(3), *[(False, True)] * 6):
        run(*params)
        count += 1
    assert count == 192
    ledger_count = 0
    values = [(0, 0x55), (0x80, 0), (0x80, 0x55), (0x80, 0x66)]
    for gen, n, first, second in itertools.product((6, 7), (0, 1, MASK32), values, values):
        run(before=True, flag=True, pair=(first, second), initial=(n, 0x55, gen))
        ledger_count += 1
    assert ledger_count == 96
    run(kind=2, before=True, flag=True, disconnect=True)
    run(kind=2, reset=0x100)
    run(before=True, flag=True, change_post=True)
    for hook in hooks:
        e.cpu.hook_del(hook)
    e.handlers.clear()
    return count, ledger_count, 3


def entry_generation(e, original, rollover_only=False):
    # The movl immediate follows its disp32: PC after the relocation field
    # is +8, not +4. The rollover store targets the SAME generation dword.
    gpu, out = e.allocate(0x5400), e.allocate(8)
    bss = original.BASES['.bss']
    events, case = [], {}
    e.wb(gpu + 0x915, 0x80)

    def lock_state(a):
        assert a[0] == gpu
        events.append('lock')
        return 0

    def master(a):
        assert a[:5] == [gpu + 0x4120, 0, 0, 0, 0], a
        events.append('master')
        return 0x140000a1

    def enter(a):
        assert a[:2] == [out, 0], a
        events.append('enter')
        if not case['status']:
            e.wq(out, 0x12345678)
        return case['status']

    def clear(a):
        assert a[:3] == [bss + LEDGER, 0, COUNT * 12], a
        assert e.d(bss + GENERATION) == 0, 'generation must clear before table'
        assert e.read(bss + LEDGER, COUNT * 12) == b'\xa5' * (COUNT * 12)
        events.append('clear')
        e.write(a[0], bytes(a[2]))
        return a[0]

    def log(a):
        assert a[:3] == [MODULE, 0x6bb1000, case['status']], a
        events.append('log')
        return 0

    def assertion(a):
        assert a[:2] == [case['status'], 0x6bb], a
        events.append('status')
        return 0

    hooks = [e.install(target, fn) for target, fn in [
        ('_nv031390rm', lock_state), ('_nv053907rm', master),
        ('_nv054076rm', enter), ('_nv052705rm', clear),
        ('_nv047869rm', log), ('_nv046747rm', assertion)]]
    count = 0
    generations = (MASK32,) if rollover_only else (0, MASK32 - 1, MASK32)
    for generation, status in itertools.product(generations, (0, 0x55)):
        case['status'] = status
        e.write(bss + LEDGER, b'\xa5' * (COUNT * 12))
        e.wd(bss + GENERATION, generation)
        e.wq(out, 0)
        events.clear()
        assert e.call('_nv013843rm', gpu, out) == status
        expected = ['lock', 'master', 'enter']
        if status:
            expected += ['log', 'status']
            expected_gen, expected_table = generation, b'\xa5' * (COUNT * 12)
        elif generation == MASK32:
            expected.append('clear')
            expected_gen, expected_table = 0, bytes(COUNT * 12)
        else:
            expected_gen, expected_table = generation + 1, b'\xa5' * (COUNT * 12)
        assert events == expected, (generation, status, events)
        actual_gen = e.d(bss + GENERATION)
        assert actual_gen == expected_gen, (generation, status, actual_gen, expected_gen)
        assert e.read(bss + LEDGER, COUNT * 12) == expected_table
        assert e.q(out) == (0 if status else 0x12345678)
        count += 1
    for hook in hooks:
        e.cpu.hook_del(hook)
    e.handlers.clear()
    assert count == (2 if rollover_only else 6)
    return count


def entry_admission(e, original):
    gpu, out = e.allocate(0x5400), e.allocate(8)
    bss = original.BASES['.bss']
    events, case = [], {}
    e.wd(gpu + 0xc9c, 0x1234)

    def lock_state(a):
        assert a[0] == gpu, a
        events.append(('lock',))
        return case['locked']

    def allowed(a):
        assert a[0] == 0x1234, a
        events.append(('allowed',))
        return case['allowed']

    def master(a):
        assert a[:5] == [gpu + 0x4120, 0, 0, 0, 0], a
        events.append(('master',))
        return case['master']

    def enter(a):
        assert a[:2] == [out, 0] and e.q(out) == 0, a
        events.append(('enter',))
        if not case['status']:
            e.wq(out, 0x12345678)
        return case['status']

    def log(a):
        assert a[0] == MODULE, a
        line = a[1] >> 16
        assert line in (0x69b, 0x6af, 0x6bb), a
        events.append(('log', line, (a[2] & MASK32) if a[1] & 0x1000 else None))
        return 0

    def assertion(a):
        assert a[0] == 0x69b, a
        events.append(('assert', a[0]))
        return 0

    def status(a):
        assert a[:2] == [case['status'], 0x6bb], a
        events.append(('status', a[0], a[1]))
        return 0

    hooks = [e.install(target, fn) for target, fn in [
        ('_nv031390rm', lock_state), ('_nv054098rm', allowed),
        ('_nv053907rm', master), ('_nv054076rm', enter),
        ('_nv047869rm', log), ('_nv046745rm', assertion),
        ('_nv046747rm', status)]]
    # The 0x918 gate reads a WORD, not the entire dword.
    flags = [(0x80, 0, 0, 0), (0, 0, 0, 0), (0x80, 0x80, 0, 0),
             (0x80, 0, 1, 0), (0x80, 0, 0x100, 0),
             (0x80, 0, 0, 0x80), (0x80, 0, 0x10000, 0)]
    count = 0
    for locked, admitted, raw, connection, context_status in itertools.product(
            (0, 0x80), (0, 0x80), (0x140000a1, MASK32), flags, (0, 0x55)):
        attached, reset917, reset918, reset926 = connection
        case.update(locked=locked, allowed=admitted, master=raw, status=context_status)
        e.wb(gpu + 0x915, attached)
        e.wb(gpu + 0x917, reset917)
        e.wd(gpu + 0x918, reset918)
        e.wb(gpu + 0x926, reset926)
        e.wq(out, 0)
        e.write(bss + LEDGER, b'\xa5' * (COUNT * 12))
        e.wd(bss + GENERATION, 7)
        events.clear()
        actual = e.call('_nv013843rm', gpu, out)
        expected = [('lock',)]
        if locked:
            expected.append(('allowed',))
            if not admitted:
                expected += [('log', 0x69b, None), ('assert', 0x69b)]
        expected.append(('master',))
        if raw == MASK32:
            expected.append(('log', 0x6af, MASK32))
        if not attached or reset917 or reset918 & 0xffff or reset926:
            code = 0xf
        else:
            expected.append(('enter',))
            code = context_status
            if code:
                expected += [('log', 0x6bb, code), ('status', code, 0x6bb)]
        assert actual == code and events == expected, (case, connection, actual, events, expected)
        assert e.q(out) == (0 if code else 0x12345678)
        assert e.d(bss + GENERATION) == (7 if code else 8)
        assert e.read(bss + LEDGER, COUNT * 12) == b'\xa5' * (COUNT * 12)
        count += 1
    for hook in hooks:
        e.cpu.hook_del(hook)
    e.handlers.clear()
    assert count == 112
    return count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--object', type=Path, required=True)
    parser.add_argument('--entry-only', action='store_true',
                        help='only C058 outstanding rollover cases and new admission matrix')
    args = parser.parse_args()
    if not __debug__:
        parser.error('assertions must be enabled')
    import rmapi_binary_emulator as original
    original.ORIGINAL = args.object.resolve(strict=True)
    e = original.Emulator()
    result = {'passed': True, 'original_sha256': original.DIGEST}
    if not args.entry_only:
        life, ledger, edges = traversal(e, original)
        result.update(lifecycle_cases=life, ledger_cases=ledger, edge_cases=edges)
        e.reset()
    result['entry_generation_cases'] = entry_generation(e, original, args.entry_only)
    e.reset()
    result['entry_admission_cases'] = entry_admission(e, original)
    result['scope'] = ('Original entry instructions; lock/context/HAL/diagnostic fixtures, no GPU or real context proof'
                       if args.entry_only else
                       'Original traversal/entry instructions; iterator/source/context/HAL/diagnostic fixtures, no GPU or real context proof')
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
