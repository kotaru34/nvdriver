#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Summarize C074 admission logs from ONE module lifetime; never open a GPU."""
import argparse
import collections
import json
import re
import sys
import unittest

PREFIX = 'nv_rs_uvm_admission:'
LINE = re.compile(r'\bevent=([0-9]{1,10}) subject=([0-9]{1,20}) value=0x([0-9a-fA-F]{1,8})\s*$')
CAP = 1024
MASKS = {1: 0x1f, 2: 0x3ff, 5: 1, 8: 3}
CHANNEL = ('backing_args', 'tsg_info', 'gpu_root_gate', 'gpfifo_va_chid',
           'map_returned_some', 'bind_returned_instance', 'registry_recorded',
           'chid_in_scratch', 'bar0_pointer')
SYS = ('length_nonzero', 'page_list', 'vas_lookup', 'gpu_root_gate', 'map_returned_some')


def summarize(lines):
    counts = collections.Counter()
    statuses = collections.Counter()
    channels = []
    sys_observations = collections.Counter()
    polls = collections.Counter()
    cache_mismatch = 0
    invalid = 0
    seen = 0
    for line in lines:
        if PREFIX not in line:
            continue
        seen += 1
        if seen > CAP:
            continue
        match = LINE.fullmatch(line.split(PREFIX, 1)[1].strip())
        if match is None:
            invalid += 1
            continue
        event, subject, value = int(match[1]), int(match[2]), int(match[3], 16)
        if event not in range(1, 9) or subject >= 1 << 64 or value & ~MASKS.get(event, 0xffffffff):
            invalid += 1
            continue
        counts[str(event)] += 1
        if event == 1:
            sys_observations[f'0x{value:x}'] += 1
        elif event == 2:
            channels.append({'runlist': subject >> 32, 'chid': subject & 0xffffffff,
                             'flags': f'0x{value:x}',
                             'missing_observations': [name for i, name in enumerate(CHANNEL) if not value & (1 << i)],
                             'scratch_at_capacity': bool(value & 512)})
        elif event == 5:
            cache_mismatch += int(value == 0)
        elif event == 8:
            polls[('exhausted', 'clear_observed', 'exhausted_read_error', 'ambiguous_clear_read_error')[value]] += 1
        else:
            statuses[f'{event}:0x{value:x}'] += 1
    return {'records': seen, 'invalid_records': invalid, 'cap_reached_or_exceeded': seen >= CAP,
            'possibly_mixed_or_duplicate': seen > CAP,
            'event_counts': dict(counts), 'sys_flags_counts': dict(sys_observations),
            'sys_missing_observations': {flags: [name for i, name in enumerate(SYS) if not int(flags, 16) & (1 << i)] for flags in sys_observations},
            'channels': channels, 'cache_count_mismatches': cache_mismatch,
            'returned_status_counts': dict(statuses), 'runlist_polls': dict(polls),
            'gpu_completion': 'not_observable',
            'scope': 'one module lifetime assumed; no cross-event identity or completion proof; missing records are unknown'}


class Tests(unittest.TestCase):
    def test_empty(self):
        self.assertEqual(summarize(['unrelated'])['records'], 0)

    def test_channel(self):
        r = summarize([f'{PREFIX} event=2 subject={6 << 32 | 64} value=0x1ef',
                       f'{PREFIX} event=2 subject=65 value=0x3ff'])
        self.assertEqual(r['channels'][0]['missing_observations'], ['map_returned_some'])
        self.assertEqual(r['channels'][0]['runlist'], 6)
        self.assertTrue(r['channels'][1]['scratch_at_capacity'])
        self.assertEqual(r['gpu_completion'], 'not_observable')

    def test_poll(self):
        r = summarize([f'{PREFIX} event=8 subject=0 value=0x{x:x}' for x in range(4)])
        self.assertEqual(r['runlist_polls'], dict.fromkeys(('exhausted', 'clear_observed', 'exhausted_read_error', 'ambiguous_clear_read_error'), 1))

    def test_invalid_and_cap(self):
        r = summarize([f'{PREFIX} event=8 subject=0 value=0x4', f'{PREFIX} bad'] + [f'{PREFIX} event=5 subject=0 value=0x0'] * CAP)
        self.assertEqual(r['invalid_records'], 2)
        self.assertEqual(r['cache_count_mismatches'], CAP - 2)
        self.assertTrue(r['possibly_mixed_or_duplicate'])

    def test_sys_and_status(self):
        r = summarize([f'{PREFIX} event=1 subject=4 value=0xf', f'{PREFIX} event=6 subject=0 value=0x51'])
        self.assertEqual(r['sys_missing_observations']['0xf'], ['map_returned_some'])
        self.assertEqual(r['returned_status_counts']['6:0x51'], 1)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('trace', nargs='?', help='saved log or - for stdin')
    p.add_argument('--self-test', action='store_true')
    a = p.parse_args()
    if a.self_test:
        return 0 if unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(Tests)).wasSuccessful() else 1
    if a.trace is None:
        p.error('provide saved log or --self-test')
    if a.trace == '-':
        r = summarize(sys.stdin)
    else:
        with open(a.trace, encoding='utf-8', errors='replace') as f:
            r = summarize(f)
    print(json.dumps(r, indent=2, sort_keys=True))
    return 0 if r['records'] and not r['invalid_records'] and not r['possibly_mixed_or_duplicate'] else 2


if __name__ == '__main__':
    raise SystemExit(main())
