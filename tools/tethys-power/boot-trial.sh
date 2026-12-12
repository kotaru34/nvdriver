#!/usr/bin/env bash
# Run only after a full VM poweroff/start. All tests are hard gates.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
for unit in ninfer-power-proxy.service ninfer-nvml-helper.service ninfer.service; do
    if systemctl is-active --quiet "$unit"; then
        echo "Stop $unit before the trial" >&2
        exit 1
    fi
done
if grep -Eq '^(nvidia|nvidia_uvm|nvidia_drm|nouveau) ' /proc/modules; then
    echo 'Stock driver loaded; refusing trial' >&2
    exit 1
fi
if grep -q '^nvidia_rs ' /proc/modules; then
    echo 'nvidia_rs already loaded; start from cold VM' >&2
    exit 1
fi
sudo modprobe nvidia_rs \
  pci_target=0000:01:00.0 runtime_engines=1 driver_version=580.178.04 gsp_abi=580 \
  compat_chardev_major=1 uvm_sysfs_compat=1 \
  v100_hbm_ndiv=0 v100_p0_gpc_ndiv=184 v100_pmu_volt=1 \
  idle_pstate=1 idle_pstate_override=1 idle_pstate_gpc_khz=135000 idle_pstate_delay_s=1 \
  enable_resizable_bar=0 nvlink=0 force_p2p=0 disable_ecc=0
sudo bash tools/bind_dev_nodes.sh --bind
sudo python3 tools/tethys-power/rust_clock_backend.py prepare
python3 tools/tethys-power/resident_test.py
STAGE="/opt/nvdriver/tethys-power-$(git rev-parse HEAD)/$(uname -r)"
sudo python3 tools/tethys-power/install.py apply --backup "$STAGE/userspace-backup"
# Do not install an automatic restart loop during first hardware acceptance.
for unit in ninfer-power-proxy.service ninfer-nvml-helper.service ninfer.service; do
    sudo install -d "/run/systemd/system/$unit.d"
    printf '[Service]\nRestart=no\n' | sudo tee "/run/systemd/system/$unit.d/zzzz-tethys-power-trial.conf" >/dev/null
done
sudo systemctl daemon-reload
sudo systemctl unmask --runtime ninfer-power-proxy.service ninfer-nvml-helper.service
sudo systemctl start --no-block ninfer-power-proxy.service
printf 'RESIDENT GATE PASS; starting NInfer for live acceptance\n'
sudo python3 tools/tethys-power/acceptance.py | tee tethys-power-live-acceptance.json
