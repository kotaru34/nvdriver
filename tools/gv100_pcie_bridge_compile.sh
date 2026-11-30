#!/bin/sh
# SPDX-License-Identifier: MIT
# Compile the complete C bridge in a temporary directory, never load it.
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
SRC=$ROOT/kernel-open/uvm_bridge
if [ "$#" -gt 3 ] || { [ "$#" -eq 3 ] && [ "$3" != --verify-abi ]; }; then
    echo 'Usage: gv100_pcie_bridge_compile.sh [kernel-build-dir] [main-Module.symvers [--verify-abi]]' >&2
    exit 2
fi
KDIR=${1:-/lib/modules/$(uname -r)/build}
KDIR=$(realpath -e -- "$KDIR")
test -f "$KDIR/Makefile" || { echo 'Missing kernel build Makefile' >&2; exit 2; }
TMP=$(mktemp -d)
trap 'rm -rf -- "$TMP"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM HUP
for file in Kbuild uvm_bridge.c nv_uvm_abi.h nv_uvm_channel_diag.h nv_uvm_channel_params.h; do
    cp -- "$SRC/$file" "$TMP/$file"
done
# Never use the caller's KBUILD_EXTRA_SYMBOLS, modpost warning bypass or
# alternate output path. Work exclusively with the selected kernel headers.
unset KBUILD_EXTRA_SYMBOLS KBUILD_MODPOST_WARN KBUILD_MODPOST_NOFINAL KBUILD_OUTPUT KBUILD_EXTMOD KBUILD_EXTMOD_OUTPUT KBUILD_SRC KBUILD_ABS_SRCTREE MAKEFLAGS MFLAGS
printf 'Kbuild reported release: '
make -s -C "$KDIR" kernelrelease
HEADER_RELEASE=$(sed -n 's/^#define UTS_RELEASE "\([^"]*\)"$/\1/p' "$KDIR/include/generated/utsrelease.h")
test -n "$HEADER_RELEASE" || { echo 'Missing generated UTS_RELEASE' >&2; exit 2; }
printf 'Generated UTS_RELEASE: %s\n' "$HEADER_RELEASE"
printf 'Source hashes (SHA256):\n'
(cd "$TMP" && sha256sum Kbuild uvm_bridge.c nv_uvm_abi.h nv_uvm_channel_diag.h nv_uvm_channel_params.h)
if [ "$#" -ge 2 ]; then
    test -s "$2" || { echo 'Missing or empty main Module.symvers' >&2; exit 2; }
    MAIN_SYMVERS=$(realpath -e -- "$2")
    MAIN=$(dirname -- "$MAIN_SYMVERS")
    if [ "$#" -eq 3 ]; then
        for file in nvidia_rs.ko nvidia/nv-rust.o_binary; do
            test -s "$MAIN/$file" || { echo "Missing retained main artifact: $file" >&2; exit 2; }
        done
        STOCK=$(modinfo -n nvidia)
        STOCK_UVM=$(modinfo -n nvidia-uvm)
        STOCK_MAGIC=$(modinfo -F vermagic "$STOCK")
        test "${STOCK_MAGIC%% *}" = "$HEADER_RELEASE" || { echo 'Stock/header release mismatch' >&2; exit 2; }
        test "$(modinfo -F version "$STOCK")" = 580.178.04 || { echo 'Unexpected stock nvidia version' >&2; exit 2; }
        test "$(modinfo -F version "$STOCK_UVM")" = 580.178.04 || { echo 'Unexpected stock UVM version' >&2; exit 2; }
        for file in "$STOCK_UVM" "$MAIN/nvidia_rs.ko"; do
            test "$(modinfo -F vermagic "$file")" = "$STOCK_MAGIC" || { echo 'Stock/main vermagic mismatch' >&2; exit 2; }
        done
        printf 'Retained main SHA256 (module, Rust object):\n'
        sha256sum "$MAIN/nvidia_rs.ko" "$MAIN/nvidia/nv-rust.o_binary" | cut -d ' ' -f1
    fi
    cp -- "$MAIN_SYMVERS" "$TMP/main.symvers"
    printf 'Main symbol table SHA256: '
    sha256sum "$TMP/main.symvers" | cut -d ' ' -f1
    make -C "$KDIR" M="$TMP" KBUILD_EXTRA_SYMBOLS="$TMP/main.symvers" modules
    test -s "$TMP/nvidia_rs_uvm_bridge.ko"
    printf 'Bridge vermagic: '
    modinfo -F vermagic "$TMP/nvidia_rs_uvm_bridge.ko"
    printf 'Bridge exported UVM symbols: '
    awk '$2 ~ /^nvUvmInterface/ {n++} END {print n+0; if (n != 76) exit 1}' "$TMP/Module.symvers"
    modinfo -F parm "$TMP/nvidia_rs_uvm_bridge.ko" | grep '^debug_channel_snapshot:'
    if [ "$#" -eq 3 ]; then
        test "$(modinfo -F vermagic "$TMP/nvidia_rs_uvm_bridge.ko")" = "$STOCK_MAGIC" || { echo 'Stock/bridge vermagic mismatch' >&2; exit 2; }
        # Preserve the existing checker's paths and report semantics inside the
        # disposable tree; the original checkout and retained files are untouched.
        CHECK=$TMP/check
        mkdir -p "$CHECK/tools" "$CHECK/kernel-open/nvidia"
        for file in check_uvm_symbol_conformance.py modversion_records.py abi_crc_checks.py; do
            cp -- "$ROOT/tools/$file" "$CHECK/tools/$file"
        done
        ln -s "$MAIN/nvidia_rs.ko" "$CHECK/kernel-open/nvidia_rs.ko"
        ln -s "$MAIN/nvidia/nv-rust.o_binary" "$CHECK/kernel-open/nvidia/nv-rust.o_binary"
        ln -s "$TMP/main.symvers" "$CHECK/kernel-open/Module.symvers"
        ln -s "$TMP" "$CHECK/kernel-open/uvm_bridge"
        python3 "$CHECK/tools/check_uvm_symbol_conformance.py"
        echo 'PASS: full bridge compile/link/modpost and existing UVM ABI checks (load NOT tested)'
    else
        echo 'PASS: full bridge module compile/link/modpost (ABI parity and load NOT tested)'
    fi
else
    make -C "$KDIR" M="$TMP" uvm_bridge.o
    test -s "$TMP/uvm_bridge.o"
    nm --defined-only "$TMP/uvm_bridge.o" | grep '[[:space:]]__param_debug_channel_snapshot$'
    echo 'PASS: complete bridge C translation unit (link/modpost/ABI/load NOT tested)'
fi
