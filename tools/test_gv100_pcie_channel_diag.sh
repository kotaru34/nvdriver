#!/bin/sh
# SPDX-License-Identifier: MIT
# Host fixture: compiles the actual production diagnostic helper, no GPU.
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT HUP INT TERM
mkdir -p "$TMP/linux"
cat > "$TMP/linux/types.h" <<'MOCK'
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef uint64_t u64;
MOCK
printf '#define READ_ONCE(x) (*(const volatile __typeof__(x) *)&(x))\n' > "$TMP/linux/compiler.h"
printf '#define EINVAL 22\n#define ENOSPC 28\n' > "$TMP/linux/errno.h"
printf '#include <stdio.h>\n' > "$TMP/linux/kernel.h"
cat > "$TMP/test.c" <<'TEST'
#include <assert.h>
#include <string.h>
#include "nv_uvm_channel_diag.h"
int main(void)
{
    u32 userd[64] = {0};
    const struct nv_rs_uvm_diag_identity id = {42, 1, 64, true};
    const struct nv_rs_uvm_diag_identity shadow = {43, 2, 65, false};
    char buf[160];
    userd[0x88 / 4] = 3;
    userd[0x8c / 4] = 4;
    assert(nv_rs_uvm_diag_line(buf, sizeof(buf), 0, &id, userd, sizeof(userd), 0) > 0);
    assert(strcmp(buf, "slot=0 gen=42 rl=1 chid=64 doorbell=mmio get=3 put=4 notifier=0x0000\n") == 0);
    assert(nv_rs_uvm_diag_line(buf, sizeof(buf), 1, &shadow, userd, sizeof(userd), 0xffff) > 0);
    assert(strstr(buf, "doorbell=shadow get=3 put=4 notifier=0xffff"));
    assert(nv_rs_uvm_diag_line(buf, sizeof(buf), 0, &id, NULL, 0, 0) == -EINVAL);
    assert(nv_rs_uvm_diag_line(buf, sizeof(buf), 0, &id, userd, 0x8f, 0) == -EINVAL);
    assert(nv_rs_uvm_diag_line(buf, 3, 0, &id, userd, sizeof(userd), 0) == -ENOSPC);
    const struct nv_rs_uvm_diag_identity max = {UINT64_MAX, UINT32_MAX, UINT32_MAX, false};
    userd[0x88/4] = UINT32_MAX; userd[0x8c/4] = UINT32_MAX;
    int n = nv_rs_uvm_diag_line(buf, sizeof(buf), 255, &max, userd, sizeof(userd), 0xffff);
    assert(n > 0 && n * NV_RS_UVM_DIAG_MAX_ROWS + 128 < 4096);
    printf("PASS: MMIO/shadow, notifier, bounds, truncation, max row %d bytes\n", n);
    return 0;
}
TEST
${CC:-cc} -std=gnu11 -Wall -Wextra -Werror -I "$TMP" \
    -I "$ROOT/kernel-open/uvm_bridge" "$TMP/test.c" -o "$TMP/test"
"$TMP/test"
