# Reproduce the baseline (operator runbook)

Read STATUS.md and BASELINE.md first. This is a historical recipe for the pinned upstream commit, not a recommendation to deploy it. **Do not repeat the managed hang on an unchanged build.** No unattended GPU runs. Production NInfer stays on stock. Never run these commands on a shared host without explicit permission. Obtain a disposable/isolated VM and recovery access. The original host's GPU IDs and paths are not this test machine's IDs.

## Recovery preparation

Proxmox disk-only snapshot (vmstate=0) while VM stopped, with EFI variables included. Directory storage with a raw EFI disk blocked snapshot; conversion to QCOW2 with `qm disk move VMID efidisk0 STORAGE --format qcow2 --delete 0` preserved the EFI contents (verified by qemu-img compare) and MOK. Back up EFI and config before conversion. Do not need to modify the main QCOW2 disk. Snapshot does not reset physical GPU. Confirm stock boots before changing anything. Use a second root/SSH session; the web console on the test VM has preexisting display artifacts. Do not rely on it.

## Build and firmware

Use exact commit 4472b75ccd698fb96b6a3077d283e5a18cd63610 or a specifically reviewed fork commit. Record kernel and compiler versions, commit, module hashes and test output before switching. The tested host had matching kernel headers, GCC 13.3 and Rust 1.100.0; IBT off. Use upstream Makefile and documentation. Run make modules, make uvm-bridge, make modeset-bridge; capture output. Do not run install.sh blindly. Run the upstream validation gate in an isolated environment before additional hardware testing; the original single-run gate was not reproduced; C022 records cumulative 30/30 via isolated alternate route, not a hardware authorization. WARNING: validate_all.sh includes a final live empty-target insmod/rmmod test, not a pure offline step. Obtain specific approval before that step, and do not run it on the production guest just to get a pass. See INSTALL-PREFLIGHT.md. For Ubuntu variable-length modversions use the shared parser introduced in C004 and strict CRC checkers from C005/C010. Stock parser smoke passed C006; full target UVM bridge eight checks passed C011, enhanced modeset 13/13 passed C023. No --force. C011 adds bash tools/validate_all.sh --host-only: 26 selected steps including EDU guest compilation, four explicit skips (initramfs, guest, guest_iommu, live). Host-only alone is not a full 30/30 pass; see C011 and the later C022 cumulative evidence. Do not use the no-argument full mode without approved isolation.

```sh
python3 tools/extract_gv100_firmware.py \
  --rm-object /usr/src/nvidia-srv-580.178.04/nvidia/nv-kernel.o_binary \
  --manifest /tmp/gv100-firmware-pack.json
sudo install -D -m 0644 target/firmware/nvidia-rs/580.178.04/gv100.fw \
  /lib/firmware/nvidia-rs/580.178.04/gv100.fw
sha256sum /lib/firmware/nvidia-rs/580.178.04/gv100.fw
```
Check both hashes against BASELINE.md for the base, or use the read-only preflight in INSTALL-PREFLIGHT.md before installation. Never bypass source hash check or publish the extracted pack.

## Secure Boot

Use a locally generated module-signing MOK, stored root-only; enroll its DER certificate with mokutil --import and confirm via OVMF MOK manager. Verify mokutil --test-key and mokutil --sb-state after reboot. Do not disable Secure Boot. Sign copies in an isolated staging directory (do not overwrite stock modules):
```sh
STAGE="/opt/nvdriver/4472b75/$(uname -r)"
sudo install -d -m 0755 "$STAGE"
sudo install -m 0644 kernel-open/nvidia_rs.ko \
  kernel-open/uvm_bridge/nvidia_rs_uvm_bridge.ko \
  kernel-open/modeset_bridge/nvidia_rs_modeset_bridge.ko "$STAGE/"
for module in "$STAGE"/*.ko; do
  sudo "/lib/modules/$(uname -r)/build/scripts/sign-file" sha256 \
    /root/nvdriver-mok/MOK.priv /root/nvdriver-mok/MOK.der "$module" || exit 1
  modinfo -F signer "$module"
  modinfo -F vermagic "$module"
done
```
Use an appropriate new staging directory for changed commits. Verify enrollment and hashes; never publish private signing keys.

## Temporary test switch (only with operator approval and after offline gate)

Check no new oops bit in kernel taint, no stuck NVIDIA tasks, and known-good stock nvidia-smi. Stop NInfer, power proxy, NVML helper and nvidia-persistenced; verify no GPU processes with fuser and no VRAM usage. Verify correct BDF. Only use temporary /run/modprobe.d/nvdriver-test.conf (blacklist nvidia, install nvidia /bin/false). Remove stock modules in dependency order (nvidia_drm, nvidia_modeset, nvidia_uvm, nvidia_peermem if present, nvidia); abort on any failed removal. No force. Keep stock packages and initramfs unchanged.

Historical exact parameters, **not** certified stock electrical behavior:
```sh
sudo insmod "$STAGE/nvidia_rs.ko" pci_target=0000:01:00.0 \
  runtime_engines=1 v100_hbm_ndiv=0 v100_p0_gpc_ndiv=172 \
  v100_p0_volt_uv=0 disable_ecc=0 enable_resizable_bar=0 \
  dyn_bar1_p2p=0 force_p2p=0 nvlink=0 unpriv_profiling=0 gsp_abi=580
sudo insmod "$STAGE/nvidia_rs_uvm_bridge.ko"
sudo insmod "$(modinfo -n nvidia_uvm)"
```
Check each return code individually. Confirm lspci shows nvidia_rs, lsmod shows nvidia_rs + bridge + original nvidia_uvm only. Verify character device major/minor before mapping.
```sh
sudo touch /dev/nvidiactl /dev/nvidia0
sudo mount --bind /dev/nvidia-rs-rmapi-ctl /dev/nvidiactl
sudo mount --bind /dev/nvidia-rs-rmapi-gpu0 /dev/nvidia0
UVM_MAJOR=$(awk '$2 == "nvidia-uvm" {print $1}' /proc/devices)
test -n "$UVM_MAJOR" || exit 1
sudo rm -f /dev/nvidia-uvm /dev/nvidia-uvm-tools
sudo mknod -m 0600 /dev/nvidia-uvm c "$UVM_MAJOR" 0
sudo mknod -m 0600 /dev/nvidia-uvm-tools c "$UVM_MAJOR" 1
```
Inspect the paths and module list again. Do not assume previous major/minor numbers survive reboot. Do not expose world-writable devices for first tests.

## Regression workloads

New source tests/gv100-pcie/smoke.cu preserves the exact 32-int computation and adds BEGIN/PASS per call on stderr. C024 records successful compile-only preparation with CUDA 12.9. Do not recompile unchanged binary solely to repeat evidence. Historical compile and explicit execution recipe (execution requires separate approval):
```sh
/usr/local/cuda-12.9/bin/nvcc -O2 -arch=sm_70 tests/gv100-pcie/smoke.cu -o /tmp/gv100-smoke
sudo timeout -k 5s 60s /tmp/gv100-smoke explicit
```
The managed case uses the same binary with argument managed. It is reserved for a reviewed fix and fresh operator approval on the experimental driver; on stock, test with free VRAM. A timeout is a failure even if the command cannot be killed; stop further GPU opens. No heavy load or power/clock writes until real safety limits verified.

On hang: use the already-open second session for ps and /proc/PID/stack, save dmesg and relevant status. No forced module removal or GPU reset through sysfs/setpci. Normal guest reboot was unsuccessful after the hang. Operator can sync if possible then full Proxmox Stop → Start (hard stop risks filesystem writes); do not reboot host or rollback disk unless necessary. Verify stock modules, nvidia-smi, power cap and no new Xid/oops, then restore NInfer. Existing local logs are private; publish sanitized excerpts only. Do not mistake NInfer VRAM exhaustion for driver failure.
