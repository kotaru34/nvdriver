import unittest
from gv100_pcie_channel_compare import parse, compare


def snap(*rows, omitted=0, invalid=0):
    return ''.join(r + '\n' for r in rows) + f'total={len(rows)+omitted} shown={len(rows)} omitted={omitted} invalid={invalid} completion=unknown\n'


def row(slot=0, gen=42, rl=1, chid=64, get=3, put=4, notifier='0000'):
    return f'slot={slot} gen={gen} rl={rl} chid={chid} doorbell=mmio get={get} put={put} notifier=0x{notifier}'


class Tests(unittest.TestCase):
    def test_change_without_completion(self):
        r = compare(parse(snap(row())), parse(snap(row(get=4, notifier='ffff'))))
        self.assertEqual(r['gpu_completion'], 'unknown')
        self.assertEqual(r['changed_slots'], [0])
        self.assertTrue(r['matched'][0]['get_changed'])
        self.assertFalse(r['matched'][0]['put_changed'])
        self.assertEqual(r['matched'][0]['notifier_after'], 65535)

    def test_unchanged(self):
        r = compare(parse(snap(row(get=4))), parse(snap(row(get=4))))
        self.assertEqual(r['changed_slots'], [])
        self.assertEqual(r['gpu_completion'], 'unknown')

    def test_reuse_and_omission(self):
        r = compare(parse(snap(row(), row(slot=1, gen=43))), parse(snap(row(gen=44), omitted=1)))
        self.assertEqual(r['matched'], [])
        self.assertEqual([x['observation'] for x in r['unmatched']], ['generation_changed', 'not_observed_in_both'])

    def test_identity_conflict(self):
        with self.assertRaises(ValueError):
            compare(parse(snap(row())), parse(snap(row(chid=65))))
        with self.assertRaises(ValueError):
            compare(parse(snap(row())), parse(snap(row(slot=1))))

    def test_invalid_snapshots(self):
        for s in ('', snap(row())[:-1], snap(row(), row()), snap(row(), row(slot=1)),
                  snap(row(gen=0)), snap(row(get=2**32)), snap(row(slot=256)), snap(omitted=257), snap(row(), invalid=1),
                  snap(row()).replace('shown=1', 'shown=2'), snap(row()).replace('completion=unknown', 'completion=done')):
            with self.subTest(s=s), self.assertRaises(ValueError):
                parse(s)

    def test_empty_and_invalid_counts(self):
        r = compare(parse(snap(omitted=2, invalid=1)), parse(snap()))
        self.assertEqual(r['before']['invalid'], 1)
        self.assertEqual(r['matched'], [])
        self.assertEqual(r['gpu_completion'], 'unknown')


if __name__ == '__main__':
    unittest.main(verbosity=2)
