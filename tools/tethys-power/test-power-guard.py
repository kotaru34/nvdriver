#!/usr/bin/env python3
"""Decision tests; never touch hardware or systemd."""
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch
fake=types.ModuleType('rust_clock_backend')
fake.RustClock=object
fake.PARAMS=Path('/unused')
with patch.dict(sys.modules,{'rust_clock_backend':fake}):
    spec=importlib.util.spec_from_file_location('guard',Path(__file__).with_name('power-guard.py'))
    g=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(g)
class Test(unittest.TestCase):
    def test_driver_start(self):
        self.assertIsNone(g.decide(['inactive']*3,'activating',999))
    def test_offline(self):
        self.assertEqual(g.decide(['inactive','failed','inactive'],'active',999),('offline',0))
    def test_proxy_failed(self):
        self.assertEqual(g.decide(['failed','active','active'],'active',999),('incomplete stack',15))
    def test_startup(self):
        self.assertIsNone(g.decide(['active']*3,'active',100))
    def test_endpoint_failure(self):
        self.assertEqual(g.decide(['active']*3,'active',300),('unhealthy endpoints',15))
    def test_active(self):
        self.assertIsNone(g.decide(['active']*3,'active',999,{'leases':2,'target':'active'},{'governor':'active','policy':1,'gpc_mhz':1500},True))
    def test_idle(self):
        self.assertIsNone(g.decide(['active']*3,'active',999,{'leases':0,'target':'idle'},{'governor':'low-power','policy':2,'gpc_mhz':135},True))
    def test_stuck_active(self):
        self.assertEqual(g.decide(['active']*3,'active',999,{'leases':0,'target':'active'},{'governor':'active','policy':1,'gpc_mhz':1530},True),('zero leases without verified idle',120))
    def test_lease_without_active(self):
        self.assertEqual(g.decide(['active']*3,'active',999,{'leases':1,'target':'active'},{'governor':'low-power','policy':2,'gpc_mhz':135},True),('lease without active GPU',15))
if __name__=='__main__': unittest.main()
