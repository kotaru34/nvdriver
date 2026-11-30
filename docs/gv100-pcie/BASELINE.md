# GV100 PCIe hardware baseline — 2026-11-30

This is a sanitized record of actual operator-supplied console output from a single physical card. It is not a general compatibility claim. Time stamps and host-specific identifiers are omitted. No firmware, proprietary objects, private keys or raw host logs are distributed.

## Tested configuration

- Upstream exact base: `4472b75ccd698fb96b6a3077d283e5a18cd63610`.
- Tesla V100 PCIe 32 GB (GV100GL), PCI ID 10de:1db6, subsystem 10de:124a, revision a1, guest BDF 0000:01:00.0, VBIOS 88.00.7E.00.03 (reported during initial audit).
- Ubuntu 24.04.4 LTS, x86-64, kernel 6.8.0-147-generic, GCC 13.3, Rust 1.100.0, kernel IBT disabled. OVMF Secure Boot enabled, lockdown integrity. Proxmox/KVM with single GPU PCIe passthrough. Stock driver prebuilt Ubuntu server modules, not DKMS.
- NVIDIA userspace and stock kernel modules 580.178.04; CUDA toolkit 12.9 (nvcc 12.9.86), reported driver API 13.0. No stock package replacement.
- NInfer v0.21.0-tethys normally runs on this card; it and its NVML helper/power proxy were stopped for hardware smoke tests.

## Verified results

| Test | Stock | Rust + stock UVM bridge |
|---|---|---|
| PCI binding | PASS | PASS |
| Signed module load with Secure Boot | PASS | PASS |
| NVML enumeration | PASS | PASS (partial NVML implementation) |
| CUDA Driver API, device count/name/SM 7.0 | PASS in normal usage | PASS (explicit API calls) |
| Explicit allocation/copies/kernel/sync/result/free | PASS in normal usage | PASS (32 ints, one block of 32 threads) |
| Managed allocation variant of same smoke | PASS on stock with idle GPU | HANG |
| Power cap reported | 250 W | 300 W (SXM2 hardcoded) |
| Power reading | stock telemetry | fallback estimate observed |
| Recovery | stock restored | normal guest reboot after UVM hang did not restore SSH; full VM Stop → Start restored stock driver and NInfer |

The Rust CUDA API test returned 31.7325439453125 GiB and compute capability 7.0. The explicit test printed PASS for device selection, allocation, H2D, execution, D2H and CPU verification (output element i = 2*i+1). The managed variant changed only cudaMalloc to cudaMallocManaged (128 bytes requested, not 4 KiB). Original stdout was buffered; exact application-level failing call is not established. The new tests/gv100-pcie/smoke.cu adds unbuffered stderr boundaries; it is a faithful workload derivative but has not yet been compiled or run.

### Build/ABI evidence

`make modules` succeeded, main module static check reported 11/11. `make uvm-bridge` and `make modeset-bridge` compiled, but their default checker failed on Ubuntu Noble kmod 31 because its modprobe --dump-modversions cannot parse the stock module's variable records. Local fallback parser read __versions entries as little-endian u32 next, u32 crc, NUL-terminated symbol, with record bounds checked. This gave 284 stock UVM CRCs, 102 bridge CRCs; all 76 required exports/CRCs and 76 backing handlers verified. Modeset: 101 stock modeset CRCs, 253 stock DRM CRCs, 14 bridge CRCs; required nvidia_get_rm_ops CRC 0xfb08ecf0 matched; 8 backing handlers verified. Bridge checks passed. Vermagic exactly matched: 6.8.0-147-generic SMP preempt mod_unload modversions. Full upstream validate_all.sh 30/30 on this environment was NOT recorded; do not claim it.

### Firmware evidence

First RM open failed to find nvidia-rs/580.178.04/gv100.fw (ENOENT). Extracted from /usr/src/nvidia-srv-580.178.04/nvidia/nv-kernel.o_binary with upstream tools/extract_gv100_firmware.py.
- Source SHA256: 5269a23ffba19a17fe16f076463e7ad4151254659441d1711bee6c6221ff6f4b
- Pack: 85 records, 472613 bytes
- Pack SHA256: 681b0cee99790916693178bafef281d648113f6f653abb5a50ac9e43f803aecc
- Installed /lib/firmware/nvidia-rs/580.178.04/gv100.fw; after a clean reboot and same module parameters NVML enumeration and CUDA smoke passed. Firmware is generated locally only.

### UVM hang (P0)

PID of managed regression was in R state; timeout and Ctrl-C did not stop it. Another SSH session worked. /proc/PID/stack:
```
uvm_spin_loop+0xf0/0x180 [nvidia_uvm]
uvm_tracker_wait+0xbe/0x260 [nvidia_uvm]
uvm_page_table_range_vec_init+0x201/0x2a0 [nvidia_uvm]
uvm_va_range_map_rm_allocation+0x2da/0x4c0 [nvidia_uvm]
uvm_map_external_allocation_on_gpu+0x33c/0x530 [nvidia_uvm]
uvm_api_map_external_allocation+0x5d5/0x850 [nvidia_uvm]
uvm_ioctl+0x1764/0x1cf0 [nvidia_uvm]
uvm_unlocked_ioctl_entry.part.0+0x7b/0xf0 [nvidia_uvm]
uvm_unlocked_ioctl_entry+0x6b/0x90 [nvidia_uvm]
```
No panic/oops recorded in supplied tail. This is a tracker wait in external mapping/page-table setup, NOT evidence of a particular managed page fault or mutex deadlock. Hypotheses: CE push execution, mapping/coherency, semaphore release/visibility, or channel setup. Need evidence to distinguish. Stock initially returned cudaSetDevice out of memory while NInfer used 32304/32768 MiB. After stopping NInfer and helpers, 0 MiB used, identical managed test passed in full. Do not treat the OOM as a stock UVM failure. Full Stop → Start recovered stock and the normal 250 W cap; no snapshot rollback was needed.

### Power/telemetry (P0)

Rust reported GPC/SM 1290 MHz, HBM 877 MHz, ECC enabled (reported), current/default/max limit 300 W and min 150 W, GPU temp 33 C, 41.30 W power at 0% load.
```
GV100 PMU PMGR gpu=0x00000100 load=0x0 poll=0xdead ch0=0 mW ch7=0 mW
GV100 P0 boost active: GPC 555.0 -> 1290.0 MHz, XBAR 1380.0 MHz
```
Static findings on the pinned base:
- src/nvidia/kernel/pmu_bringup.rs runtime_ina3221_init scans ports 0/2 and addresses 0x40..0x43; 0xdead denotes no matching sensor discovered by that scan, not proof no physical sensor exists.
- src/nvidia/kernel/rmapi_node.rs live_power_mw fallback = min(300000, 39500 + 1800*util_pct + 600*max(temp_c-30,0)) mW. At idle/33 C gives 41300 mW, exactly observed.
- src/nvidia/src/rmapi/nvml_ctrl.rs hardcodes SXM2 policy data (300 W default/max). kernel-open/nvidia/hwmon_adapter.c also hardcodes 300000000 microwatts. src/nvidia/src/gpu/pmu_task_stack.rs contains SXM2 policy constants.
- src/nvidia/kernel/rmapi_engine.rs pmu_apply_power_control updates policy state and latches last_pmu_rpc. This function alone does not establish hardware enforcement.
- RM control errors 0x56 (NOT_SUPPORTED), 0x57 seen; SM/memory clock sample queries returned Unknown Error. Not all NVML controls are implemented.
- No proof that firmware actually raised physical power limit to 300 W; no proof of actual 250 W enforcement or complete thermal safeguards. Do not load-test or OC until verified. Reporting 250 W instead would not itself fix hardware enforcement.

## What was NOT tested

cuBLAS, tensor cores, NInfer on Rust, long-running stability, power-limit writes, real power/temperature guard, dynamic P-states, ECC error injection, HBM overclocking, other PCIe cards, other operating systems. Do not turn these into pass claims.
