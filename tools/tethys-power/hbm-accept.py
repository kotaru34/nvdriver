#!/usr/bin/env python3
"""Resume HBM acceptance after a successful memory sweep and stock rollback."""
import argparse
import importlib.util
import json
import os
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('hbm_trial', HERE / 'hbm-trial.py')
h = importlib.util.module_from_spec(spec)
spec.loader.exec_module(h)
a = h.a


def evidence(path, target):
    records = [json.loads(line) for line in path.read_text().splitlines() if line.strip().startswith('{')]
    if not records or records[-1].get('stage') != 'stock_restored':
        raise RuntimeError('Expected completed memory sweep followed by verified stock restoration')
    restored = records[-1]['gpu']
    if not h.matches(restored, 65) or restored['sbe'] or restored['dbe']:
        raise RuntimeError('Prior stock rollback or ECC not verified')
    baseline, = [r['result'] for r in records if r.get('stage') == 'baseline_inference']
    passes = [r for r in records if r.get('stage') == 'memory_pass']
    expected = [n for n in h.LADDER if n <= target]
    if [r['ndiv'] for r in passes] != expected:
        raise RuntimeError('Incomplete or unexpected prior sweep')
    for r in passes:
        if not h.matches(r['gpu'], r['ndiv']) or r['gpu']['sbe'] or r['gpu']['dbe']:
            raise RuntimeError('Prior memory telemetry failed')
        if len(r['tests']) != 2 or any(
            t['tested_gib'] < 20 or t['patterns'] != 6 or t['mismatches'] != 0
            or t['copy_gb_s'] <= 0 for t in r['tests']
        ):
            raise RuntimeError('Prior integrity test incomplete')
    return baseline, passes


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--resume-log', type=Path, required=True)
    p.add_argument('--target', type=int, choices=h.LADDER[1:], default=82)
    p.add_argument('--apply-best', action='store_true')
    args = p.parse_args()
    if os.geteuid() != 0:
        raise SystemExit('Run with sudo')
    baseline, passes = evidence(args.resume_log, args.target)
    h.run(['systemctl', 'is-active', '--quiet', 'tethys-nvdriver.service'])
    if h.PARAM.read_text().strip() != '0' or (h.PARAMS / 'v100_hbm_ndiv_map').read_text().strip():
        raise RuntimeError('Expected stock HBM and no per-GPU HBM override')
    target_param = h.PARAMS / 'v100_p0_gpc_ndiv'
    if target_param.read_text().strip() != '204':
        raise RuntimeError('Expected existing 1530 MHz GPC target')
    initial = h.gpu()
    if not h.matches(initial, 65) or initial['sbe'] or initial['dbe']:
        raise RuntimeError(f'Stock or ECC preflight failed: {initial}')
    h.new_requests()
    clock = h.RustClock()
    accepted = False
    changed = False
    samples = []
    def observe():
        sample = h.gpu()
        samples.append(sample)
        h.health(sample, initial, args.target)
        if target_param.read_text().strip() != '204':
            raise RuntimeError('GPC target changed during test')
    try:
        # The previous rollback stopped the stack. Also handle a stock stack
        # that was restarted in the meantime, without changing clocks on live VRAM.
        h.stop_stack()
        clock.active()
        changed = True
        h.set_clock(args.target)
        observe()
        model = h.start_stack()
        before = a.idle(clock)
        observe()
        rounds = []
        for i in range(2):
            live = a.concurrent_gate(model, clock, observe=observe)
            after = a.idle(clock)
            observe()
            h.emit(stage='inference_round', round=i+1, result=live, idle=after)
            for r in live['responses']:
                if r['timings']['cache_n'] != 0 or r['timings']['prompt_n'] < 2000:
                    raise RuntimeError('Uncached inference not verified')
            rounds.append(live)
        cancel = a.stream(model, 99, threading.Barrier(1), cancel=True)
        after_cancel = a.idle(clock)
        observe()
        # The GPC target stays at 204. Its actual frequency can be derated by
        # the driver's own power/thermal guards, just as on the stock-HBM run.
        # Report this independently instead of treating it as a VRAM error.
        h.emit(stage='acceptance', status='PASS', best_ndiv=args.target,
               best_mhz=h.mhz(args.target), memory_evidence=passes,
               baseline_inference=baseline, overclock_inference=rounds,
               gpc_target_mhz=1530,
               gpc_observed_min=min(r['active_clock_min_mhz'] for r in rounds),
               gpc_observed_max=max(r['active_clock_max_mhz'] for r in rounds),
               peak_sampled_watts=max(s['watts'] for s in samples),
               peak_sampled_temp_c=max(s['temp_c'] for s in samples),
               idle_before=before, idle_after=after, idle_after_cancel=after_cancel,
               cancel=cancel, boot_unchanged=True)
        accepted = True
    finally:
        if changed and (not accepted or not args.apply_best):
            h.stop_stack()
            h.set_clock(65)
            clock.active()
            h.emit(stage='stock_restored', gpu=h.gpu())
            if accepted:
                h.start_stack()
        elif accepted:
            h.emit(stage='runtime_target_retained', ndiv=args.target,
                   mem_mhz=h.mhz(args.target), boot_unchanged=True)


if __name__ == '__main__':
    main()
