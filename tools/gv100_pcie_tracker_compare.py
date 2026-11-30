#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Correlate saved stock 580.178.04 tracker lines with C007 channel snapshots."""
import argparse
from collections import Counter
import json
from pathlib import Path
import re

from gv100_pcie_channel_compare import parse, compare

MARKER = 'Tracker entry for value '
# uvm_tracker.c:285 and uvm_channel.c:2378 at tag 580.178.04.
TRACKER = re.compile(r'Tracker entry for value (\d+) \(sema VA 0x[0-9a-fA-F]+\) channel ID (\d+):(\d+) \(0x([0-9a-fA-F]+):0x([0-9a-fA-F]+)\) (CE|SEC2|WLC|LCIC) (\d+) GPU .+')


def correlate(before, after, lines):
    comparison = compare(before, after)
    observed = Counter()
    unparsed = 0
    for line in lines:
        if MARKER not in line:
            continue
        m = TRACKER.search(line)
        if not m:
            unparsed += 1
            continue
        value, rl, chid, rl_hex, chid_hex, kind, engine = m.groups()
        try:
            value, rl, chid, engine = map(int, (value, rl, chid, engine))
            if (value >= 2**64 or any(v >= 2**32 for v in (rl, chid, engine)) or
                (rl, chid) != (int(rl_hex, 16), int(chid_hex, 16))):
                raise ValueError('inconsistent tracker fields')
        except ValueError:
            unparsed += 1
            continue
        observed[rl, chid, kind, engine, value] += 1
    rows = []
    for (rl, chid, kind, engine, value), count in sorted(observed.items()):
        pair = (rl, chid)
        before_slots = [s for s, r in before['rows'].items() if (r['rl'], r['chid']) == pair]
        after_slots = [s for s, r in after['rows'].items() if (r['rl'], r['chid']) == pair]
        stable = [r for r in comparison['matched'] if (r['runlist'], r['chid']) == pair]
        candidate = None
        if len(before_slots) > 1 or len(after_slots) > 1:
            observation = 'ambiguous_visible_identity'
        elif len(stable) == 1:
            observation = 'stable_visible_candidate'
            candidate = stable[0]
        else:
            observation = 'no_stable_visible_match'
        rows.append({'runlist': rl, 'chid': chid, 'kind': kind, 'engine_index': engine,
                     'tracker_target': value, 'log_lines': count, 'observation': observation,
                     'candidate': candidate})
    return {'tracker_entries': rows, 'recognized_lines': sum(observed.values()),
            'unparsed_tracker_lines': unparsed, 'before': comparison['before'],
            'after': comparison['after'], 'gpu_completion': 'unknown',
            'scope': 'Caller attests one GPU, one bridge lifetime, log bracketed by snapshots. Visible candidates only; omitted channels and fallback IDs may hide ambiguity. No completion or causal inference.'}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('before', type=Path)
    p.add_argument('log', type=Path)
    p.add_argument('after', type=Path)
    p.add_argument('--single-gpu-same-lifetime-bracketed', action='store_true', required=True)
    a = p.parse_args()
    try:
        with a.log.open(encoding='utf-8', errors='replace') as log:
            result = correlate(parse(a.before.read_text()), parse(a.after.read_text()), log)
    except (OSError, ValueError) as e:
        p.exit(2, f'ERROR: {e}\n')
    print(json.dumps(result, indent=2))
    return 0 if result['recognized_lines'] else 2


if __name__ == '__main__':
    raise SystemExit(main())
