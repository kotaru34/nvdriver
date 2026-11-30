#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Guest-only gate entry point: require unchanged, permissive guest signing policy."""
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]


def policy(sysroot):
    return {'sig_enforce': (sysroot / 'module/module/parameters/sig_enforce').read_text().strip(),
            'lockdown': (sysroot / 'kernel/security/lockdown').read_text().strip()}


def run(expected, preflight, execute, sysroot):
    result = {'passed': False, 'policy': None, 'live': None, 'error': None}
    try:
        result['policy'] = policy(sysroot)
        if result['policy'] != {'sig_enforce': 'N', 'lockdown': '[none] integrity confidentiality'}:
            raise ValueError('guest signing policy is not explicitly permissive; no load attempted')
        p = preflight()
        if p['passed'] is not True or p['kernel_release'] != expected['kernel_release_expected'] or any(p[k] != expected[k] for k in ('module_sha256', 'probe_sha256')):
            raise ValueError('fresh preflight or artifact identity mismatch; no load attempted')
        result['live'] = execute(ROOT, sysroot / 'module/nvidia_rs', p)
        result['passed'] = result['live']['passed'] is True
    except (OSError, ValueError, RuntimeError, KeyError) as exc:
        result['error'] = f'{type(exc).__name__}: {exc}'
    return result


def main():
    # -I -S drops the script directory; explicitly allow only the packaged tools.
    sys.path.insert(0, str(ROOT / 'tools'))
    from gv100_pcie_live_preflight import preflight
    from run_live_control import execute
    result = run(json.loads((ROOT / 'expected.json').read_text()), preflight, execute, Path('/sys'))
    print('NV_RS_LIVE_RESULT ' + json.dumps(result, separators=(',', ':')), flush=True)
    return 0 if result['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
