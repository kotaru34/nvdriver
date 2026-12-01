#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Selected GV100 group wait predicate oracle; no live GPU or native execution."""
import argparse
import itertools
import json
from pathlib import Path


def pbdma_cases():
    for group in (0, 1, 0x321, 0xfff):
        other = (group + 1) & 0xfff
        for state, current_type, next_type, current, nxt in itertools.product(
                range(8), range(2), range(2), (group, other), (group, other)):
            raw = current | (current_type << 12) | (state << 13) | (nxt << 16) | (next_type << 28)
            busy = state != 0 and ((current_type == 1 and current == group)
                                  or (state >= 4 and next_type == 1 and nxt == group))
            logs = []
            if state != 0 and current_type == 0:
                logs += [('log', 0x4600000), ('assert', 0x460)]
            if state >= 4 and next_type == 0:
                logs += [('log', 0x4630000), ('assert', 0x463)]
            yield group, raw, int(busy), logs


def engine_cases():
    fields = ((0, 0), (1, 0), (0, 0), (0, 0), (0, 0), (0, 1), (1, 0), (1, 1))
    for group, chid in ((0, 1), (1, 0xfff), (0xfff, 0), (0x321, 0x123), (17, 17)):
        other = (group + 1) & 0xfff
        if other == chid:
            other = (other + 1) & 0xfff
        ids = (group, chid, other)
        for context, current_type, next_type, current, nxt in itertools.product(
                range(8), range(2), range(2), ids, ids):
            raw = current | (current_type << 12) | (context << 13) | (nxt << 16) | (next_type << 28)
            selected = group if current_type else chid
            cur_enabled, next_enabled = fields[context]
            busy = (cur_enabled and current == selected) or (next_enabled and nxt == selected)
            yield group, chid, raw, int(busy)


def run(e, stop):
    gpu = e.allocate(0x4200)
    fifo = e.allocate(0x200)
    group = e.allocate(0x200)
    physical = e.allocate(0x500)
    channel = e.allocate(0x300)
    e.wq(physical + 0x470, channel)
    e.wq(physical + 0x398, group)
    e.wq(fifo + 0x1b8, stop + 0x200)
    pbdma_id, engine_index, engine_descriptor = 3, 7, 0x12345678
    events = []
    raw = 0
    expected_register = 0

    def read(a):
        assert a[:5] == [gpu + 0x4120, 0, 0, expected_register, 0], a
        events.append(('read', a[3]))
        return raw

    def lookup(a):
        assert a[:5] == [gpu, fifo, 0, engine_descriptor, 1], a
        e.wd(a[5], engine_index)
        events.append(('lookup', engine_index))
        return 0

    def get_fifo(_):
        events.append(('fifo',))
        return fifo

    def diagnostic(a):
        assert a[0] == 0xe1b64ae and a[1] in (0x4600000, 0x4630000), a
        events.append(('log', a[1]))
        return 0

    def assertion(a):
        assert a[0] in (0x460, 0x463), a
        events.append(('assert', a[0]))
        return 0

    # All hooks are installed before either original leaf executes.
    e.install('_nv053907rm', read)
    e.install('_nv030608rm', get_fifo)
    e.install('_nv047869rm', diagnostic)
    e.install('_nv046745rm', assertion)
    e.install(stop + 0x200, lookup)

    expected_register = 0x3080 + 4 * pbdma_id
    pbdma = 0
    for group_id, raw, busy, logs in pbdma_cases():
        e.wd(group + 0x128, group_id)
        events.clear()
        actual = e.call('_nv028059rm', gpu, fifo, pbdma_id, group)
        assert actual == busy, (group_id, hex(raw), actual, busy)
        assert events == [('read', expected_register)] + logs, (hex(raw), events)
        pbdma += 1

    expected_register = 0x2640 + 8 * engine_index
    engine = 0
    for group_id, chid, raw, busy in engine_cases():
        e.wd(group + 0x128, group_id)
        e.wd(channel + 0x274, chid)
        events.clear()
        actual = e.call('_nv028037rm', gpu, fifo, engine_descriptor, physical)
        assert actual == busy, (group_id, chid, hex(raw), actual, busy)
        assert events == [('fifo',), ('lookup', engine_index), ('read', expected_register)], events
        engine += 1
    assert (pbdma, engine) == (512, 1440)
    return pbdma, engine


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--object', type=Path, required=True)
    args = parser.parse_args()
    if not __debug__:
        parser.error('assertions must be enabled')
    import rmapi_binary_emulator as original
    original.ORIGINAL = args.object.resolve(strict=True)
    e = original.Emulator()
    pbdma, engine = run(e, original.STOP)
    print(json.dumps({'passed': True, 'original_sha256': original.DIGEST,
                      'pbdma_cases': pbdma, 'engine_cases': engine,
                      'scope': 'Original group-wait predicates; register/lookup/diagnostic fixtures, no wait-loop or GPU proof'}, indent=2))


if __name__ == '__main__':
    main()
