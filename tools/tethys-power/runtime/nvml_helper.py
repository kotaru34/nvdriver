#!/usr/bin/env python3
"""Privileged, local-only clock controller. One Unix connection = one GPU lease."""
import asyncio
import ctypes as C
import json
import logging
import os
import signal
import socket
import struct
import urllib.request
from pathlib import Path
from rust_clock_backend import RustClock, bound_driver

LOG = logging.getLogger('nvml-helper')
SOCKET = Path('/run/ninfer-power/clock.sock')
IDLE_SECONDS = 1
STATE = Path("/var/lib/ninfer-power/mode")

class NVML:
    def __init__(self, index=0):
        self.lib = C.CDLL('libnvidia-ml.so.1')
        self.lib.nvmlErrorString.argtypes = [C.c_int]
        self.lib.nvmlErrorString.restype = C.c_char_p
        for name, args in {
            'nvmlInit_v2': [], 'nvmlShutdown': [],
            'nvmlDeviceGetHandleByIndex_v2': [C.c_uint, C.POINTER(C.c_void_p)],
            'nvmlDeviceSetGpuLockedClocks': [C.c_void_p, C.c_uint, C.c_uint],
            'nvmlDeviceResetGpuLockedClocks': [C.c_void_p],
        }.items():
            fn = getattr(self.lib, name)
            fn.argtypes, fn.restype = args, C.c_int
        self.call('nvmlInit_v2')
        self.gpu = C.c_void_p()
        self.call('nvmlDeviceGetHandleByIndex_v2', index, C.byref(self.gpu))

    def call(self, name, *args):
        rc = getattr(self.lib, name)(*args)
        if rc:
            raise RuntimeError(f'{name}: {self.lib.nvmlErrorString(rc).decode()} ({rc})')

    def active(self):
        self.call('nvmlDeviceSetGpuLockedClocks', self.gpu, 1380, 1380)

    def auto(self):
        self.call('nvmlDeviceResetGpuLockedClocks', self.gpu)

    def idle(self):
        self.call('nvmlDeviceSetGpuLockedClocks', self.gpu, 135, 135)

    def close(self):
        self.call('nvmlShutdown')


def backend_idle():
    # A safety check at the idle transition, not continuous request polling.
    request = urllib.request.Request('http://127.0.0.1:8081/v1/load')
    key = os.environ.get('NINFER_API_KEY')
    if key:
        request.add_header('Authorization', 'Bearer ' + key)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=2) as reply:
        data = json.load(reply)
    if data['object'] != 'ninfer.load':
        return False
    counts = data['requests']
    return all(counts.get(k, 0) == 0 for k in (
        'running', 'waiting', 'paused', 'prefilling', 'decode_ready', 'materializing', 'replaying'
    )) and counts['admitted'] == 0


class Controller:
    def __init__(self, gpu, check=backend_idle, delay=IDLE_SECONDS, mode="manual", save=lambda mode: None):
        self.gpu, self.check, self.delay = gpu, check, delay
        self.leases = 0
        self.timer = None
        self.stopping = False
        self.connections = set()
        self.mode, self.save = mode, save
        self.target = 'unknown'

    def apply(self, target):
        getattr(self.gpu, target)()
        self.target = target
        LOG.info('%s: backend=%s', target.upper(), getattr(self.gpu, 'backend', 'nvidia'))

    def set_mode(self, mode):
        if mode != self.mode:
            old_target = self.target
            self.apply('auto' if mode == 'auto' else 'active')
            try:
                self.save(mode)
            except Exception:
                self.apply(old_target if old_target != 'unknown' else 'auto')
                raise
            self.mode = mode
            if self.timer:
                self.timer.cancel()
                self.timer = None
            self.arm()
        return self.status()

    def status(self):
        return {'mode': self.mode, 'target': self.target, 'leases': self.leases, 'backend': getattr(self.gpu, 'backend', 'nvidia')}

    async def control(self, command, writer):
        # The group-accessible socket permits leases, but only UID 0 can change policy.
        peer = writer.get_extra_info('socket').getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize('3i'))
        _, uid, _ = struct.unpack('3i', peer)
        if uid != 0:
            writer.write(b'ERR permission denied\n')
        else:
            try:
                if command == b'STATUS\n':
                    result = self.status()
                elif command in (b'MANUAL\n', b'AUTO\n'):
                    result = self.set_mode(command.decode().strip().lower())
                else:
                    raise ValueError('invalid command')
                writer.write((json.dumps(result) + '\n').encode())
            except Exception as exc:
                LOG.exception('Mode change failed')
                writer.write(('ERR ' + str(exc) + '\n').encode())
        await writer.drain()

    def arm(self):
        if self.mode == 'manual' and not self.stopping and not self.leases:
            self.timer = asyncio.create_task(self.idle_after_delay())

    async def idle_after_delay(self):
        try:
            while self.mode == 'manual' and not self.leases and not self.stopping:
                await asyncio.sleep(self.delay)
                try:
                    safe = await asyncio.to_thread(self.check)
                    if safe and self.mode == 'manual' and not self.leases and not self.stopping:
                        self.apply('idle')
                        return
                except Exception as exc:
                    LOG.warning('Idle deferred: %s', exc)
                # Retry only while a transition is pending (e.g. startup or cancellation).
        except asyncio.CancelledError:
            raise

    async def handle(self, reader, writer):
        self.connections.add(writer)
        held = False
        acquiring = False
        try:
            command = await asyncio.wait_for(reader.readline(), 3)
            if self.stopping:
                return
            if command != b'ACQUIRE\n':
                await self.control(command, writer)
                return
            acquiring = True
            if self.timer:
                self.timer.cancel()
                self.timer = None
            if not self.leases and self.mode == 'manual':
                # Reassert on first lease, in case the backend was restarted.
                self.apply('active')
            self.leases += 1
            held = True
            writer.write(b'OK\n')
            await writer.drain()
            # EOF also releases the lease if the proxy dies or a client cancels.
            await reader.read(1)
        except (OSError, asyncio.TimeoutError, RuntimeError, ValueError) as exc:
            LOG.warning('Lease error: %s', exc)
        finally:
            if held:
                self.leases -= 1
            if acquiring and not self.leases and not self.stopping and (self.timer is None or self.timer.done()):
                self.arm()
            self.connections.discard(writer)
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass

    async def shutdown(self):
        self.stopping = True
        if self.timer:
            self.timer.cancel()
            await asyncio.gather(self.timer, return_exceptions=True)
        for writer in list(self.connections):
            writer.close()
        self.apply('auto')


def load_mode():
    try:
        mode = STATE.read_text().strip()
    except FileNotFoundError:
        return 'manual'
    if mode not in ('manual', 'auto'):
        raise ValueError('Invalid saved clock mode')
    return mode


def save_mode(mode):
    temp = STATE.with_suffix('.tmp')
    temp.write_text(mode + '\n')
    temp.replace(STATE)


async def main():
    global STATE
    driver = bound_driver()
    if driver == 'nvidia_rs':
        gpu = RustClock()
        STATE = STATE.with_name('mode-rust')
    elif driver == 'nvidia':
        gpu = NVML()
    else:
        raise RuntimeError(f'Unsupported PCI driver: {driver}')
    controller = Controller(gpu, mode=load_mode(), save=save_mode)
    server = None
    try:
        controller.apply('auto' if controller.mode == 'auto' else 'active')
        SOCKET.unlink(missing_ok=True)
        server = await asyncio.start_unix_server(controller.handle, path=str(SOCKET), limit=128)
        SOCKET.chmod(0o660)
        controller.arm()
        stop = asyncio.Event()
        for sig in (signal.SIGTERM, signal.SIGINT):
            asyncio.get_running_loop().add_signal_handler(sig, stop.set)
        LOG.info('Ready: %s', SOCKET)
        await stop.wait()
    finally:
        if server:
            server.close()
            await server.wait_closed()
        try:
            await controller.shutdown()
        finally:
            SOCKET.unlink(missing_ok=True)
            gpu.close()

if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, format='%(levelname)s %(message)s')
    asyncio.run(main())
