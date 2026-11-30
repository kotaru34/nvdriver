#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Compare saved C007 CPU USERD snapshots from ONE bridge module lifetime."""
import argparse
import json
from pathlib import Path
import re

ROW = re.compile(r'slot=(\d+) gen=(\d+) rl=(\d+) chid=(\d+) doorbell=(mmio|shadow) get=(\d+) put=(\d+) notifier=0x([0-9a-f]{4})')
SUMMARY = re.compile(r'total=(\d+) shown=(\d+) omitted=(\d+) invalid=(\d+) completion=unknown')


def parse(text):
    if len(text) > 4096 or not text.endswith('\n'):
        raise ValueError('incomplete or oversized snapshot')
    lines = text.splitlines()
    summary = SUMMARY.fullmatch(lines[-1])
    if not summary:
        raise ValueError('missing snapshot summary')
    total, shown, omitted, invalid = map(int, summary.groups())
    if shown != len(lines) - 1 or shown > 24 or total > 256 or total != shown + omitted or invalid > omitted:
        raise ValueError('inconsistent snapshot counts')
    rows = {}
    generations = set()
    for line in lines[:-1]:
        match = ROW.fullmatch(line)
        if not match:
            raise ValueError('invalid snapshot row')
        slot, gen, rl, chid, doorbell, get, put, notifier = match.groups()
        slot, gen, rl, chid, get, put = map(int, (slot, gen, rl, chid, get, put))
        if (slot >= 256 or slot in rows or gen in generations or not 0 < gen < 2**64 or
            any(v >= 2**32 for v in (slot, rl, chid, get, put))):
            raise ValueError('duplicate or invalid channel identity/counter')
        generations.add(gen)
        rows[slot] = {'gen': gen, 'rl': rl, 'chid': chid, 'doorbell': doorbell,
                      'get': get, 'put': put, 'notifier': int(notifier, 16)}
    return {'counts': {'total': total, 'shown': shown, 'omitted': omitted, 'invalid': invalid}, 'rows': rows}


def compare(before, after):
    matched, changed, unmatched = [], [], []
    a, b = before['rows'], after['rows']
    a_gen = {r['gen']: s for s, r in a.items()}
    b_gen = {r['gen']: s for s, r in b.items()}
    if any(a_gen[g] != b_gen[g] for g in a_gen.keys() & b_gen.keys()):
        raise ValueError('same generation moved to another slot')
    for slot in sorted(a.keys() | b.keys()):
        old, new = a.get(slot), b.get(slot)
        if old is None or new is None:
            unmatched.append({'slot': slot, 'observation': 'not_observed_in_both'})
            continue
        if old['gen'] != new['gen']:
            unmatched.append({'slot': slot, 'observation': 'generation_changed'})
            continue
        if any(old[k] != new[k] for k in ('rl', 'chid', 'doorbell')):
            raise ValueError('same generation has different channel identity')
        row = {'slot': slot, 'generation': old['gen'], 'runlist': old['rl'], 'chid': old['chid'],
               'doorbell': old['doorbell'], 'get_changed': old['get'] != new['get'],
               'put_changed': old['put'] != new['put'], 'notifier_before': old['notifier'],
               'notifier_after': new['notifier']}
        matched.append(row)
        if row['get_changed'] or row['put_changed'] or old['notifier'] != new['notifier']:
            changed.append(slot)
    return {'before': before['counts'], 'after': after['counts'], 'matched': matched,
            'changed_slots': changed, 'unmatched': unmatched, 'gpu_completion': 'unknown',
            'scope': 'Saved CPU observations only; caller attests same bridge lifetime; no tracker or hardware completion inference.'}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('before', type=Path)
    p.add_argument('after', type=Path)
    p.add_argument('--same-module-lifetime', action='store_true', required=True)
    args = p.parse_args()
    try:
        result = compare(parse(args.before.read_text()), parse(args.after.read_text()))
    except (OSError, ValueError) as exc:
        p.exit(2, f'ERROR: {exc}\n')
    print(json.dumps(result, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
