#!/usr/bin/env bash
# Build, test, sign and stage for the next cold boot. No unload/live replacement.
set -Eeuo pipefail
trap 'rc=$?; printf "STAGE FAILED: line %s, exit %s, command: %s\n" "$LINENO" "$rc" "$BASH_COMMAND" >&2' ERR
cd "$(git rev-parse --show-toplevel)"
export PATH="$HOME/.cargo/bin:$PATH"
K="$(uname -r)"
REV="$(git rev-parse HEAD)"
STAGE="/opt/nvdriver/tethys-power-$REV/$K"
DEST="/lib/modules/$K/updates/nvdriver/nvidia_rs.ko"
test -z "$(git status --porcelain --untracked-files=no)"
test -f "$DEST"
test -x "/lib/modules/$K/build/scripts/sign-file"
# Older mokutil releases can report enrolled with a nonzero exit status.
# Accept only the exact affirmative message, not a pending or blocked key.
printf 'CHECK MOK enrollment\n'
mok_rc=0
mok_output="$(sudo env LC_ALL=C mokutil --test-key /root/nvdriver-mok/MOK.der 2>&1)" || mok_rc=$?
printf '%s\nMOK exit status: %s\n' "$mok_output" "$mok_rc"
if ! grep -Fxq '/root/nvdriver-mok/MOK.der is already enrolled' <<<"$mok_output"; then
    echo 'MOK enrollment not confirmed; refusing to stage' >&2
    exit 1
fi
printf 'CHECK stage destination: %s\n' "$STAGE"
if sudo test -e "$STAGE/nvidia_rs.ko"; then
    echo 'A staged module already exists; refusing to overwrite its rollback backup' >&2
    exit 1
fi
printf 'CHECK userspace integration\n'
sudo python3 tools/tethys-power/install.py check
sudo python3 tools/tethys-power/test_integration.py /opt/ninfer-power
cargo test -p nv-rs-core --lib gpu::pmu_pmgr::tests 2>&1 | tee tethys-pmu-tests.log
grep -q 'external_idle_policy_preserves_auto_and_forces_only_explicit_modes .* ok' tethys-pmu-tests.log
cargo test -p nv-rs-core --lib gpu::gv100_p0_boost::tests 2>&1 | tee tethys-boost-tests.log
grep -q 'gv100_gpc_telemetry_includes_135mhz_without_relaxing_other_domains .* ok' tethys-boost-tests.log
nice -n 10 make modules 2>&1 | tee "tethys-power-build-$K.log"
modinfo -F parm kernel-open/nvidia_rs.ko | grep '^idle_pstate_override:'
sudo install -d -m 0755 "$STAGE"
sudo install -m 0644 "$DEST" "$STAGE/previous.ko"
sudo install -m 0644 kernel-open/nvidia_rs.ko "$STAGE/nvidia_rs.ko"
sudo "/lib/modules/$K/build/scripts/sign-file" sha256 \
    /root/nvdriver-mok/MOK.priv /root/nvdriver-mok/MOK.der "$STAGE/nvidia_rs.ko"
test -n "$(modinfo -F signer "$STAGE/nvidia_rs.ko")"
test "$(modinfo -F vermagic "$STAGE/nvidia_rs.ko" | cut -d' ' -f1)" = "$K"
sudo install -m 0644 "$STAGE/nvidia_rs.ko" "$DEST.new"
sudo mv -f "$DEST.new" "$DEST"
if ! sudo depmod -a "$K" || ! test "$(modinfo -n nvidia_rs)" = "$DEST" || ! cmp -s "$STAGE/nvidia_rs.ko" "$DEST"; then
    sudo install -m 0644 "$STAGE/previous.ko" "$DEST"
    sudo depmod -a "$K"
    echo 'Staging verification failed; previous module restored' >&2
    exit 1
fi
sha256sum "$STAGE/nvidia_rs.ko" "$DEST" "$STAGE/previous.ko"
printf 'STAGE PASS: %s\nROLLBACK MODULE: %s/previous.ko\n' "$REV" "$STAGE"
