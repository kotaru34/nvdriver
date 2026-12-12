#!/usr/bin/env bash
# Build, test, sign and stage for the next cold boot. No unload/live replacement.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
export PATH="$HOME/.cargo/bin:$PATH"
K="$(uname -r)"
REV="$(git rev-parse HEAD)"
STAGE="/opt/nvdriver/tethys-power-$REV/$K"
DEST="/lib/modules/$K/updates/nvdriver/nvidia_rs.ko"
test -z "$(git status --porcelain --untracked-files=no)"
test -f "$DEST"
test -x "/lib/modules/$K/build/scripts/sign-file"
sudo mokutil --test-key /root/nvdriver-mok/MOK.der
sudo test ! -e "$STAGE/nvidia_rs.ko"
sudo python3 tools/tethys-power/install.py check
sudo python3 tools/tethys-power/test_integration.py /opt/ninfer-power
cargo test -p nv-rs-core --lib gpu::pmu_pmgr::tests
cargo test -p nv-rs-core --lib gpu::gv100_p0_boost::tests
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
sudo depmod -a "$K"
test "$(modinfo -n nvidia_rs)" = "$DEST"
sha256sum "$STAGE/nvidia_rs.ko" "$DEST" "$STAGE/previous.ko"
printf 'STAGE PASS: %s\nROLLBACK MODULE: %s/previous.ko\n' "$REV" "$STAGE"
