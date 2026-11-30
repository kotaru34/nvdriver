#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Prepare and run the existing EDU guest test without host privilege or GPU access."""
import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile

from guest_results import validate_guest_results

ROOT = Path(__file__).resolve().parents[2]


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def check_static(path):
    if not path.is_file():
        raise ValueError(f'not a file: {path}')
    headers = subprocess.check_output(['readelf', '-lW', str(path)], text=True)
    dynamic = subprocess.check_output(['readelf', '-dW', str(path)], text=True)
    if re.search(r'^\s*INTERP\s', headers, re.M) or '(NEEDED)' in dynamic:
        raise ValueError(f'dynamically linked executable: {path}; static executable required')


def write_newc(stream, entries):
    """Write Linux newc, including a guest-only console node without host mknod."""
    def record(ino, name, mode, data, major=0, minor=0):
        encoded = name.encode('ascii') + b'\0'
        fields = (ino, mode, 0, 0, 2 if stat.S_ISDIR(mode) else 1, 0,
                  len(data), 0, 0, major, minor, len(encoded), 0)
        header = b'070701' + ''.join(f'{v:08x}' for v in fields).encode('ascii')
        stream.write(header + encoded)
        stream.write(b'\0' * (-(len(header) + len(encoded)) % 4))
        stream.write(data)
        stream.write(b'\0' * (-len(data) % 4))

    ino = 1
    for name in ('bin', 'dev', 'proc', 'sys', 'tmp'):
        record(ino, name, stat.S_IFDIR | 0o755, b'')
        ino += 1
    record(ino, 'dev/console', stat.S_IFCHR | 0o600, b'', 5, 1)
    ino += 1
    for name, mode, data in entries:
        record(ino, name, stat.S_IFREG | mode, data)
        ino += 1
    record(ino, 'TRAILER!!!', 0, b'')


def qemu_args(bundle, accel, iommu):
    args = ['qemu-system-x86_64', '-no-user-config', '-machine', f'q35,accel={accel}',
            '-cpu', 'host' if accel == 'kvm' else 'max', '-m', '512', '-smp', '2',
            '-nodefaults', '-display', 'none', '-serial', 'stdio', '-monitor', 'none',
            '-no-reboot', '-nic', 'none', '-device', 'edu,addr=01.0,dma_mask=4294967295',
            '-kernel', str(bundle / 'vmlinuz'), '-initrd', str(bundle / 'initramfs.cpio.gz'),
            '-append', 'console=ttyS0 rdinit=/init panic=-1 nokaslr']
    if iommu:
        args[args.index('-append') + 1] += ' intel_iommu=on iommu.strict=1'
        args += ['-device', 'intel-iommu,intremap=off,caching-mode=on']
    return args


def prepare(kernel, busybox):
    module = ROOT / 'target/vm-module/nv_rs_edu_test.ko'
    rmapi = ROOT / 'target/vm-module/rmapi_user_test'
    release = os.uname().release
    magic = subprocess.check_output(['modinfo', '-F', 'vermagic', str(module)], text=True).strip()
    if magic.split()[:1] != [release]:
        raise ValueError('EDU module vermagic does not match the running kernel release')
    # The operator supplies a readable boot image of this exact kernel release.
    # A filename or hash cannot independently establish kernel compatibility.
    check_static(busybox)
    check_static(rmapi)
    entries = [('bin/busybox', 0o755, busybox.read_bytes()),
               ('test.ko', 0o644, module.read_bytes()),
               ('rmapi_test', 0o755, rmapi.read_bytes()),
               ('init', 0o755, (ROOT / 'tools/vm/edu_init.sh').read_bytes())]
    out = ROOT / 'target/vm-local'
    out.mkdir(parents=True, exist_ok=True)
    bundle = Path(tempfile.mkdtemp(prefix='edu-', dir=out))
    try:
        shutil.copyfile(kernel, bundle / 'vmlinuz')
        with (bundle / 'initramfs.cpio.gz').open('wb') as raw:
            with gzip.GzipFile(fileobj=raw, mode='wb', filename='', mtime=0) as archive:
                write_newc(archive, entries)
        receipt = {'kernel_release_expected': release, 'module_vermagic': magic,
                   'archive_entries': {name: hashlib.sha256(data).hexdigest()
                                       for name, _, data in entries},
                   'bundle_sha256': {name: digest(bundle / name)
                                     for name in ('vmlinuz', 'initramfs.cpio.gz')}}
        (bundle / 'manifest.json').write_text(json.dumps(receipt, indent=2) + '\n')
    except BaseException:
        shutil.rmtree(bundle)
        raise
    print(f'PASS initramfs (local archive preparation only): {bundle}')
    return bundle


def run_guest(bundle, accel, iommu):
    receipt = json.loads((bundle / 'manifest.json').read_text())
    for name in ('vmlinuz', 'initramfs.cpio.gz'):
        if digest(bundle / name) != receipt['bundle_sha256'][name]:
            raise ValueError(f'bundle hash mismatch: {name}')
    if accel == 'kvm' and not os.access('/dev/kvm', os.R_OK | os.W_OK):
        raise ValueError('KVM unavailable to this user; select --accel tcg explicitly')
    args = qemu_args(bundle, accel, iommu)
    suffix = 'iommu' if iommu else 'normal'
    report_dir = Path(tempfile.mkdtemp(prefix=f'{suffix}-{accel}-', dir=bundle))
    timeout = False
    try:
        p = subprocess.run(args, capture_output=True, timeout=90 if accel == 'kvm' else 300)
        out = (p.stdout + p.stderr).decode(errors='replace')
        code = p.returncode
    except subprocess.TimeoutExpired as e:
        timeout = True
        out = ((e.stdout or b'') + (e.stderr or b'')).decode(errors='replace')
        code = None
    (report_dir / 'serial.log').write_text(out)
    results = []
    errors = []
    for match in re.findall(r'NV_RS_VM_PASS (\{[^\n]*\})', out):
        try:
            record = json.loads(match)
            if not isinstance(record, dict):
                raise ValueError('not an object')
            results.append(record)
        except ValueError:
            errors.append('malformed EDU result')
    errors.extend(validate_guest_results(results, out, iommu))
    report = {'passed': not timeout and code == 0 and not errors,
              'validation_errors': errors, 'exit_code': code, 'timeout': timeout,
              'guest_results': results, 'command': args, 'inputs': receipt,
              'scope': 'Isolated QEMU EDU only; no NVIDIA GPU or CUDA parity'}
    (report_dir / 'validation.json').write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps(report, indent=2))
    print(f'Reports: {report_dir}')
    return 0 if report['passed'] else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    prep = commands.add_parser('prepare')
    prep.add_argument('--kernel', type=Path, required=True)
    prep.add_argument('--busybox', type=Path, required=True)
    run = commands.add_parser('run')
    run.add_argument('bundle', type=Path)
    run.add_argument('--accel', choices=('kvm', 'tcg'), required=True)
    run.add_argument('--iommu', action='store_true')
    args = parser.parse_args()
    if os.geteuid() == 0:
        parser.error('run as an ordinary user, not root')
    try:
        if args.command == 'prepare':
            prepare(args.kernel, args.busybox)
            return 0
        return run_guest(args.bundle.resolve(), args.accel, args.iommu)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as e:
        parser.exit(2, f'ERROR: {e}\n')


if __name__ == '__main__':
    raise SystemExit(main())
