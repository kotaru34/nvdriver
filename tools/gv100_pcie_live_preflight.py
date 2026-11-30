#!/usr/bin/env python3
"""Read-only prerequisites for isolated empty-target software control tests."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def run(*args):
    return subprocess.check_output(args, text=True).strip()


def inspect(root, sysroot, procroot, release):
    checks = {}
    devices = sysroot / 'bus/pci/devices'
    modules = sysroot / 'module'
    # No class filter: refuse every NVIDIA PCI function, even if unbound.
    checks['no_nvidia_pci_functions'] = not any(
        (dev / 'vendor').read_text().strip().lower() == '0x10de'
        for dev in devices.iterdir()
    )
    checks['no_nvidia_or_nouveau_modules'] = not any(
        mod.name.startswith('nvidia') or mod.name == 'nouveau'
        for mod in modules.iterdir()
    )
    checks['module_loading_enabled'] = (procroot / 'sys/kernel/modules_disabled').read_text().strip() == '0'
    checks['no_kernel_oops_taint'] = not (int((procroot / 'sys/kernel/tainted').read_text()) & (1 << 7))
    module = root / 'kernel-open/nvidia_rs.ko'
    probe = root / 'target/compat32-rust-driver'
    if not module.is_file() or not probe.is_file():
        raise ValueError('missing main module or compat32 probe')
    magic = run('modinfo', '-F', 'vermagic', str(module))
    checks['module_name'] = run('modinfo', '-F', 'name', str(module)) == 'nvidia_rs'
    checks['module_release_and_modversions'] = magic.split()[:1] == [release] and 'modversions' in magic.split()
    checks['empty_target_parameter_present'] = any(
        line.startswith('pci_target:') for line in run('modinfo', '-F', 'parm', str(module)).splitlines()
    )
    header = probe.read_bytes()[:20]
    checks['i386_static_probe'] = (
        header[:6] == b'\x7fELF\x01\x01' and header[16:20] == b'\x02\x00\x03\x00'
        and 'INTERP' not in run('readelf', '-lW', str(probe))
        and '(NEEDED)' not in run('readelf', '-dW', str(probe))
        and os.access(probe, os.X_OK)
    )
    return {'passed': all(checks.values()), 'checks': checks,
            'kernel_release': release, 'module_vermagic': magic,
            'module_sha256': hashlib.sha256(module.read_bytes()).hexdigest(),
            'probe_sha256': hashlib.sha256(probe.read_bytes()).hexdigest(),
            'module_has_signer': bool(run('modinfo', '-F', 'signer', str(module))),
            'signature_trust_verified': False, 'isolation_verified': False,
            'load_authorized': False,
            'scope': 'Read-only prerequisites; operator must verify disposable GPU-free VM and approve load.'}


def preflight():
    return inspect(ROOT, Path('/sys'), Path('/proc'), os.uname().release)


if __name__ == '__main__':
    try:
        report = preflight()
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        raise SystemExit(2)
    print(json.dumps(report, indent=2))
    raise SystemExit(0 if report['passed'] else 1)
