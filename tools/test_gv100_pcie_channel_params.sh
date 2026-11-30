#!/bin/sh
# SPDX-License-Identifier: MIT
# Compile the production input guard, without GPU or kernel dependencies.
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
TMP=$(mktemp -d)
trap 'rm -rf -- "$TMP"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM HUP
mkdir -p "$TMP/linux"
cat > "$TMP/linux/types.h" <<'MOCK'
#include <stdbool.h>
#include <stdint.h>
typedef uint32_t u32;
MOCK
cat > "$TMP/test.c" <<'TEST'
#include <assert.h>
#include <stdio.h>
#include "nv_uvm_channel_params.h"
int main(void)
{
    const u32 counts[] = {0, 1, 3, 1024, UINT32_MAX};
    const u32 locations[] = {0, 1, 2, 3, UINT32_MAX};
    unsigned int n = 0;
    for (unsigned int i = 0; i < 5; i++)
        for (unsigned int j = 0; j < 5; j++)
            for (unsigned int k = 0; k < 5; k++) {
                bool expected = i != 0 && j < 3 && k < 3;
                assert(nv_rs_uvm_channel_params_valid(counts[i], locations[j], locations[k]) == expected);
                n++;
            }
    printf("PASS: %u channel parameter guard cases (not allocation or placement tests)\n", n);
    return 0;
}
TEST
${CC:-cc} -std=gnu11 -Wall -Wextra -Werror -I "$TMP" \
    -I "$ROOT/kernel-open/uvm_bridge" "$TMP/test.c" -o "$TMP/test"
"$TMP/test"
