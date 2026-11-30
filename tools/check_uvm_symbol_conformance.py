#!/usr/bin/env python3
"""Verify 100% symbol & CONFIG_MODVERSIONS CRC conformance for stock nvidia-uvm.ko.

Checks:
1. Every undefined symbol in stock nvidia-uvm.ko that is provided by stock nvidia.ko
   (all 76 nvUvmInterface* symbols) is exported by kernel-open/uvm_bridge/nvidia_rs_uvm_bridge.ko.
2. Every CONFIG_MODVERSIONS CRC in stock nvidia-uvm.ko matches nvidia_rs_uvm_bridge.ko's
   Module.symvers 76/76; provider binaries are independently checked against
   the sidecar CRC tables. This is not a module-load guarantee.
3. Every nv_rs_uvm_iface_* symbol imported by nvidia_rs_uvm_bridge.ko is defined in
   kernel-open/nvidia/nv-rust.o_binary and exported by kernel-open/nvidia_rs.ko with
   matching CRC (76/76).
4. nvidia_rs.ko itself does NOT export nvUvmInterface* directly (preserving side-by-side
   Dual-GPU Parity compatibility with stock nvidia.ko on the host).
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

from modversion_records import ModversionError, parse_modversions
from abi_crc_checks import crc_mismatches as compare_crcs, parse_symvers

ROOT = Path(__file__).resolve().parents[1]
RUST_OBJ = ROOT / "kernel-open/nvidia/nv-rust.o_binary"
NVIDIA_RS_KO = ROOT / "kernel-open/nvidia_rs.ko"
NVIDIA_RS_SYMVERS = ROOT / "kernel-open/Module.symvers"
BRIDGE_KO = ROOT / "kernel-open/uvm_bridge/nvidia_rs_uvm_bridge.ko"
BRIDGE_SYMVERS = ROOT / "kernel-open/uvm_bridge/Module.symvers"
REPORT_OUT = ROOT / "reports/uvm-symbol-conformance.json"


def run(*args: str) -> str:
    return subprocess.check_output(args, text=True)


def parse_elf_symbols(path: Path) -> tuple[set[str], set[str]]:
    defined: set[str] = set()
    undefined: set[str] = set()
    for line in run("readelf", "-sW", str(path)).splitlines():
        parts = line.split()
        if len(parts) < 8 or not parts[0].endswith(":"):
            continue
        bind, ndx, name = parts[4], parts[6], parts[7]
        if ndx == "UND":
            undefined.add(name)
        elif bind == "GLOBAL":
            defined.add(name)
    return defined, undefined




def read_export_crcs(path: Path) -> tuple[set[str], dict[str, str]]:
    """Inspect unstripped x86-64 ET_REL provider exports, not a sidecar table.

    Linux 6.8+ native module builds emit __ksymtab[_gpl] and
    __kcrctab[_gpl] with per-symbol labels. Unsupported layouts fail closed.
    """
    data = path.read_bytes()
    if data[:6] != b'\x7fELF\x02\x01' or data[16:20] != b'\x01\x00\x3e\x00':
        raise ModversionError('expected little-endian x86-64 relocatable provider')
    sections = {}
    for line in run('readelf', '-SW', str(path)).splitlines():
        m = re.match(r'^\s*\[\s*(\d+)\]\s+(\S+)\s+(\S+)\s+([0-9a-fA-F]+)\s+([0-9a-fA-F]+)\s+([0-9a-fA-F]+)\s+', line)
        if m:
            idx, name, kind, addr, off, size = m.groups()
            sections[idx] = (name, kind, int(addr, 16), int(off, 16), int(size, 16))
    exports, crcs = {}, {}
    crc_sections = {'__kcrctab', '__kcrctab_gpl'}
    if any(name in {p + sec for p in ('.rel', '.rela') for sec in crc_sections} and size
           for name, _, _, _, size in sections.values()):
        raise ModversionError('relocated export CRC table is unsupported')
    for line in run('readelf', '-sW', str(path)).splitlines():
        fields = line.split()
        if len(fields) != 8 or not fields[0].endswith(':') or fields[3] == 'SECTION':
            continue
        label = fields[7]
        if not label.startswith(('__ksymtab_', '__crc_')):
            continue
        prefix = '__ksymtab_' if label.startswith('__ksymtab_') else '__crc_'
        symbol = label[len(prefix):]
        sec = sections.get(fields[6])
        valid = {'__ksymtab', '__ksymtab_gpl'} if prefix == '__ksymtab_' else crc_sections
        if sec is None or sec[0] not in valid or sec[1] != 'PROGBITS' or sec[2] != 0:
            raise ModversionError(f'unsupported export label layout: {label}')
        name, _, _, off, size = sec
        value = int(fields[1], 16)
        width = 4 if prefix == '__crc_' else 1
        if value % 4 or value + width > size or off + size > len(data):
            raise ModversionError(f'invalid export label bounds: {label}')
        dest = exports if prefix == '__ksymtab_' else crcs
        if symbol in dest:
            raise ModversionError(f'duplicate export label: {label}')
        dest[symbol] = name if prefix == '__ksymtab_' else (
            name, f'0x{int.from_bytes(data[off + value:off + value + 4], "little"):08x}')
    if not exports or set(exports) != set(crcs):
        raise ModversionError('missing or inconsistent provider export/CRC labels')
    if any(exports[symbol].replace('__ksymtab', '__kcrctab') != crcs[symbol][0]
           for symbol in exports):
        raise ModversionError('export and CRC license sections disagree')
    return set(exports), {symbol: entry[1] for symbol, entry in crcs.items()}


def main() -> int:
    for p in (RUST_OBJ, NVIDIA_RS_KO, NVIDIA_RS_SYMVERS, BRIDGE_KO, BRIDGE_SYMVERS):
        if not p.exists():
            print(f"ERROR: missing build artifact: {p}", file=sys.stderr)
            return 2

    stock_uvm_ko = Path(run("modinfo", "-n", "nvidia-uvm").strip())
    stock_nv_ko = Path(run("modinfo", "-n", "nvidia").strip())

    _, stock_uvm_und = parse_elf_symbols(stock_uvm_ko)
    stock_nv_def, _ = parse_elf_symbols(stock_nv_ko)
    required_uvm_syms = sorted(stock_uvm_und & stock_nv_def)

    stock_uvm_crcs = parse_modversions(stock_uvm_ko)
    bridge_symvers = parse_symvers(BRIDGE_SYMVERS)
    bridge_def, bridge_und = parse_elf_symbols(BRIDGE_KO)
    bridge_modvers = parse_modversions(BRIDGE_KO)

    nv_rs_symvers = parse_symvers(NVIDIA_RS_SYMVERS)
    rust_def, _ = parse_elf_symbols(RUST_OBJ)
    main_def, _ = parse_elf_symbols(NVIDIA_RS_KO)
    bridge_exports, bridge_export_crcs = read_export_crcs(BRIDGE_KO)
    main_exports, main_export_crcs = read_export_crcs(NVIDIA_RS_KO)
    bridge_table_mismatches = compare_crcs(
        required_uvm_syms, bridge_export_crcs, bridge_symvers, "binary_crc", "symvers_crc"
    )

    missing_bridge_exports = [s for s in required_uvm_syms if s not in bridge_symvers or s not in bridge_def or s not in bridge_exports]
    crc_mismatches = compare_crcs(
        required_uvm_syms, stock_uvm_crcs, bridge_symvers, "stock_crc", "bridge_crc"
    )

    bridge_nv_rs_imports = sorted(s for s in bridge_und if s.startswith("nv_rs_uvm_iface_"))
    missing_rust_defs = [s for s in bridge_nv_rs_imports if s not in rust_def]
    missing_nv_rs_exports = [s for s in bridge_nv_rs_imports if s not in nv_rs_symvers or s not in main_exports or s not in main_def]
    bridge_to_nv_rs_crc_mismatches = compare_crcs(
        bridge_nv_rs_imports, bridge_modvers, nv_rs_symvers, "bridge_crc", "nv_rs_crc"
    )
    main_table_mismatches = compare_crcs(
        bridge_nv_rs_imports, main_export_crcs, nv_rs_symvers, "binary_crc", "symvers_crc"
    )
    nv_rs_direct_uvm_collisions = sorted(s for s in set(nv_rs_symvers) | main_exports
                                        if s.startswith("nvUvmInterface"))

    checks = {
        "bridge_binary_export_crcs_match_symvers": not bridge_table_mismatches,
        "main_binary_export_crcs_match_symvers": not main_table_mismatches,
        "stock_uvm_required_symbol_count_76": len(required_uvm_syms) == 76,
        "all_stock_uvm_symbols_exported_by_bridge": len(missing_bridge_exports) == 0,
        "all_stock_uvm_modversions_crcs_match": len(crc_mismatches) == 0,
        "all_76_rust_ffi_handlers_linked_and_exported": (
            len(bridge_nv_rs_imports) == 76
            and len(missing_rust_defs) == 0
            and len(missing_nv_rs_exports) == 0
        ),
        "bridge_to_nvidia_rs_modversions_crcs_match": len(bridge_to_nv_rs_crc_mismatches) == 0,
        "no_direct_nvUvmInterface_collision_in_nvidia_rs": len(nv_rs_direct_uvm_collisions) == 0,
    }
    passed = all(checks.values())

    report = {
        "passed": passed,
        "stock_uvm_ko": str(stock_uvm_ko),
        "stock_nvidia_ko": str(stock_nv_ko),
        "required_symbol_count": len(required_uvm_syms),
        "bridge_exported_count": len(required_uvm_syms) - len(missing_bridge_exports),
        "exact_crc_match_count": len(required_uvm_syms) - len(crc_mismatches),
        "rust_ffi_backing_count": len(bridge_nv_rs_imports),
        "checks": checks,
        "bridge_binary_export_crc_mismatches": bridge_table_mismatches,
        "main_binary_export_crc_mismatches": main_table_mismatches,
        "missing_bridge_exports": missing_bridge_exports,
        "crc_mismatches": crc_mismatches,
        "missing_rust_defs": missing_rust_defs,
        "missing_nv_rs_exports": missing_nv_rs_exports,
        "bridge_to_nv_rs_crc_mismatches": bridge_to_nv_rs_crc_mismatches,
        "nv_rs_direct_uvm_collisions": nv_rs_direct_uvm_collisions,
    }
    REPORT_OUT.parent.mkdir(parents=True, exist_ok=True)
    REPORT_OUT.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({
        "passed": passed,
        "required_symbols": len(required_uvm_syms),
        "exact_crc_matches": report["exact_crc_match_count"],
        "rust_ffi_backing": report["rust_ffi_backing_count"],
        "checks": checks,
    }))
    return 0 if passed else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ModversionError, OSError, subprocess.SubprocessError) as exc:
        print(f"ERROR: cannot verify module CRCs: {exc}", file=sys.stderr)
        raise SystemExit(2)
