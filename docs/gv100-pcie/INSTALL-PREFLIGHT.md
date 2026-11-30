# INST-01 — pinned artifact preflight

The read-only tools/gv100_pcie_preflight.py checks the known C000 firmware source and pack by exact SHA-256, pack size, header magic/version/record count and embedded source hash. Constants match BASELINE.md, extract_gv100_firmware.py and reports/gv100-firmware-pack.json. No generic acceptance of a changed firmware image. For a different firmware pack, first review source and compatibility and update the pinned evidence explicitly. Never upload the object or pack.

Firmware-only usage (no root, no GPU open, no writes):

    python3 tools/gv100_pcie_preflight.py \
      --source /usr/src/nvidia-srv-580.178.04/nvidia/nv-kernel.o_binary \
      --pack /lib/firmware/nvidia-rs/580.178.04/gv100.fw

If an isolated directory already contains the three signed replacement .ko copies, add --stage PATH --stock-module "$(modinfo -n nvidia)". The tool checks all three filenames, rejects symlinked stage module files, records file SHA-256, compares full vermagic against stock nvidia.ko for the current uname release, checks stock version 580.178.04 and modversions, and checks that signature metadata is present, sha256 and consistent across the three files. Signer names and key identities are not printed. Metadata is NOT cryptographic signature verification; a forged or corrupted signature can still contain metadata. Verify signature integrity and actual enrolled MOK independently, and inspect Secure Boot/lockdown as in REPRODUCE.md. No certificate, private key or raw module is accepted/uploaded by the tool. A passing result means only the selected artifact checks passed, never approval to load. Recheck hashes against reviewed build and keep staging immutable until use; the tool does not prevent concurrent file replacement. Exit 0 selected checks pass, 1 mismatch, 2 unreadable/invalid input or subprocess failure.

Full ABI conformance requires actual build artifacts and the shared CRC checkers. This tool deliberately does not validate all CRCs, build provenance, actual signature trust, host recovery, PWR/THERM or hardware authorization. No automatic extraction, signing, installation, module load/unload, service stop, blacklist, device change or rollback. The tested firmware hash is public metadata only.

Safety correction: upstream tools/validate_all.sh includes a final live step sudo -n python3 tools/run_live_control.py, which actually insmods nvidia_rs.ko with empty pci_target and rmmods it. Do not treat the whole script as offline or run it on the production guest just to obtain a 30/30 result. Plan a separately approved isolated empty-target module test, retain complete 30/30 requirement before physical GPU experiments; skipped live is not a pass. Earlier non-live build/QEMU steps must also be reviewed for environment and device isolation before execution.
