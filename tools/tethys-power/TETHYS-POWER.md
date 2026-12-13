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
zero-lease idle grace (120s). On confirmed failure, stops all three
inference services, verifies no CUDA clients/allocated VRAM, then requests
and reads back P8 135 MHz. Does not auto-restart the stack or change HBM.
Healthy active leases are not interrupted. If GPU/driver/VM hangs or
an unmanaged CUDA client remains, P8 cannot be guaranteed; inspect host
and logs. This is a dedicated single-GPU VM, not a general GPU scheduler.

## Check
```bash
nvidia-smi
sudo python3 /opt/ninfer-power/rust_clock_backend.py status
systemctl status tethys-power-guard.timer --no-pager
sudo journalctl -b -u tethys-power-guard.service -n 40 --no-pager
```

## Restore service after a fault
Inspect logs, correct the fault, then:
```bash
sudo systemctl start ninfer-power-proxy.service
```
Proxy dependencies start engine and helper. Do not start only ninfer.service.

## Maintenance (manual CUDA tests or NInfer upgrades)
```bash
sudo python3 /usr/local/libexec/tethys-nvdriver/power-guard.py --pause-minutes 30
# Perform maintenance; finish before pause expires.
sudo systemctl start ninfer-power-proxy.service
sudo python3 /usr/local/libexec/tethys-nvdriver/power-guard.py --resume
```
The timer stays enabled and resumes protection automatically when the pause
expires (maximum 120 minutes, no pause survives reboot). If leaving inference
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
