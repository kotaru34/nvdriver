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
