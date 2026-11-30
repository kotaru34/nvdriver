# SPDX-License-Identifier: GPL-2.0
import hashlib
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import gv100_pcie_preflight as p


class Tests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / 'source'
        self.pack = self.root / 'pack'
        self.source.write_bytes(b'local synthetic RM object')
        source_sha = hashlib.sha256(self.source.read_bytes()).hexdigest()
        self.pack.write_bytes(b'NVRSFW01' + struct.pack('<II', 1, 85) + bytes.fromhex(source_sha) + b'fixture')
        patches = {'SOURCE_SHA': source_sha, 'PACK_SHA': hashlib.sha256(self.pack.read_bytes()).hexdigest(),
                   'PACK_SIZE': self.pack.stat().st_size}
        self.addCleanup(patch.stopall)
        patch.multiple(p, **patches).start()
        self.stock = self.root / 'nvidia.ko'
        self.stock.write_bytes(b'stock fixture')
        self.stage = self.root / 'stage'
        self.stage.mkdir()
        self.magic = '6.8.0-test SMP preempt mod_unload modversions'
        self.fields = {self.stock: {'name': 'nvidia', 'version': p.STOCK_VERSION, 'vermagic': self.magic}}
        for name in p.MODULES:
            file = self.stage / (name + '.ko')
            file.write_bytes(name.encode())
            self.fields[file] = {'name': name, 'vermagic': self.magic, 'signer': 'private test signer',
                                 'sig_key': 'test key identity', 'sig_hashalgo': 'sha256'}

    def info(self, path, field):
        return self.fields[path].get(field, '')

    def stage_result(self):
        return p.stage_metadata(self.stage, self.stock, '6.8.0-test', self.info)

    def test_firmware_exact_and_unchanged(self):
        before = self.pack.read_bytes()
        self.assertTrue(p.firmware(self.source, self.pack)['passed'])
        self.assertEqual(self.pack.read_bytes(), before)

    def test_source_pack_corruption(self):
        self.source.write_bytes(b'wrong source')
        self.assertFalse(p.firmware(self.source, self.pack)['passed'])
        self.pack.write_bytes(b'truncated')
        result = p.firmware(self.source, self.pack)
        self.assertFalse(result['passed'])
        self.assertFalse(result['checks']['header_count_matches'])

    def test_stage_metadata_only_and_privacy(self):
        result = self.stage_result()
        self.assertTrue(result['passed'])
        self.assertIn('not performed', result['signature_verification'])
        self.assertNotIn('private test signer', str(result))
        self.assertNotIn('test key identity', str(result))

    def test_stage_failures(self):
        path = self.stage / 'nvidia_rs.ko'
        for field, value in (('name', 'nvidia'), ('vermagic', 'other'), ('signer', ''),
                             ('sig_key', 'different'), ('sig_hashalgo', 'sha1')):
            with self.subTest(field=field):
                original = self.fields[path][field]
                self.fields[path][field] = value
                self.assertFalse(self.stage_result()['passed'])
                self.fields[path][field] = original

    def test_missing_and_symlink_stage(self):
        path = self.stage / 'nvidia_rs.ko'
        path.unlink()
        self.assertFalse(self.stage_result()['passed'])
        path.symlink_to(self.stock)
        self.assertFalse(self.stage_result()['passed'])

    def test_wrong_stock_reference(self):
        for field, value in (('name', 'other'), ('version', 'different'), ('vermagic', 'other modversions'),
                             ('vermagic', '6.8.0-test SMP')):
            with self.subTest(field=field, value=value):
                original = self.fields[self.stock][field]
                self.fields[self.stock][field] = value
                self.assertFalse(self.stage_result()['passed'])
                self.fields[self.stock][field] = original


if __name__ == '__main__':
    unittest.main(verbosity=2)
