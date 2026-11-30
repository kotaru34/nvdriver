#!/bin/sh
# SPDX-License-Identifier: MIT
# Compile the complete C bridge in a temporary directory, never load it.
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
SRC=$ROOT/kernel-open/uvm_bridge
if [ "$#" -gt 2 ]; then
    echo 'Usage: gv100_pcie_bridge_compile.sh [kernel-build-dir] [main-Module.symvers]' >&2
    exit 2
fi
KDIR=${1:-/lib/modules/$(uname -r)/build}
KDIR=$(realpath -e -- "$KDIR")
test -f "$KDIR/Makefile" || { echo 'Missing kernel build Makefile' >&2; exit 2; }
TMP=$(mktemp -d)
trap 'rm -rf -- "$TMP"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM HUP
for file in Kbuild uvm_bridge.c nv_uvm_abi.h nv_uvm_channel_diag.h; do
    cp -- "$SRC/$file" "$TMP/$file"
done
# Never use the caller's KBUILD_EXTRA_SYMBOLS, modpost warning bypass or
# alternate output path. Work exclusively with the selected kernel headers.
unset KBUILD_EXTRA_SYMBOLS KBUILD_MODPOST_WARN KBUILD_MODPOST_NOFINAL KBUILD_OUTPUT KBUILD_EXTMOD KBUILD_EXTMOD_OUTPUT KBUILD_SRC KBUILD_ABS_SRCTREE MAKEFLAGS MFLAGS
printf 'Kernel release: '
make -s -C "$KDIR" kernelrelease
printf 'Source hashes (SHA256):\n'
(cd "$TMP" && sha256sum Kbuild uvm_bridge.c nv_uvm_abi.h nv_uvm_channel_diag.h)
if [ "$#" -eq 2 ]; then
    test -s "$2" || { echo 'Missing or empty main Module.symvers' >&2; exit 2; }
    cp -- "$2" "$TMP/main.symvers"
    printf 'Main symbol table SHA256: '
    sha256sum "$TMP/main.symvers" | cut -d ' ' -f1
    make -C "$KDIR" M="$TMP" KBUILD_EXTRA_SYMBOLS="$TMP/main.symvers" modules
    test -s "$TMP/nvidia_rs_uvm_bridge.ko"
    printf 'Bridge vermagic: '
    modinfo -F vermagic "$TMP/nvidia_rs_uvm_bridge.ko"
    printf 'Bridge exported UVM symbols: '
    awk '$2 ~ /^nvUvmInterface/ {n++} END {print n+0; if (n != 76) exit 1}' "$TMP/Module.symvers"
    modinfo -F parm "$TMP/nvidia_rs_uvm_bridge.ko" | grep '^debug_channel_snapshot:'
    echo 'PASS: full bridge module compile/link/modpost (ABI parity and load NOT tested)'
else
    make -C "$KDIR" M="$TMP" uvm_bridge.o
    test -s "$TMP/uvm_bridge.o"
    nm --defined-only "$TMP/uvm_bridge.o" | grep '[[:space:]]__param_debug_channel_snapshot$'
    echo 'PASS: complete bridge C translation unit (link/modpost/ABI/load NOT tested)'
fi
