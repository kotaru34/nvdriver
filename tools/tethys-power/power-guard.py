#!/usr/bin/env python3
"""Independent fail-closed watchdog for the single dedicated Tethys GV100 VM."""
import argparse
import fcntl
import json
import logging
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import urllib.request

sys.path.insert(0, '/opt/ninfer-power')
from rust_clock_backend import RustClock, PARAMS

LOG = logging.getLogger('tethys-power-guard')
UNITS = ('ninfer-power-proxy.service', 'ninfer-nvml-helper.service', 'ninfer.service')
DRIVER = 'tethys-nvdriver.service'
STATE = Path('/run/tethys-power-guard/fault.json')
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
PAUSE = STATE.with_name('pause-until')
LOCK = STATE.with_name('lock')
START_GRACE = 240
FAULT_GRACE = 15
IDLE_GRACE = 120

def run(*args, timeout=15):
    return subprocess.check_output(args, text=True, timeout=timeout).strip()

def unit(name):
    fields = run('systemctl','show','-p','ActiveState','-p','ActiveEnterTimestampMonotonic',
                 '-p','StateChangeTimestampMonotonic','-p','MainPID',name)
    return dict(line.split('=',1) for line in fields.splitlines())

def age(u):
    stamp = int(u.get('ActiveEnterTimestampMonotonic','0'))
    return time.monotonic() - stamp/1_000_000 if stamp else float('inf')

def leases():
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(4)
        s.connect('/run/ninfer-power/clock.sock')
        s.sendall(b'STATUS\n')
        with s.makefile('rb') as f:
            d = json.loads(f.readline(65536))
    if (d.get('backend') != 'nvidia_rs' or d.get('mode') != 'manual'
        or type(d.get('leases')) is not int or d['leases'] < 0
        or d.get('target') not in ('active','idle')):
        raise RuntimeError(f'Unexpected helper state: {d}')
    return d

def ready():
    req=urllib.request.Request('http://127.0.0.1:8080/v1/models')
    # Only the local unauthenticated deployment is supported.
    with OPENER.open(req,timeout=4) as r:
        if not json.load(r)['data']:
            raise RuntimeError('No model returned')

def nvml():
    values=run('nvidia-smi','-i','0','--query-gpu=pstate,clocks.sm,memory.used,power.draw',
               '--format=csv,noheader,nounits').split(',')
    pstate,clock,used,watts=(v.strip() for v in values)
    return dict(pstate=pstate,gpc_mhz=int(clock),used_mib=int(used),watts=float(watts))

def empty_gpu():
    s=nvml()
    apps=run('nvidia-smi','-i','0','--query-compute-apps=pid','--format=csv,noheader,nounits')
    return not apps and s['used_mib']<=256

def clear_fault():
    STATE.unlink(missing_ok=True)

def fault_elapsed(kind):
    now=time.monotonic()
    try:
        old=json.loads(STATE.read_text())
        if old['kind']==kind and 0<=old['since']<=now:
            return now-old['since']
    except (OSError,ValueError,KeyError,TypeError):
        pass
    STATE.write_text(json.dumps({'kind':kind,'since':now}))
    return 0

def decide(states, driver, now_age, helper=None, gpu=None, ready_ok=False):
    """Pure decision: (reason, grace); None means leave the healthy stack alone."""
    if driver=='activating':
        return None
    if all(s in ('inactive','failed') for s in states):
        return ('offline',0)
    if not all(s=='active' for s in states):
        return ('incomplete stack',FAULT_GRACE)
    if helper is None or not ready_ok:
        return None if now_age<START_GRACE else ('unhealthy endpoints',FAULT_GRACE)
    if helper['leases']>0:
        if (helper['target']!='active' or gpu is None
            or gpu['governor']!='active' or gpu['policy']!=1 or gpu['gpc_mhz']<555):
            return ('lease without active GPU',FAULT_GRACE)
        return None
    if (helper['target']=='idle' and gpu is not None and gpu['governor']=='low-power'
        and gpu['policy']==2 and gpu['gpc_mhz']==135):
        return None
    if now_age<START_GRACE:
        return None
    return ('zero leases without verified idle',IDLE_GRACE)

def settle_offline(clock):
    # Do not force idle while an unidentified CUDA client is still resident.
    # An explicit stop cancels systemd automatic restarts; no service is
    # automatically restarted by this guard.
    for _ in range(10):
        states=[unit(u)['ActiveState'] for u in UNITS]
        if all(s in ('inactive','failed') for s in states) and empty_gpu():
            # Recheck just before the write. Dedicated VM: no concurrent manual CUDA
            # launches or direct engine clients outside the managed stack.
            if not all(unit(u)['ActiveState'] in ('inactive','failed') for u in UNITS):
                raise RuntimeError('Stack restarted during guard action')
            s=clock.status()
            if s['policy']!=2 or s['governor']!='low-power' or s['gpc_mhz']!=135:
                try:
                    clock.idle()
                except Exception:
                    # RustClock.idle's default recovery forces active. For an empty
                    # GPU use the native automatic governor instead.
                    clock.auto()
                    raise
            actual=nvml()
            if actual['pstate']!='P8' or actual['gpc_mhz']!=135:
                clock.auto()
                raise RuntimeError(f'P8 readback failed: {actual}')
            return actual
        time.sleep(2)
    raise RuntimeError('GPU still has a CUDA client or allocated VRAM; refusing forced P8')

def check():
    if PAUSE.exists():
        try:
            until=float(PAUSE.read_text())
            if time.monotonic()<until:
                return
        except (OSError,ValueError):
            pass
        PAUSE.unlink(missing_ok=True)
        clear_fault()
        LOG.info('Maintenance pause expired; protection resumed')
    d=unit(DRIVER)['ActiveState']
    if d=='activating':
        clear_fault()
        return
    if not (PARAMS/'idle_pstate_override').exists():
        LOG.warning('Rust GPU runtime unavailable; cannot verify minimum power')
        return
    clock=RustClock()
    details=[unit(u) for u in UNITS]
    states=[u['ActiveState'] for u in details]
    helper=None
    gpu=None
    ready_ok=False
    if all(s=='active' for s in states):
        try:
            helper=leases()
            gpu=clock.status()
            ready()
            ready_ok=True
        except Exception as e:
            LOG.warning('Health probe failed: %s',e)
    decision=decide(states,d,age(details[2]),helper,gpu,ready_ok)
    if decision is None:
        clear_fault()
        return
    reason,grace=decision
    if fault_elapsed(reason)<grace:
        LOG.warning('Observed %s; allowing %ss grace',reason,grace)
        return
    if reason!='offline':
        LOG.error('Fail-closed stop: %s; states=%s',reason,states)
        run('systemctl','stop',*UNITS,timeout=150)
    # In the already-offline path, avoid repeatedly logging healthy P8.
    prior=clock.status()
    actual=settle_offline(clock)
    if reason!='offline' or prior['policy']!=2 or prior['gpc_mhz']!=135:
        LOG.warning('FAILSAFE P8 VERIFIED: %s',actual)
    clear_fault()

def main():
    if os.geteuid()!=0:
        raise RuntimeError('Root required')
    p=argparse.ArgumentParser()
    group=p.add_mutually_exclusive_group()
    group.add_argument('--pause-minutes',type=int,choices=range(1,121),metavar='1..120')
    group.add_argument('--resume',action='store_true')
    args=p.parse_args()
    STATE.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    with LOCK.open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        if args.pause_minutes:
            PAUSE.write_text(str(time.monotonic()+args.pause_minutes*60))
            clear_fault()
            print(f'Protection paused for {args.pause_minutes} minutes; auto-resume enabled')
        elif args.resume:
            PAUSE.unlink(missing_ok=True)
            clear_fault()
            print('Protection resumed; next timer tick will check GPU')
        else:
            check()

if __name__=='__main__':
    logging.basicConfig(level=logging.INFO,format='%(levelname)s %(message)s')
    main()
