# SPDX-License-Identifier: MIT
import hashlib
import json
import pathlib
import stat
import tarfile
from unittest.mock import patch
import subprocess
import tempfile
import unittest
import collect_gv100_allocator_evidence as collector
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

    def test_bookkeeping_profile(self):
        self.assertEqual(collector.PROFILES['alloc-params'], collector.TARGETS)
        self.assertEqual(collector.PROFILES['bookkeeping'], (
            (None, 0xae340), ('_nv043260rm', None), ('_nv043255rm', None),
            ('_nv043273rm', None), ('_nv015317rm', None)))

    def test_descriptor_retirement_profile(self):
        targets = (('_nv043700rm', None), ('_nv013934rm', None))
        self.assertEqual(collector.PROFILES['descriptor-retirement'], targets)
        with tempfile.TemporaryDirectory() as d:
            path = pathlib.Path(d)
            asm, obj, out = path / 'test.s', path / 'test.o', path / 'out.tar.gz'
            asm.write_text('.text\n' + ''.join(
                f'.globl {name}\n.type {name},@function\n{name}:\n'
                f'    nop\n    ret\n.size {name}, .-{name}\n'
                for name, _ in targets))
            subprocess.run(['cc', '-c', str(asm), '-o', str(obj)], check=True)
            args = ['collector', '--object', str(obj), '--output', str(out),
                    '--profile', 'descriptor-retirement']
            # Substitute only the fixture ELF digest; exercise actual selection and collection.
            with patch('sys.argv', args), patch.object(collector, 'DIGEST', collector.digest(obj)):
                collector.main()
            with tarfile.open(out, 'r:gz') as archive:
                self.assertEqual(set(archive.getnames()),
                                 {'manifest.json', *(name + '.txt' for name, _ in targets)})
                manifest = json.load(archive.extractfile('manifest.json'))
                self.assertEqual(manifest['profile'], 'descriptor-retirement')
                self.assertEqual([r['symbol'] for r in manifest['functions']],
                                 [name for name, _ in targets])
                for r in manifest['functions']:
                    data = archive.extractfile(r['symbol'] + '.txt').read()
                    self.assertEqual(r['size'], 2)
                    self.assertEqual(r['section'], '.text')
                    self.assertEqual(r['sha256'], hashlib.sha256(data).hexdigest())
                    self.assertEqual(r['lines'], len(data.splitlines()))
                self.assertTrue(all(m.isfile() and m.mode == 0o600 for m in archive.getmembers()))
            self.assertEqual(stat.S_IMODE(out.stat().st_mode), 0o600)

    def test_private_archive_and_no_overwrite(self):
        with tempfile.TemporaryDirectory() as d:
            path = pathlib.Path(d)
            obj, out = path / 'test.o', path / 'out.tar.gz'
            obj.write_bytes(b'fixture')
            data = b'fixture listing\n'
            records = [{'symbol': '_nv1rm', 'sha256': hashlib.sha256(data).hexdigest()}]
            args = ['collector', '--object', str(obj), '--output', str(out), '--profile', 'bookkeeping']
            # Replace only object identity and collection with fixtures; execute real CLI/archive path.
            with patch('sys.argv', args), patch.object(collector, 'DIGEST', collector.digest(obj)), \
                    patch.object(collector, 'collect', return_value=({'_nv1rm.txt': data}, records)) as gather:
                collector.main()
                gather.assert_called_once_with(obj.resolve(), collector.PROFILES['bookkeeping'])
                self.assertEqual(stat.S_IMODE(out.stat().st_mode), 0o600)
                original = out.read_bytes()
                with tarfile.open(out, 'r:gz') as archive:
                    self.assertEqual(set(archive.getnames()), {'_nv1rm.txt', 'manifest.json'})
                    self.assertTrue(all(m.isfile() and m.mode == 0o600 for m in archive.getmembers()))
                    self.assertEqual(archive.extractfile('_nv1rm.txt').read(), data)
                    manifest = json.load(archive.extractfile('manifest.json'))
                    self.assertEqual(manifest['profile'], 'bookkeeping')
                    self.assertEqual(manifest['functions'], records)
                # Fresh fixture dictionary so the second call does not inherit manifest.json.
                gather.return_value = ({'_nv1rm.txt': data}, records)
                with self.assertRaises(SystemExit) as exc:
                    collector.main()
                self.assertEqual(exc.exception.code, 2)
                self.assertEqual(out.read_bytes(), original)


if __name__ == '__main__':
    unittest.main(verbosity=2)
