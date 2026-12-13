#!/usr/bin/env bash
# Promote the accepted module; never rebuild, unload, or restart the live stack.
set -Eeuo pipefail
trap 'rc=$?; echo "PROMOTION FAILED: line $LINENO exit $rc: $BASH_COMMAND" >&2' ERR
cd "$(git rev-parse --show-toplevel)"
TOOLS="$(pwd)/tools/tethys-power"
MODULE_REV=16068e732f9b127389f4f6cb6db61a5a31e54533
K="$(uname -r)"
STAGE="/opt/nvdriver/tethys-power-$MODULE_REV/$K"
DEST="/lib/modules/$K/updates/nvdriver/nvidia_rs.ko"
BACKUP="/var/backups/tethys-nvdriver-promotion-$MODULE_REV"
SYS=/etc/systemd/system
UNITS=(ninfer.service ninfer-nvml-helper.service ninfer-power-proxy.service)
sudo -v
test "$K" = 6.8.0-147-generic
sudo test -f "$STAGE/userspace-backup/manifest.tsv"
sudo test -f "$STAGE/previous.ko"
sudo cmp "$STAGE/nvidia_rs.ko" "$DEST"
test "$(modinfo -n nvidia_rs)" = "$DEST"
test -n "$(modinfo -F signer "$DEST")"
test "$(cat /sys/module/nvidia_rs/parameters/v100_p0_gpc_ndiv)" = 204
test "$(cat /sys/module/nvidia_rs/parameters/idle_pstate_gpc_khz)" = 135000
test "$(readlink -f /sys/bus/pci/devices/0000:01:00.0/driver)" = /sys/bus/pci/drivers/nvidia_rs
for unit in "${UNITS[@]}"; do
    systemctl is-active --quiet "$unit"
done
# Evidence must match the accepted live profile, not merely contain a PASS string.
python3 - <<'PY'
import json
from pathlib import Path
for name, mhz in [('tethys-power-live-acceptance.json',1380),
                  ('tethys-power-1530-uncached.json',1530)]:
    data=json.loads(Path(name).read_text())
    assert data['status']=='PASS'
    c=data['concurrent']
    assert c['max_leases']==2 and c['active_clock_min_mhz']==mhz and c['active_clock_max_mhz']==mhz
    for key in ('idle_before','idle_after','idle_after_cancel'):
        d=data[key]
        assert d['pstate']=='P8' and d['gpc_mhz']==135 and d['ecc_uncorrected']=='0'
    if mhz==1530:
        assert all(r['timings']['cache_n']==0 and r['timings']['prompt_n']>=2000 for r in c['responses'])
print('ACCEPTANCE EVIDENCE PASS')
PY
# Confirm exact existing userspace integration, and preserve the original trial files.
sudo cmp "$TOOLS/rust_clock_backend.py" /opt/ninfer-power/rust_clock_backend.py
sudo python3 "$TOOLS/install.py" check
sudo test -f "$SYS/ninfer.service.d/zz-tethys-power-backend.conf"
sudo test -f "$SYS/ninfer-nvml-helper.service.d/zz-tethys-power-backend.conf"
sudo grep -Fxq manual /var/lib/ninfer-power/mode-rust || {
    # The controller defaults to manual if the file is absent. Never overwrite AUTO.
    if sudo test -e /var/lib/ninfer-power/mode-rust; then
        echo 'Rust helper not in manual mode; refusing promotion' >&2
        exit 1
    fi
}
bash -n "$TOOLS/boot-service.sh"
bash -n "$TOOLS/unpromote.sh"
# Do not overwrite any existing persistent deployment.
for path in /etc/tethys-nvdriver /usr/local/libexec/tethys-nvdriver \
    "$SYS/tethys-nvdriver.service" "$BACKUP"; do
    if sudo test -e "$path"; then echo "Already exists: $path" >&2; exit 1; fi
done
for unit in "${UNITS[@]}"; do
    if sudo test -e "$SYS/$unit.d/zzz-tethys-driver-required.conf"; then
        echo "Existing driver dependency for $unit" >&2; exit 1
    fi
done
# Store the exact pre-promotion enable state. No changes to the running services.
enable_states=""
unit_paths=()
for unit in "${UNITS[@]}"; do
    state="$(systemctl is-enabled "$unit" 2>/dev/null || true)"
    case "$state" in enabled|disabled) ;; *) echo "Unexpected enable state $unit: $state" >&2; exit 1;; esac
    enable_states+="$(printf '%s\t%s' "$unit" "$state")"
sudo install -m 0644 "$TOOLS/unpromote.sh" "$BACKUP/unpromote.sh"
# The backup script can undo partial writes if validation/enable fails.
rollback_on_error() {
    rc=$?
    trap - ERR
    echo "Promotion failed; restoring boot-only configuration" >&2
    sudo bash "$BACKUP/unpromote.sh" --keep-running || echo 'Automatic configuration rollback failed; inspect before reboot' >&2
    exit "$rc"
}
trap rollback_on_error ERR
sudo install -d -m 0755 /etc/tethys-nvdriver /usr/local/libexec/tethys-nvdriver
hash="$(sha256sum "$DEST" | awk '{print $1}')"
printf 'ACCEPTED_KERNEL=%s\nACCEPTED_SHA256=%s\n' "$K" "$hash" | sudo tee /etc/tethys-nvdriver/accepted.conf >/dev/null
sudo chmod 0644 /etc/tethys-nvdriver/accepted.conf
sudo install -o root -g root -m 0755 "$TOOLS/boot-service.sh" /usr/local/libexec/tethys-nvdriver/boot-service.sh
sudo install -o root -g root -m 0755 tools/bind_dev_nodes.sh /usr/local/libexec/tethys-nvdriver/bind-dev-nodes.sh
sudo install -o root -g root -m 0644 "$TOOLS/tethys-nvdriver.service" "$SYS/tethys-nvdriver.service"
for unit in "${UNITS[@]}"; do
    sudo install -d "$SYS/$unit.d"
    printf '[Unit]\nRequires=tethys-nvdriver.service\nAfter=tethys-nvdriver.service\n' |
        sudo tee "$SYS/$unit.d/zzz-tethys-driver-required.conf" >/dev/null
done
# Keep the existing service ordering; the proxy must also require both backends.
printf 'Requires=ninfer.service ninfer-nvml-helper.service\nAfter=ninfer.service ninfer-nvml-helper.service\n' |
    sudo tee -a "$SYS/ninfer-power-proxy.service.d/zzz-tethys-driver-required.conf" >/dev/null
sudo systemctl daemon-reload
sudo systemd-analyze verify "$SYS/tethys-nvdriver.service" "${unit_paths[@]}"
sudo systemctl enable tethys-nvdriver.service "${UNITS[@]}"
for unit in tethys-nvdriver.service "${UNITS[@]}"; do
    systemctl is-enabled --quiet "$unit"
done
trap - ERR
echo "PROMOTION PASS: persistent boot installed; current services unchanged"
echo "MODULE REV: $MODULE_REV"
echo "BOOT BACKUP: $BACKUP"
echo 'Cold poweroff/start the VM before exercising the new boot service.'
\n'
    fragment="$(systemctl show -p FragmentPath --value "$unit")"
    test -f "$fragment"
    unit_paths+=("$fragment")
done
sudo install -d -m 0700 "$BACKUP"
printf '%s' "$enable_states" | sudo tee "$BACKUP/enabled.tsv" >/dev/null
sudo install -m 0644 "$TOOLS/unpromote.sh" "$BACKUP/unpromote.sh"
# The backup script can undo partial writes if validation/enable fails.
rollback_on_error() {
    rc=$?
    trap - ERR
    echo "Promotion failed; restoring boot-only configuration" >&2
    sudo bash "$BACKUP/unpromote.sh" --keep-running || echo 'Automatic configuration rollback failed; inspect before reboot' >&2
    exit "$rc"
}
trap rollback_on_error ERR
sudo install -d -m 0755 /etc/tethys-nvdriver /usr/local/libexec/tethys-nvdriver
hash="$(sha256sum "$DEST" | awk '{print $1}')"
printf 'ACCEPTED_KERNEL=%s\nACCEPTED_SHA256=%s\n' "$K" "$hash" | sudo tee /etc/tethys-nvdriver/accepted.conf >/dev/null
sudo chmod 0644 /etc/tethys-nvdriver/accepted.conf
sudo install -o root -g root -m 0755 "$TOOLS/boot-service.sh" /usr/local/libexec/tethys-nvdriver/boot-service.sh
sudo install -o root -g root -m 0755 tools/bind_dev_nodes.sh /usr/local/libexec/tethys-nvdriver/bind-dev-nodes.sh
sudo install -o root -g root -m 0644 "$TOOLS/tethys-nvdriver.service" "$SYS/tethys-nvdriver.service"
for unit in "${UNITS[@]}"; do
    sudo install -d "$SYS/$unit.d"
    printf '[Unit]\nRequires=tethys-nvdriver.service\nAfter=tethys-nvdriver.service\n' |
        sudo tee "$SYS/$unit.d/zzz-tethys-driver-required.conf" >/dev/null
done
# Keep the existing service ordering; the proxy must also require both backends.
printf 'Requires=ninfer.service ninfer-nvml-helper.service\nAfter=ninfer.service ninfer-nvml-helper.service\n' |
    sudo tee -a "$SYS/ninfer-power-proxy.service.d/zzz-tethys-driver-required.conf" >/dev/null
sudo systemctl daemon-reload
sudo systemd-analyze verify tethys-nvdriver.service "${UNITS[@]}"
sudo systemctl enable tethys-nvdriver.service "${UNITS[@]}"
for unit in tethys-nvdriver.service "${UNITS[@]}"; do
    systemctl is-enabled --quiet "$unit"
done
trap - ERR
echo "PROMOTION PASS: persistent boot installed; current services unchanged"
echo "MODULE REV: $MODULE_REV"
echo "BOOT BACKUP: $BACKUP"
echo 'Cold poweroff/start the VM before exercising the new boot service.'
