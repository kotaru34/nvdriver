import hashlib
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import run_live_control as live


class RunnerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for path in ('kernel-open', 'reports'):
            (self.root / path).mkdir()
        self.module = self.root / 'kernel-open/nvidia_rs.ko'
        self.module.write_bytes(b'fixture')
        self.sys = self.root / 'sysmodule'
        self.prereq = {'module_sha256': hashlib.sha256(b'fixture').hexdigest()}
        self.calls = []
        self.fail_at = None
        self.timeout_at = None
        self.oops = False
        self.oops_at = None
        self.invalid_target = False
        self.start_patch('bindings', return_value={})
        self.start_patch('no_oops', side_effect=lambda: not self.oops)
        p = patch.object(live.subprocess, 'run', side_effect=self.run_command)
        p.start()
        self.addCleanup(p.stop)

    def start_patch(self, name, **kwargs):
        p = patch.object(live, name, **kwargs)
        p.start()
        self.addCleanup(p.stop)

    def run_command(self, command, **kwargs):
        self.calls.append(command)
        n = len(self.calls)
        if n == self.timeout_at:
            raise subprocess.TimeoutExpired(command, 30, output=b'partial', stderr=b'error')
        if n == self.fail_at:
            return subprocess.CompletedProcess(command, 1, '', 'failed')
        if command[0] == 'insmod':
            (self.sys / 'parameters').mkdir(parents=True)
            (self.sys / 'parameters/pci_target').write_text('unexpected' if self.invalid_target else '\n')
        if command[0] == 'rmmod':
            (self.sys / 'parameters/pci_target').unlink()
            (self.sys / 'parameters').rmdir()
            self.sys.rmdir()
        if n == self.oops_at:
            self.oops = True
        return subprocess.CompletedProcess(command, 0, '{}', '')

    def execute(self):
        return live.execute(self.root, self.sys, self.prereq)

    def test_pass(self):
        r = self.execute()
        self.assertTrue(r['passed'])
        self.assertEqual(len(self.calls), 6)
        self.assertTrue(r['module_unloaded'])

    def test_probe_failure(self):
        self.fail_at = 3
        r = self.execute()
        self.assertFalse(r['passed'])
        self.assertEqual(self.calls[-1][0], 'rmmod')
        self.assertEqual(r['runs'][2]['exit_code'], 1)

    def test_probe_timeout(self):
        self.timeout_at = 2
        r = self.execute()
        self.assertFalse(r['passed'])
        self.assertTrue(r['cleanup_blocked'])
        self.assertEqual(r['runs'][1]['stdout'], 'partial')
        self.assertEqual(len(self.calls), 2)

    def test_unload_timeout(self):
        self.timeout_at = 6
        r = self.execute()
        self.assertFalse(r['passed'])
        self.assertIn('TimeoutExpired', r['cleanup_error'])
        self.assertFalse(r['module_unloaded'])
        self.assertEqual(len(self.calls), 6)

    def test_oops(self):
        self.oops_at = 2
        r = self.execute()
        self.assertFalse(r['passed'])
        self.assertTrue(r['cleanup_blocked'])
        self.assertFalse(r['no_kernel_oops_after'])
        self.assertEqual(len(self.calls), 2)

    def test_nonempty_target(self):
        self.invalid_target = True
        r = self.execute()
        self.assertFalse(r['passed'])
        self.assertTrue(r['cleanup_blocked'])
        self.assertEqual(len(self.calls), 1)

    def test_hash_mismatch(self):
        self.module.write_bytes(b'changed')
        with self.assertRaises(RuntimeError):
            self.execute()
        self.assertEqual(self.calls, [])

    def test_insmod_failure(self):
        self.fail_at = 1
        r = self.execute()
        self.assertFalse(r['passed'])
        self.assertEqual(len(self.calls), 1)


if __name__ == '__main__':
    unittest.main(verbosity=2)
