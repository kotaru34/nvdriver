# GV100 lease-controlled power trial

Base: upstream c1121e078279c175d18726fef2dbaa60e727ce1a. This branch is a focused integration, not the legacy reverse-engineering branch.

## Kernel changes

- GV100 GPC NAFLL telemetry accepts NDIV 18 (135 MHz); other domains keep their old validation range.
- Root-writable idle_pstate_override: 0 = upstream automatic policy, 1 = force active, 2 = force low-power. Invalid values conservatively force active. The override is global to the module. Do not use on a multi-GPU deployment.
- Mode 2 intentionally ignores hardware activity signals. Use only after the external scheduler has drained all GPU work. All clock/voltage writes, readback, thermal and power-limit policies remain in the upstream implementation. This is not a hardware power-gating or GPU reset API.
- Dynamic V/F must be successfully initialized for 135 MHz. PCIe V100 1380 MHz (NDIV 184) is the initial validated target; 1530 MHz is an explicit upstream upper bound, not a validated PCIe operating point.
- The userspace lease helper waits for applied mode and valid GPC telemetry before acknowledging. If idle does not settle it requests active mode. If active cannot be confirmed the proxy fails closed. Stock NVIDIA continues to use the original NVML backend; saved Rust and stock modes are separate.

## Trial

Run stage.sh as the normal user from the pinned worktree. It checks the existing deployment, runs focused tests, builds with the upstream static gate, signs with the enrolled MOK, saves the previous module, then installs only the on-disk module for the next boot. It never unloads a live GPU. The original signed upstream and stock backups are not overwritten.

After a full VM poweroff/start, run boot-trial.sh as the normal user. It loads the module with conservative HBM2/PCIe options and dynamic V/F, checks three idle/wake cycles with a resident CUDA Graph, and only then patches the existing helper and proxy with backups. It starts the existing NInfer and runs the live acceptance gate through port 8080. Direct port 8081 is loopback-only and must not be used by clients that bypass lease control.

No automatic boot integration is installed by these trial scripts. Preserve the currently working cold-boot recovery path until actual hardware acceptance succeeds. Do not interpret offline tests as hardware validation.

## Rollback

Stop the proxy, helper and inference service. Restore userspace from the BACKUP path printed by install.py apply using sudo python3 tools/tethys-power/install.py restore --backup PATH. Restore the previous signed module printed by stage.sh to /lib/modules/$(uname -r)/updates/nvdriver/nvidia_rs.ko, run sudo depmod -a, then cold poweroff/start. The original stock NVIDIA configuration and its existing backup remain available. Do not force-remove a hung GPU module.

The live acceptance includes concurrent SSE streams, cancellation and return to 135 MHz. Benchmark higher clocks only after this gate passes and with explicit hardware/thermal validation; never override the driver's voltage and safety clamps.

The rollback.sh helper restores both saved userspace files and the previous signed upstream module for the next cold boot. It does not force-unload the active module.

Optional post-acceptance tuning: sudo python3 tools/tethys-power/tune.py --max-ndiv 184. An explicit --allow-above-vbios is required for 190, 196, 200 or 204. By default the old target is restored; --apply-best keeps only the best successfully observed target until reboot. The sweep is a short acceptance benchmark, not a proof of long-term stability. It stops on driver clock capping, 74 C, excessive power or changed ECC counters; it never writes voltage, HBM, power-limit or raw hardware registers.
