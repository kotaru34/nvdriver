#!/usr/bin/env python3
"""Install the dual backend without replacing the existing controller protocol."""
import argparse
import os
import shutil
import stat
import subprocess
import tempfile
import time
from pathlib import Path
from transport_upgrade import patch_proxy_transport

ROOT = Path('/opt/ninfer-power')
DROPINS = Path('/etc/systemd/system')


def once(source, old, new):
    if source.count(old) != 1:
        raise ValueError(f'Expected exactly one source anchor: {old[:100]!r}')
    return source.replace(old, new, 1)


def patch_proxy(source):
    bypass = 'if needs_gpu(request) and not driver_manages_clocks() else no_lease()'
    normal = 'if needs_gpu(request) else no_lease()'
    if bypass in source:
        source = once(source, bypass, normal)
    if source.count(normal) != 1:
        raise ValueError('Unexpected proxy lease path')
    # Remove the old bypass function and its import if present.
    start = source.find('def driver_manages_clocks():\n')
    if start >= 0:
        end = source.index('async def forward(request):', start)
        source = source[:start] + source[end:]
        source = once(source, 'from pathlib import Path\n', '')
    old = 'asyncio.wait_for(reader.readline(), 3)'
    new = 'asyncio.wait_for(reader.readline(), 15)'
    if old in source:
        source = once(source, old, new)
    elif source.count(new) != 1:
        raise ValueError('Unexpected lease acknowledgement timeout')
    source = patch_proxy_transport(source)
    compile(source, 'power_proxy.py', 'exec')
    return source


def patch_helper(source):
    marker = 'from rust_clock_backend import RustClock, bound_driver'
    if marker in source:
        compile(source, 'nvml_helper.py', 'exec')
        return source
    source = once(source, 'from pathlib import Path\n',
                  'from pathlib import Path\n' + marker + '\n')
    source = once(source, '    gpu = NVML()\n', '''    global STATE
    driver = bound_driver()
    if driver == 'nvidia_rs':
        gpu = RustClock()
        STATE = STATE.with_name('mode-rust')
    elif driver == 'nvidia':
        gpu = NVML()
    else:
        raise RuntimeError(f'Unsupported PCI driver: {driver}')
''')
    source = once(source, "        LOG.info('%s: %s', target.upper(), {'active': '1380 MHz', 'idle': '135 MHz', 'auto': 'driver control'}[target])",
                  "        LOG.info('%s: backend=%s', target.upper(), getattr(self.gpu, 'backend', 'nvidia'))")
    source = once(source, "return {'mode': self.mode, 'target': self.target, 'leases': self.leases}",
                  "return {'mode': self.mode, 'target': self.target, 'leases': self.leases, 'backend': getattr(self.gpu, 'backend', 'nvidia')}")
    compile(source, 'nvml_helper.py', 'exec')
    return source


def desired(root, dropins):
    return {
        root / 'power_proxy.py': patch_proxy((root / 'power_proxy.py').read_text()),
        root / 'nvml_helper.py': patch_helper((root / 'nvml_helper.py').read_text()),
        root / 'rust_clock_backend.py': Path(__file__).with_name('rust_clock_backend.py').read_text(),
        dropins / 'ninfer.service.d/zz-tethys-power-backend.conf':
            '[Service]\nExecStartPre=\nExecStartPre=+/usr/bin/python3 /opt/ninfer-power/rust_clock_backend.py prepare\n',
        dropins / 'ninfer-nvml-helper.service.d/zz-tethys-power-backend.conf':
            '[Service]\nExecStopPost=\nExecStopPost=/usr/bin/python3 /opt/ninfer-power/rust_clock_backend.py reset\nReadWritePaths=-/sys/module/nvidia_rs/parameters/idle_pstate_override\n',
    }


def atomic_write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix='.' + path.name + '.', dir=path.parent)
    tmp = Path(name)
    try:
        if path.exists():
            meta = path.stat()
            os.fchmod(fd, stat.S_IMODE(meta.st_mode))
            os.fchown(fd, meta.st_uid, meta.st_gid)
        else:
            os.fchmod(fd, 0o644)
        with os.fdopen(fd, 'w') as stream:
            stream.write(data)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def apply(root, dropins, backup):
    files = desired(root, dropins)
    backup.mkdir(mode=0o700, parents=True, exist_ok=False)
    manifest = []
    for i, path in enumerate(files):
        exists = path.exists()
        if exists:
            shutil.copy2(path, backup / str(i))
        manifest.append(f'{i}\t{int(exists)}\t{path}\n')
    (backup / 'manifest.tsv').write_text(''.join(manifest))
    try:
        for path, data in files.items():
            atomic_write(path, data)
    except BaseException:
        restore(backup)
        raise


def restore(backup):
    for line in (backup / 'manifest.tsv').read_text().splitlines():
        i, exists, name = line.split('\t', 2)
        path = Path(name)
        if exists == '1':
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(backup / i, path)
        else:
            path.unlink(missing_ok=True)


def main():
    p = argparse.ArgumentParser()
    p.add_argument('action', choices=['check', 'apply', 'restore'])
    p.add_argument('--backup', type=Path)
    args = p.parse_args()
    if args.action == 'check':
        for path, data in desired(ROOT, DROPINS).items():
            print('CHECK', path, len(data))
        return
    if os.geteuid() != 0:
        raise SystemExit('Run apply/restore as root')
    units = ['ninfer-power-proxy.service', 'ninfer-nvml-helper.service', 'ninfer.service']
    for unit in units:
        state = subprocess.check_output(['systemctl', 'show', '-p', 'ActiveState', '--value', unit], text=True).strip()
        if state not in ('inactive', 'failed'):
            raise SystemExit(f'Stop {unit} before changing its configuration ({state})')
    if args.action == 'apply':
        # The existing pre-start/stop-post entries are replaced, not all other service options.
        for unit, key in [('ninfer.service', 'ExecStartPre'), ('ninfer-nvml-helper.service', 'ExecStopPost')]:
            current = subprocess.check_output(['systemctl', 'show', '-p', key, '--value', unit], text=True)
            if current.count('path=') != 1 or ('/usr/bin/nvidia-smi' not in current and '/opt/ninfer-power/rust_clock_backend.py' not in current):
                raise SystemExit(f'Unexpected {unit} {key}; do not overwrite: {current}')
        backup = args.backup or Path('/var/backups/ninfer-power-tethys-' + time.strftime('%Y%m%d-%H%M%S'))
        apply(ROOT, DROPINS, backup)
        print('BACKUP', backup)
    else:
        if not args.backup:
            raise SystemExit('Specify --backup')
        restore(args.backup)
    subprocess.run(['systemctl', 'daemon-reload'], check=True)


if __name__ == '__main__':
    main()

