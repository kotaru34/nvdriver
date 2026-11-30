# UVM-01 — isolated compile-only bridge gate

C008 adds tools/gv100_pcie_bridge_compile.sh. It copies only Kbuild, uvm_bridge.c, nv_uvm_abi.h and nv_uvm_channel_diag.h to a disposable directory and invokes the selected installed Linux kernel build system. It records kernel release and source hashes; cleanup removes only the temporary directory. No root, module load/unload, signing, install, stock driver modification, CUDA or GPU open. Use trusted headers and normal build tools.

Default mode, on the target Ubuntu guest or matching offline build environment:

    sh tools/gv100_pcie_bridge_compile.sh

Optional explicit kernel build path:

    sh tools/gv100_pcie_bridge_compile.sh /lib/modules/$(uname -r)/build

This compiles the entire actual C translation unit (uvm_bridge.o) and checks that the diagnostic module parameter exists in its symbol table. It does NOT perform module linking/modpost or prove CRC parity. It bypasses the repository Makefile's dependency on rebuilding the Rust main module; does not execute validate_all.sh.

Optional full standalone bridge module build, only if a trusted, matching main Module.symvers is already available from the exact reviewed main module and same kernel configuration:

    sh tools/gv100_pcie_bridge_compile.sh /lib/modules/$(uname -r)/build /path/to/Module.symvers

This copies that symbol table, runs strict modpost, checks 76 nvUvmInterface exports and presence of debug_channel_snapshot in modinfo, and reports vermagic. No synthetic symbols or warning bypass permitted for actual driver validation. It does not prove that the provided symbol table belongs to a real matching main binary; operator must establish that provenance. Full stock/bridge CRC comparison, reviewed build artifacts, signing, physical gates remain separate. Script removes the temporary .ko even on success: validation only, not installation. No hardware run is authorized.

Local C008 script tests use a synthetic C fixture with the actual C007 getter and helper on real Linux 6.12 headers. The full standalone build mode test additionally uses a synthetic provider and 76 synthetic exports; these are tests of the build tool only, not NVIDIA driver parity. Actual bridge compilation is still pending.

## C009: target C compile result and combined ABI mode

Actual C008 source compiled on target Ubuntu 6.8.0-147-generic, 76 existing missing-prototype warnings, no errors; diagnostic parameter present. See checkpoints/C009.md for exact hashes. No need to repeat object-only now.

If the exact trusted main build artifacts survive, use:

    sh tools/gv100_pcie_bridge_compile.sh /lib/modules/$(uname -r)/build kernel-open/Module.symvers --verify-abi

The main table must be accompanied by nvidia_rs.ko and nvidia/nv-rust.o_binary in its directory layout. This checks stock versions and generated UTS_RELEASE versus stock vermagic, exact vermagic equality of stock/main/bridge, then runs the existing strict UVM checker in temporary tree. It does not independently establish provenance of main artifacts/table, signature trust, semantic parity or load safety. Output includes Kbuild release and generated UTS_RELEASE, which can differ. Temporary module and report removed. No sudo, no load or install, no automatic rebuild of main. Missing artifact means stop, not bypass. Synthetic Kbuild integration test and deliberate CRC mismatch test passed as expected; target full link/ABI not yet tested.

## C010: missing main artifact and provider binary checks

Target generated UTS_RELEASE matches 6.8.0-147-generic; C009 stopped because the old main Module.symvers was missing or empty. The successful target C object compile remains accepted. A clean detached worktree at the reviewed commit is preferred for a fresh main build; use the upstream make modules target only (compile + static check), then the integrated --verify-abi command. Use already-installed Rust 1.100.0 and x86_64-unknown-none, lower CPU priority and limited parallelism. LTO still consumes RAM; defer if insufficient headroom. No package install, no root, no module load. Retain generated main artifacts locally, not in Git.

The UVM checker additionally validates actual native x86-64 provider export and CRC labels/values against the sidecar tables. Unknown/stripped provider layouts fail closed. C010 synthetic Kbuild fixture passed eight checks; one-byte modification in main binary alone failed the new check even though old checks passed. Real target main/bridge tests still pending.
