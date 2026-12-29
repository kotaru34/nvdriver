#!/usr/bin/env python3
"""Decision tests; never touch hardware or systemd."""
import importlib.util
import sys
import types
import tempfile
import subprocess
from contextlib import ExitStack
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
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
class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        for name in ('STATE','PAUSE','PROGRESS','RECOVERY','HISTORY'):
            self.stack.enter_context(patch.object(g, name, Path(self.temp.name) / name))
        params = Path(self.temp.name)
        (params / 'idle_pstate_override').touch()
        self.stack.enter_context(patch.object(g, 'PARAMS', params))
        self.now = 1000
        self.stack.enter_context(patch.object(g.time, 'monotonic', side_effect=lambda: self.now))
        self.clock = Mock()
        self.clock.status.return_value = {'policy': 1, 'governor': 'active', 'gpc_mhz': 1530}
        self.stack.enter_context(patch.object(g, 'RustClock', return_value=self.clock))
        self.states = ['active'] * 3
        self.identity = 'test-invocation'
        self.stack.enter_context(patch.object(g, 'unit', side_effect=self.unit))
        self.helper = {'leases': 0, 'target': 'active'}
        self.stack.enter_context(patch.object(g, 'leases', side_effect=lambda: self.helper))
        self.load = {'requests': dict.fromkeys(g.COUNTS, 0), 'counters': dict.fromkeys(g.COUNTERS, 0),
                     'model': 'test-model'}
        self.load['requests'].update(admitted=1, running=1, prefilling=1)
        self.load['counters']['computed_prefill_tokens'] = 4096
        self.extra = {}
        self.stack.enter_context(patch.object(g, 'read_load', side_effect=lambda: self.load))
        self.stack.enter_context(patch.object(g, 'context_counters', side_effect=lambda: self.extra))
        self.ready = self.stack.enter_context(patch.object(g, 'ready'))
        self.smoke = self.stack.enter_context(patch.object(g, 'smoke'))
        self.run = self.stack.enter_context(patch.object(g, 'run'))
        self.capture = self.stack.enter_context(patch.object(g, 'capture'))
        self.safe = self.stack.enter_context(patch.object(g, 'kernel_safe'))
        self.settle = self.stack.enter_context(patch.object(g, 'settle_offline',
                            return_value={'pstate': 'P8', 'gpc_mhz': 135, 'used_mib': 0}))

    def unit(self, name):
        state = 'active' if name == g.DRIVER else self.states[g.UNITS.index(name)]
        return {'ActiveState': state, 'InvocationID': self.identity,
                'MainPID': '123' if state == 'active' else '0',
                'ActiveEnterTimestampMonotonic': '1'}

    def tick(self, seconds=0):
        self.now += seconds
        g.check()

    def commands(self, action):
        return [call for call in self.run.call_args_list if call.args[:2] == ('systemctl', action)]

    def idle(self):
        self.load['requests'] = dict.fromkeys(g.COUNTS, 0)
        self.helper = {'leases': 0, 'target': 'idle'}
        self.clock.status.return_value = {'policy': 2, 'governor': 'low-power', 'gpc_mhz': 135}

    def trigger(self):
        self.tick()
        self.tick(g.STALL_GRACE)
        self.assertEqual(g.read_state(g.RECOVERY)['phase'], 'stopping')
        self.assertEqual(len(self.commands('stop')), 1)

    def test_long_prefill_with_disconnected_client_keeps_clock_and_service(self):
        for _ in range(10):
            self.tick(100)
            self.load['counters']['computed_prefill_tokens'] += 4096
        self.assertFalse(self.commands('stop'))
        self.assertFalse(g.RECOVERY.exists())

    def test_zero_leases_cancelled_chunk_drains_normally(self):
        self.tick()
        self.tick(180)
        self.idle()
        self.tick(15)
        self.assertFalse(self.commands('stop'))
        self.assertFalse(g.PROGRESS.exists())

    def test_prefill_stall_even_with_held_lease(self):
        self.helper['leases'] = 1
        self.trigger()
        self.capture.assert_called_once()

    def test_zero_leases_stall_recovers_after_failed_stop(self):
        self.trigger()
        self.states = ['inactive','inactive','failed']
        self.tick(100)
        self.assertEqual(g.read_state(g.RECOVERY)['phase'], 'starting')
        self.assertEqual(len(self.commands('start')), 1)
        self.assertEqual(self.commands('start')[0].args[-1], g.UNITS[0])
        self.assertEqual(len(g.read_state(g.HISTORY)), 1)
        self.states = ['active'] * 3
        self.identity = 'fresh-invocation'
        self.idle()
        self.tick(15)
        self.smoke.assert_called_once_with('test-model')
        self.assertFalse(g.RECOVERY.exists())

    def test_stop_intent_survives_oneshot_interruption(self):
        self.trigger()
        self.states = ['deactivating'] * 3
        self.tick(15)
        self.assertFalse(self.commands('start'))
        self.states = ['inactive','inactive','failed']
        self.tick(100)
        self.assertEqual(len(self.commands('start')), 1)

    def test_manual_offline_is_not_restarted(self):
        self.states = ['inactive','inactive','failed']
        self.tick()
        self.settle.assert_called_once()
        self.assertFalse(self.commands('start'))
        self.assertFalse(g.RECOVERY.exists())

    def test_active_clock_mismatch_is_not_restarted(self):
        self.helper = {'leases': 1, 'target': 'active'}
        self.clock.status.return_value = {'policy': 2, 'governor': 'low-power', 'gpc_mhz': 135}
        self.tick()
        self.tick(g.FAULT_GRACE)
        self.assertFalse(g.read_state(g.RECOVERY)['recoverable'])
        self.states = ['inactive'] * 3
        self.tick(15)
        self.assertEqual(g.read_state(g.RECOVERY)['phase'], 'latched')
        self.assertFalse(self.commands('start'))

    def test_kernel_fault_blocks_restart(self):
        self.trigger()
        self.states = ['inactive'] * 3
        self.safe.side_effect = RuntimeError('Xid')
        self.tick(100)
        self.assertEqual(g.read_state(g.RECOVERY)['phase'], 'latched')
        self.settle.assert_not_called()
        self.assertFalse(self.commands('start'))

    def test_unknown_cuda_client_blocks_restart(self):
        self.trigger()
        self.states = ['inactive'] * 3
        self.settle.side_effect = g.GpuNotEmpty('VRAM retained')
        self.tick(100)
        self.assertEqual(g.read_state(g.RECOVERY)['phase'], 'stopping')
        self.tick(120)
        self.assertEqual(g.read_state(g.RECOVERY)['phase'], 'latched')
        self.assertFalse(self.commands('start'))

    def test_attempt_budget_latches(self):
        self.trigger()
        g.write_state(g.HISTORY, [self.now - 10, self.now - 2])
        self.states = ['inactive'] * 3
        self.tick(100)
        self.assertEqual(g.read_state(g.RECOVERY)['phase'], 'latched')
        self.assertFalse(self.commands('start'))

    def test_probe_not_repeated_after_timeout(self):
        self.trigger()
        self.states = ['inactive'] * 3
        self.tick(100)
        self.states = ['active'] * 3
        self.identity = 'fresh'
        self.idle()
        self.smoke.side_effect = TimeoutError('probe stalled')
        self.tick(15)
        self.tick(15)
        self.smoke.assert_called_once()
        self.assertEqual(g.read_state(g.RECOVERY)['phase'], 'starting')
        self.tick(g.RECOVERY_START_GRACE)
        self.assertEqual(g.read_state(g.RECOVERY)['phase'], 'stopping')
        self.assertEqual(len(self.commands('stop')), 2)

    def test_progress_during_replay_and_transfer_prevents_stall(self):
        self.load['requests'].update(prefilling=0, replaying=1)
        self.extra = {'ninfer_replayed_tokens_total': 100}
        self.tick()
        for _ in range(5):
            self.extra['ninfer_replayed_tokens_total'] += 1000
            self.tick(200)
        self.assertFalse(self.commands('stop'))

    def test_metrics_temporarily_unavailable_does_not_reset_stall(self):
        self.extra = {'ninfer_replayed_tokens_total': 100}
        self.tick()
        self.extra = {}
        self.tick(200)
        self.extra = {'ninfer_replayed_tokens_total': 100}
        self.tick(100)
        self.assertEqual(len(self.commands('stop')), 1)

    def test_changed_invocation_resets_progress(self):
        self.tick()
        self.identity = 'replacement'
        self.tick(g.STALL_GRACE)
        self.assertFalse(self.commands('stop'))

    def test_failed_endpoints_only_recover_if_power_verified(self):
        self.ready.side_effect = RuntimeError('HTTP not responding')
        self.tick()
        self.tick(g.FAULT_GRACE)
        self.assertTrue(g.read_state(g.RECOVERY)['recoverable'])

    def test_still_starting_does_not_restart_before_deadline(self):
        self.trigger()
        self.states = ['inactive'] * 3
        self.tick(100)
        self.states = ['active'] * 3
        self.identity = 'fresh'
        self.ready.side_effect = RuntimeError('model loading')
        self.tick(450)
        self.assertEqual(g.read_state(g.RECOVERY)['phase'], 'starting')
        self.assertEqual(len(self.commands('stop')), 1)

    def test_startup_busy_progress_not_baseline(self):
        self.trigger()
        self.states = ['inactive'] * 3
        self.tick(100)
        self.states = ['active'] * 3
        self.identity = 'fresh'
        self.helper['leases'] = 1
        self.tick(15)
        self.assertTrue(g.RECOVERY.exists())
        self.load['counters']['computed_prefill_tokens'] += 4096
        self.tick(15)
        self.assertFalse(g.RECOVERY.exists())
        self.smoke.assert_not_called()

    def test_maintenance_pause_blocks_pending_recovery(self):
        self.trigger()
        self.states = ['inactive'] * 3
        g.PAUSE.write_text(str(self.now + 1800))
        self.tick(100)
        self.assertFalse(self.commands('start'))

    def test_external_new_invocation_never_stopped_by_pending_recovery(self):
        self.trigger()
        self.identity = 'external'
        self.tick(15)
        self.assertFalse(g.RECOVERY.exists())
        self.assertEqual(len(self.commands('stop')), 1)

    def test_stop_timeout_latches(self):
        self.trigger()
        self.states = ['deactivating'] * 3
        self.tick(g.RECOVERY_STOP_GRACE)
        self.assertEqual(g.read_state(g.RECOVERY)['phase'], 'latched')
        self.assertFalse(self.commands('start'))

    def test_interrupted_stop_submission_remembers_intent(self):
        self.tick()
        self.run.side_effect = subprocess.TimeoutExpired('systemctl', 1)
        with self.assertRaises(subprocess.TimeoutExpired):
            self.tick(g.STALL_GRACE)
        self.assertEqual(g.read_state(g.RECOVERY)['phase'], 'stopping')
        self.states = ['inactive','inactive','failed']
        self.run.side_effect = None
        self.tick(100)
        self.assertEqual(len(self.commands('start')), 1)

    def test_unverified_clock_on_endpoint_failure_stays_fail_closed(self):
        self.ready.side_effect = RuntimeError('HTTP not responding')
        self.clock.status.return_value = {'policy': 0, 'governor': 'auto', 'gpc_mhz': 135}
        self.tick()
        self.tick(g.FAULT_GRACE)
        self.assertFalse(g.read_state(g.RECOVERY)['recoverable'])

    def test_ordinary_offline_lingering_client_has_deadline(self):
        self.states = ['inactive'] * 3
        self.settle.side_effect = g.GpuNotEmpty('retained client')
        self.tick()
        self.tick(g.RECOVERY_STOP_GRACE)
        self.assertEqual(g.read_state(g.RECOVERY)['phase'], 'latched')
        self.assertFalse(self.commands('start'))

    def test_latched_offline_does_not_open_gpu_again(self):
        self.trigger()
        self.states = ['inactive'] * 3
        self.safe.side_effect = RuntimeError('Xid')
        self.tick()
        before = self.safe.call_count
        self.tick(30)
        self.assertEqual(self.safe.call_count, before)
        self.settle.assert_not_called()

    def test_context_transfer_not_prefill_progress(self):
        self.extra = {'ninfer_context_transfer_bytes_total{resource="kv"}': 100}
        self.tick()
        self.extra = {'ninfer_context_transfer_bytes_total{resource="kv"}': 200}
        self.tick(g.STALL_GRACE)
        self.assertEqual(len(self.commands('stop')), 1)

    def test_capture_does_not_override_concurrent_stop(self):
        self.tick()
        self.capture.side_effect = lambda *a: setattr(self, 'states', ['inactive'] * 3)
        self.tick(g.STALL_GRACE)
        self.assertFalse(g.RECOVERY.exists())
        self.assertFalse(self.commands('stop'))
        self.assertFalse(self.commands('start'))

    def test_prefill_recovers_during_capture(self):
        self.tick()
        def advance(*args):
            self.load['counters']['computed_prefill_tokens'] += 4096
        self.capture.side_effect = advance
        self.tick(g.STALL_GRACE)
        self.capture.assert_called_once()
        self.assertFalse(g.RECOVERY.exists())
        self.assertFalse(self.commands('stop'))

    def test_endpoints_recover_during_capture(self):
        self.ready.side_effect = RuntimeError('unavailable')
        self.tick()
        self.capture.side_effect = lambda *a: setattr(self.ready, 'side_effect', None)
        self.tick(g.FAULT_GRACE)
        self.capture.assert_called_once()
        self.assertFalse(g.RECOVERY.exists())
        self.assertFalse(self.commands('stop'))

class CommandTests(unittest.TestCase):
    def test_normal_command(self):
        rc, output = g.bounded_command([sys.executable, '-c', 'print("ok")'], 2)
        self.assertEqual((rc, output.strip()), (0, 'ok'))

    def test_command_timeout(self):
        with self.assertRaises(subprocess.TimeoutExpired):
            g.bounded_command([sys.executable, '-c', 'import time; time.sleep(20)'], 0.1)

if __name__=='__main__': unittest.main()
