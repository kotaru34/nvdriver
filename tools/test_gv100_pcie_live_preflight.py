import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import gv100_pcie_live_preflight as p


class TestPreflight(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        self.sys = self.root / 'sys'
        self.proc = self.root / 'proc'
        for d in ('sys/bus/pci/devices/fixture', 'sys/module', 'proc/sys/kernel', 'kernel-open', 'target'):
            (self.root / d).mkdir(parents=True)
        self.vendor = self.sys / 'bus/pci/devices/fixture/vendor'
        self.vendor.write_text('0x1234\n')
        (self.proc / 'sys/kernel/modules_disabled').write_text('0\n')
        (self.proc / 'sys/kernel/tainted').write_text('0\n')
        (self.root / 'kernel-open/nvidia_rs.ko').write_bytes(b'module fixture')
        self.probe = self.root / 'target/compat32-rust-driver'
        self.probe.write_bytes(b'\x7fELF\x01\x01' + bytes(10) + b'\x02\x00\x03\x00')
        self.probe.chmod(0o755)
        self.metadata = {'vermagic': 'fixture SMP modversions', 'name': 'nvidia_rs',
                         'parm': 'pci_target:target', 'signer': ''}
        def run(*args):
            if args[0] == 'modinfo':
                return self.metadata[args[2]]
            return ''
        patcher = patch.object(p, 'run', side_effect=run)
        patcher.start()
        self.addCleanup(patcher.stop)

    def inspect(self):
        return p.inspect(self.root, self.sys, self.proc, 'fixture')

    def test_baseline(self):
        r = self.inspect()
        self.assertTrue(r['passed'])
        self.assertFalse(r['load_authorized'])
        self.assertFalse(r['isolation_verified'])
        self.assertFalse(r['signature_trust_verified'])

    def test_gpu_and_loaded_modules(self):
        self.vendor.write_text('0x10de')
        self.assertFalse(self.inspect()['passed'])
        self.vendor.write_text('0x1234')
        (self.sys / 'module/nvidia_uvm').mkdir()
        self.assertFalse(self.inspect()['passed'])

    def test_kernel_and_abi(self):
        self.metadata['vermagic'] = 'wrong SMP modversions'
        self.assertFalse(self.inspect()['passed'])
        self.metadata['vermagic'] = 'fixture SMP modversions'
        (self.proc / 'sys/kernel/tainted').write_text('128')
        self.assertFalse(self.inspect()['passed'])
        (self.proc / 'sys/kernel/tainted').write_text('0')
        (self.proc / 'sys/kernel/modules_disabled').write_text('1')
        self.assertFalse(self.inspect()['passed'])

    def test_missing_and_invalid_artifacts(self):
        self.probe.write_bytes(b'not elf')
        self.assertFalse(self.inspect()['passed'])
        self.probe.unlink()
        with self.assertRaises(ValueError):
            self.inspect()

    def test_unreadable_pci_metadata(self):
        self.vendor.unlink()
        with self.assertRaises(OSError):
            self.inspect()


if __name__ == '__main__':
    unittest.main(verbosity=2)
