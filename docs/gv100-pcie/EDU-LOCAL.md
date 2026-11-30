# Local QEMU EDU route (C013)

Host-only tests cumulatively passed C011+C012; initramfs, guest, guest_iommu, live not yet accepted. This route uses the exact upstream EDU test init and unchanged result validator, without upstream host account or root. It tests virtual EDU adapters, not the physical V100 or GPU parity. Do not run tools/validate_all.sh without --host-only on production.

Prerequisites: existing verified C012 target/vm-module/nv_rs_edu_test.ko and rmapi_user_test, readable exact running-kernel boot image, statically linked BusyBox with required applets, qemu-system-x86_64 supporting edu and intel-iommu. Check availability first; if missing do not automatically install packages or change KVM permissions. Run as regular user. A root-only kernel image may require an operator-approved read-only copy; do not change /boot permissions. Use a matching kernel config that allows loading the unsigned test module in the nested guest; do not alter host Secure Boot or bypass signature enforcement.

Prepare using explicit inputs:

    python3 tools/vm/edu_local.py prepare --kernel /path/to/matching/vmlinuz --busybox /path/to/static/busybox

Record the printed target/vm-local/edu-* directory. Inspect manifest and verify the kernel image provenance. Run normal EDU first, with chosen acceleration:

    nice -n 10 python3 tools/vm/edu_local.py run target/vm-local/edu-REPLACE --accel kvm

If KVM not accessible, choose tcg explicitly (bounded 300s instead of 90s; may not reproduce KVM behavior). If normal mode fails, inspect serial.log and validation.json and stop. If it passes, run the same bundle with --iommu. Both use fixed q35, 512MiB, two vCPUs, no network, no drives, no host GPU device. Guest init loads only EDU fixture in the virtual kernel and powers off only that VM. Runner never loads any host module. Logs stored in unique bundle subdirectories, keep raw logs local. Capture passed/errors/counts, acceleration and kernel release. Separate approval and isolated environment still required for live empty-target step. No claim TCG substitute for original KVM gate without reviewing results.
