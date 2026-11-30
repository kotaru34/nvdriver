#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Run the approved empty-target gate only in a fresh diskless nested KVM guest."""
import argparse
import gzip
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile

import live_local as base

ROOT = base.ROOT
MARKER = 'NV_RS_LIVE_RESULT '


def verified_files(bundle, manifest):
    """Recover regular files in memory from the C020 archive, without extracting paths."""
    for name in ('vmlinuz', 'initramfs.cpio.gz'):
        if base.digest(bundle / name) != manifest['bundle_sha256'][name]:
            raise ValueError(f'bundle hash mismatch: {name}')
    files = {}
    with gzip.open(bundle / 'initramfs.cpio.gz', 'rb') as f:
        def read(n):
            data = f.read(n)
            if len(data) != n:
                raise ValueError('truncated newc archive')
            return data
        while True:
            h = read(110)
            if h[:6] != b'070701':
                raise ValueError('invalid newc header')
            mode, size, namesize = (int(h[i:i+8], 16) for i in (14, 54, 94))
            if not 1 <= namesize <= 4096 or size > 256 * 1024 * 1024:
                raise ValueError('invalid newc sizes')
            n = read(namesize)
            if not n.endswith(b'\0'):
                raise ValueError('invalid newc name')
            name = n[:-1].decode('ascii')
            if not name or any(x in ('', '.', '..') for x in name.split('/')):
                raise ValueError('unsafe newc name')
            read(-(110 + namesize) % 4)
            data = read(size)
            read(-size % 4)
            if name == 'TRAILER!!!':
                if size or f.read(1):
                    raise ValueError('unexpected archive tail')
                break
            if stat.S_ISDIR(mode) or name == 'dev/console' and stat.S_ISCHR(mode):
                if size:
                    raise ValueError('unexpected special entry data')
                continue
            if not stat.S_ISREG(mode) or name in files or mode & 0o7000:
                raise ValueError('unexpected archive entry: ' + name)
            files[name] = (mode & 0o777, data)
    if {n: base.sha(d) for n, (_, d) in files.items()} != manifest['archive_entries']:
        raise ValueError('archive entry digest mismatch')
    return files


def prepare(source, receipt_dir):
    manifest = json.loads((source / 'manifest.json').read_text())
    files = verified_files(source, manifest)
    receipt = json.loads((receipt_dir / 'validation.json').read_text())
    # Revalidate the retained actual serial record, not just a claimed passed flag.
    checked = base.validate((receipt_dir / 'serial.log').read_text(), manifest,
                            receipt['exit_code'], receipt['timeout'])
    if checked['passed'] is not True or receipt.get('passed') is not True or receipt.get('command') != base.qemu_args(source):
        raise ValueError('no matching successful C020 preflight receipt')
    if receipt.get('guest_preflight') != checked['guest_preflight']:
        raise ValueError('preflight report differs from serial')
    for name in base.SCRIPTS:
        if files['work/tools/' + name][1] != (ROOT / 'tools' / name).read_bytes():
            raise ValueError('C020 live script differs from current checkout: ' + name)
    if files['init'][1] != (ROOT / 'tools/vm/live_preflight_init.sh').read_bytes():
        raise ValueError('not the C020 preflight init')
    expected = {k: manifest[k] for k in ('kernel_release_expected', 'module_sha256', 'probe_sha256')}
    files['init'] = (0o755, (ROOT / 'tools/vm/live_execute_init.sh').read_bytes())
    files['work/tools/live_guest.py'] = (0o644, (ROOT / 'tools/vm/live_guest.py').read_bytes())
    files['work/expected.json'] = (0o644, json.dumps(expected).encode())
    out = Path(tempfile.mkdtemp(prefix='execute-', dir=source))
    try:
        shutil.copyfile(source / 'vmlinuz', out / 'vmlinuz')
        if base.digest(out / 'vmlinuz') != manifest['bundle_sha256']['vmlinuz']:
            raise ValueError('kernel changed during copy')
        with (out / 'initramfs.cpio.gz').open('wb') as raw:
            with gzip.GzipFile(fileobj=raw, mode='wb', filename='', mtime=0) as archive:
                base.write_archive(archive, files)
        result = {**expected, 'mode': 'empty-target-live', 'archive_entries': {n: base.sha(d) for n, (_, d) in files.items()},
                  'bundle_sha256': {n: base.digest(out / n) for n in ('vmlinuz', 'initramfs.cpio.gz')},
                  'source_bundle_sha256': manifest['bundle_sha256']}
        (out / 'manifest.json').write_text(json.dumps(result, indent=2) + '\n')
    except BaseException:
        shutil.rmtree(out)
        raise
    return out


def validate(serial, manifest, code, timeout):
    errors = []
    result = None
    if code != 0 or timeout:
        errors.append('guest did not exit normally')
    lines = [s[len(MARKER):] for s in serial.splitlines() if s.startswith(MARKER)]
    if len(lines) != 1:
        errors.append('missing or duplicate live report')
    else:
        try:
            result = json.loads(lines[0])
            if not isinstance(result, dict):
                raise ValueError('not an object')
            if result.get('passed') is not True or result.get('error') is not None:
                raise ValueError('guest live execution failed')
            if result['policy'] != {'sig_enforce': 'N', 'lockdown': '[none] integrity confidentiality'}:
                raise ValueError('unexpected guest signing policy')
            r = result['live']
            pre = r['preflight']
            frame = 'NV_RS_PREFLIGHT_BEGIN\n' + json.dumps(pre) + '\nNV_RS_PREFLIGHT_END 0\n'
            if not base.validate(frame, manifest, 0, False)['passed']:
                raise ValueError('fresh live preflight mismatch')
            if (r['passed'] is not True or r['error'] is not None or r['cleanup_error'] is not None or
                r['cleanup_blocked'] is not False or r['module_unloaded'] is not True or
                r['no_kernel_oops_after'] is not True or r['pci_before'] != {} or r['pci_after'] != {} or
                r['pci_target'] != '' or r['module_sha256'] != manifest['module_sha256']):
                raise ValueError('live runner state mismatch')
            expected = [['insmod', '/work/kernel-open/nvidia_rs.ko', 'pci_target='],
                        ['/work/target/compat32-rust-driver'],
                        ['/usr/bin/python3', '/work/tools/live_control_test.py'],
                        ['/usr/bin/python3', '/work/tools/probe_original_clients.py', '/dev/nvidia-rsctl'],
                        ['/usr/bin/python3', '/work/tools/probe_original_software_controls_replay.py'],
                        ['rmmod', 'nvidia_rs']]
            runs = r['runs']
            if len(runs) != 6 or any(x['command'] != cmd or type(x['exit_code']) is not int or x['exit_code'] != 0 or x.get('timeout') for x, cmd in zip(runs, expected)):
                raise ValueError('expected six successful commands in order')
            compat, controls, clients, replay = (json.loads(x['stdout']) for x in runs[1:5])
            if compat != {'i386_software_control_cases_passed': 5, 'node': '/dev/nvidia-rsctl', 'scope': 'ROOT_NVOS21_NVOS64_NULL_FREE_only'}:
                raise ValueError('compat32 result mismatch')
            if (controls['passed'] is not True or len(controls['checks']) != 116 or
                any(x['passed'] is not True for x in controls['checks']) or
                controls['module_sha256'] != manifest['module_sha256'] or controls['original_nvidia_version'] != 'unloaded'):
                raise ValueError('control checks mismatch')
            if clients['device_node'] != '/dev/nvidia-rsctl' or clients['original_driver'] != 'unloaded' or clients['cleanup_handles_remaining'] != [] or len(clients['records']) != 8:
                raise ValueError('client probe mismatch')
            if (replay['node'] != '/dev/nvidia-rsctl' or replay['module_identity']['name'] != 'nvidia_rs' or
                replay['module_identity']['file_sha256'] != manifest['module_sha256'] or not replay['records']):
                raise ValueError('replay recording mismatch')
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            errors.append(str(e))
    return {'passed': not errors, 'validation_errors': errors, 'exit_code': code, 'timeout': timeout,
            'guest_result': result, 'scope': 'Nested empty-target software controls only; no GPU or stock parity'}


def run_guest(bundle):
    manifest = json.loads((bundle / 'manifest.json').read_text())
    if manifest.get('mode') != 'empty-target-live':
        raise ValueError('not a live execution bundle')
    verified_files(bundle, manifest)
    if not os.access('/dev/kvm', os.R_OK | os.W_OK):
        raise ValueError('KVM unavailable to this user')
    args = base.qemu_args(bundle)
    out = Path(tempfile.mkdtemp(prefix='run-', dir=bundle))
    print(f'Private reports: {out}', flush=True)
    timeout = False
    with (out / 'serial.log').open('wb') as log:
        try:
            code = subprocess.run(args, stdout=log, stderr=subprocess.STDOUT, timeout=270, env=base.ENV).returncode
        except subprocess.TimeoutExpired:
            code, timeout = None, True
    report = validate((out / 'serial.log').read_text(errors='replace'), manifest, code, timeout)
    report['command'] = args
    (out / 'validation.json').write_text(json.dumps(report, indent=2) + '\n')
    guest = report['guest_result'] or {}
    live = guest.get('live') or {}
    runs = live.get('runs') or []
    summary = {k: v for k, v in report.items() if k not in ('guest_result', 'command')}
    summary.update(policy=guest.get('policy'), guest_error=guest.get('error'), runner_error=live.get('error'),
                   cleanup_error=live.get('cleanup_error'), module_sha256=live.get('module_sha256'),
                   module_unloaded=live.get('module_unloaded'), no_kernel_oops_after=live.get('no_kernel_oops_after'),
                   run_exit_codes=[r.get('exit_code') for r in runs])
    print(json.dumps(summary, indent=2))
    return 0 if report['passed'] else 1


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest='command', required=True)
    prep = sub.add_parser('prepare')
    prep.add_argument('source', type=Path)
    prep.add_argument('--preflight-report', type=Path, required=True)
    run = sub.add_parser('run')
    run.add_argument('bundle', type=Path)
    run.add_argument('--approve-empty-target', action='store_true', required=True)
    args = p.parse_args()
    if os.geteuid() == 0:
        p.error('run as ordinary user, not root')
    try:
        if args.command == 'prepare':
            print(prepare(args.source.resolve(), args.preflight_report.resolve()))
            return 0
        return run_guest(args.bundle.resolve())
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        p.exit(2, f'ERROR: {exc}\n')


if __name__ == '__main__':
    raise SystemExit(main())
