#!/bin/bash
# The handoff's full validation list. Prints one PASS/FAIL line per step.
# --host-only skips privileged guest preparation, guest runs and live load.
cd "$(dirname "$0")/.." || exit 2
mode=full
case "$#:$1" in
    0:) ;;
    1:--host-only) mode=host-only ;;
    *) echo 'Usage: validate_all.sh [--host-only]' >&2; exit 2 ;;
esac
if [ "$mode" = host-only ]; then
    export PATH=$HOME/.cargo/bin:$PATH
    mkdir -p target/validate-logs || exit 2
    LOGS=$(mktemp -d target/validate-logs/host-only.XXXXXXXX) || exit 2
    echo "Host-only validation; logs: $LOGS"
else
    export PATH=$HOME/.cargo/bin:$HOME/.codex/packages/standalone/releases/0.169.0-x86_64-unknown-linux-musl/codex-path:$PATH
    LOGS=target/validate-logs; mkdir -p "$LOGS" || exit 2
fi
rc=0; passed=0; failed=0; skipped=0
step() { n=$1; shift; if "$@" >"$LOGS/$n.log" 2>&1; then echo "PASS $n"; passed=$((passed+1)); else echo "FAIL $n (see $LOGS/$n.log)"; failed=$((failed+1)); rc=1; fi; }
skip() { echo "SKIP $1 (host-only; not a pass)"; skipped=$((skipped+1)); }
step fmt cargo fmt --all -- --check
step clippy cargo clippy --workspace --all-targets -- -D warnings
step test cargo test --workspace
for t in device_software software_manager timeout_runtime pf_software dma_bridge clock_store file_cleanup gpu_arch_codegen gpu_registry native_compute pci_bridge registry_bridge rom_capture_bridge system_memory_bridge thread_state_bridge wpr_shadow_owner; do step test_$t sh tools/test_$t.sh; done
for t in gpu_firmware_owner lsf_image_owner; do step test_$t bash tools/test_$t.sh; done
step modules make modules
step audit make -C src/nvidia audit-codegen
step native_codegen python3 tools/check_native_codegen.py
step guest_build sh tools/vm/build_guest_test.sh
if [ "$mode" = host-only ]; then
    skip initramfs
    skip guest
    skip guest_iommu
else
    step initramfs sh tools/vm/build_initramfs.sh
    step guest python3 tools/vm/run_guest.py
    step guest_iommu python3 tools/vm/run_guest.py --iommu
fi
step result_gate python3 tests/vm/test_result_gate.py
if [ "$mode" = host-only ]; then
    skip live
else
    step live sudo -n python3 tools/run_live_control.py
fi
grep -h "test result" "$LOGS/test.log" | awk '{p+=$4; f+=$6} END{print "tests passed",p,"failed",f}'
modinfo -F vermagic kernel-open/nvidia_rs.ko || rc=1
sha256sum kernel-open/nvidia_rs.ko target/vm-module/nv_rs_edu_test.ko || rc=1
printf 'Validation summary: mode=%s pass=%s fail=%s skip=%s total=%s\n' "$mode" "$passed" "$failed" "$skipped" "$((passed+failed+skipped))"
if [ "$mode" = host-only ]; then
    echo 'Full 30/30 gate NOT satisfied by host-only mode; skipped steps require separate isolated validation.'
fi
exit $rc
