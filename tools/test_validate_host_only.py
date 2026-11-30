# SPDX-License-Identifier: MIT
"""Exercise the actual validation runner's dispatch with inert command stubs.

No real build, sudo, VM or kernel load occurs in these tests.
"""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

RUNNER = Path(__file__).with_name('validate_all.sh')


class DispatchTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.tools = self.root / 'tools'
        self.tools.mkdir()
        shutil.copyfile(RUNNER, self.tools / 'validate_all.sh')
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        self.home = self.root / 'home'
        self.home.mkdir()
        self.trace = self.root / 'trace'
        self.env = dict(os.environ, HOME=str(self.home),
                        PATH=f'{self.bin}:/usr/bin:/bin', TRACE=str(self.trace))
        stub = '''#!/bin/sh
printf '%s %s\\n' "${0##*/}" "$*" >> "$TRACE"
case "${0##*/} $*" in
    *"$FAIL_COMMAND"*) [ -z "$FAIL_COMMAND" ] || exit 7 ;;
esac
exit 0
'''
        for name in ('cargo', 'sh', 'bash', 'make', 'python3', 'modinfo', 'sha256sum', 'sudo'):
            path = self.bin / name
            path.write_text(stub)
            path.chmod(0o755)

    def run_gate(self, *args, fail=''):
        self.trace.write_text('')
        p = subprocess.run(['/bin/bash', str(self.tools / 'validate_all.sh'), *args],
                           env=dict(self.env, FAIL_COMMAND=fail), capture_output=True, text=True)
        return p, self.trace.read_text().splitlines()

    def test_host_only(self):
        p, calls = self.run_gate('--host-only')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('mode=host-only pass=26 fail=0 skip=4 total=30', p.stdout)
        self.assertIn('Full 30/30 gate NOT satisfied', p.stdout)
        for command in ('sudo ', 'sh tools/vm/build_initramfs.sh', 'python3 tools/vm/run_guest.py'):
            self.assertFalse(any(c.startswith(command) for c in calls), calls)
        self.assertIn('sh tools/vm/build_guest_test.sh', calls)
        self.assertIn('python3 tests/vm/test_result_gate.py', calls)
        self.assertEqual(len(list((self.root / 'target/validate-logs').glob('host-only.*'))), 1)
        p, _ = self.run_gate('--host-only')
        self.assertEqual(p.returncode, 0)
        self.assertEqual(len(list((self.root / 'target/validate-logs').glob('host-only.*'))), 2)

    def test_failures_propagate(self):
        p, _ = self.run_gate('--host-only', fail='cargo clippy')
        self.assertEqual(p.returncode, 1)
        self.assertIn('pass=25 fail=1 skip=4 total=30', p.stdout)
        p, _ = self.run_gate('--host-only', fail='sha256sum')
        self.assertEqual(p.returncode, 1)

    def test_full_dispatch_unchanged(self):
        p, calls = self.run_gate()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('mode=full pass=30 fail=0 skip=0 total=30', p.stdout)
        self.assertIn('sh tools/vm/build_initramfs.sh', calls)
        self.assertIn('python3 tools/vm/run_guest.py', calls)
        self.assertIn('python3 tools/vm/run_guest.py --iommu', calls)
        self.assertIn('sudo -n python3 tools/run_live_control.py', calls)

    def test_invalid_args(self):
        for args in (('--unknown',), ('--host-only', 'extra')):
            p, calls = self.run_gate(*args)
            self.assertEqual(p.returncode, 2)
            self.assertFalse(calls)


if __name__ == '__main__':
    unittest.main(verbosity=2)
