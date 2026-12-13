#!/usr/bin/env python3
"""Fresh cold-boot gate, retaining driver power/thermal derating."""
import importlib.util
import os
import threading
from pathlib import Path
HERE=Path(__file__).resolve().parent
spec=importlib.util.spec_from_file_location('hbm_trial',HERE/'hbm-trial.py')
h=importlib.util.module_from_spec(spec)
spec.loader.exec_module(h)
a=h.a

def require(ok,msg):
    if not ok: raise RuntimeError(msg)

def main():
    require(os.geteuid()==0,'Run with sudo')
    for u in ['tethys-nvdriver.service',*h.UNITS]:
        h.run(['systemctl','is-enabled','--quiet',u])
        h.run(['systemctl','is-active','--quiet',u])
    h.run(['journalctl','-b','-u','tethys-nvdriver.service','--no-pager','-n','25'])
    require(h.PARAM.read_text().strip()=='82','HBM target did not persist (possible stock fallback)')
    require((h.PARAMS/'v100_p0_gpc_ndiv').read_text().strip()=='204','GPC target did not persist')
    base=h.gpu()
    require(h.matches(base,82) and base['sbe']==0 and base['dbe']==0,'HBM/ECC readback failed')
    h.new_requests()
    clock=h.RustClock()
    model=a.models()
    before=a.idle(clock)
    samples=[]
    def observe():
        s=h.gpu()
        samples.append(s)
        h.health(s,base,82)
        require(h.PARAM.read_text().strip()=='82','HBM target changed')
        require((h.PARAMS/'v100_p0_gpc_ndiv').read_text().strip()=='204','GPC target changed')
    observe()
    rounds=[]
    for i in range(2):
        r=a.concurrent_gate(model,clock,observe=observe)
        require(r['active_clock_max_mhz']==1530,'1530 MHz not observed')
        for s in r['responses']:
            require(s['timings']['cache_n']==0 and s['timings']['prompt_n']>=2000,'Uncached workload not verified')
        after=a.idle(clock)
        observe()
        rounds.append(r)
        h.emit(stage='boot_inference_round',round=i+1,result=r,idle=after)
    cancel=a.stream(model,99,threading.Barrier(1),cancel=True)
    idle_cancel=a.idle(clock)
    observe()
    h.emit(status='PERSISTENT HBM BOOT PASS',hbm_mhz=1107,gpc_target_mhz=1530,
           rounds=rounds,idle_before=before,idle_after=after,idle_after_cancel=idle_cancel,
           cancel=cancel,peak_sampled_watts=max(s['watts'] for s in samples),
           peak_sampled_temp_c=max(s['temp_c'] for s in samples),ecc=h.gpu())
if __name__=='__main__':
    main()
