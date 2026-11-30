import json
import unittest
from gv100_pcie_tracker_compare import correlate, parse


def snapshot(*rows, omitted=0):
    return parse(''.join(r + '\n' for r in rows) +
                 f'total={len(rows)+omitted} shown={len(rows)} omitted={omitted} invalid=0 completion=unknown\n')


def row(slot=0, gen=42, get=3, put=4, notifier='0000'):
    return f'slot={slot} gen={gen} rl=6 chid=64 doorbell=mmio get={get} put={put} notifier=0x{notifier}'


LINE = 'private-host: Tracker entry for value 10 (sema VA 0xdeadbeef) channel ID 6:64 (0x6:0x40) CE 2 GPU private-gpu\n'


class Tests(unittest.TestCase):
    def test_candidate(self):
        r = correlate(snapshot(row()), snapshot(row(get=4, notifier='001f')), [LINE, LINE])
        self.assertEqual(r['recognized_lines'], 2)
        self.assertEqual(len(r['tracker_entries']), 1)
        t = r['tracker_entries'][0]
        self.assertEqual(t['observation'], 'stable_visible_candidate')
        self.assertEqual(t['tracker_target'], 10)
        self.assertTrue(t['candidate']['get_changed'])
        self.assertEqual(t['candidate']['notifier_after'], 31)
        self.assertEqual(r['gpu_completion'], 'unknown')
        for secret in ('private-host', 'private-gpu', 'deadbeef'):
            self.assertNotIn(secret, json.dumps(r))

    def test_reuse(self):
        r = correlate(snapshot(row()), snapshot(row(gen=43)), [LINE])
        self.assertEqual(r['tracker_entries'][0]['observation'], 'no_stable_visible_match')

    def test_omission(self):
        r = correlate(snapshot(row()), snapshot(omitted=1), [LINE])
        self.assertIsNone(r['tracker_entries'][0]['candidate'])
        self.assertEqual(r['after']['omitted'], 1)

    def test_ambiguous(self):
        r = correlate(snapshot(row(), row(slot=1, gen=43)), snapshot(row()), [LINE])
        self.assertEqual(r['tracker_entries'][0]['observation'], 'ambiguous_visible_identity')

    def test_bad_hex_proxy_and_overflow(self):
        lines = [LINE.replace('0x40)', '0x41)'), LINE.replace('ID 6:64 (0x6:0x40) CE 2', 'Proxy 0 CE 2'),
                 LINE.replace('value 10', f'value {2**64}')]
        r = correlate(snapshot(row()), snapshot(row()), lines)
        self.assertEqual(r['unparsed_tracker_lines'], 3)
        self.assertEqual(r['recognized_lines'], 0)

    def test_empty(self):
        r = correlate(snapshot(), snapshot(), ['unrelated log'])
        self.assertEqual(r['tracker_entries'], [])
        self.assertEqual(r['gpu_completion'], 'unknown')

    def test_targets_not_merged(self):
        r = correlate(snapshot(row()), snapshot(row()), [LINE, LINE.replace('value 10', 'value 11')])
        self.assertEqual([x['tracker_target'] for x in r['tracker_entries']], [10, 11])


if __name__ == '__main__':
    unittest.main(verbosity=2)
