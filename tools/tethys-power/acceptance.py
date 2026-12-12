#!/usr/bin/env python3
"""Live gate for the actual proxy + NInfer, including concurrent SSE leases."""
import concurrent.futures
import json
import os
import socket
import subprocess
import threading
import time
import urllib.request
from rust_clock_backend import RustClock

URL = 'http://127.0.0.1:8080'
SOCKET = '/run/ninfer-power/clock.sock'
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def status():
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(20)
        s.connect(SOCKET)
        s.sendall(b'STATUS\n')
        with s.makefile('rb') as f:
            data = json.loads(f.readline())
    if data['backend'] != 'nvidia_rs' or data['mode'] != 'manual':
        raise RuntimeError(f'Expected manual Rust backend: {data}')
    return data


def req(path, data=None, timeout=30):
    headers = {'Content-Type': 'application/json'}
    key = os.environ.get('NINFER_API_KEY')
    if key:
        headers['Authorization'] = 'Bearer ' + key
    body = None if data is None else json.dumps(data).encode()
    return OPENER.open(urllib.request.Request(URL + path, data=body, headers=headers), timeout=timeout)


def models():
    deadline = time.monotonic() + 600
    last = None
    while time.monotonic() < deadline:
        for unit in ('ninfer.service', 'ninfer-nvml-helper.service', 'ninfer-power-proxy.service'):
            if subprocess.run(['systemctl', 'is-failed', '--quiet', unit]).returncode == 0:
                raise RuntimeError(f'Service failed: {unit}')
        try:
            with req('/v1/models', timeout=5) as r:
                return json.load(r)['data'][0]['id']
        except (OSError, KeyError, IndexError, ValueError) as exc:
            last = str(exc)
        time.sleep(2)
    raise RuntimeError(f'NInfer did not become ready: {last}')


def nvml():
    fields = subprocess.check_output(
        ['nvidia-smi', '--query-gpu=pstate,clocks.sm,power.draw,temperature.gpu,ecc.errors.uncorrected.volatile.total',
         '--format=csv,noheader,nounits'], text=True, timeout=20).strip().split(',')
    pstate, clock, power, temp, ecc = (x.strip() for x in fields)
    return {'pstate': pstate, 'gpc_mhz': int(clock), 'watts': float(power),
            'temperature_c': int(temp), 'ecc_uncorrected': ecc}


def idle(clock, timeout=60):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = {'lease': status(), 'driver': clock.status()}
        if (last['lease']['leases'] == 0 and last['lease']['target'] == 'idle'
            and last['driver']['governor'] == 'low-power' and last['driver']['policy'] == 2
            and last['driver']['gpc_mhz'] == 135):
            actual = nvml()
            if actual['pstate'] != 'P8' or actual['gpc_mhz'] != 135:
                raise RuntimeError(f'NVML idle disagrees: {actual}')
            return actual
        time.sleep(0.25)
    raise RuntimeError(f'Idle did not settle: {last}')


def stream(model, index, barrier, cancel=False, max_tokens=768):
    # Distinct longer prompts exercise prefill, decode and overlapping requests.
    prompt = ('Write a detailed technical explanation of packet switching, routing, '
              'TCP, congestion control, and Ethernet. Use numbered sections and examples. '
              f'Test identifier {index}.')
    context = '\n'.join(
        f'Example {n}: a router receives an Ethernet frame, examines the destination, '
        'selects a route, and sends the packet to its next hop.'
        for n in range(80)
    )
    prompt += '\nUse this context for your explanation:\n' + context
    body = {'model': model, 'messages': [{'role': 'user', 'content': prompt}],
            'max_tokens': max_tokens, 'stream': True}
    barrier.wait(timeout=15)
    count, done, timings = 0, False, {}
    with req('/v1/chat/completions', body, timeout=180) as r:
        for line in r:
            if not line.startswith(b'data: '):
                continue
            payload = line[6:].strip()
            if payload == b'[DONE]':
                done = True
                break
            message = json.loads(payload)
            if 'error' in message:
                raise RuntimeError(str(message['error']))
            for choice in message.get('choices', []):
                delta = choice.get('delta', {})
                if delta.get('content') or delta.get('reasoning_content'):
                    count += 1
            if 'timings' in message:
                timings = message['timings']
            if cancel and count >= 5:
                return {'cancelled_after_chunks': count}
    if not done or count < 10:
        raise RuntimeError(f'Incomplete SSE stream: chunks={count}, done={done}')
    return {'chunks': count, 'timings': timings}


def concurrent_gate(model, clock, observe=None):
    barrier = threading.Barrier(3)
    highest, max_leases, samples = 0, 0, []
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(stream, model, i, barrier) for i in range(2)]
        barrier.wait(timeout=15)
        while not all(f.done() for f in futures):
            s = status()
            d = clock.status()
            max_leases = max(max_leases, s['leases'])
            if s['leases'] > 0:
                if s['target'] != 'active' or d['governor'] != 'active' or d['gpc_mhz'] < 555:
                    raise RuntimeError(f'Lease observed without verified active GPU: {s} {d}')
                highest = max(highest, d['gpc_mhz'])
                samples.append(d['gpc_mhz'])
                if observe:
                    observe()
            time.sleep(0.15)
        results = [f.result() for f in futures]
    if max_leases != 2 or not samples:
        raise RuntimeError(f'Did not observe two concurrent leases: {max_leases}')
    return {'max_leases': max_leases, 'active_clock_max_mhz': highest,
            'active_clock_min_mhz': min(samples), 'responses': results}


def main():
    if os.geteuid() != 0:
        raise SystemExit('Run as root to read the privileged STATUS socket')
    clock = RustClock()
    model = models()
    before = idle(clock)
    result = concurrent_gate(model, clock)
    after = idle(clock)
    # Closing a stream early must release its lease and wait for backend drain.
    barrier = threading.Barrier(1)
    cancel = stream(model, 99, barrier, cancel=True)
    cancelled_idle = idle(clock)
    if before['ecc_uncorrected'] != after['ecc_uncorrected'] or after['ecc_uncorrected'] != cancelled_idle['ecc_uncorrected']:
        raise RuntimeError('Uncorrectable ECC counter changed')
    print(json.dumps({'status': 'PASS', 'idle_before': before, 'concurrent': result,
                      'idle_after': after, 'cancel': cancel, 'idle_after_cancel': cancelled_idle},
                     indent=2))


if __name__ == '__main__':
    main()
