#!/usr/bin/env python3
"""Verify 100% symbol & CONFIG_MODVERSIONS CRC conformance for stock nvidia-modeset.ko and nvidia-drm.ko.

Checks:
1. Every undefined symbol in stock nvidia-modeset.ko and nvidia-drm.ko that is provided
   by stock nvidia.ko (`nvidia_get_rm_ops`) is exported by
   `kernel-open/modeset_bridge/nvidia_rs_modeset_bridge.ko`.
2. Every CONFIG_MODVERSIONS CRC in stock nvidia-modeset.ko / nvidia-drm.ko matches
   `nvidia_rs_modeset_bridge.ko`'s Module.symvers for the stock RM imports; this is
   not a module-load guarantee.
3. Each stock consumer of the bridge is checked independently. DRM-to-stock-modeset
   imports are inventoried only; their provider export CRCs are not verified here.
4. Every `nv_rs_modeset_*` symbol imported by `nvidia_rs_modeset_bridge.ko` is defined in
   `kernel-open/nvidia/nv-rust.o_binary` and exported by `kernel-open/nvidia_rs.ko` with
   matching CRC.
5. `nvidia_rs.ko` itself does NOT export `nvidia_get_rm_ops` directly (preserving
   side-by-side Dual-GPU Parity compatibility with stock `nvidia.ko` on the host).
6. Both replacement provider binaries independently match the relevant sidecar CRCs,
   exact stock/FFI symbol sets and collision checks (same reader as the UVM gate).
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from modversion_records import ModversionError, parse_modversions
from abi_crc_checks import consumer_crc_mismatches, crc_mismatches as compare_crcs, parse_symvers
from check_uvm_symbol_conformance import read_export_crcs
from modeset_provider_checks import verify as verify_providers

ROOT = Path(__file__).resolve().parents[1]
RUST_OBJ = ROOT / "kernel-open/nvidia/nv-rust.o_binary"
NVIDIA_RS_KO = ROOT / "kernel-open/nvidia_rs.ko"
NVIDIA_RS_SYMVERS = ROOT / "kernel-open/Module.symvers"
BRIDGE_KO = ROOT / "kernel-open/modeset_bridge/nvidia_rs_modeset_bridge.ko"
BRIDGE_SYMVERS = ROOT / "kernel-open/modeset_bridge/Module.symvers"
REPORT_OUT = ROOT / "reports/modeset-symbol-conformance.json"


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




def main() -> int:
    for p in (RUST_OBJ, NVIDIA_RS_KO, NVIDIA_RS_SYMVERS, BRIDGE_KO, BRIDGE_SYMVERS):
        if not p.exists():
            print(f"ERROR: missing build artifact: {p}", file=sys.stderr)
            return 2

    stock_modeset_ko = Path(run("/sbin/modinfo", "-n", "nvidia-modeset").strip())
    stock_drm_ko = Path(run("/sbin/modinfo", "-n", "nvidia-drm").strip())
    stock_nv_ko = Path(run("/sbin/modinfo", "-n", "nvidia").strip())

    stock_nv_def, _ = parse_elf_symbols(stock_nv_ko)
    stock_ms_def, stock_ms_und = parse_elf_symbols(stock_modeset_ko)
    _, stock_drm_und = parse_elf_symbols(stock_drm_ko)

    required_from_nvidia = sorted((stock_ms_und | stock_drm_und) & stock_nv_def)
    drm_from_modeset = sorted(stock_drm_und & stock_ms_def)

    stock_ms_crcs = parse_modversions(stock_modeset_ko)
    stock_drm_crcs = parse_modversions(stock_drm_ko)
    consumers = [
        ("modeset", stock_ms_und & stock_nv_def, stock_ms_crcs),
        ("drm", stock_drm_und & stock_nv_def, stock_drm_crcs),
    ]

    bridge_symvers = parse_symvers(BRIDGE_SYMVERS)
    bridge_def, bridge_und = parse_elf_symbols(BRIDGE_KO)
    bridge_modvers = parse_modversions(BRIDGE_KO)

    nv_rs_symvers = parse_symvers(NVIDIA_RS_SYMVERS)
    rust_def, _ = parse_elf_symbols(RUST_OBJ)

    missing_bridge_exports = [
        s for s in required_from_nvidia if s not in bridge_symvers or s not in bridge_def
    ]
    crc_mismatches = consumer_crc_mismatches(consumers, bridge_symvers)
    mismatched_symbols = {failure["symbol"] for failure in crc_mismatches}
    stock_required_crcs = {}
    for symbol in required_from_nvidia:
        values = {crcs.get(symbol) for _, required, crcs in consumers if symbol in required}
        stock_required_crcs[symbol] = next(iter(values)) if len(values) == 1 else None

    bridge_nv_rs_imports = sorted(s for s in bridge_und if s.startswith("nv_rs_modeset_"))
    missing_rust_defs = [s for s in bridge_nv_rs_imports if s not in rust_def]
    missing_nv_rs_exports = [s for s in bridge_nv_rs_imports if s not in nv_rs_symvers]
    bridge_to_nv_rs_crc_mismatches = compare_crcs(
        bridge_nv_rs_imports, bridge_modvers, nv_rs_symvers, "bridge_crc", "nv_rs_crc"
    )
    nv_rs_direct_collisions = sorted(s for s in nv_rs_symvers if s in required_from_nvidia)

    checks = {
        "stock_required_nvidia_symbol_count_nonzero": len(required_from_nvidia) > 0,
        "all_stock_modeset_drm_nvidia_symbols_exported_by_bridge": len(missing_bridge_exports) == 0,
        "all_stock_modeset_drm_modversions_crcs_match": len(crc_mismatches) == 0,
        "all_bridge_rust_ffi_handlers_linked_and_exported": (
            len(bridge_nv_rs_imports) == 8
            and len(missing_rust_defs) == 0
            and len(missing_nv_rs_exports) == 0
        ),
        "bridge_to_nvidia_rs_modversions_crcs_match": len(bridge_to_nv_rs_crc_mismatches) == 0,
        "no_direct_nvidia_get_rm_ops_collision_in_nvidia_rs": len(nv_rs_direct_collisions) == 0,
    }
    main_def, _ = parse_elf_symbols(NVIDIA_RS_KO)
    main_exports, main_crcs = read_export_crcs(NVIDIA_RS_KO)
    bridge_exports, bridge_crcs = read_export_crcs(BRIDGE_KO)
    provider_checks, provider_details = verify_providers(
        required_from_nvidia, bridge_nv_rs_imports, main_def, main_exports, main_crcs,
        nv_rs_symvers, bridge_exports, bridge_crcs, bridge_symvers
    )
    checks.update(provider_checks)
    passed = all(checks.values())

    report = {
        "passed": passed,
        "stock_modeset_ko": str(stock_modeset_ko),
        "stock_drm_ko": str(stock_drm_ko),
        "stock_nvidia_ko": str(stock_nv_ko),
        "required_from_nvidia": required_from_nvidia,
        "drm_from_modeset": drm_from_modeset,
        "required_symbol_count": len(required_from_nvidia),
        "bridge_exported_count": len(required_from_nvidia) - len(missing_bridge_exports),
        "exact_crc_match_count": len(required_from_nvidia) - len(mismatched_symbols),
        "rust_ffi_backing_count": len(bridge_nv_rs_imports),
        "symbol_crcs": {
            s: {"stock": stock_required_crcs.get(s), "bridge": bridge_symvers.get(s),
                "consumers": {name: crcs.get(s) for name, required, crcs in consumers if s in required}}
            for s in required_from_nvidia
        },
        "checks": checks,
        "missing_bridge_exports": missing_bridge_exports,
        "crc_mismatches": crc_mismatches,
        "missing_rust_defs": missing_rust_defs,
        "missing_nv_rs_exports": missing_nv_rs_exports,
        "bridge_to_nv_rs_crc_mismatches": bridge_to_nv_rs_crc_mismatches,
        "nv_rs_direct_collisions": nv_rs_direct_collisions,
        **provider_details,
    }
    REPORT_OUT.parent.mkdir(parents=True, exist_ok=True)
    REPORT_OUT.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({
        "passed": passed,
        "required_symbols": len(required_from_nvidia),
        "exact_crc_matches": report["exact_crc_match_count"],
        "rust_ffi_backing": report["rust_ffi_backing_count"],
        "symbol_crcs": report["symbol_crcs"],
        "checks": checks,
    }))
    return 0 if passed else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ModversionError, OSError, subprocess.SubprocessError) as exc:
        print(f"ERROR: cannot verify module CRCs: {exc}", file=sys.stderr)
        raise SystemExit(2)
