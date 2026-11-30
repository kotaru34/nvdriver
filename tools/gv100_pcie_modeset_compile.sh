#!/bin/sh
# SPDX-License-Identifier: MIT
# Compile/link/CRC check only; never load or install modules.
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
if [ "$#" -lt 1 ] || [ "$#" -gt 3 ]; then
    echo 'Usage: gv100_pcie_modeset_compile.sh expected-main-sha256 [kernel-build-dir [main-Module.symvers]]' >&2
    exit 2
fi
test "$(id -u)" -ne 0 || { echo 'Run as ordinary user' >&2; exit 2; }
EXPECTED=$1
KDIR=$(realpath -e -- "${2:-/lib/modules/$(uname -r)/build}")
MAIN_SYMVERS=$(realpath -e -- "${3:-$ROOT/kernel-open/Module.symvers}")
MAIN=$(dirname -- "$MAIN_SYMVERS")
for file in "$KDIR/Makefile" "$MAIN_SYMVERS" "$MAIN/nvidia_rs.ko" "$MAIN/nvidia/nv-rust.o_binary"; do
    test -s "$file" || { echo "Missing artifact: $file" >&2; exit 2; }
done
ACTUAL=$(sha256sum "$MAIN/nvidia_rs.ko" | cut -d ' ' -f1)
test "$ACTUAL" = "$EXPECTED" || { echo 'Main module hash mismatch' >&2; exit 2; }
HEADER_RELEASE=$(sed -n 's/^#define UTS_RELEASE "\([^"]*\)"$/\1/p' "$KDIR/include/generated/utsrelease.h")
test -n "$HEADER_RELEASE" || { echo 'Missing generated UTS_RELEASE' >&2; exit 2; }
STOCK_MAGIC=$(modinfo -F vermagic "$(modinfo -n nvidia)")
test "${STOCK_MAGIC%% *}" = "$HEADER_RELEASE" || { echo 'Stock/header release mismatch' >&2; exit 2; }
for name in nvidia nvidia-modeset nvidia-drm; do
    stock=$(modinfo -n "$name")
    test "$(modinfo -F version "$stock")" = 580.178.04 || { echo "Unexpected stock version: $name" >&2; exit 2; }
    test "$(modinfo -F vermagic "$stock")" = "$STOCK_MAGIC" || { echo "Stock vermagic mismatch: $name" >&2; exit 2; }
done
test "$(modinfo -F vermagic "$MAIN/nvidia_rs.ko")" = "$STOCK_MAGIC" || { echo 'Main vermagic mismatch' >&2; exit 2; }
TMP=$(mktemp -d)
trap 'rm -rf -- "$TMP"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM HUP
SRC=$ROOT/kernel-open/modeset_bridge
for file in Kbuild modeset_bridge.c nv_modeset_abi.h; do
    cp -- "$SRC/$file" "$TMP/$file"
done
cp -- "$MAIN_SYMVERS" "$TMP/main.symvers"
unset KBUILD_EXTRA_SYMBOLS KBUILD_MODPOST_WARN KBUILD_MODPOST_NOFINAL KBUILD_OUTPUT KBUILD_EXTMOD KBUILD_EXTMOD_OUTPUT KBUILD_SRC KBUILD_ABS_SRCTREE MAKEFLAGS MFLAGS
printf 'Generated UTS_RELEASE: %s\nMain module SHA256: %s\n' "$HEADER_RELEASE" "$ACTUAL"
printf 'Source hashes (SHA256):\n'
(cd "$TMP" && sha256sum Kbuild modeset_bridge.c nv_modeset_abi.h)
printf 'Retained Rust object and main symvers SHA256:\n'
sha256sum "$MAIN/nvidia/nv-rust.o_binary" "$TMP/main.symvers" | cut -d ' ' -f1
make -C "$KDIR" M="$TMP" KBUILD_EXTRA_SYMBOLS="$TMP/main.symvers" modules
BRIDGE=$TMP/nvidia_rs_modeset_bridge.ko
test -s "$BRIDGE"
test "$(modinfo -F vermagic "$BRIDGE")" = "$STOCK_MAGIC" || { echo 'Bridge vermagic mismatch' >&2; exit 2; }
printf 'Bridge SHA256: '
sha256sum "$BRIDGE" | cut -d ' ' -f1
CHECK=$TMP/check
mkdir -p "$CHECK/tools" "$CHECK/kernel-open/nvidia"
for file in check_modeset_symbol_conformance.py check_uvm_symbol_conformance.py modversion_records.py abi_crc_checks.py modeset_provider_checks.py; do
    cp -- "$ROOT/tools/$file" "$CHECK/tools/$file"
done
ln -s "$MAIN/nvidia_rs.ko" "$CHECK/kernel-open/nvidia_rs.ko"
ln -s "$MAIN/nvidia/nv-rust.o_binary" "$CHECK/kernel-open/nvidia/nv-rust.o_binary"
ln -s "$TMP/main.symvers" "$CHECK/kernel-open/Module.symvers"
ln -s "$TMP" "$CHECK/kernel-open/modeset_bridge"
if python3 "$CHECK/tools/check_modeset_symbol_conformance.py"; then
    echo 'PASS: modeset compile/link/modpost and ABI checks (load NOT tested)'
else
    rc=$?
    report=$CHECK/reports/modeset-symbol-conformance.json
    if [ -f "$report" ]; then cat "$report"; fi
    exit "$rc"
fi
