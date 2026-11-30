# SPDX-License-Identifier: GPL-2.0
import unittest
from modeset_provider_checks import REQUIRED_STOCK, REQUIRED_FFI, verify


class Tests(unittest.TestCase):
    def setUp(self):
        self.stock = set(REQUIRED_STOCK)
        self.ffi = set(REQUIRED_FFI)
        self.main_def = set(self.ffi)
        self.main_exports = set(self.ffi)
        self.main_crc = dict.fromkeys(self.ffi, '0x12345678')
        self.main_symvers = dict(self.main_crc)
        self.bridge_exports = set(self.stock)
        self.bridge_crc = dict.fromkeys(self.stock, '0xfb08ecf0')
        self.bridge_symvers = dict(self.bridge_crc)

    def verify(self):
        return verify(self.stock, self.ffi, self.main_def, self.main_exports,
                      self.main_crc, self.main_symvers, self.bridge_exports,
                      self.bridge_crc, self.bridge_symvers)

    def test_exact(self):
        checks, details = self.verify()
        self.assertTrue(all(checks.values()))
        self.assertTrue(all(not v for v in details.values()))

    def test_main_crc(self):
        s = sorted(self.ffi)[0]
        self.main_crc[s] = '0x00000000'
        self.assertFalse(self.verify()[0]['main_binary_export_crcs_match_symvers'])
        self.main_crc.pop(s)
        self.assertFalse(self.verify()[0]['main_binary_export_crcs_match_symvers'])

    def test_bridge_crc(self):
        self.bridge_crc['nvidia_get_rm_ops'] = '0x00000000'
        self.assertFalse(self.verify()[0]['bridge_binary_export_crcs_match_symvers'])
        self.bridge_crc.clear()
        self.assertFalse(self.verify()[0]['bridge_binary_export_crcs_match_symvers'])

    def test_definition_and_export(self):
        s = sorted(self.ffi)[0]
        self.main_def.remove(s)
        self.assertFalse(self.verify()[0]['main_binary_ffi_handlers_defined_and_exported'])
        self.main_def.add(s)
        self.main_exports.remove(s)
        self.assertFalse(self.verify()[0]['main_binary_ffi_handlers_defined_and_exported'])

    def test_exact_names_not_counts(self):
        self.ffi.remove(sorted(self.ffi)[0])
        self.ffi.add('nv_rs_modeset_fake')
        self.assertFalse(self.verify()[0]['exact_modeset_ffi_import_set'])
        self.stock.add('extra')
        self.assertFalse(self.verify()[0]['exact_stock_rm_import_set'])
        self.bridge_exports.add('extra')
        self.assertFalse(self.verify()[0]['bridge_binary_exports_exact'])

    def test_collision(self):
        self.main_exports.add('nvidia_get_rm_ops')
        self.assertFalse(self.verify()[0]['no_direct_nvidia_get_rm_ops_binary_collision'])
        self.main_exports.remove('nvidia_get_rm_ops')
        self.main_symvers['nvidia_get_rm_ops'] = '0x12345678'
        self.assertFalse(self.verify()[0]['no_direct_nvidia_get_rm_ops_binary_collision'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
