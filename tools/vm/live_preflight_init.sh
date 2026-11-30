#!/bin/busybox sh
# SPDX-License-Identifier: MIT
# This init never loads a module. Only the disposable guest is powered off.
set -eu
export PATH=/usr/sbin:/usr/bin:/bin
/bin/busybox mount -t proc proc /proc
/bin/busybox mount -t sysfs sysfs /sys
/bin/busybox mount -t devtmpfs devtmpfs /dev
rc=0
/usr/bin/python3 -I -S /work/tools/gv100_pcie_live_preflight.py >/tmp/preflight.json 2>/tmp/preflight.err || rc=$?
echo NV_RS_PREFLIGHT_BEGIN
/bin/busybox cat /tmp/preflight.json
echo "NV_RS_PREFLIGHT_END $rc"
/bin/busybox cat /tmp/preflight.err
/bin/busybox poweroff -f
