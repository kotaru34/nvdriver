#!/usr/bin/env python3
"""NVDriver GV100 lease backend. Never write hardware registers from userspace."""
import argparse
import logging
import os
import subprocess
import time
from pathlib import Path

LOG = logging.getLogger('rust-clock')
PARAMS = Path('/sys/module/nvidia_rs/parameters')
DEVICES = Path('/sys/bus/pci/devices')
GPU_PROC = Path('/proc/driver/nvidia/gpus')


def pci_name():
    return os.environ.get('NINFER_GPU_PCI', '0000:01:00.0')


def bound_driver(pci=None, devices=DEVICES):
    name = pci or pci_name()
    return (devices / name / 'driver').resolve(strict=True).name


class RustClock:
    backend = 'nvidia_rs'

    def __init__(self, pci=None, params=PARAMS, devices=DEVICES, proc=GPU_PROC,
                 timeout=8.0, pause=time.sleep):
        self.pci = pci or pci_name()
        self.param = params / 'idle_pstate_override'
        self.power = proc / self.pci / 'power'
        self.timeout, self.pause = timeout, pause
        if bound_driver(self.pci, devices) != 'nvidia_rs':
            raise RuntimeError('Rust driver not bound to selected GPU')
        # Override is global, not per GPU. Refuse an ambiguous multi-GPU deployment.
        bound = [p for p in devices.iterdir()
                 if (p / 'driver').is_symlink() and (p / 'driver').resolve().name == 'nvidia_rs']
        if len(bound) != 1:
            raise RuntimeError('Rust clock override requires exactly one bound GPU')
        self.param.read_text()  # fail closed on unpatched driver
        self.idle_mhz = int((params / 'idle_pstate_gpc_khz').read_text()) // 1000
        if self.idle_mhz != 135:
            raise RuntimeError('Expected idle_pstate_gpc_khz=135000')
        hw = list((devices / self.pci / 'hwmon').glob('hwmon*/gpc_clock_mhz'))
        if len(hw) != 1:
            raise RuntimeError('Expected one Rust hwmon GPC clock')
        self.clock = hw[0]

    def status(self):
        fields = dict(line.split(':', 1) for line in self.power.read_text().splitlines() if ':' in line)
        return {'policy': int(self.param.read_text()),
                'governor': fields['Idle P-State Governor'].strip(),
                'override': int(fields['Idle P-State Override']),
                'gpc_mhz': int(self.clock.read_text())}

    def _wait(self, policy):
        deadline = time.monotonic() + self.timeout
        last = None
        while time.monotonic() < deadline:
            try:
                last = self.status()
                if last['policy'] == policy and last['override'] == policy:
                    if policy == 1 and last['governor'] == 'active' and last['gpc_mhz'] >= 555:
                        return last
                    if policy == 2 and last['governor'] == 'low-power' and last['gpc_mhz'] == self.idle_mhz:
                        return last
            except (OSError, KeyError, ValueError) as exc:
                last = str(exc)
            self.pause(0.10)
        raise RuntimeError(f'P-state {policy} did not settle: {last}')

    def _set(self, policy):
        self.param.write_text(f'{policy}\n')
        state = self._wait(policy)
        LOG.info('verified P-state: %s', state)
        return state

    def active(self):
        return self._set(1)

    def idle(self):
        try:
            return self._set(2)
        except (OSError, RuntimeError):
            # Never silently leave an unverified idle request in effect.
            self.param.write_text('1\n')
            raise

    def auto(self):
        self.param.write_text('0\n')

    def close(self):
        pass


def prepare():
    driver = bound_driver()
    if driver == 'nvidia':
        subprocess.run(['/usr/bin/nvidia-smi', '-i', '0', '-rgc'], check=True, timeout=15)
    elif driver == 'nvidia_rs':
        # A read-only NVML query initializes the runtime on first open.
        subprocess.run(['/usr/bin/nvidia-smi', '-i', '0', '--query-gpu=name', '--format=csv,noheader'],
                       check=True, timeout=30, stdout=subprocess.DEVNULL)
        RustClock().active()
    else:
        raise RuntimeError(f'Unsupported PCI driver: {driver}')


def reset():
    # Used only after a helper stops. Do not initialize a stopped runtime or
    # attempt NVML clock writes on an unpatched Rust module.
    driver = bound_driver()
    if driver == 'nvidia':
        subprocess.run(['/usr/bin/nvidia-smi', '-i', '0', '-rgc'], check=True, timeout=15)
    elif driver == 'nvidia_rs':
        p = PARAMS / 'idle_pstate_override'
        if p.exists():
            p.write_text('1\n')
    else:
        raise RuntimeError(f'Unsupported PCI driver: {driver}')


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, format='%(levelname)s %(message)s')
    p = argparse.ArgumentParser()
    p.add_argument('action', choices=['prepare', 'reset', 'status', 'idle', 'active'])
    args = p.parse_args()
    if args.action == 'prepare':
        prepare()
    elif args.action == 'reset':
        reset()
    else:
        print(getattr(RustClock(), args.action)())
