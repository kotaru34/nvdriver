#!/usr/bin/env bash
# No driver reload, no NInfer restart, no GPU clock changes by installer.
set -Eeuo pipefail
cd "$(git rev-parse --show-toplevel)"
T=tools/tethys-power
D=/usr/local/libexec/tethys-nvdriver
S=/etc/systemd/system
sudo -v
sudo test -d "$D"
sudo cmp "$T/boot-service-hbm.sh" "$D/boot-service.sh"
sudo cmp "$T/rust_clock_backend.py" /opt/ninfer-power/rust_clock_backend.py
for u in tethys-nvdriver ninfer ninfer-nvml-helper ninfer-power-proxy; do
    systemctl is-active --quiet "$u.service"
done
test "$(cat /sys/module/nvidia_rs/parameters/v100_hbm_ndiv)" = 82
test "$(cat /sys/module/nvidia_rs/parameters/v100_p0_gpc_ndiv)" = 204
# Earlier root-run trials may have left root-owned __pycache__ directories.
# Compile in memory and isolate import caches without modifying ownership.
python3 -B -c 'import pathlib, sys; p=pathlib.Path(sys.argv[1]); compile(p.read_bytes(), str(p), "exec")' "$T/power-guard.py"
python3 -B "$T/test-power-guard.py"
for path in "$D/power-guard.py" "$S/tethys-power-guard.service" "$S/tethys-power-guard.timer"; do
    if sudo test -e "$path"; then echo "Already exists: $path" >&2; exit 1; fi
done
undo() {
    rc=$?
    trap - ERR
    sudo systemctl disable --now tethys-power-guard.timer || true
    sudo systemctl stop tethys-power-guard.service || true
    sudo rm -f "$D/power-guard.py" "$S/tethys-power-guard.service" "$S/tethys-power-guard.timer"
    sudo systemctl daemon-reload
    exit "$rc"
}
trap undo ERR
sudo install -o root -g root -m 0644 "$T/power-guard.py" "$D/power-guard.py"
sudo install -o root -g root -m 0644 "$T/tethys-power-guard.service" "$S/tethys-power-guard.service"
sudo install -o root -g root -m 0644 "$T/tethys-power-guard.timer" "$S/tethys-power-guard.timer"
sudo systemctl daemon-reload
sudo systemd-analyze verify "$S/tethys-power-guard.service" "$S/tethys-power-guard.timer"
sudo systemctl enable --now tethys-power-guard.timer
systemctl is-active --quiet tethys-power-guard.timer
systemctl is-enabled --quiet tethys-power-guard.timer
trap - ERR
echo 'POWER GUARD INSTALL PASS'
