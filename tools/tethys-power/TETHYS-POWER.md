# Tethys GPU power profile / NVDRIVER

Accepted 2026-12-13 on bs-tethys-core, dedicated Tesla V100 PCIe 32 GB.
Kernel 6.8.0-147-generic, NVIDIA userspace 580.178.04, signed Rust module
16068e732f9b127389f4f6cb6db61a5a31e54533. NInfer 0.25.0-tethys.
Boot profile commit f7ad7ffb502e61bed286f181b9fc869dbff2e3eb.

## Profile
- GPC: 135 MHz idle, 1530 MHz target under load; native power/thermal derating retained.
- HBM2: 1107 MHz (NDIV 82), stock 877.5 MHz fallback, adaptive ECC backoff.
- ECC enabled; 26.519 GiB tested, 14 memory tests, 0 mismatches, 0 SBE/DBE.
- Measured read+write copy bandwidth: 635.76 -> 798.88 GB/s.
- Cold boot: PERSISTENT HBM BOOT PASS; 29.04 W at 38 C idle,
  1462–1530 MHz during inference, two concurrent uncached rounds,
  zero ECC errors, cancellation verified. Sampled peak 280.86 W / 57 C.
- Long-term stability not proven; peaks over nominal 250 W merit monitoring.

## Services
tethys-nvdriver.service initializes at stock HBM and 1380 MHz GPC, then
verifies 1530 and 1107 before NInfer. ninfer.service listens on local 8081;
ninfer-power-proxy.service exposes 8080 and uses ninfer-nvml-helper.service
for event-driven leases. Always use 8080, never direct 8081 for inference.

Independent tethys-power-guard.timer checks every ~15s, with bounded
startup grace (240s), incomplete-stack/endpoint grace (15s), and stuck
zero-lease idle grace (120s). The guard now also reads NInfer's published
`/v1/load` counters and selected aggregate `/metrics` counters. A disconnected
HTTP client can release its lease while the current GPU chunk is still
executing; verified active clocks stay active while backend work advances.
A continuously busy engine with no completed work for 300s (600s for
context materialization/replay or waiting-only work) is classified as a stall.
This is a no-progress deadline, not a total request deadline; a 512K request
may run for hours if it continues to advance.

On a confirmed stall or unavailable inference endpoints with independently
verified power state, collect evidence, stop the three units asynchronously,
and poll their actual state. After offline/empty VRAM/no CUDA clients and P8
135 MHz readback, attempt to start the proxy, which pulls in the engine and
helper. Do **not** reload the driver, reset the card, reboot the VM or change
HBM or GPC profiles. The guard checks recent kernel errors and kernel oops taint
before reopening the stack. Hard power/clock faults, unknown backend state,
retained CUDA clients, and inability to verify the GPU cause fail-closed
latching, not automatic restart. An ordinary manual offline state never
auto-starts; pause the guard for intentional stop/maintenance during recovery.

Recovery is recorded atomically under `/run/tethys-power-guard/` so a killed
oneshot cannot lose its stop/start intent. At most two start attempts per
30 minutes; a 210s stop deadline and 600s startup/readiness deadline avoid
endless loops. Successful recovery requires a one-token test via the same
8080 proxy or observed real workload progress. A synthetic probe HTTP 4xx
is reported as HTTP ready but not inference-verified, rather than restarting
an otherwise healthy service for a schema or authorization disagreement.
A timeout is not retried within that attempt. These timings are conservative
defaults, not measured 512K chunk-latency guarantees. A verified clock fault
still fails closed. A GPU/kernel/VM wedge can require human intervention.

This is a dedicated single-GPU VM, not a general GPU scheduler. Healthy
concurrent requests are not interrupted merely because another request has
disconnected. Progress is engine-wide; this does not detect every possible
per-lane starvation when other lanes continue to complete work.

## Incident evidence and known cause (2026-12-27)

Observed: the old guard logged "zero leases without verified idle" for 120s,
stopped the proxy, helper and engine, then verified P8 with no allocated VRAM.
NInfer logged a stationary prefill and ignored SIGTERM for 90s; systemd
issued SIGKILL. The guard intentionally never restarted anything before this
change. The proxy closes its Unix lease on HTTP handler cancellation while
the engine only observes request cancellation at completed scheduler units.
This mismatch explains how the fail-closed stop occurs; it is not proof of
why the CUDA call wedged, nor proof that the client disconnected in this
particular request.

The 2026-12-21 hang's earlier GDB trace was
`Forward::moe -> ExpertStream::enqueue -> cudaMemcpy2DAsync -> cuMemcpy2DAsync_v2
-> sched_yield`. The current incident had no pre-stop stack capture, so the
same underlying GPU stall is a hypothesis, not a confirmed diagnosis.
NInfer source at 0210032 confirms the wide prefill path overlaps copy-engine
DMA with layer compute via alternating ring halves and CUDA events. A host
thread blocked inside cudaMemcpy2DAsync never returns to the worker's
exception recovery or cancellation boundary; merely changing Restart= or
HTTP read timeouts cannot fix this. The expert bank is actually allocated with
cudaHostAlloc and checked with cudaHostGetDevicePointer; the
allow-unlocked-host-memory flag is not evidence that these expert banks are
pageable. Driver DMA/event servicing, GPC/HBM stability and an engine stream
ordering/resource-lifetime problem remain distinct candidates. No C++,
kernel-driver, checkpoint, or clock change is made without a reproducer.

On the next incident, inspect root-only
`/var/log/tethys-power-guard/<UTC timestamp>/`: state (aggregate counters,
service invocation identity, lease/clock), kernel journal, memory info,
thread states, executable path, and a time-limited plain-GDB backtrace if
GDB is available. Function arguments, locals, request bodies and core dumps
are not collected. The last eight incident directories are retained. The
backtrace is deliberately attempted before the guard stops the engine.
If GDB blocks or is unavailable, the guard still stops and attempts safe
recovery. Plain GDB is preferred to cuda-gdb, which blocked during the
earlier event. We do not open a new CUDA/debug context while stalled.
Use the stack to distinguish stream submission vs. kernel/driver wait, then
reproduce on the same NInfer version/vary one factor at a time: accepted
clock profile vs. stock HBM/GPC, Rust vs. stock driver on a controlled
maintenance boot, and expert streaming vs. non-streamed prefill if supported.
Record the first differing trace and counters rather than treating a silent
restart as a root-cause fix. Do not unload/rebind/reset live GPUs.

## Upgrade existing guard

From the repository worktree containing this change:

```bash
bash tools/tethys-power/upgrade-power-guard.sh
```

The installer verifies the accepted previous guard's SHA256, runs the
hardware-free regression tests, waits for an in-progress guard invocation,
backs up the installed file and atomically replaces only the Python guard.
It temporarily stops/restarts the timer, not inference, the driver, or the
clock helper. It refuses to overwrite an unexpected installed guard. It
does not implicitly enable or start a previously disabled timer.
If inference is already offline after a previous incident (as in the
December 27 case), use the restore procedure below once GPU/driver health is
confirmed. Ordinary offline detection intentionally does not auto-start.

## Check
```bash
nvidia-smi
sudo python3 /opt/ninfer-power/rust_clock_backend.py status
systemctl status tethys-power-guard.timer --no-pager
sudo journalctl -b -u tethys-power-guard.service -n 40 --no-pager
sudo ls -lt /var/log/tethys-power-guard
```

## Restore service after a fault
Inspect logs and the incident directory, correct the fault if recovery latched,
then start the full stack:
```bash
sudo systemctl start ninfer-power-proxy.service
sudo python3 /usr/local/libexec/tethys-nvdriver/power-guard.py --resume
```
Proxy dependencies start engine and helper. Do not start only ninfer.service.

## Maintenance (manual CUDA tests or NInfer upgrades)
```bash
sudo python3 /usr/local/libexec/tethys-nvdriver/power-guard.py --pause-minutes 30
# Perform maintenance; finish before pause expires.
sudo systemctl start ninfer-power-proxy.service
sudo python3 /usr/local/libexec/tethys-nvdriver/power-guard.py --resume
```
Pausing cancels pending automatic recovery; an explicit resume clears the
recovery latch and attempt budget. The timer stays enabled and resumes
protection automatically when the pause expires (maximum 120 minutes, no
pause survives reboot). If leaving inference
off, resume protection without starting the proxy. Never force P8 on live CUDA work.

## Remove watchdog only
```bash
sudo systemctl disable --now tethys-power-guard.timer
sudo systemctl stop tethys-power-guard.service
sudo rm /etc/systemd/system/tethys-power-guard.{service,timer}
sudo rm /usr/local/libexec/tethys-nvdriver/power-guard.py
sudo systemctl daemon-reload
```

## HBM rollback only
From ~/nvdriver-tethys-power:
```bash
sudo python3 tools/tethys-power/promote-hbm.py --restore
sudo systemctl poweroff
```
Start VM in Proxmox. Boot HBM is stock, GPC profile unchanged.
Original boot script and acceptance logs:
 /var/backups/tethys-nvdriver-hbm-82/
Original power-promotion backup:
 /var/backups/tethys-nvdriver-promotion-16068e732f9b127389f4f6cb6db61a5a31e54533/
Stock NVIDIA backup:
 /root/nvidia-stock-backup-20261212-172559/
Do not unload the live module. New kernels need separate qualification.
