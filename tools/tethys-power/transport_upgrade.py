#!/usr/bin/env python3
"""Upgrade only the NInfer loopback power proxy; leave the clock controller intact."""
import argparse
import os
import shutil
import stat
import subprocess
import tempfile
import time
from pathlib import Path

MARK = '# Tethys transport reliability v1'
OLD = '''async def forward(request):
    if request.headers.get('Upgrade'):'''
NEW = '''# Tethys transport reliability v1
async def forward(request):
    import uuid
    request_id = uuid.uuid4().hex[:12]
    stage = 'lease'
    started = asyncio.get_running_loop().time()
    try:
        return await forward_with_lease(request, request_id, started)
    except asyncio.CancelledError:
        # Browser/proxy disconnect during clock activation is not a GPU fault.
        stage = request.get('tethys_stage', stage)
        LOG.warning('Proxy request cancelled id=%s stage=%s elapsed_ms=%.0f',
                    request_id, stage, (asyncio.get_running_loop().time() - started) * 1000)
        raise
    except web.HTTPException as exc:
        # Do not keep a socket alive after an admission/transport failure.
        exc.force_close()
        if exc.status == 503 and request.get('tethys_stage', 'lease') == 'lease':
            exc.headers['X-Tethys-Transport-Retryable'] = '1'
        raise


async def forward_with_lease(request, request_id, started):
    if request.headers.get('Upgrade'):'''


def once(source, old, new):
    if source.count(old) != 1:
        raise ValueError(f'Unsupported proxy source anchor: {old[:80]!r}')
    return source.replace(old, new, 1)


def patch_proxy_transport(source):
    if MARK in source:
        for anchor in (NEW, "request['tethys_stage'] = 'upstream_headers'",
                       "request['tethys_stage'] = 'stream'", 'response.force_close()',
                       'TCPConnector(limit=64, force_close=True)',
                       "headers={'X-Tethys-Transport-Retryable': '1'}"):
            if source.count(anchor) != 1:
                raise ValueError('Existing transport patch differs from reviewed source')
        return source
    source = once(source, OLD, NEW)
    source = once(source, "        try:\n            async with request.app['client'].request(",
                  "        request['tethys_stage'] = 'upstream_headers'\n        try:\n            async with request.app['client'].request(")
    source = once(source, '                await response.prepare(request)\n',
                  "                response.force_close()  # Avoid stale keep-alive on the client leg.\n"
                  "                request['tethys_stage'] = 'stream'\n"
                  "                await response.prepare(request)\n")
    source = once(source, "            LOG.warning('Upstream/transport error: %s', exc)",
                  "            LOG.warning('Proxy transport failure id=%s stage=%s elapsed_ms=%.0f kind=%s',\n"
                  "                        request_id, request.get('tethys_stage'),\n"
                  "                        (asyncio.get_running_loop().time() - started) * 1000, type(exc).__name__)")
    source = once(source, "            raise web.HTTPBadGateway(text='NInfer upstream unavailable') from exc",
                  "            # A fresh inference request is safe only before any response headers.\n"
                  "            raise web.HTTPBadGateway(text='NInfer upstream unavailable',\n"
                  "                                     headers={'X-Tethys-Transport-Retryable': '1'}) from exc")
    source = once(source, 'TCPConnector(limit=64)', 'TCPConnector(limit=64, force_close=True)')
    compile(source, 'power_proxy.py', 'exec')
    return source


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['check', 'apply'])
    parser.add_argument('--path', type=Path, default=Path('/opt/ninfer-power/power_proxy.py'))
    args = parser.parse_args()
    original = args.path.read_text()
    patched = patch_proxy_transport(original)
    if patched == original:
        print('ALREADY_PATCHED')
        return
    if args.action == 'check':
        print('CHECK_OK')
        return
    if os.geteuid() != 0:
        raise SystemExit('Run apply as root')
    active = subprocess.check_output(['systemctl', 'show', '-p', 'ActiveState', '--value',
                                      'ninfer-power-proxy.service'], text=True).strip()
    if active not in ('inactive', 'failed'):
        raise SystemExit('Stop ninfer-power-proxy.service after active chats finish')
    backup = args.path.with_name(args.path.name + '.before-transport-' + time.strftime('%Y%m%d-%H%M%S'))
    if backup.exists():
        raise SystemExit('Backup already exists')
    shutil.copy2(args.path, backup)
    meta = args.path.stat()
    fd, filename = tempfile.mkstemp(prefix='.power_proxy.', dir=args.path.parent)
    try:
        os.fchmod(fd, stat.S_IMODE(meta.st_mode))
        os.fchown(fd, meta.st_uid, meta.st_gid)
        with os.fdopen(fd, 'w') as stream:
            stream.write(patched)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(filename, args.path)
    finally:
        Path(filename).unlink(missing_ok=True)
    print('PASS: proxy transport upgrade; backup:', backup)


if __name__ == '__main__':
    main()
