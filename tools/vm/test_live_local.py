import gzip
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import live_local as live


class LiveLocalTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.edu = self.root / 'edu'
        self.edu.mkdir()
        (self.edu / 'vmlinuz').write_bytes(b'kernel')
        with gzip.open(self.edu / 'initramfs.cpio.gz', 'wb') as archive:
            live.write_archive(archive, {'bin/busybox': (0o755, b'busybox')})
        self.receipt = {'kernel_release_expected': 'fixture',
                        'archive_entries': {'bin/busybox': live.sha(b'busybox')},
                        'bundle_sha256': {name: live.digest(self.edu / name) for name in ('vmlinuz', 'initramfs.cpio.gz')}}
        (self.edu / 'manifest.json').write_text(json.dumps(self.receipt))
        for name in ('kernel-open', 'target', 'tools/vm'):
            (self.root / name).mkdir(parents=True, exist_ok=True)
        for name in ('kernel-open/nvidia_rs.ko', 'target/compat32-rust-driver', 'tools/vm/live_preflight_init.sh'):
            (self.root / name).write_bytes(name.encode())
        for name in live.SCRIPTS:
            (self.root / 'tools' / name).write_text('# fixture')
        self.module = live.digest(self.root / 'kernel-open/nvidia_rs.ko')
        self.probe = live.digest(self.root / 'target/compat32-rust-driver')
        self.manifest = {'kernel_release_expected': 'fixture', 'module_sha256': self.module, 'probe_sha256': self.probe}
        self.result = {'passed': True, 'kernel_release': 'fixture', 'module_sha256': self.module,
                       'probe_sha256': self.probe, 'load_authorized': False,
                       'signature_trust_verified': False, 'isolation_verified': False,
                       'checks': dict.fromkeys(('no_nvidia_pci_functions', 'no_nvidia_or_nouveau_modules',
                           'module_loading_enabled', 'no_kernel_oops_taint', 'module_name',
                           'module_release_and_modversions', 'empty_target_parameter_present', 'i386_static_probe'), True)}

    def prepare(self):
        with patch.object(live, 'ROOT', self.root), patch.object(live, 'runtime_files', return_value={}):
            return live.prepare(self.edu, self.module, self.probe)

    def serial(self, rc=0):
        return 'NV_RS_PREFLIGHT_BEGIN\r\n' + json.dumps(self.result, indent=2) + f'\r\nNV_RS_PREFLIGHT_END {rc}\r\n'

    def test_prepare(self):
        b = self.prepare()
        m = json.loads((b / 'manifest.json').read_text())
        self.assertEqual(m['module_sha256'], self.module)
        self.assertEqual(live.read_entry(b / 'initramfs.cpio.gz', 'bin/busybox'), b'busybox')
        self.assertEqual(live.sha(live.read_entry(b / 'initramfs.cpio.gz', 'work/kernel-open/nvidia_rs.ko')), self.module)
        self.assertEqual(m['bundle_sha256']['vmlinuz'], self.receipt['bundle_sha256']['vmlinuz'])
        self.assertEqual(live.digest(b / 'initramfs.cpio.gz'), m['bundle_sha256']['initramfs.cpio.gz'])

    def test_changed_edu(self):
        (self.edu / 'vmlinuz').write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, 'EDU bundle hash mismatch'):
            self.prepare()

    def test_changed_artifact(self):
        (self.root / 'target/compat32-rust-driver').write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, 'artifact hash mismatch'):
            self.prepare()

    def test_missing_entry(self):
        with self.assertRaisesRegex(ValueError, 'not found'):
            live.read_entry(self.edu / 'initramfs.cpio.gz', 'missing')

    def test_valid(self):
        self.assertTrue(live.validate(self.serial(), self.manifest, 0, False)['passed'])

    def test_exit_and_markers(self):
        for serial, code, timeout in [(self.serial(), 1, False), (self.serial(), 0, True),
                                       ('', 0, False), (self.serial() * 2, 0, False), (self.serial(1), 0, False)]:
            self.assertFalse(live.validate(serial, self.manifest, code, timeout)['passed'])

    def test_checks_and_identity(self):
        self.result['checks'].pop('i386_static_probe')
        self.assertFalse(live.validate(self.serial(), self.manifest, 0, False)['passed'])
        self.result['checks']['i386_static_probe'] = True
        self.result['module_sha256'] = 'wrong'
        self.assertFalse(live.validate(self.serial(), self.manifest, 0, False)['passed'])

    def test_qemu_no_devices(self):
        args = live.qemu_args(self.edu)
        for forbidden in ('-device', '-drive', '-virtfs', '-fsdev', '-netdev', '-hda', '-readconfig'):
            self.assertNotIn(forbidden, args)
        self.assertEqual(args[args.index('-nic') + 1], 'none')
        self.assertIn('q35,accel=kvm', args)
        self.assertIn('-nodefaults', args)


if __name__ == '__main__':
    unittest.main(verbosity=2)
