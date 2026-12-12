#!/usr/bin/env python3
"""Opt-in real inference clock sweep. Never bypass driver rail/thermal/power guards."""
import argparse
import json
import os
import time
from pathlib import Path
from acceptance import models, idle, concurrent_gate, nvml
from rust_clock_backend import RustClock, PARAMS

CANDIDATES = (184, 190, 196, 200, 204)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--max-ndiv', type=int, choices=CANDIDATES, default=184)
    parser.add_argument('--allow-above-vbios', action='store_true',
                        help='Explicitly permit experimental clocks above the PCIe 1380 MHz target')
    parser.add_argument('--rounds', type=int, choices=(1, 2, 3), default=2)
    parser.add_argument('--apply-best', action='store_true',
                        help='Keep the highest passing target in memory; no boot configuration changes')
    args = parser.parse_args()
    if os.geteuid() != 0:
        raise SystemExit('Run as root')
    if args.max_ndiv > 184 and not args.allow_above_vbios:
        raise SystemExit('Higher targets are experimental on PCIe V100; require --allow-above-vbios')
    gate = json.loads(Path('tethys-power-live-acceptance.json').read_text())
    if gate['status'] != 'PASS':
        raise RuntimeError('Complete the live acceptance first')
    clock = RustClock()
    param = PARAMS / 'v100_p0_gpc_ndiv'
    old = int(param.read_text())
    model = models()
    baseline = idle(clock)
    if not baseline['ecc_uncorrected'].isdigit():
        raise RuntimeError('Uncorrectable ECC telemetry unavailable')
    best = None
    results = []
    successful = False
    last_sample = 0.0
    peak = {}

    def observe():
        nonlocal last_sample
        if time.monotonic() - last_sample < 1:
            return
        last_sample = time.monotonic()
        sample = nvml()
        peak['temp_c'] = max(peak.get('temp_c', 0), sample['temperature_c'])
        peak['watts'] = max(peak.get('watts', 0), sample['watts'])
        if (sample['temperature_c'] >= 74 or sample['watts'] > 255
            or sample['ecc_uncorrected'] != baseline['ecc_uncorrected']):
            param.write_text(f'{old}\n')
            raise RuntimeError(f'Thermal/power/ECC guard: {sample}')

    try:
        for ndiv in CANDIDATES:
            if ndiv > args.max_ndiv:
                break
            requested = ndiv * 15 // 2
            param.write_text(f'{ndiv}\n')
            peak.clear()
            last_sample = 0.0
            rounds = []
            for _ in range(args.rounds):
                idle(clock)
                rounds.append(concurrent_gate(model, clock, observe=observe))
                after = idle(clock)
                if after['ecc_uncorrected'] != baseline['ecc_uncorrected']:
                    raise RuntimeError('ECC counter changed')
            measured = max(x['active_clock_max_mhz'] for x in rounds)
            record = {'ndiv': ndiv, 'requested_mhz': requested, 'observed_mhz': measured,
                      'peak': dict(peak), 'rounds': rounds}
            results.append(record)
            print(json.dumps(record), flush=True)
            if measured != requested:
                print('Driver did not sustain the requested clock; stop increasing targets.', flush=True)
                break
            best = ndiv
        successful = best is not None
        print(json.dumps({'status': 'PASS' if successful else 'NO_VALID_TARGET',
                          'best_tested_ndiv': best, 'best_tested_mhz': best * 15 // 2 if best else None,
                          'results': results}, indent=2))
    finally:
        chosen = best if successful and args.apply_best else old
        param.write_text(f'{chosen}\n')
        print(f'Restored/selected target NDIV {chosen}; boot configuration unchanged', flush=True)
    if not successful:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
