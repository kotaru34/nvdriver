#!/bin/sh
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
OUT="$ROOT/target/vm"
FS="$OUT/root"
mkdir -p "$FS/bin" "$FS/dev" "$FS/proc" "$FS/sys" "$FS/tmp"
cp /usr/bin/busybox "$FS/bin/busybox"
cp "$ROOT/target/vm-module/nv_rs_edu_test.ko" "$FS/test.ko"
cp "$ROOT/target/vm-module/rmapi_user_test" "$FS/rmapi_test"
sudo -n cat "/boot/vmlinuz-$(uname -r)" > "$OUT/vmlinuz"
if [ ! -e "$FS/dev/console" ]; then sudo -n mknod "$FS/dev/console" c 5 1; fi
cp "$ROOT/tools/vm/edu_init.sh" "$FS/init"
chmod +x "$FS/init"
(cd "$FS" && find . -print0 | cpio --null -o -H newc 2>/dev/null | gzip -n -1 > "$OUT/initramfs.cpio.gz")
