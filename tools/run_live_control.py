#!/usr/bin/env python3
"""Load only the isolated empty-target control module and record actual exits."""
from pathlib import Path
import hashlib
import json
import os
import subprocess

from gv100_pcie_live_preflight import preflight

R = Path(__file__).resolve().parent.parent


def run_step(command, runs, **kwargs):
    """Record failures as well as successful subprocess exits."""
    entry = {'command': command, 'exit_code': None}
    runs.append(entry)
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=30, **kwargs)
    except subprocess.TimeoutExpired as exc:
        entry.update(timeout=True, stdout=decode(exc.stdout), stderr=decode(exc.stderr))
        raise
    except OSError as exc:
        entry['error'] = str(exc)
        raise
    entry.update(exit_code=result.returncode, stdout=result.stdout, stderr=result.stderr)
    result.check_returncode()
    return result


def decode(output):
    return output.decode(errors='replace') if isinstance(output, bytes) else output or ''


def bindings():
    found = {}
    for device in Path('/sys/bus/pci/devices').iterdir():
        if (device / 'vendor').read_text().strip().lower() == '0x10de':
            found[device.name] = {
                'driver': (device / 'driver').resolve().name if (device / 'driver').exists() else None,
                'device': (device / 'device').read_text().strip(),
            }
    return found


def no_oops():
    return not (int(Path('/proc/sys/kernel/tainted').read_text()) & (1 << 7))


def execute(root, module_sys, prerequisites):
    module = root / 'kernel-open/nvidia_rs.ko'
    runs = []
    failure = None
    loaded = False
    cleanup_blocked = False
    cleanup_error = None
    if module_sys.exists():
        raise RuntimeError('Refusing to replace an already loaded module')
    before = bindings()
    report = {'scope': 'Live isolated control tests with empty pci_target. No GPU binding or DMA activation.',
              'module_sha256': hashlib.sha256(module.read_bytes()).hexdigest(),
              'preflight': prerequisites, 'pci_before': before}
    if before or report['module_sha256'] != prerequisites['module_sha256']:
        raise RuntimeError('PCI or module identity changed after preflight')
    try:
        run_step(['insmod', str(module), 'pci_target='], runs)
        loaded = True
        report['pci_target'] = (module_sys / 'parameters/pci_target').read_text().strip()
        if report['pci_target'] != '':
            cleanup_blocked = True
            raise RuntimeError('Unexpected nonempty pci_target')
        for command in [[str(root / 'target/compat32-rust-driver')],
                        ['/usr/bin/python3', str(root / 'tools/live_control_test.py')],
                        ['/usr/bin/python3', str(root / 'tools/probe_original_clients.py'), '/dev/nvidia-rsctl'],
                        ['/usr/bin/python3', str(root / 'tools/probe_original_software_controls_replay.py')]]:
            if not no_oops():
                cleanup_blocked = True
                raise RuntimeError('Kernel oops taint appeared; stopping')
            result = run_step(command, runs, env={**os.environ, 'NV_RS_NODE': '/dev/nvidia-rsctl'})
            if command[-1].endswith('probe_original_software_controls_replay.py'):
                (root / 'reports/software-controls-rust-live.json').write_text(
                    json.dumps(json.loads(result.stdout), indent=2) + '\n')
    except BaseException as exc:
        failure = f'{type(exc).__name__}: {exc}'
        if isinstance(exc, (subprocess.TimeoutExpired, KeyboardInterrupt, SystemExit)):
            cleanup_blocked = True
    finally:
        if loaded:
            try:
                if cleanup_blocked or not no_oops():
                    cleanup_blocked = True
                else:
                    run_step(['rmmod', 'nvidia_rs'], runs)
            except BaseException as exc:
                cleanup_error = f'{type(exc).__name__}: {exc}'
        try:
            after = bindings()
            healthy = no_oops()
        except (OSError, ValueError) as exc:
            after = None
            healthy = False
            cleanup_error = cleanup_error or f'{type(exc).__name__}: {exc}'
        report.update(runs=runs, error=failure, cleanup_error=cleanup_error,
                      cleanup_blocked=cleanup_blocked, pci_after=after,
                      no_kernel_oops_after=healthy, module_unloaded=not module_sys.exists())
    report['passed'] = (failure is None and cleanup_error is None and not cleanup_blocked
                        and healthy and len(runs) == 6 and all(r['exit_code'] == 0 for r in runs)
                        and report['module_unloaded'] and before == after)
    return report


def main():
    if os.geteuid() != 0:
        raise SystemExit('Run with sudo; test node is root-only')
    prerequisites = preflight()
    if not prerequisites['passed']:
        print(json.dumps(prerequisites, indent=2))
        raise SystemExit('Refusing live test: isolated prerequisites failed')
    report = execute(R, Path('/sys/module/nvidia_rs'), prerequisites)
    print(json.dumps(report, indent=2))
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
