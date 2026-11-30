#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Prepare and run a diskless GPU-free nested guest; preflight only (no module load)."""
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

ROOT = Path(__file__).resolve().parents[2]
ENV = {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LC_ALL': 'C'}
SCRIPTS = ('gv100_pcie_live_preflight.py', 'run_live_control.py', 'live_control_test.py',
           'probe_original_clients.py', 'probe_original_software_controls_replay.py')


def sha(data):
    return hashlib.sha256(data).hexdigest()


def digest(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def command(*args):
    return subprocess.check_output(args, text=True, env=ENV).strip()


def read_entry(archive, wanted):
    """Read one regular file from the already verified EDU newc; never extract paths."""
    with gzip.open(archive, 'rb') as f:
        while True:
            h = f.read(110)
            if len(h) != 110 or h[:6] != b'070701':
                raise ValueError('invalid EDU newc header')
            mode, size, namesize = (int(h[i:i+8], 16) for i in (14, 54, 94))
            if not 1 <= namesize <= 4096 or size > 256 * 1024 * 1024:
                raise ValueError('invalid EDU newc sizes')
            name = f.read(namesize)
            if len(name) != namesize or not name.endswith(b'\0'):
                raise ValueError('invalid EDU newc name')
            f.read(-(110 + namesize) % 4)
            data = f.read(size)
            if len(data) != size:
                raise ValueError('truncated EDU newc data')
            f.read(-size % 4)
            if name == wanted.encode() + b'\0':
                if not stat.S_ISREG(mode):
                    raise ValueError('EDU entry is not a regular file')
                return data
            if name == b'TRAILER!!!\0':
                raise ValueError(f'EDU entry not found: {wanted}')


def write_archive(stream, files):
    dirs = {'dev', 'proc', 'sys', 'tmp'}
    for name in files:
        dirs.update(str(p) for p in Path(name).parents if str(p) != '.')
    def record(ino, name, mode, data, major=0, minor=0):
        n = name.encode('ascii') + b'\0'
        fields = (ino, mode, 0, 0, 2 if stat.S_ISDIR(mode) else 1, 0,
                  len(data), 0, 0, major, minor, len(n), 0)
        h = b'070701' + ''.join(f'{v:08x}' for v in fields).encode('ascii')
        stream.write(h + n + b'\0' * (-(len(h) + len(n)) % 4))
        stream.write(data + b'\0' * (-len(data) % 4))
    ino = 1
    for name in sorted(dirs, key=lambda x: (x.count('/'), x)):
        record(ino, name, stat.S_IFDIR | 0o755, b'')
        ino += 1
    record(ino, 'dev/console', stat.S_IFCHR | 0o600, b'', 5, 1)
    ino += 1
    for name, (mode, data) in sorted(files.items()):
        record(ino, name, stat.S_IFREG | mode, data)
        ino += 1
    record(ino, 'TRAILER!!!', 0, b'')


def runtime_files():
    """Copy only distro Python stdlib and explicit tools, plus their ELF dependencies."""
    files = {}
    def add(source, destination=None):
        source = Path(source)
        name = str(destination or source).lstrip('/')
        if name not in files:
            files[name] = (0o755 if source.stat().st_mode & 0o111 else 0o644, source.read_bytes())
    def dependencies(source):
        # ldd is used only on trusted installed distro ELF files, never the driver or probe.
        for line in command('/usr/bin/ldd', str(source)).splitlines():
            if 'not found' in line:
                raise ValueError(f'missing runtime dependency: {line}')
            match = re.search(r'(?:=>\s*|^\s*)(/\S+)\s+\(', line)
            if match:
                add(match.group(1))
            elif 'linux-vdso' not in line and line.strip() != 'statically linked':
                raise ValueError(f'unrecognized ldd output: {line}')
    python = Path('/usr/bin/python3')
    version = command(str(python), '-I', '-S', '-c', 'import sys; print("%d.%d" % sys.version_info[:2])')
    stdlib = Path('/usr/lib') / ('python' + version)
    if not stdlib.is_dir():
        raise ValueError('distro Python stdlib not found')
    for tool in (python, Path('/usr/sbin/modinfo'), Path('/usr/bin/readelf'),
                 Path('/usr/sbin/insmod'), Path('/usr/sbin/rmmod')):
        add(tool)
        dependencies(tool)
    for p in sorted(stdlib.rglob('*')):
        if not p.is_file() or {'__pycache__', 'site-packages', 'dist-packages', 'test', 'tests'} & set(p.relative_to(stdlib).parts):
            continue
        if p.name in ('sitecustomize.py', 'usercustomize.py'):
            continue
        if p.suffix != '.py' and not (p.suffix == '.so' and p.parent.name == 'lib-dynload'):
            continue
        if not p.resolve().is_relative_to(stdlib):
            raise ValueError(f'out-of-tree stdlib file: {p}')
        add(p)
        if p.suffix == '.so':
            dependencies(p)
    return files


def prepare(edu, module_sha, probe_sha):
    receipt = json.loads((edu / 'manifest.json').read_text())
    for name in ('vmlinuz', 'initramfs.cpio.gz'):
        if digest(edu / name) != receipt['bundle_sha256'][name]:
            raise ValueError(f'EDU bundle hash mismatch: {name}')
    busybox = read_entry(edu / 'initramfs.cpio.gz', 'bin/busybox')
    if sha(busybox) != receipt['archive_entries']['bin/busybox']:
        raise ValueError('EDU BusyBox hash mismatch')
    files = {'bin/busybox': (0o755, busybox),
             'init': (0o755, (ROOT / 'tools/vm/live_preflight_init.sh').read_bytes())}
    for relative, expected, mode in (('kernel-open/nvidia_rs.ko', module_sha, 0o644),
                                     ('target/compat32-rust-driver', probe_sha, 0o755)):
        data = (ROOT / relative).read_bytes()
        if sha(data) != expected:
            raise ValueError(f'artifact hash mismatch: {relative}')
        files['work/' + relative] = (mode, data)
    for name in SCRIPTS:
        files['work/tools/' + name] = (0o644, (ROOT / 'tools' / name).read_bytes())
    files.update(runtime_files())
    out = ROOT / 'target/vm-local'
    out.mkdir(parents=True, exist_ok=True)
    bundle = Path(tempfile.mkdtemp(prefix='live-', dir=out))
    try:
        shutil.copyfile(edu / 'vmlinuz', bundle / 'vmlinuz')
        if digest(bundle / 'vmlinuz') != receipt['bundle_sha256']['vmlinuz']:
            raise ValueError('kernel changed during copy')
        with (bundle / 'initramfs.cpio.gz').open('wb') as raw:
            with gzip.GzipFile(fileobj=raw, mode='wb', filename='', mtime=0) as archive:
                write_archive(archive, files)
        manifest = {'kernel_release_expected': receipt['kernel_release_expected'],
                    'module_sha256': module_sha, 'probe_sha256': probe_sha,
                    'archive_entries': {name: sha(data) for name, (_, data) in files.items()},
                    'bundle_sha256': {name: digest(bundle / name) for name in ('vmlinuz', 'initramfs.cpio.gz')}}
        (bundle / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
    except BaseException:
        shutil.rmtree(bundle)
        raise
    print(bundle)
    return bundle


def qemu_args(bundle):
    return ['qemu-system-x86_64', '-no-user-config', '-machine', 'q35,accel=kvm',
            '-cpu', 'host', '-m', '1024', '-smp', '2', '-nodefaults', '-display', 'none',
            '-serial', 'stdio', '-monitor', 'none', '-no-reboot', '-nic', 'none',
            '-kernel', str(bundle / 'vmlinuz'), '-initrd', str(bundle / 'initramfs.cpio.gz'),
            '-append', 'console=ttyS0 rdinit=/init panic=-1 nokaslr']


def validate(serial, manifest, code, timeout):
    records = re.findall(r'^NV_RS_PREFLIGHT_BEGIN\n(.*?)\nNV_RS_PREFLIGHT_END (\d+)$', serial.replace('\r', ''), re.M | re.S)
    errors = []
    result = None
    if timeout or code != 0:
        errors.append('guest did not exit normally')
    if len(records) != 1 or serial.count('NV_RS_PREFLIGHT_BEGIN') != 1 or serial.count('NV_RS_PREFLIGHT_END') != 1:
        errors.append('missing or duplicate preflight report')
    else:
        try:
            result = json.loads(records[0][0])
            if not isinstance(result, dict):
                raise ValueError('not an object')
            checks = result.get('checks')
            required = {'no_nvidia_pci_functions', 'no_nvidia_or_nouveau_modules', 'module_loading_enabled',
                        'no_kernel_oops_taint', 'module_name', 'module_release_and_modversions',
                        'empty_target_parameter_present', 'i386_static_probe'}
            if (records[0][1] != '0' or result.get('passed') is not True or not isinstance(checks, dict)
                    or set(checks) != required or any(v is not True for v in checks.values())):
                errors.append('guest preflight checks failed')
            for k, expected in (('kernel_release', manifest['kernel_release_expected']),
                                ('module_sha256', manifest['module_sha256']), ('probe_sha256', manifest['probe_sha256']),
                                ('load_authorized', False), ('signature_trust_verified', False), ('isolation_verified', False)):
                if type(result.get(k)) is not type(expected) or result.get(k) != expected:
                    errors.append(f'preflight identity mismatch: {k}')
        except (ValueError, KeyError) as e:
            errors.append(f'invalid preflight report: {e}')
    return {'passed': not errors, 'validation_errors': errors, 'exit_code': code, 'timeout': timeout,
            'guest_preflight': result, 'scope': 'Read-only nested guest preflight; no module load or GPU parity'}


def run_guest(bundle):
    manifest = json.loads((bundle / 'manifest.json').read_text())
    for name in ('vmlinuz', 'initramfs.cpio.gz'):
        if digest(bundle / name) != manifest['bundle_sha256'][name]:
            raise ValueError(f'bundle hash mismatch: {name}')
    if not os.access('/dev/kvm', os.R_OK | os.W_OK):
        raise ValueError('KVM unavailable to this user')
    args = qemu_args(bundle)
    report_dir = Path(tempfile.mkdtemp(prefix='preflight-', dir=bundle))
    timeout = False
    try:
        p = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=180, env=ENV)
        output, code = p.stdout, p.returncode
    except subprocess.TimeoutExpired as e:
        timeout, output, code = True, e.stdout or b'', None
    serial = output.decode(errors='replace')
    (report_dir / 'serial.log').write_text(serial)
    report = validate(serial, manifest, code, timeout)
    report['command'] = args
    (report_dir / 'validation.json').write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps(report, indent=2))
    print(f'Reports: {report_dir}')
    return 0 if report['passed'] else 1


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest='command', required=True)
    prep = sub.add_parser('prepare')
    prep.add_argument('--edu-bundle', type=Path, required=True)
    prep.add_argument('--module-sha256', required=True)
    prep.add_argument('--probe-sha256', required=True)
    run = sub.add_parser('preflight')
    run.add_argument('bundle', type=Path)
    args = p.parse_args()
    if os.geteuid() == 0:
        p.error('run as an ordinary user, not root')
    try:
        if args.command == 'prepare':
            prepare(args.edu_bundle.resolve(), args.module_sha256, args.probe_sha256)
            return 0
        return run_guest(args.bundle.resolve())
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as e:
        p.exit(2, f'ERROR: {e}\n')


if __name__ == '__main__':
    raise SystemExit(main())
