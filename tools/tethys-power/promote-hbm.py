#!/usr/bin/env python3
"""Stage only the accepted HBM boot extension; leave the live GPU and services untouched."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import importlib.util
import shutil

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('hbm_accept', HERE/'hbm-accept.py')
h = importlib.util.module_from_spec(spec)
spec.loader.exec_module(h)
trial = h.h
DEST = Path('/usr/local/libexec/tethys-nvdriver/boot-service.sh')
BACKUP = Path('/var/backups/tethys-nvdriver-hbm-82')
UNITS = ['tethys-nvdriver.service', *trial.UNITS]

def require(ok, message):
    if not ok:
        raise RuntimeError(message)

def atomic(path, data):
    fd, name = tempfile.mkstemp(prefix='.hbm-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as f:
            os.fchmod(f.fileno(), 0o755)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)

def main():
    p = argparse.ArgumentParser()
    p.add_argument('--trial-log', type=Path, default=Path('tethys-hbm-trial.log'))
    p.add_argument('--accept-log', type=Path, default=Path('tethys-hbm-accept.log'))
    p.add_argument('--restore', action='store_true')
    args = p.parse_args()
    require(os.geteuid()==0,'Run with sudo')
    require(DEST.is_file() and not DEST.is_symlink(),'Expected installed root-owned boot script')
    meta=DEST.stat()
    require(meta.st_uid==0 and not meta.st_mode & (stat.S_IWGRP|stat.S_IWOTH),'Unsafe boot script ownership')
    old=(HERE/'boot-service.sh').read_bytes()
    new=(HERE/'boot-service-hbm.sh').read_bytes()
    if args.restore:
        saved=(BACKUP/'boot-service.sh').read_bytes()
        require(saved==old,'Backup differs from original accepted boot script')
        require(DEST.read_bytes() in (old,new),'Unknown installed boot script; refusing overwrite')
        atomic(DEST,saved)
        print('HBM BOOT ROLLBACK PASS: stock HBM on next cold boot; live GPU unchanged')
        return
    require(DEST.read_bytes()==old,'Installed script differs from accepted original; refusing overwrite')
    require(not BACKUP.exists(),'HBM backup already exists; refusing overwrite')
    for u in UNITS:
        trial.run(['systemctl','is-enabled','--quiet',u])
        trial.run(['systemctl','is-active','--quiet',u])
    baseline, passes = h.evidence(args.trial_log,82)
    records=[json.loads(line) for line in args.accept_log.read_text().splitlines() if line.strip().startswith('{')]
    require(records and records[-1].get('stage')=='runtime_target_retained' and records[-1].get('ndiv')==82,'Missing retained runtime target')
    accepted,=[r for r in records if r.get('stage')=='acceptance']
    require(accepted['status']=='PASS' and accepted['best_ndiv']==82 and accepted['best_mhz']==1107,'Missing HBM acceptance')
    require(accepted['memory_evidence']==passes and accepted['baseline_inference']==baseline,'Acceptance evidence mismatch')
    require(len(accepted['overclock_inference'])==2,'Missing two inference rounds')
    for r in accepted['overclock_inference']:
        require(r['max_leases']==2 and r['active_clock_max_mhz']==1530,'Missing concurrent lease/GPC evidence')
        require(len(r['responses'])==2,'Missing responses')
        for s in r['responses']:
            require(s['timings']['cache_n']==0 and s['timings']['prompt_n']>=2000,'Missing uncached inference')
    for key in ('idle_before','idle_after','idle_after_cancel'):
        d=accepted[key]
        require(d['pstate']=='P8' and d['gpc_mhz']==135 and d['ecc_uncorrected']=='0','Idle gate failed')
    require(accepted['cancel']['cancelled_after_chunks']==5,'Cancellation gate failed')
    require(accepted['peak_sampled_temp_c']<74 and accepted['peak_sampled_watts']<285,'Recorded health gate failed')
    require(trial.PARAM.read_text().strip()=='82','Live HBM request not 82')
    require((trial.PARAMS/'v100_p0_gpc_ndiv').read_text().strip()=='204','Live GPC request not 204')
    require(not (trial.PARAMS/'v100_hbm_ndiv_map').read_text().strip(),'Unexpected per-GPU HBM override')
    gpu=trial.gpu()
    require(trial.matches(gpu,82) and gpu['sbe']==0 and gpu['dbe']==0,'Live HBM/ECC verification failed')
    trial.run(['bash','-n',str(HERE/'boot-service-hbm.sh')])
    BACKUP.mkdir(mode=0o700)
    shutil.copy2(DEST,BACKUP/'boot-service.sh')
    for label, src in [('trial.log',args.trial_log),('accept.log',args.accept_log)]:
        shutil.copyfile(src,BACKUP/label)
    (BACKUP/'sha256.json').write_text(json.dumps({'stock':hashlib.sha256(old).hexdigest(),'hbm':hashlib.sha256(new).hexdigest()},indent=2)+'\n')
    try:
        atomic(DEST,new)
        trial.run(['bash','-n',str(DEST)])
        require(DEST.read_bytes()==new,'Installed boot script mismatch')
    except BaseException:
        atomic(DEST,old)
        raise
    print(json.dumps({'status':'HBM PROMOTION PASS','gpc_target_mhz':1530,'hbm_mhz':1107,
                      'backup':str(BACKUP),'live_gpu':gpu,'live_services_unchanged':True}))
    print('Cold poweroff/start to verify the persistent HBM profile.')

if __name__=='__main__':
    main()
