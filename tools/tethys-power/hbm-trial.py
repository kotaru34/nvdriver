#!/usr/bin/env python3
"""Opt-in HBM clock sweep. Boot profile unchanged; no raw MMIO or voltage writes."""
import argparse
import json
import os
import subprocess
import tempfile
import time
import uuid
from pathlib import Path
import acceptance as a
from rust_clock_backend import RustClock, PARAMS

HERE = Path(__file__).resolve().parent
PARAM = PARAMS / 'v100_hbm_ndiv'
UNITS = ['ninfer-power-proxy.service', 'ninfer-nvml-helper.service', 'ninfer.service']
LADDER = [65, 67, 70, 74, 78, 80, 82]
# NVML reports integer MHz; tolerate either nearest integer or truncation.
def mhz(n):
    return n * 13.5

def emit(**data):
    print(json.dumps(data), flush=True)

def run(args, timeout=60, **kw):
    return subprocess.run(args, check=True, timeout=timeout, **kw)

def gpu():
    fields = subprocess.check_output(
        ['nvidia-smi','-i','0','--query-gpu=clocks.mem,clocks.sm,pstate,temperature.gpu,power.draw,'
         'ecc.errors.corrected.volatile.total,ecc.errors.uncorrected.volatile.total,memory.used',
         '--format=csv,noheader,nounits'], text=True, timeout=15).strip().split(',')
    mem,sm,ps,temp,power,sbe,dbe,used = (x.strip() for x in fields)
    return dict(mem_mhz=int(mem),sm_mhz=int(sm),pstate=ps,temp_c=int(temp),
                watts=float(power),sbe=int(sbe),dbe=int(dbe),used_mib=int(used))

def matches(sample,n):
    return abs(sample['mem_mhz']-mhz(n)) <= 1

over_limit_since = None

def health(sample,base,n):
    global over_limit_since
    now=time.monotonic()
    if sample['watts']>=285:
        raise RuntimeError(f'GPU instantaneous power guard: {sample}')
    if sample['watts']>250:
        if over_limit_since is None:
            over_limit_since=now
        elif now-over_limit_since>=3:
            raise RuntimeError(f'GPU sustained power guard: {sample}')
    else:
        over_limit_since=None
    if not matches(sample,n):
        raise RuntimeError(f'HBM readback/backoff: expected {mhz(n)} MHz, got {sample}')
    if sample['sbe']!=base['sbe'] or sample['dbe']!=base['dbe']:
        raise RuntimeError(f'ECC counter changed: {sample}')
    if sample['temp_c']>=74:
        raise RuntimeError(f'GPU temperature guard: {sample}')

def stop_stack():
    run(['systemctl','stop',*UNITS], timeout=120)
    for u in UNITS:
        if subprocess.run(['systemctl','is-active','--quiet',u]).returncode==0:
            raise RuntimeError(f'{u} still active')
    # No other CUDA client may be running. Do not rely only on a process list.
    for _ in range(20):
        sample=gpu()
        apps=subprocess.check_output(
            ['nvidia-smi','-i','0','--query-compute-apps=pid','--format=csv,noheader,nounits'],
            text=True,timeout=15).strip()
        if sample['used_mib']<=256 and not apps:
            return
        time.sleep(1)
    raise RuntimeError('VRAM still allocated; refusing HBM clock change')

def set_clock(n):
    PARAM.write_text(f'{0 if n==65 else n}\n')
    for _ in range(20):
        s=gpu()
        if matches(s,n):
            time.sleep(2)
            s=gpu()
            if matches(s,n):
                return s
        time.sleep(1)
    raise RuntimeError(f'HBM clock request {n} not verified: {s}')

def start_stack():
    run(['systemctl','start','--no-block',UNITS[0]])
    return a.models()

def new_requests():
    original=a.req
    def req(path,data=None,timeout=30):
        if path=='/v1/chat/completions' and data:
            data['messages'][0]['content']=str(uuid.uuid4())+'\n'+data['messages'][0]['content']
        return original(path,data,timeout)
    a.req=req

def main():
    p=argparse.ArgumentParser()
    p.add_argument('--max-ndiv',type=int,choices=LADDER,default=78)
    p.add_argument('--apply-best',action='store_true',help='Keep successful HBM target until next cold boot')
    args=p.parse_args()
    if os.geteuid()!=0: raise SystemExit('Run with sudo')
    clock=RustClock()
    if PARAM.read_text().strip()!='0':
        raise RuntimeError('Start from the accepted stock-HBM profile (parameter 0)')
    if (PARAMS/'v100_hbm_ndiv_map').read_text().strip():
        raise RuntimeError('Per-GPU HBM override exists; refusing ambiguous configuration')
    if (PARAMS/'v100_p0_gpc_ndiv').read_text().strip()!='204':
        raise RuntimeError('Expected accepted 1530 MHz GPC target')
    for u in UNITS+['tethys-nvdriver.service']:
        run(['systemctl','is-active','--quiet',u])
    initial=gpu()
    if not matches(initial,65) or initial['dbe']!=0:
        raise RuntimeError(f'Expected stock HBM with zero DBE: {initial}')
    new_requests()
    results=[]
    best=65
    changed=False
    accepted=False
    try:
        # Compile before taking inference offline.
        with tempfile.TemporaryDirectory(prefix='tethys-hbm-') as tmp:
            binary=Path(tmp)/'hbm-test'
            run(['/usr/local/cuda-12.9/bin/nvcc','-O2','-arch=sm_70',
                 str(HERE/'hbm-test.cu'),'-o',str(binary)],timeout=120)
            model=a.models()
            a.idle(clock)
            baseline=a.concurrent_gate(model,clock,observe=lambda:health(gpu(),initial,65))
            a.idle(clock)
            emit(stage='baseline_inference',result=baseline)
            changed=True
            stop_stack()
            clock.active()
            for n in LADDER:
                if n>args.max_ndiv:break
                sample=set_clock(n)
                health(sample,initial,n)
                emit(stage='testing',ndiv=n,expected_mhz=mhz(n),gpu=sample)
                # Repeated full-buffer pattern/CPU sampling and bandwidth checks.
                tests=[]
                for _ in range(2):
                    with subprocess.Popen([str(binary)],stdout=subprocess.PIPE,text=True) as proc:
                        deadline=time.monotonic()+180
                        try:
                            while proc.poll() is None:
                                if time.monotonic()>deadline:raise TimeoutError('CUDA HBM test timed out')
                                health(gpu(),initial,n)
                                time.sleep(1)
                            out,_=proc.communicate(timeout=5)
                            if proc.returncode:raise RuntimeError(f'CUDA HBM test exit {proc.returncode}')
                            test=json.loads(out)
                            if test['mismatches']!=0 or test['tested_gib']<20:
                                raise RuntimeError(f'Insufficient/failed HBM test: {test}')
                            tests.append(test)
                        finally:
                            if proc.poll() is None:
                                proc.kill()
                    health(gpu(),initial,n)
                result=dict(ndiv=n,mem_mhz=mhz(n),tests=tests,gpu=gpu())
                results.append(result)
                best=n
                emit(stage='memory_pass',**result)
            # Never keep an overclock merely because memory PLL locked.
            model=start_stack()
            before=a.idle(clock)
            health(gpu(),initial,best)
            live=a.concurrent_gate(model,clock,observe=lambda:health(gpu(),initial,best))
            after=a.idle(clock)
            import threading
            cancel=a.stream(model,99,threading.Barrier(1),cancel=True)
            after_cancel=a.idle(clock)
            health(gpu(),initial,best)
            if live['active_clock_min_mhz']!=1530:
                raise RuntimeError('GPC was not held at the accepted 1530 MHz during inference')
            for r in live['responses']:
                if r['timings']['cache_n']!=0 or r['timings']['prompt_n']<2000:
                    raise RuntimeError('Uncached inference not verified')
            accepted=True
            emit(stage='acceptance',status='PASS',best_ndiv=best,best_mhz=mhz(best),
                 baseline_inference=baseline,overclock_inference=live,results=results,
                 idle_before=before,idle_after=after,idle_after_cancel=after_cancel,cancel=cancel)
    finally:
        if changed and (not accepted or not args.apply_best):
            # Never restart with an unknown clock or retained CUDA context.
            stop_stack()
            set_clock(65)
            clock.active()
            emit(stage='stock_restored',gpu=gpu())
            # On a failed test, do not automatically reload the model.
            if accepted:
                start_stack()
        elif accepted:
            emit(stage='runtime_target_retained',ndiv=best,mem_mhz=mhz(best),boot_unchanged=True)
    if not accepted:raise SystemExit(1)

if __name__=='__main__':
    main()
