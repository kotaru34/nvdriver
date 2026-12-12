#!/usr/bin/env python3
"""Offline integration fixtures. Use existing deployed helper and proxy sources."""
import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from rust_clock_backend import RustClock
from install import patch_helper, patch_proxy, apply, restore


class BackendTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.params, self.devices, self.proc = (base / x for x in ('params', 'devices', 'proc'))
        for p in (self.params, self.devices, self.proc):
            p.mkdir()
        self.pci = '0000:01:00.0'
        driver = base / 'drivers' / 'nvidia_rs'
        driver.mkdir(parents=True)
        gpu = self.devices / self.pci
        gpu.mkdir()
        (gpu / 'driver').symlink_to(driver)
        self.power = self.proc / self.pci / 'power'
        self.power.parent.mkdir()
        self.clock = gpu / 'hwmon/hwmon0/gpc_clock_mhz'
        self.clock.parent.mkdir(parents=True)
        self.param = self.params / 'idle_pstate_override'
        self.param.write_text('1')
        (self.params / 'idle_pstate_gpc_khz').write_text('135000')
        self.publish(1, 'active', 1380)
        self.backend = RustClock(self.pci, self.params, self.devices, self.proc, timeout=0.15)

    def publish(self, policy, mode, mhz):
        self.power.write_text(f'Idle P-State Governor: {mode}\nIdle P-State Override: {policy}\n')
        self.clock.write_text(str(mhz))

    def test_idle_active_and_auto(self):
        def tick(_):
            p = int(self.param.read_text())
            self.publish(p, 'low-power' if p == 2 else 'active', 135 if p == 2 else 1380)
        self.backend.pause = tick
        self.assertEqual(self.backend.idle()['gpc_mhz'], 135)
        self.assertEqual(self.backend.active()['gpc_mhz'], 1380)
        self.backend.auto()
        self.assertEqual(int(self.param.read_text()), 0)

    def test_idle_rejects_stale_300_and_recovers_active(self):
        self.publish(2, 'low-power', 300)
        with self.assertRaises(RuntimeError):
            self.backend.idle()
        self.assertEqual(int(self.param.read_text()), 1)

    def test_active_rejects_stale_idle(self):
        self.publish(1, 'active', 135)
        with self.assertRaises(RuntimeError):
            self.backend.active()

    def test_missing_override_fails_closed(self):
        self.param.unlink()
        with self.assertRaises(FileNotFoundError):
            RustClock(self.pci, self.params, self.devices, self.proc)

    def test_multiple_rust_gpus_rejected(self):
        extra = self.devices / '0000:02:00.0'
        extra.mkdir()
        (extra / 'driver').symlink_to((self.devices / self.pci / 'driver').resolve())
        with self.assertRaises(RuntimeError):
            RustClock(self.pci, self.params, self.devices, self.proc)

    def test_active_accepts_driver_derating(self):
        self.publish(1, 'active', 1200)
        self.assertEqual(self.backend.active()['gpc_mhz'], 1200)


class PatchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.proxy = (SOURCE / 'power_proxy.py').read_text()
        cls.helper = (SOURCE / 'nvml_helper.py').read_text()

    def test_patch_and_idempotence(self):
        p, h = patch_proxy(self.proxy), patch_helper(self.helper)
        self.assertEqual(patch_proxy(p), p)
        self.assertEqual(patch_helper(h), h)
        self.assertIn('if needs_gpu(request) else no_lease()', p)
        self.assertIn('reader.readline(), 15', p)
        self.assertIn('gpu = RustClock()', h)
        self.assertIn('gpu = NVML()', h)

    def test_removes_existing_bypass(self):
        p = patch_proxy(self.proxy)
        old = p.replace('import logging\n','import logging\nfrom pathlib import Path\n',1)
        old = old.replace('async def forward(request):','def driver_manages_clocks():\n    return True\n\n\nasync def forward(request):',1)
        old = old.replace('if needs_gpu(request) else no_lease()', 'if needs_gpu(request) and not driver_manages_clocks() else no_lease()',1)
        self.assertEqual(patch_proxy(old), p)

    def test_unknown_source_rejected(self):
        with self.assertRaises(ValueError):
            patch_proxy('unknown')
        with self.assertRaises(ValueError):
            patch_helper('unknown')

    def test_install_restore(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            root, dropins, backup = base/'opt',base/'etc',base/'backup'
            root.mkdir()
            (root/'power_proxy.py').write_text(self.proxy)
            (root/'nvml_helper.py').write_text(self.helper)
            apply(root,dropins,backup)
            self.assertIn('gpu = RustClock()', (root/'nvml_helper.py').read_text())
            self.assertTrue((root/'rust_clock_backend.py').exists())
            restore(backup)
            self.assertEqual((root/'power_proxy.py').read_text(),self.proxy)
            self.assertEqual((root/'nvml_helper.py').read_text(),self.helper)
            self.assertFalse((root/'rust_clock_backend.py').exists())

    def test_controller_two_leases_and_idle_gate(self):
        ns = {'__name__': 'test_helper'}
        exec(compile(patch_helper(self.helper), 'nvml_helper.py', 'exec'),ns)
        async def run():
            calls=[]
            allow=False
            class GPU:
                def active(self): calls.append('active')
                def idle(self): calls.append('idle')
                def auto(self): calls.append('auto')
            def check(): return allow
            controller=ns['Controller'](GPU(),check=check,delay=0.01)
            with tempfile.TemporaryDirectory() as d:
                path=str(Path(d)/'clock.sock')
                server=await asyncio.start_unix_server(controller.handle,path=path)
                async def acquire():
                    r,w=await asyncio.open_unix_connection(path)
                    w.write(b'ACQUIRE\n');await w.drain()
                    self.assertEqual(await asyncio.wait_for(r.readline(),1),b'OK\n')
                    return w
                async with server:
                    w1=await acquire();w2=await acquire()
                    self.assertEqual(controller.leases,2)
                    self.assertEqual(calls,['active'])
                    w1.close();await w1.wait_closed();await asyncio.sleep(.05)
                    self.assertEqual(controller.leases,1)
                    self.assertNotIn('idle',calls)
                    w2.close();await w2.wait_closed();await asyncio.sleep(.05)
                    self.assertEqual(controller.leases,0)
                    self.assertNotIn('idle',calls)
                    allow=True
                    await asyncio.sleep(.08)
                    self.assertEqual(calls,['active','idle'])
                    await controller.shutdown()
        asyncio.run(run())


if __name__ == '__main__':
    SOURCE = Path(sys.argv.pop(1)) if len(sys.argv)>1 else Path('/opt/ninfer-power')
    unittest.main(verbosity=2)
