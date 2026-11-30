#!/bin/busybox sh
# SPDX-License-Identifier: MIT
# Only the disposable nested guest executes this init.
set -eu
export PATH=/usr/sbin:/usr/bin:/bin
/bin/busybox mount -t proc proc /proc
/bin/busybox mount -t sysfs sysfs /sys
/bin/busybox mount -t devtmpfs devtmpfs /dev
/bin/busybox mount -t securityfs -o ro securityfs /sys/kernel/security || echo NV_RS_SECURITYFS_MOUNT_FAILED
/bin/busybox mkdir -p /work/reports
/usr/bin/python3 -I -S /work/tools/live_guest.py || echo NV_RS_LIVE_GUEST_FAILED
/bin/busybox poweroff -f
