#!/usr/bin/env python3
"""Test 135 MHz and wake with a resident, non-root CUDA Graph context."""
import os
import select
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent


def clock(action):
    subprocess.run(['sudo', 'python3', str(HERE / 'rust_clock_backend.py'), action],
                   check=True, timeout=40)


def nvml(idle):
    result = subprocess.check_output(
        ['nvidia-smi', '--query-gpu=pstate,clocks.sm,power.draw,temperature.gpu',
         '--format=csv,noheader,nounits'], text=True, timeout=15).strip()
    fields = [x.strip() for x in result.split(',')]
    print('NVML', result, flush=True)
    if idle and (fields[0] != 'P8' or int(fields[1]) != 135):
        raise RuntimeError('NVML did not confirm P8 / 135 MHz')
    if not idle and (fields[0] != 'P0' or int(fields[1]) < 555):
        raise RuntimeError('NVML did not confirm wake')


def line(proc, expected):
    if not select.select([proc.stdout], [], [], 30)[0]:
        raise TimeoutError('CUDA resident process did not reply')
    data = proc.stdout.readline()
    if data != expected:
        raise RuntimeError(f'Expected {expected!r}, got {data!r}')


def main():
    if os.geteuid() == 0:
        raise SystemExit('Run as the normal NInfer user, not root')
    nvcc = os.environ.get('NVCC', '/usr/local/cuda-12.9/bin/nvcc')
    with tempfile.TemporaryDirectory(prefix='resident-cuda-') as tmp:
        binary = Path(tmp) / 'resident'
        subprocess.run([nvcc, '-O2', '-arch=sm_70', str(HERE / 'resident.cu'), '-o', str(binary)],
                       check=True, timeout=120)
        clock('active')
        proc = subprocess.Popen([str(binary)], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        try:
            line(proc, b'READY\n')
            for n in range(3):
                clock('idle')
                nvml(True)
                clock('active')
                nvml(False)
                proc.stdin.write(b'RUN\n')
                proc.stdin.flush()
                line(proc, b'PASS\n')
                print(f'PASS resident CUDA Graph P8/P0 cycle {n + 1}/3', flush=True)
            proc.stdin.write(b'STOP\n')
            proc.stdin.flush()
            if proc.wait(timeout=30) != 0:
                raise RuntimeError('CUDA cleanup failed')
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
            clock('active')
    print('PASS resident-context hardware gate')


if __name__ == '__main__':
    main()
