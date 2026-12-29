#!/usr/bin/env bash
# Update only the already-installed guard; no driver reload or inference restart.
set -Eeuo pipefail
cd "$(dirname "$(readlink -f "$0")")"
D=/usr/local/libexec/tethys-nvdriver
OLD=3902db3ca3686692a63462e0ff23bff389f4395e1979f255296cdd4833e9eda0
TIMER=tethys-power-guard.timer
SERVICE=tethys-power-guard.service
sudo -v
sudo test -f "$D/power-guard.py"
python3 -B -c 'from pathlib import Path; p=Path("power-guard.py"); compile(p.read_bytes(), str(p), "exec")'
python3 -B test-power-guard.py
if sudo cmp -s power-guard.py "$D/power-guard.py"; then
    echo 'POWER GUARD RECOVERY ALREADY INSTALLED'
    exit 0
fi
read -r installed _ < <(sudo sha256sum "$D/power-guard.py")
if [[ "$installed" != "$OLD" ]]; then
    echo "Installed guard differs from accepted 139ccede baseline ($installed); refusing overwrite." >&2
    exit 1
fi
systemctl is-active --quiet "$TIMER" || {
    echo 'Existing guard timer is not active; refusing ambiguous maintenance state.' >&2
    exit 1
}
backup="$(sudo mktemp -d /var/backups/tethys-power-guard-recovery.XXXXXXXX)"
sudo chmod 0700 "$backup"
sudo cp -a "$D/power-guard.py" "$backup/power-guard.py"
replaced=no
finish() {
    rc=$?
    trap - EXIT
    if [[ "$rc" != 0 && "$replaced" == yes ]]; then
        sudo install -o root -g root -m 0644 "$backup/power-guard.py" "$D/power-guard.py.restore.$$"
        sudo mv -T "$D/power-guard.py.restore.$$" "$D/power-guard.py"
    fi
    sudo rm -f "$D/power-guard.py.new.$$"
    sudo systemctl start "$TIMER" || rc=1
    exit "$rc"
}
trap finish EXIT
sudo systemctl stop "$TIMER"
# If the old guard is stopping a live engine, let it finish; never kill the
# oneshot halfway through a safety action or replace its script under it.
for ((i=0; i<250; i++)); do
    state=$(systemctl show -p ActiveState --value "$SERVICE")
    [[ "$state" == inactive || "$state" == failed ]] && break
    sleep 1
done
[[ "$state" == inactive || "$state" == failed ]] || {
    echo 'Guard invocation did not settle; no files changed.' >&2
    exit 1
}
read -r current _ < <(sudo sha256sum "$D/power-guard.py")
[[ "$current" == "$OLD" ]] || { echo 'Guard changed during upgrade.' >&2; exit 1; }
sudo install -o root -g root -m 0644 power-guard.py "$D/power-guard.py.new.$$"
sudo mv -T "$D/power-guard.py.new.$$" "$D/power-guard.py"
replaced=yes
sudo cmp power-guard.py "$D/power-guard.py"
sudo systemctl start "$TIMER"
systemctl is-active --quiet "$TIMER"
if ! command -v gdb >/dev/null; then
    echo 'WARNING: gdb is not installed; incident capture will retain other evidence.'
fi
echo "POWER GUARD RECOVERY INSTALL PASS; rollback: $backup/power-guard.py"
