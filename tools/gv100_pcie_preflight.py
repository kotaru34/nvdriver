#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Read-only preflight for the pinned GV100 PCIe baseline; not load approval."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import sys

SOURCE_SHA = '5269a23ffba19a17fe16f076463e7ad4151254659441d1711bee6c6221ff6f4b'
PACK_SHA = '681b0cee99790916693178bafef281d648113f6f653abb5a50ac9e43f803aecc'
PACK_SIZE = 472613
PACK_COUNT = 85
STOCK_VERSION = '580.178.04'
MODULES = ('nvidia_rs', 'nvidia_rs_uvm_bridge', 'nvidia_rs_modeset_bridge')


def digest(path):
    if not path.is_file():
        raise ValueError('not a regular file')
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def firmware(source, pack):
    source_hash = digest(source)
    pack_hash = digest(pack)
    with pack.open('rb') as stream:
        header = stream.read(48)
    header_ok = len(header) == 48 and header[:8] == b'NVRSFW01'
    version, count = struct.unpack_from('<II', header, 8) if header_ok else (None, None)
    checks = {
        'source_sha256_matches': source_hash == SOURCE_SHA,
        'pack_sha256_matches': pack_hash == PACK_SHA,
        'pack_size_matches': pack.stat().st_size == PACK_SIZE,
        'header_version_matches': version == 1,
        'header_count_matches': count == PACK_COUNT,
        'header_source_matches': header_ok and header[16:48].hex() == SOURCE_SHA,
    }
    return {'passed': all(checks.values()), 'checks': checks,
            'source_sha256': source_hash, 'pack_sha256': pack_hash}


def modinfo(path, field):
    if not path.is_file():
        raise ValueError('module is not a regular file')
    result = subprocess.run(['modinfo', '-F', field, str(path.resolve())],
                            check=True, capture_output=True, text=True, timeout=15)
    return result.stdout.strip()


def stage_metadata(stage, stock, release, info=modinfo):
    stock_magic = info(stock, 'vermagic')
    stock_version = info(stock, 'version')
    stock_name = info(stock, 'name')
    checks = {
        'stock_module_name_matches': stock_name == 'nvidia',
        'stock_version_matches': stock_version == STOCK_VERSION,
        'stock_kernel_matches': stock_magic.split()[:1] == [release],
        'stock_modversions_enabled': 'modversions' in stock_magic.split(),
    }
    modules, signature_ids = {}, []
    for name in MODULES:
        path = stage / (name + '.ko')
        if path.is_symlink() or not path.is_file():
            modules[name] = {'passed': False, 'reason': 'missing or symlinked stage file'}
            continue
        magic = info(path, 'vermagic')
        signer = info(path, 'signer')
        key = info(path, 'sig_key')
        algo = info(path, 'sig_hashalgo')
        module_checks = {
            'name_matches': info(path, 'name') == name,
            'vermagic_matches': bool(stock_magic) and magic == stock_magic,
            'signature_metadata_present': bool(signer and key and algo),
            'signature_hash_sha256': algo == 'sha256',
        }
        signature_ids.append((signer, key) if signer and key else None)
        modules[name] = {'passed': all(module_checks.values()), 'checks': module_checks,
                         'sha256': digest(path)}
    checks['same_signature_identity_metadata'] = (len(signature_ids) == len(MODULES)
                                                  and None not in signature_ids
                                                  and len(set(signature_ids)) == 1)
    return {'passed': all(checks.values()) and all(m['passed'] for m in modules.values()),
            'checks': checks, 'modules': modules,
            'signature_verification': 'not performed; metadata is not proof of authenticity or MOK trust'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True, help='local original RM object')
    parser.add_argument('--pack', type=Path, required=True, help='local generated firmware pack')
    parser.add_argument('--stage', type=Path, help='optional isolated directory of signed .ko files')
    parser.add_argument('--stock-module', type=Path, help='uncompressed or kmod-readable stock nvidia.ko')
    args = parser.parse_args()
    if (args.stage is None) != (args.stock_module is None):
        parser.error('--stage and --stock-module must be specified together')
    result = {'scope': 'read-only pinned artifact checks; not authorization to load modules',
              'hardware_test_authorized': False,
              'signature_trust_verified': False,
              'full_abi_gate_verified': False,
              'stage_checked': args.stage is not None}
    try:
        result['firmware'] = firmware(args.source, args.pack)
        if args.stage is not None:
            result['stage'] = stage_metadata(args.stage, args.stock_module, os.uname().release)
        result['passed'] = result['firmware']['passed'] and (not args.stage or result['stage']['passed'])
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        result['passed'] = False
        result['error_type'] = type(error).__name__
        print(json.dumps(result, indent=2, sort_keys=True))
        return 2
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result['passed'] else 1


if __name__ == '__main__':
    sys.exit(main())
