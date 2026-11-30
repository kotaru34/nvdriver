# Local QEMU EDU route (C013)

Host-only tests cumulatively passed C011+C012; initramfs, guest, guest_iommu, live not yet accepted. This route uses the exact upstream EDU test init and unchanged result validator, without upstream host account or root. It tests virtual EDU adapters, not the physical V100 or GPU parity. Do not run tools/validate_all.sh without --host-only on production.

Prerequisites: existing verified C012 target/vm-module/nv_rs_edu_test.ko and rmapi_user_test, readable exact running-kernel boot image, statically linked BusyBox with required applets, qemu-system-x86_64 supporting edu and intel-iommu. Check availability first; if missing do not automatically install packages or change KVM permissions. Run as regular user. A root-only kernel image may require an operator-approved read-only copy; do not change /boot permissions. Use a matching kernel config that allows loading the unsigned test module in the nested guest; do not alter host Secure Boot or bypass signature enforcement.

Prepare using explicit inputs:

    python3 tools/vm/edu_local.py prepare --kernel /path/to/matching/vmlinuz --busybox /path/to/static/busybox

Record the printed target/vm-local/edu-* directory. Inspect manifest and verify the kernel image provenance. Run normal EDU first, with chosen acceleration:

    nice -n 10 python3 tools/vm/edu_local.py run target/vm-local/edu-REPLACE --accel kvm

If KVM not accessible, choose tcg explicitly (bounded 300s instead of 90s; may not reproduce KVM behavior). If normal mode fails, inspect serial.log and validation.json and stop. If it passes, run the same bundle with --iommu. Both use fixed q35, 512MiB, two vCPUs, no network, no drives, no host GPU device. Guest init loads only EDU fixture in the virtual kernel and powers off only that VM. Runner never loads any host module. Logs stored in unique bundle subdirectories, keep raw logs local. Capture passed/errors/counts, acceleration and kernel release. Separate approval and isolated environment still required for live empty-target step. No claim TCG substitute for original KVM gate without reviewing results.

## C014: target prerequisites and setup

The existing Ubuntu AI VM has static BusyBox, /dev/kvm (root:kvm 0660) and matching boot image (root:root 0600); QEMU is not found in PATH. Current user lacks KVM and boot image access. This check is safe on the existing VM. No PVE host changes requested.

Review package transaction before installation: apt-get -s install --no-install-recommends qemu-system-x86. If acceptable, operator can install that package with sudo. For KVM, grant normal group membership with sudo usermod -aG kvm "$(id -un)" if approved, then log in via a new SSH session. Do not chmod /dev/kvm. A private copy of matching vmlinuz can be made using sudo cat with unprivileged redirection and umask 077, in a private directory. Do not chmod /boot or change Secure Boot. Use that image with edu_local.py prepare. Verify qemu-system-x86_64 --version and -device help for edu/intel-iommu. Run normal EDU first; only on PASS run IOMMU. If KVM fails, stop and investigate rather than changing PVE or using privileged QEMU. Separate isolated GPU-free VM for future live empty-target validation. No NInfer stop required for EDU; resource contention remains possible.
