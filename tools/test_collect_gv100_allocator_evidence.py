# SPDX-License-Identifier: MIT
import pathlib
import subprocess
import tempfile
import unittest
from collect_gv100_allocator_evidence import collect, select, symbols


class Tests(unittest.TestCase):
    def test_exact_elf(self):
        with tempfile.TemporaryDirectory() as d:
            path = pathlib.Path(d)
            (path / 'test.s').write_text('''
.text
.globl _nv1rm
.type _nv1rm,@function
_nv1rm:
    nop
    ret
.size _nv1rm, .-_nv1rm
.globl _nv2rm
.type _nv2rm,@function
_nv2rm:
    call _nv1rm
    ret
.size _nv2rm, .-_nv2rm
''')
            subprocess.run(['cc', '-c', str(path / 'test.s'), '-o', str(path / 'test.o')], check=True)
            obj = path / 'test.o'
            self.assertEqual(symbols(obj), [('_nv1rm', 0, 2), ('_nv2rm', 2, 6)])
            files, records = collect(obj, ((None, 0), ('_nv2rm', 2)))
            self.assertEqual(set(files), {'_nv1rm.txt', '_nv2rm.txt'})
            self.assertEqual(records[1]['size'], 6)
            self.assertIn(b'R_X86_64_PLT32', files['_nv2rm.txt'])

    def test_ambiguity_and_missing(self):
        records = [('_nv1rm', 0, 2), ('_nv2rm', 0, 2)]
        for name, offset in ((None, 0), ('_nv1rm', 1), ('_nv3rm', None)):
            with self.assertRaises(ValueError):
                select(records, name, offset)
        self.assertEqual(select(records, '_nv1rm', 0), records[0])

    def test_cli_rejects_wrong_hash(self):
        with tempfile.TemporaryDirectory() as d:
            path = pathlib.Path(d)
            (path / 'obj').write_bytes(b'wrong')
            result = subprocess.run(['python3', str(pathlib.Path(__file__).with_name('collect_gv100_allocator_evidence.py')),
                                     '--object', str(path / 'obj'), '--output', str(path / 'out.tar.gz')],
                                    capture_output=True)
            self.assertEqual(result.returncode, 2)
            self.assertIn(b'SHA256 mismatch', result.stderr)
            self.assertFalse((path / 'out.tar.gz').exists())


if __name__ == '__main__':
    unittest.main(verbosity=2)
