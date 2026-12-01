#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
OUT=target/irq-owner
mkdir -p "$OUT"
cc -std=c11 -Wall -Wextra -Werror -pthread -DNV_RS_IRQ_OWNER_FIXTURE -Itests/dma-mock -c tests/dma-mock/gpu_registry.c -o "$OUT/registry.o"
cc -std=c11 -Wall -Wextra -Werror -Itests/irq-mock -c tests/irq-mock/owned.c -o "$OUT/irq.o"
RUSTC=${RUSTC:-$HOME/.cargo/bin/rustc}
"$RUSTC" --edition=2021 --crate-name nv_rs_abi --crate-type=rlib src/common/abi/src/lib.rs -o "$OUT/libnv_rs_abi.rlib"
"$RUSTC" --edition=2021 --crate-name nv_rs_core --crate-type=rlib src/nvidia/src/lib.rs --extern nv_rs_abi="$OUT/libnv_rs_abi.rlib" -o "$OUT/libnv_rs_core.rlib"
"$RUSTC" --edition=2021 --cfg nv_rs_irq_owner_fixture --test tests/dma-mock/gpu_registry.rs --extern nv_rs_abi="$OUT/libnv_rs_abi.rlib" --extern nv_rs_core="$OUT/libnv_rs_core.rlib" -L dependency="$OUT" -C link-arg="$OUT/registry.o" -C link-arg="$OUT/irq.o" -C link-arg=-lpthread -o "$OUT/test"
"$OUT/test" --test-threads=1 "${1:-checked_irq_owner}"
