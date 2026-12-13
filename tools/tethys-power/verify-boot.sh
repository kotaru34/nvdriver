#!/usr/bin/env bash
# Verify persistent services, exact clock profile and a new uncached inference run.
set -Eeuo pipefail
trap 'rc=$?; echo "BOOT ACCEPTANCE FAILED: line $LINENO exit $rc: $BASH_COMMAND" >&2' ERR
cd "$(git rev-parse --show-toplevel)"
sudo -v
for unit in tethys-nvdriver.service ninfer.service ninfer-nvml-helper.service ninfer-power-proxy.service; do
    systemctl is-enabled --quiet "$unit"
    systemctl is-active --quiet "$unit"
done
sudo journalctl -b -u tethys-nvdriver.service --no-pager -n 25
test "$(cat /sys/module/nvidia_rs/parameters/v100_p0_gpc_ndiv)" = 204
test "$(cat /sys/module/nvidia_rs/parameters/idle_pstate_gpc_khz)" = 135000
report="tethys-power-boot-$(date +%Y%m%d-%H%M%S).json"
sudo python3 - <<'PY' | tee "$report"
import sys
import uuid
sys.path.insert(0, "tools/tethys-power")
import acceptance as a
original = a.req
def uncached(path, data=None, timeout=30):
    if path == "/v1/chat/completions" and data:
        data["messages"][0]["content"] = str(uuid.uuid4()) + "\n" + data["messages"][0]["content"]
    return original(path, data, timeout)
a.req = uncached
a.main()
PY
python3 - "$report" <<'PY'
import json
import sys
with open(sys.argv[1]) as f:
    data = json.load(f)
assert data["status"] == "PASS"
c = data["concurrent"]
assert c["max_leases"] == 2
assert c["active_clock_min_mhz"] == c["active_clock_max_mhz"] == 1530
for r in c["responses"]:
    assert r["timings"]["cache_n"] == 0
    assert r["timings"]["prompt_n"] >= 2000
for key in ("idle_before", "idle_after", "idle_after_cancel"):
    d = data[key]
    assert d["pstate"] == "P8" and d["gpc_mhz"] == 135 and d["ecc_uncorrected"] == "0"
print("PERSISTENT BOOT PASS: 135/1530 MHz, uncached prefill, concurrent decode, cancellation")
PY
echo "EVIDENCE: $report"
