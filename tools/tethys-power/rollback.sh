#!/usr/bin/env bash
# Restore the previously signed upstream module and the exact pre-trial helper configuration.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
K="$(uname -r)"
STAGE="/opt/nvdriver/tethys-power-$(git rev-parse HEAD)/$K"
DEST="/lib/modules/$K/updates/nvdriver/nvidia_rs.ko"
sudo test -f "$STAGE/previous.ko"
sudo systemctl stop ninfer-power-proxy.service ninfer-nvml-helper.service ninfer.service
if sudo test -f "$STAGE/userspace-backup/manifest.tsv"; then
    sudo python3 tools/tethys-power/install.py restore --backup "$STAGE/userspace-backup"
fi
for unit in ninfer-power-proxy.service ninfer-nvml-helper.service ninfer.service; do
    sudo rm -f "/run/systemd/system/$unit.d/zzzz-tethys-power-trial.conf"
done
sudo systemctl daemon-reload
sudo install -m 0644 "$STAGE/previous.ko" "$DEST.new"
sudo mv -f "$DEST.new" "$DEST"
sudo depmod -a "$K"
sudo cmp "$STAGE/previous.ko" "$DEST"
echo 'ROLLBACK STAGED. Cold poweroff/start the VM; do not unload the live module.'
