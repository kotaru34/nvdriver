# SPDX-License-Identifier: MIT
"""Local packaging and dispatch fixtures, not a guest execution test."""
import gzip
import hashlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import edu_local as e


class Tests(unittest.TestCase):
    def test_archive_console_and_payload(self):
        buf = io.BytesIO()
        e.write_newc(buf, [('init', 0o755, b'hello\n'), ('test.ko', 0o644, b'abc')])
        listing = subprocess.check_output(['cpio', '-itv'], input=buf.getvalue(),
                                          stderr=subprocess.DEVNULL).decode()
        console = next(line for line in listing.splitlines() if line.endswith('dev/console'))
        self.assertTrue(console.startswith('crw-------'), console)
        self.assertIn('5,', console)
        self.assertRegex(console, r'5,\s*1\s')
        self.assertIn('-rwxr-xr-x', listing)
        with tempfile.TemporaryDirectory() as temp:
            subprocess.run(['cpio', '-id', 'init', 'test.ko'], input=buf.getvalue(),
                           cwd=temp, check=True, capture_output=True)
            self.assertEqual((Path(temp) / 'init').read_bytes(), b'hello\n')
            self.assertEqual((Path(temp) / 'test.ko').read_bytes(), b'abc')
            self.assertFalse((Path(temp) / 'dev/console').exists())

    def test_qemu_arguments(self):
        for accel in ('kvm', 'tcg'):
            for iommu in (False, True):
                args = e.qemu_args(Path('/fixture'), accel, iommu)
                self.assertEqual(args[0], 'qemu-system-x86_64')
                self.assertEqual(args[args.index('-machine') + 1], f'q35,accel={accel}')
                self.assertEqual(args[args.index('-nic') + 1], 'none')
                self.assertIn('-nodefaults', args)
                self.assertIn('-no-user-config', args)
                self.assertEqual([args[i+1] for i,v in enumerate(args) if v == '-device'],
                                 ['edu,addr=01.0,dma_mask=4294967295'] +
                                 (['intel-iommu,intremap=off,caching-mode=on'] if iommu else []))
                for forbidden in ('sudo', '-drive', '-blockdev', '-netdev', '-virtfs', '-fsdev'):
                    self.assertNotIn(forbidden, args)
                self.assertEqual('intel_iommu=on' in args[args.index('-append') + 1], iommu)

    def test_static_detection(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / 'fixture.c'
            source.write_text('int main(void) { return 0; }\n')
            for name, flags in [('static', ['-static']), ('dynamic', [])]:
                subprocess.run(['cc', *flags, str(source), '-o', str(root / name)], check=True)
            e.check_static(root / 'static')
            with self.assertRaisesRegex(ValueError, 'dynamically linked'):
                e.check_static(root / 'dynamic')

    def test_hash_gate_and_failed_guest(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            inputs = {'vmlinuz': b'kernel fixture', 'initramfs.cpio.gz': b'archive fixture'}
            for name, data in inputs.items():
                (root / name).write_bytes(data)
            receipt = {'bundle_sha256': {name: hashlib.sha256(data).hexdigest()
                                         for name, data in inputs.items()}}
            (root / 'manifest.json').write_text(json.dumps(receipt))
            with patch.object(e.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, b'', b'')) as mock:
                self.assertEqual(e.run_guest(root, 'tcg', False), 1)
                mock.assert_called_once()
                self.assertEqual(mock.call_args.kwargs['timeout'], 300)
            (root / 'vmlinuz').write_bytes(b'tampered')
            with patch.object(e.subprocess, 'run') as mock:
                with self.assertRaisesRegex(ValueError, 'bundle hash mismatch'):
                    e.run_guest(root, 'tcg', False)
                mock.assert_not_called()


if __name__ == '__main__':
    unittest.main(verbosity=2)
