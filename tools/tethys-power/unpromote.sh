#!/usr/bin/env bash
# Remove only the new persistent boot integration. Keep the accepted module and helper.
set -euo pipefail
test "$(id -u)" = 0 || { echo 'Run as root' >&2; exit 1; }
BACKUP=/var/backups/tethys-nvdriver-promotion-16068e732f9b127389f4f6cb6db61a5a31e54533
SYS=/etc/systemd/system
test -f "$BACKUP/enabled.tsv"
if [[ "${1:-}" != --keep-running ]]; then
    systemctl stop ninfer-power-proxy.service ninfer-nvml-helper.service ninfer.service
fi
systemctl disable tethys-nvdriver.service 2>/dev/null || true
# Stop the oneshot only when the stack has been stopped; it has no unload action.
if [[ "${1:-}" != --keep-running ]]; then
    systemctl stop tethys-nvdriver.service 2>/dev/null || true
fi
while IFS=$'\t' read -r unit state; do
    case "$unit" in ninfer.service|ninfer-nvml-helper.service|ninfer-power-proxy.service) ;; *) exit 1;; esac
    rm -f "$SYS/$unit.d/zzz-tethys-driver-required.conf"
    case "$state" in enabled) systemctl enable "$unit";; disabled) systemctl disable "$unit";; *) exit 1;; esac
done < "$BACKUP/enabled.tsv"
rm -f "$SYS/tethys-nvdriver.service" /etc/tethys-nvdriver/accepted.conf
rm -f /usr/local/libexec/tethys-nvdriver/{boot-service.sh,bind-dev-nodes.sh}
rmdir /etc/tethys-nvdriver /usr/local/libexec/tethys-nvdriver 2>/dev/null || true
systemctl daemon-reload
echo 'BOOT INTEGRATION REMOVED. Accepted module and helper retained; no GPU unload.'
