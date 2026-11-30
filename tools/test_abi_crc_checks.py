# SPDX-License-Identifier: GPL-2.0
import tempfile
import unittest
from pathlib import Path

from abi_crc_checks import consumer_crc_mismatches, crc_mismatches, parse_symvers
from modversion_records import ModversionError


class Tests(unittest.TestCase):
    def test_exact_and_zero_crc(self):
        expected = {'foo': '0x00000000', 'bar': '0x12345678'}
        self.assertEqual(crc_mismatches(expected, expected, expected, 'a', 'b'), [])

    def test_absence_is_not_equality(self):
        crc = {'foo': '0x00000000'}
        for imported, exported in (({}, {}), (crc, {}), ({}, crc)):
            with self.subTest(imported=imported, exported=exported):
                self.assertEqual(len(crc_mismatches(['foo'], imported, exported, 'a', 'b')), 1)

    def test_consumers_cannot_mask_each_other(self):
        good = {'foo': '0x12345678'}
        bad = {'foo': '0x87654321'}
        consumers = [('modeset', ['foo'], good), ('drm', ['foo'], bad)]
        failures = consumer_crc_mismatches(consumers, good)
        self.assertEqual(failures, [{'symbol': 'foo', 'consumer': 'drm',
                                    'stock_crc': bad['foo'], 'bridge_crc': good['foo']}])
        self.assertEqual(consumer_crc_mismatches(list(reversed(consumers)), good), failures)
        self.assertEqual(len(consumer_crc_mismatches([('drm', ['foo'], {})], good)), 1)

    def test_consumer_scope(self):
        good = {'foo': '0x12345678', 'bar': '0x00000000'}
        consumers = [('modeset', ['foo'], {'foo': good['foo']}),
                     ('drm', ['bar'], {'bar': good['bar']})]
        self.assertEqual(consumer_crc_mismatches(consumers, good), [])

    def test_symvers(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'Module.symvers'
            path.write_text('0xABCDEF01\tfoo\tmodule\tEXPORT_SYMBOL\n\n0x00000000 bar module EXPORT_SYMBOL_GPL\n')
            self.assertEqual(parse_symvers(path), {'foo': '0xabcdef01', 'bar': '0x00000000'})
            for body in ('0x1 foo module\n', 'junk\n', '0x12345678 foo\n',
                         '0x12345678 foo mod\n0x12345678 foo mod\n',
                         '0x12345678 foo mod\n0x87654321 foo other\n'):
                path.write_text(body)
                with self.subTest(body=body), self.assertRaises(ModversionError):
                    parse_symvers(path)


if __name__ == '__main__':
    unittest.main(verbosity=2)
