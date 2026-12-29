#!/usr/bin/env python3
"""Independent fail-closed watchdog for the single dedicated Tethys GV100 VM."""
import argparse
import fcntl
import json
import logging
import re
import shutil
import signal
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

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
# These are time without a completed unit, not total request/prefill time.
STALL_GRACE = 300
CONTEXT_GRACE = 600
RECOVERY_START_GRACE = 600
RECOVERY_STOP_GRACE = 210
RECOVERY_WINDOW = 1800
MAX_RECOVERY_ATTEMPTS = 2
RECOVERY = STATE.with_name('recovery.json')
HISTORY = STATE.with_name('recovery-history.json')
PROGRESS = STATE.with_name('progress.json')
DIAGNOSTICS = Path('/var/log/tethys-power-guard')
OFFLINE = ('inactive', 'failed')

class GpuNotEmpty(RuntimeError):
    pass
COUNTERS = ('computed_prefill_tokens', 'committed_decode_tokens',
            'reused_prompt_tokens', 'decode_rounds', 'decode_row_rounds')
COUNTS = ('admitted', 'running', 'waiting', 'paused', 'prefilling',
          'decode_ready', 'materializing', 'replaying')
# Counters for work not reflected in computed_prefill_tokens until a complete chunk:
METRIC_PREFIXES = ('ninfer_replayed_tokens_total', 'ninfer_replay_restores_total',
                   'ninfer_context_transfer_bytes_total', 'ninfer_prefill_seconds_total',
                   'ninfer_lossy_prefill_scouted_tokens_total',
                   'ninfer_lossy_prefill_kept_tokens_total')
RECOVERABLE = 'inference progress stalled'
ENGINE_UNAVAILABLE = 'inference endpoints unavailable with verified power state'


def bounded_command(args, timeout, stdout=subprocess.PIPE):
    # subprocess.run/check_output waits unconditionally after killing a timed
    # out child. A driver-blocked process can be in uninterruptible sleep;
    # do not let an unkillable diagnostic prevent the guard from latching.
    proc = subprocess.Popen(args, text=True, stdout=stdout,
                            stderr=subprocess.STDOUT, start_new_session=True)
    try:
        out, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        try:
            proc.communicate(timeout=1)
        except subprocess.TimeoutExpired:
            if proc.stdout:
                proc.stdout.close()
        raise
    return proc.returncode, out

def run(*args, timeout=15):
    rc, out = bounded_command(args, timeout)
    if rc:
        raise subprocess.CalledProcessError(rc, args, output=out)
    return out.strip()

def unit(name):
    fields = run('systemctl','show','-p','ActiveState','-p','ActiveEnterTimestampMonotonic',
                 '-p','StateChangeTimestampMonotonic','-p','MainPID','-p','ControlGroup',
                 '-p','InvocationID',name)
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

def get(path, timeout=4):
    req = urllib.request.Request('http://127.0.0.1:8080' + path)
    # Only the local unauthenticated deployment is supported.
    with OPENER.open(req, timeout=timeout) as reply:
        data = reply.read(2 * 1024 * 1024 + 1)
    if len(data) > 2 * 1024 * 1024:
        raise RuntimeError('oversized local health response')
    return data

def read_load():
    data = json.loads(get('/v1/load'))
    if data['object'] != 'ninfer.load':
        raise RuntimeError('unexpected load report')
    counts, counters = data['requests'], data['counters']
    # Missing fields are not evidence of idle or progress.
    for group, keys in ((counts, COUNTS), (counters, COUNTERS)):
        if any(type(group[k]) is not int or group[k] < 0 for k in keys):
            raise RuntimeError('invalid load counters')
    return {'requests': {k: counts[k] for k in COUNTS},
            'counters': {k: counters[k] for k in COUNTERS},
            'model': data['model']}

def context_counters():
    # Ignore all labels except the names of the selected counters. This is
    # aggregate work only; no request IDs, prompt text or response content.
    result = {}
    for line in get('/metrics').decode().splitlines():
        if line.startswith(METRIC_PREFIXES):
            key, value = line.rsplit(None, 1)
            if not any(key == p or key.startswith(p + '{') for p in METRIC_PREFIXES):
                continue
            number = float(value)
            if 0 <= number < float('inf'):
                result[key] = number
    return result

def progress_metrics(load):
    if not busy(load):
        return {}
    try:
        extra = context_counters()
    except Exception as exc:
        LOG.warning('Optional context progress probe failed: %s', exc)
        return {}
    if not (load['requests']['materializing'] or load['requests']['replaying']):
        extra = {k: v for k, v in extra.items()
                 if not k.startswith('ninfer_context_transfer_bytes_total')}
    return extra

def ready():
    if json.loads(get('/health')).get('status') != 'ok':
        raise RuntimeError('engine unavailable')

def smoke(model):
    # A single tiny non-user completion through the managed proxy exercises
    # admission, an actual GPU lease, inference and the response path.
    body = json.dumps({'model': model, 'messages': [{'role': 'user', 'content': 'Reply OK.'}],
                       'max_tokens': 1, 'temperature': 0, 'stream': False}).encode()
    req = urllib.request.Request('http://127.0.0.1:8080/v1/chat/completions',
                                 data=body, headers={'Content-Type': 'application/json'})
    with OPENER.open(req, timeout=45) as reply:
        data = json.loads(reply.read(65536))
    if not data.get('choices') or data['usage']['completion_tokens'] < 1:
        raise RuntimeError('recovery inference probe returned no completion')

def read_state(path, default=None):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return default

def write_state(path, data):
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(data))
    tmp.replace(path)

def busy(load):
    return any(load['requests'][k] for k in COUNTS)

def progress_age(identity, load, extra, now):
    """Persist only real work counters across one-shot guard invocations."""
    if not busy(load):
        PROGRESS.unlink(missing_ok=True)
        return 0, False
    sample = {**load['counters'], **extra}
    old = read_state(PROGRESS, {})
    previous = old.get('sample', {})
    same = old.get('identity') == identity and bool(identity)
    changed = same and any(k in previous and v > previous[k] for k, v in sample.items())
    reset = same and any(k in previous and v < previous[k] for k, v in sample.items())
    since = old.get('since', now)
    if not same or not 0 <= since <= now or changed or reset:
        since = now
    # A temporarily inaccessible /metrics must not reset the clock, nor
    # manufacture progress when the same metrics become available again.
    write_state(PROGRESS, {'identity': identity, 'since': since,
                           'sample': {**previous, **sample} if same else sample})
    return now - since, changed and not reset

def stall_limit(load):
    counts = load['requests']
    if counts['materializing'] or counts['replaying'] or not counts['running']:
        return CONTEXT_GRACE
    return STALL_GRACE

def active_clock(helper, gpu):
    return (helper is not None and helper['target'] == 'active' and gpu is not None
            and gpu['governor'] == 'active' and gpu['policy'] == 1
            and gpu['gpc_mhz'] >= 555)

def idle_clock(helper, gpu):
    return (helper is not None and helper['leases'] == 0 and helper['target'] == 'idle'
            and gpu is not None and gpu['governor'] == 'low-power'
            and gpu['policy'] == 2 and gpu['gpc_mhz'] == 135)

def recovery_attempts(now):
    return [t for t in read_state(HISTORY, []) if 0 <= now - t < RECOVERY_WINDOW]

def capture(reason, details, load, helper, gpu, recoverable):
    """Bounded, root-only evidence, prior to stopping any inference service."""
    DIAGNOSTICS.mkdir(mode=0o700, parents=True, exist_ok=True)
    DIAGNOSTICS.chmod(0o700)
    name = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ')
    directory = DIAGNOSTICS / name
    directory.mkdir(mode=0o700)
    # Only directories made by this guard; avoid unbounded disk usage.
    for old in sorted(DIAGNOSTICS.glob('20*T*Z'))[:-8]:
        if old.is_dir() and not old.is_symlink():
            shutil.rmtree(old)
    (directory / 'state.json').write_text(json.dumps(
        {'reason': reason, 'units': details, 'load': load, 'helper': helper,
         'clock': gpu, 'progress': read_state(PROGRESS)}, indent=2))
    def collect(name, command, seconds):
        with (directory / name).open('w') as output:
            try:
                rc, _ = bounded_command(command, seconds, stdout=output)
                output.write(f'\nexit={rc}\n')
            except (OSError, subprocess.TimeoutExpired) as exc:
                output.write(f'\n{type(exc).__name__}: {exc}\n')
    pid = int(details[2].get('MainPID', 0))
    collect('kernel.log', ['journalctl', '-k', '-b', '-n', '250', '--no-pager'], 4)
    collect('memory.txt', ['cat', '/proc/meminfo', '/proc/sys/kernel/tainted'], 2)
    if recoverable and pid > 0 and unit(UNITS[2]).get('InvocationID') == details[2].get('InvocationID'):
        collect('threads.txt', ['ps', '-L', '-p', str(pid), '-o',
                                'pid,tid,stat,wchan:32,comm,pcpu'], 3)
        collect('process-status.txt', ['cat', f'/proc/{pid}/status'], 2)
        collect('executable.txt', ['readlink', f'/proc/{pid}/exe'], 2)
        # Plain GDB, not cuda-gdb, which itself can block opening the wedged context.
        # Backtraces only: no locals, no memory/core dump, no request bodies.
        collect('backtrace.txt', ['gdb', '-nx', '-batch', '-iex', 'set auto-load off',
                                  '-iex', 'set debuginfod enabled off', '-p', str(pid),
                                  '-ex', 'set pagination off', '-ex', 'set print frame-arguments none',
                                  '-ex', 'thread apply all bt 24',
                                  '-ex', 'detach'], 12)
    LOG.error('Incident evidence: %s', directory)

def kernel_safe():
    # Do not reopen a driver which has just reported a GPU/PCIe/kernel fault.
    # No reset, rebind, module reload, or host reboot is attempted.
    if int(Path('/proc/sys/kernel/tainted').read_text()) & (1 << 7):
        raise RuntimeError('kernel oops taint set')
    journal = run('journalctl', '-k', '-b', '--since=-15min', '-n', '2000', '--no-pager', timeout=5)
    if re.search(r'\bXid\b|AER:.*(?<!non-)(?:fatal|uncorrected)|\bOops:|BUG:|GPU.*fallen off',
                 journal, re.IGNORECASE):
        raise RuntimeError('recent kernel/GPU fault; automatic recovery blocked')

def latch(record, why):
    record.update(phase='latched', why=why)
    write_state(RECOVERY, record)
    LOG.error('RECOVERY LATCHED: %s; manual inspection required', why)

def begin_stop(reason, details, load, helper, gpu, recoverable, revalidate=True):
    now = time.monotonic()
    record = {'phase': 'stopping', 'since': now, 'reason': reason,
              'recoverable': recoverable, 'identity': details[2].get('InvocationID')}
    # Record intent before capturing/stopping; a terminated oneshot must not
    # forget which stop it initiated.
    write_state(RECOVERY, record)
    try:
        capture(reason, details, load, helper, gpu, recoverable)
    except Exception:
        LOG.exception('Incident capture failed; proceeding with fail-closed stop')
    # Diagnostics can take several seconds. Never stop/restart a replacement
    # invocation or override an operator's concurrent ordinary shutdown.
    if recoverable and all(u['ActiveState'] == 'active' for u in details):
        current = [unit(u) for u in UNITS]
        if (not all(u['ActiveState'] == 'active' for u in current)
                or current[2].get('InvocationID') != record['identity']):
            LOG.warning('Stack changed during incident capture; cancelling recovery intent')
            RECOVERY.unlink(missing_ok=True)
            clear_fault()
            return
        if revalidate:
            try:
                ready()
                latest = read_load()
                if reason == ENGINE_UNAVAILABLE:
                    recovered = True
                elif reason == RECOVERABLE:
                    # The worker may finish its unit while we collect evidence.
                    extra = progress_metrics(latest)
                    elapsed, _ = progress_age(record['identity'], latest, extra, time.monotonic())
                    recovered = not busy(latest) or elapsed < stall_limit(latest)
                else:
                    recovered = False
                if recovered:
                    LOG.warning('Inference recovered during capture; cancelling automatic stop')
                    RECOVERY.unlink(missing_ok=True)
                    clear_fault()
                    return
            except Exception:
                # The last verified clock state was active/idle; a now
                # unavailable endpoint is not evidence that the stall cleared.
                pass
    LOG.error('Fail-closed stop: %s; auto-recovery=%s', reason, recoverable)
    run('systemctl', 'stop', '--no-block', *UNITS)

def recovery_tick(record, clock, details, driver, now):
    states = [u['ActiveState'] for u in details]
    offline = all(s in OFFLINE for s in states)
    phase = record['phase']
    if phase == 'latched':
        # The latch blocks automatic starts, not ordinary protection if an
        # operator explicitly starts the stack again.
        return offline
    if phase == 'stopping':
        if (details[2]['ActiveState'] == 'active' and record.get('identity')
                and details[2].get('InvocationID') != record['identity']):
            LOG.warning('Engine invocation replaced during recovery; deferring to operator/systemd')
            RECOVERY.unlink(missing_ok=True)
            clear_fault()
            return False
        if not offline:
            if now - record['since'] >= RECOVERY_STOP_GRACE:
                latch(record, 'stack did not stop in time')
            elif 'deactivating' not in states:
                run('systemctl', 'stop', '--no-block', *UNITS)
            return True
        try:
            # Even a failed stop job is not a failed recovery if the process
            # is actually gone and P8/empty VRAM are independently verified.
            kernel_safe()
            actual = settle_offline(clock)
            LOG.warning('FAILSAFE P8 VERIFIED: %s', actual)
        except GpuNotEmpty as exc:
            if now - record['since'] < RECOVERY_STOP_GRACE:
                LOG.warning('Waiting for CUDA teardown: %s', exc)
                return True
            latch(record, str(exc))
            return True
        except Exception as exc:
            latch(record, f'offline GPU verification failed: {exc}')
            return True
        if not stopped_units() or unit(DRIVER)['ActiveState'] != 'active':
            latch(record, 'stack or driver changed during offline verification')
            return True
        if not record['recoverable'] or driver != 'active':
            latch(record, 'non-recoverable power/driver fault')
            return True
        attempts = recovery_attempts(now)
        if len(attempts) >= MAX_RECOVERY_ATTEMPTS:
            latch(record, 'recovery attempt budget exhausted')
            return True
        # Store the budget before submitting the start job. A crash here
        # consumes an attempt, not an unbounded restart loop.
        write_state(HISTORY, attempts + [now])
        record.update(phase='starting', since=now)
        write_state(RECOVERY, record)
        clear_fault()
        PROGRESS.unlink(missing_ok=True)
        LOG.warning('RECOVERY START %d/%d: %s', len(attempts) + 1,
                    MAX_RECOVERY_ATTEMPTS, record['reason'])
        run('systemctl', 'start', '--no-block', UNITS[0])
        return True
    if phase == 'starting':
        error = None
        helper = gpu = load = None
        try:
            if not all(s == 'active' for s in states) or driver != 'active':
                raise RuntimeError('stack still starting')
            helper, gpu = leases(), clock.status()
            if helper['leases'] > 0 and not active_clock(helper, gpu):
                if fault_elapsed('lease without active GPU during recovery') >= FAULT_GRACE:
                    begin_stop('lease without active GPU during recovery', details, load, helper, gpu, False)
                    return True
                raise RuntimeError('waiting for active clock transition')
            ready()
            load = read_load()
            if busy(load) and not active_clock(helper, gpu):
                # Allow the ordinary short clock-transition race, never the
                # full model-startup deadline for a confirmed power mismatch.
                if fault_elapsed('busy without active GPU during recovery') >= FAULT_GRACE:
                    begin_stop('busy without active GPU during recovery', details, load, helper, gpu, False)
                    return True
                raise RuntimeError('waiting for active clock')
            clear_fault()
            baseline = record.get('probe_baseline', {})
            if (baseline and (active_clock(helper, gpu) or idle_clock(helper, gpu))
                    and any(v > baseline.get(k, v) for k, v in load['counters'].items())):
                LOG.warning('RECOVERY READY: work advanced after probe submission')
                RECOVERY.unlink(missing_ok=True)
                clear_fault()
                return True
            if busy(load):
                # Real user work already admitted: observe progress rather
                # than enqueue a competing probe and risk evicting its cache.
                _, advanced = progress_age(details[2].get('InvocationID'), load, {}, now)
                if advanced:
                    LOG.warning('RECOVERY READY: user work has completed units')
                    RECOVERY.unlink(missing_ok=True)
                    clear_fault()
                    return True
                raise RuntimeError('waiting for inference progress')
            # If idle, allow the helper to settle before the probe. Submit it
            # once per attempt; a timeout must not create additional work.
            if not idle_clock(helper, gpu):
                raise RuntimeError('waiting for safe idle clock state')
            if record.get('probe_attempted'):
                raise RuntimeError('probe already attempted; waiting for user progress')
            record['probe_attempted'] = True
            record['probe_baseline'] = load['counters']
            write_state(RECOVERY, record)
            try:
                smoke(load['model'])
            except urllib.error.HTTPError as exc:
                if 400 <= exc.code < 500:
                    # A schema/auth rejection is not an engine failure.
                    # Never create an outage over a synthetic probe mismatch.
                    LOG.warning('RECOVERY HTTP READY; inference probe rejected (%s); '
                                'awaiting real workload', exc.code)
                    RECOVERY.unlink(missing_ok=True)
                    clear_fault()
                    return True
                raise
            LOG.warning('RECOVERY READY: one-token inference passed')
            RECOVERY.unlink(missing_ok=True)
            clear_fault()
            PROGRESS.unlink(missing_ok=True)
            return True
        except Exception as exc:
            error = exc
        if now - record['since'] < RECOVERY_START_GRACE:
            LOG.info('Recovery readiness pending: %s', error)
            return True
        LOG.error('Recovery readiness deadline: %s', error)
        begin_stop(record['reason'], details, load, helper, gpu,
                   driver == 'active' and (active_clock(helper, gpu) or idle_clock(helper, gpu)
                                           or all(s in OFFLINE for s in states)), revalidate=False)
        return True
    raise RuntimeError('unknown recovery state; refusing automatic start')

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
    write_state(STATE, {'kind':kind,'since':now})
    return 0

def decide(states, driver, now_age, helper=None, gpu=None, ready_ok=False):
    """Pure decision: (reason, grace); None means leave the healthy stack alone."""
    if driver=='activating':
        return None
    if all(s in OFFLINE for s in states):
        return ('offline',0)
    if not all(s=='active' for s in states):
        if 'activating' in states and now_age < START_GRACE:
            return None
        return ('incomplete stack',FAULT_GRACE)
    if helper is None or not ready_ok:
        return None if now_age<START_GRACE else ('unhealthy endpoints',FAULT_GRACE)
    if helper['leases']>0:
        if not active_clock(helper, gpu):
            return ('lease without active GPU',FAULT_GRACE)
        return None
    if idle_clock(helper, gpu):
        return None
    if now_age<START_GRACE:
        return None
    return ('zero leases without verified idle',IDLE_GRACE)

def stopped_units():
    for name in UNITS:
        detail = unit(name)
        if detail['ActiveState'] not in OFFLINE or int(detail.get('MainPID', '0')) != 0:
            return False
        group = detail.get('ControlGroup')
        if group:
            # Offline cgroups often no longer exist. When still present, any
            # surviving process (including child cgroups) prevents recovery.
            base = Path('/sys/fs/cgroup') / group.lstrip('/')
            for procs in base.rglob('cgroup.procs'):
                try:
                    if procs.read_text().strip():
                        return False
                except FileNotFoundError:
                    pass
    return True

def settle_offline(clock):
    # Do not force idle while an unidentified CUDA client is still resident.
    # An explicit stop cancels systemd automatic restarts. Recovery is a
    # separate, bounded state machine; never start an ordinary offline stack.
    if not stopped_units() or not empty_gpu():
        raise GpuNotEmpty('GPU still has a CUDA client or allocated VRAM; refusing forced P8')
    # Recheck just before the write. Dedicated VM: no concurrent manual CUDA
    # launches or direct engine clients outside the managed stack.
    if not stopped_units():
        raise RuntimeError('Stack restarted during guard action')
    s = clock.status()
    if s['policy'] != 2 or s['governor'] != 'low-power' or s['gpc_mhz'] != 135:
        try:
            clock.idle()
        except Exception:
            # RustClock.idle's default recovery forces active. For an empty
            # GPU use the native automatic governor instead.
            clock.auto()
            raise
    actual = nvml()
    if actual['pstate'] != 'P8' or actual['gpc_mhz'] != 135:
        clock.auto()
        raise RuntimeError(f'P8 readback failed: {actual}')
    return actual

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
    details = [unit(u) for u in UNITS]
    states = [u['ActiveState'] for u in details]
    record = read_state(RECOVERY)
    if all(s in OFFLINE for s in states):
        if record and record['phase'] == 'latched':
            return
        try:
            kernel_safe()
        except Exception as exc:
            latch(record or {'reason': 'offline'}, f'kernel verification failed: {exc}')
            return
    clock = RustClock()
    if record and recovery_tick(record, clock, details, d, time.monotonic()):
        return
    helper = gpu = load = None
    ready_ok = False
    extra = {}
    if all(s == 'active' for s in states):
        try:
            helper = leases()
            gpu = clock.status()
            ready()
            load = read_load()
            ready_ok = True
        except Exception as e:
            LOG.warning('Health probe failed: %s', e)
        if load is not None:
            extra = progress_metrics(load)
    decision = decide(states, d, age(details[2]), helper, gpu, ready_ok)
    recoverable = False
    if ready_ok and busy(load):
        stalled, _ = progress_age(details[2].get('InvocationID'), load, extra, time.monotonic())
        # Keep active clocks for orphaned but still progressing prefill, e.g.
        # a disconnected HTTP client whose current chunk must finish.
        if active_clock(helper, gpu):
            if stalled >= stall_limit(load):
                decision = (RECOVERABLE, 0)
                recoverable = True
            elif decision is not None and decision[0] == 'zero leases without verified idle':
                LOG.warning('No HTTP leases; backend busy, %.0fs since last completed work', stalled)
                decision = None
        elif helper['leases'] == 0 and decision is None:
            decision = ('backend busy without active GPU', FAULT_GRACE)
    elif ready_ok or not all(s == 'active' for s in states):
        PROGRESS.unlink(missing_ok=True)
    if (decision is not None and decision[0] == 'unhealthy endpoints'
            and (active_clock(helper, gpu) or idle_clock(helper, gpu))):
        decision = (ENGINE_UNAVAILABLE, FAULT_GRACE)
        recoverable = True
    if decision is None:
        clear_fault()
        return
    reason, grace = decision
    if reason != 'offline' and fault_elapsed(reason) < grace:
        LOG.warning('Observed %s; allowing %ss grace', reason, grace)
        return
    if reason == 'offline':
        # Manual shutdown remains shutdown. No automatic start in this path.
        try:
            prior = clock.status()
            actual = settle_offline(clock)
        except GpuNotEmpty as exc:
            if fault_elapsed('offline CUDA client') >= RECOVERY_STOP_GRACE:
                latch({'reason': 'offline'}, str(exc))
            else:
                LOG.warning('Offline GPU still occupied: %s', exc)
            return
        except Exception as exc:
            latch({'reason': 'offline'}, f'offline GPU verification failed: {exc}')
            return
        if prior['policy'] != 2 or prior['gpc_mhz'] != 135:
            LOG.warning('FAILSAFE P8 VERIFIED: %s', actual)
        clear_fault()
        return
    if record and record['phase'] == 'latched':
        recoverable = False
    begin_stop(reason, details, load, helper, gpu, recoverable and d == 'active')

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
            RECOVERY.unlink(missing_ok=True)
            PROGRESS.unlink(missing_ok=True)
            print(f'Protection paused for {args.pause_minutes} minutes; auto-resume enabled')
        elif args.resume:
            PAUSE.unlink(missing_ok=True)
            clear_fault()
            RECOVERY.unlink(missing_ok=True)
            PROGRESS.unlink(missing_ok=True)
            HISTORY.unlink(missing_ok=True)
            print('Protection resumed; next timer tick will check GPU')
        else:
            check()

if __name__=='__main__':
    logging.basicConfig(level=logging.INFO,format='%(levelname)s %(message)s')
    main()
