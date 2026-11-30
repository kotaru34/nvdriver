import gzip
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import live_execute_local as live
import live_guest as guest
import live_local as base


class Tests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.manifest = {'kernel_release_expected': 'fixture', 'module_sha256': 'module', 'probe_sha256': 'probe'}
        self.pre = {'passed': True, 'kernel_release': 'fixture', 'module_sha256': 'module', 'probe_sha256': 'probe',
                    'load_authorized': False, 'signature_trust_verified': False, 'isolation_verified': False,
                    'checks': dict.fromkeys(('no_nvidia_pci_functions', 'no_nvidia_or_nouveau_modules', 'module_loading_enabled',
                        'no_kernel_oops_taint', 'module_name', 'module_release_and_modversions', 'empty_target_parameter_present', 'i386_static_probe'), True)}
        self.policy = {'sig_enforce': 'N', 'lockdown': '[none] integrity confidentiality'}
        commands = [['insmod', '/work/kernel-open/nvidia_rs.ko', 'pci_target='], ['/work/target/compat32-rust-driver'],
                    ['/usr/bin/python3', '/work/tools/live_control_test.py'],
                    ['/usr/bin/python3', '/work/tools/probe_original_clients.py', '/dev/nvidia-rsctl'],
                    ['/usr/bin/python3', '/work/tools/probe_original_software_controls_replay.py'], ['rmmod', 'nvidia_rs']]
        results = [{}, {'i386_software_control_cases_passed': 5, 'node': '/dev/nvidia-rsctl', 'scope': 'ROOT_NVOS21_NVOS64_NULL_FREE_only'},
                   {'passed': True, 'checks': [{'passed': True} for _ in range(116)], 'module_sha256': 'module', 'original_nvidia_version': 'unloaded'},
                   {'device_node': '/dev/nvidia-rsctl', 'original_driver': 'unloaded', 'cleanup_handles_remaining': [], 'records': [{}] * 8},
                   {'node': '/dev/nvidia-rsctl', 'module_identity': {'name': 'nvidia_rs', 'file_sha256': 'module'}, 'records': [{}]}, {}]
        self.report = {'passed': True, 'error': None, 'policy': self.policy, 'live': {'passed': True, 'error': None, 'cleanup_error': None,
                       'cleanup_blocked': False, 'module_unloaded': True, 'no_kernel_oops_after': True, 'pci_before': {}, 'pci_after': {},
                       'pci_target': '', 'module_sha256': 'module', 'preflight': self.pre,
                       'runs': [{'command': c, 'exit_code': 0, 'stdout': json.dumps(r)} for c, r in zip(commands, results)]}}

    def serial(self):
        return live.MARKER + json.dumps(self.report) + '\n'

    def check(self):
        return live.validate(self.serial(), self.manifest, 0, False)['passed']

    def test_valid(self):
        self.assertTrue(self.check())

    def test_incomplete_or_failed(self):
        self.report['live']['runs'].pop()
        self.assertFalse(self.check())
        self.report['live']['runs'].append({'exit_code': 1, 'command': ['rmmod', 'nvidia_rs']})
        self.assertFalse(self.check())

    def test_timeout_and_duplicate(self):
        self.assertFalse(live.validate(self.serial(), self.manifest, None, True)['passed'])
        self.assertFalse(live.validate(self.serial() * 2, self.manifest, 0, False)['passed'])
        self.assertFalse(live.validate('', self.manifest, 0, False)['passed'])

    def test_identity_and_cleanup(self):
        self.report['live']['module_unloaded'] = False
        self.assertFalse(self.check())
        self.report['live']['module_unloaded'] = True
        self.pre['probe_sha256'] = 'wrong'
        self.assertFalse(self.check())

    def test_policy_blocks(self):
        call = Mock()
        for p in ({'sig_enforce': 'Y', 'lockdown': '[none] integrity confidentiality'},
                  {'sig_enforce': 'N', 'lockdown': 'none [integrity] confidentiality'}):
            with patch.object(guest, 'policy', return_value=p):
                self.assertFalse(guest.run(self.manifest, Mock(), call, self.root)['passed'])
        with patch.object(guest, 'policy', side_effect=FileNotFoundError()):
            self.assertFalse(guest.run(self.manifest, Mock(), call, self.root)['passed'])
        call.assert_not_called()

    def test_guest_preflight(self):
        call = Mock(return_value={'passed': True})
        with patch.object(guest, 'policy', return_value=self.policy):
            self.assertTrue(guest.run(self.manifest, lambda: self.pre, call, self.root)['passed'])
            self.pre['module_sha256'] = 'wrong'
            self.assertFalse(guest.run(self.manifest, lambda: self.pre, call, self.root)['passed'])
        self.assertEqual(call.call_count, 1)

    def test_archive(self):
        files = {'bin/busybox': (0o755, b'busybox'), 'init': (0o755, b'init')}
        (self.root / 'vmlinuz').write_bytes(b'kernel')
        with gzip.open(self.root / 'initramfs.cpio.gz', 'wb') as f:
            base.write_archive(f, files)
        m = {'archive_entries': {k: base.sha(v[1]) for k, v in files.items()},
             'bundle_sha256': {n: base.digest(self.root / n) for n in ('vmlinuz', 'initramfs.cpio.gz')}}
        self.assertEqual(live.verified_files(self.root, m), files)
        m['archive_entries']['init'] = 'wrong'
        with self.assertRaisesRegex(ValueError, 'entry digest mismatch'):
            live.verified_files(self.root, m)

    def test_bad_control_probe(self):
        self.report['live']['runs'][2]['stdout'] = json.dumps({'passed': True, 'checks': []})
        self.assertFalse(self.check())

    def test_prepare_receipt(self):
        source = self.root / 'source'
        source.mkdir()
        receipt = source / 'receipt'
        receipt.mkdir()
        repo = self.root / 'repo'
        (repo / 'tools/vm').mkdir(parents=True)
        files = {'init': (0o755, b'old init'), 'bin/busybox': (0o755, b'bb')}
        for name in base.SCRIPTS:
            (repo / 'tools' / name).write_bytes(b'fixture')
            files['work/tools/' + name] = (0o644, b'fixture')
        for name, data in [('live_preflight_init.sh', b'old init'), ('live_execute_init.sh', b'new init'), ('live_guest.py', b'guest')]:
            (repo / 'tools/vm' / name).write_bytes(data)
        (source / 'vmlinuz').write_bytes(b'kernel')
        with gzip.open(source / 'initramfs.cpio.gz', 'wb') as f:
            base.write_archive(f, files)
        m = {**self.manifest, 'archive_entries': {k: base.sha(v[1]) for k, v in files.items()},
             'bundle_sha256': {n: base.digest(source / n) for n in ('vmlinuz', 'initramfs.cpio.gz')}}
        (source / 'manifest.json').write_text(json.dumps(m))
        serial = 'NV_RS_PREFLIGHT_BEGIN\n' + json.dumps(self.pre) + '\nNV_RS_PREFLIGHT_END 0\n'
        (receipt / 'serial.log').write_text(serial)
        result = {**base.validate(serial, m, 0, False), 'command': base.qemu_args(source)}
        (receipt / 'validation.json').write_text(json.dumps(result))
        with patch.object(live, 'ROOT', repo):
            out = live.prepare(source, receipt)
            self.assertEqual(base.read_entry(out / 'initramfs.cpio.gz', 'init'), b'new init')
            self.assertEqual(base.read_entry(source / 'initramfs.cpio.gz', 'init'), b'old init')
            (receipt / 'serial.log').write_text('invalid')
            with self.assertRaisesRegex(ValueError, 'successful C020'):
                live.prepare(source, receipt)


if __name__ == '__main__':
    unittest.main(verbosity=2)
