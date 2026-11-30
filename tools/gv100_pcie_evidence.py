#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Read only PCI sysfs metadata and saved kernel-log markers; no GPU opens."""
import argparse
import io
import json
from pathlib import Path
import re
import sys
import tempfile
import unittest
from collections import Counter

from gv100_pcie_uvm_trace import summarize

BDF = re.compile(r"[0-9a-fA-F]{4}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-7]")
HEX_ID = re.compile(r"0x[0-9a-fA-F]{4}")
MASK = re.compile(r"[0-9]{1,2}")
MARKERS = {
    "tracker_wait": r"\buvm_tracker_wait\b|\buvm_tracker_wait\+",
    "range_vec_init": r"\buvm_page_table_range_vec_init\b",
    "external_map": r"\buvm_va_range_map_rm_allocation\b",
    "pending_tracker": r"Tracker entry for value \d+ \(sema VA",
    "channel_error": r"Detected a channel error, channel",
    "stuck_warning": r"Warning: stuck waiting for \d+s",
    "pbdma_bridge": r"uvm_bridge: GPU\[\d+\] PBDMA\[\d+\] intr0=0x[0-9a-fA-F]+",
    "iommu_fault_candidate": r"(?:\bDMAR\b|\bAMD-Vi\b|\bIOMMU\b).*?(?:\bfault\b|\bfaults\b|\bfaulting\b|\bIO_PAGE_FAULT\b)",
    "iommu_default_domain": r"\biommu:\s+Default domain type:",
    "rust_driver_log": r"\bnvidia_rs:",
    "stock_driver_load": r"\bNVRM:.*\bloading NVIDIA UNIX",
    "xid_candidate": r"NVRM:.*\bXid\b",
}


def read_enum(path, accepted):
    try:
        value = path.read_text().strip()
    except OSError:
        return None
    return value if value in accepted else "unrecognized"


def read_id(path):
    try:
        value = path.read_text().strip()
    except OSError:
        return None
    return value.lower() if HEX_ID.fullmatch(value) else "unrecognized"


def read_mask(path):
    try:
        value = path.read_text().strip()
    except OSError:
        return None
    return int(value) if MASK.fullmatch(value) and 0 <= int(value) <= 64 else "unrecognized"


def pci_metadata(root, bdf):
    if not BDF.fullmatch(bdf):
        raise ValueError("expected a full PCI BDF")
    dev = root / "bus/pci/devices" / bdf.lower()
    if not dev.is_dir():
        raise FileNotFoundError("PCI device not found")
    group = dev / "iommu_group"
    driver = dev / "driver"
    try:
        driver_name = driver.readlink().name
    except OSError:
        driver_name = None
    if driver_name not in (None, "nvidia", "nvidia_rs", "nouveau", "vfio-pci"):
        driver_name = "other"
    return {
        "vendor": read_id(dev / "vendor"), "device": read_id(dev / "device"),
        "subsystem_vendor": read_id(dev / "subsystem_vendor"),
        "subsystem_device": read_id(dev / "subsystem_device"),
        "driver": driver_name,
        "iommu_group_present": group.is_dir(),
        "iommu_group_type": read_enum(group / "type", {
            "DMA", "DMA-FQ", "identity", "blocked", "unmanaged", "nested", "auto"}),
        "dma_mask_bits": read_mask(dev / "dma_mask_bits"),
        "consistent_dma_mask_bits": read_mask(dev / "consistent_dma_mask_bits"),
        "scope": "current guest metadata only; does not establish historical DMA addresses",
    }


def analyze(lines):
    counts = Counter()
    patterns = {key: re.compile(value, re.I) for key, value in MARKERS.items()}

    def observed():
        for line in lines:
            for key, pattern in patterns.items():
                if pattern.search(line):
                    counts[key] += 1
            yield line

    bridge = summarize(observed())
    return {"bridge": bridge, "marker_counts": dict(counts),
            "scope": "candidate log lines only; may span sessions; no absence or causality inference"}


class Tests(unittest.TestCase):
    def test_metadata(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            dev = root / "bus/pci/devices/0000:01:00.0"
            dev.mkdir(parents=True)
            for name, value in {"vendor": "0x10de", "device": "0x1db6",
                                "subsystem_device": "0x124a", "dma_mask_bits": "47"}.items():
                (dev / name).write_text(value)
            group = root / "group"
            group.mkdir()
            (group / "type").write_text("DMA\n")
            (dev / "iommu_group").symlink_to(group)
            (dev / "driver").symlink_to("/mock/drivers/nvidia")
            data = pci_metadata(root, "0000:01:00.0")
            self.assertEqual(data["iommu_group_type"], "DMA")
            self.assertEqual(data["dma_mask_bits"], 47)
            self.assertEqual(data["driver"], "nvidia")
            self.assertIsNone(data["consistent_dma_mask_bits"])
            self.assertNotIn("0000:01:00.0", json.dumps(data))

    def test_missing_and_invalid(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with self.assertRaises(ValueError):
                pci_metadata(root, "../escape")
            with self.assertRaises(FileNotFoundError):
                pci_metadata(root, "0000:01:00.0")
            dev = root / "bus/pci/devices/0000:01:00.0"
            dev.mkdir(parents=True)
            (dev / "dma_mask_bits").write_text("99")
            (dev / "vendor").write_text("private")
            data = pci_metadata(root, "0000:01:00.0")
            self.assertFalse(data["iommu_group_present"])
            self.assertIsNone(data["iommu_group_type"])
            self.assertEqual(data["dma_mask_bits"], "unrecognized")
            self.assertEqual(data["vendor"], "unrecognized")

    def test_log_markers_and_privacy(self):
        result = analyze(io.StringIO("""host: uvm_tracker_wait+0xbe/0x260 [nvidia_uvm]
uvm_page_table_range_vec_init+0x201/0x2a0
uvm_va_range_map_rm_allocation+0x2da/0x4c0
Tracker entry for value 10 (sema VA 0xabcdef) channel private GPU private
uvm_bridge: GPU[0] PBDMA[7] intr0=0x2 fifo_intr=0x3
uvm_bridge: DupMemory(dev=0x1) -> st=0x0
DMAR: DMA fault address 0xdeadbeef
NVRM: Xid (PCI:0000:01:00): 31
"""))
        self.assertEqual(len(result["marker_counts"]), 7)
        self.assertEqual(result["bridge"]["last_external_event"]["event"], "DupMemory")
        self.assertEqual(result["bridge"]["gpu_completion"], "not_observable")
        for private in ("abcdef", "deadbeef", "private", "0000:01:00"):
            self.assertNotIn(private, json.dumps(result))

    def test_default_domain_not_fault(self):
        data = analyze([
            "iommu: Default domain type: Translated",
            "iommu: DMA domain TLB invalidation policy: lazy mode",
            "DMAR: IOMMU enabled",
            "DMAR: [DMA Read NO_PASID] Request device [01:00.0] fault addr 0x1234",
            "AMD-Vi: Event logged [IO_PAGE_FAULT device=01:00.0 address=0x4567]",
            "nvidia_rs: loading out-of-tree module taints kernel.",
            "NVRM: loading NVIDIA UNIX x86_64 Kernel Module 580.178.04",
        ])
        self.assertEqual(data["marker_counts"], {
            "iommu_default_domain": 1, "iommu_fault_candidate": 2,
            "rust_driver_log": 1, "stock_driver_load": 1,
        })
        self.assertNotIn("01:00.0", json.dumps(data))

    def test_empty_log(self):
        data = analyze(["no matching evidence"])
        self.assertEqual(data["marker_counts"], {})
        self.assertEqual(data["bridge"]["trace_lines"], 0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bdf", help="full PCI BDF in the current guest")
    parser.add_argument("--journal", help="saved kernel log file, or - for stdin")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        return 0 if unittest.TextTestRunner(verbosity=2).run(
            unittest.defaultTestLoader.loadTestsFromTestCase(Tests)).wasSuccessful() else 1
    if not args.bdf and not args.journal:
        parser.error("provide --bdf, --journal, or --self-test")
    result = {}
    if args.bdf:
        try:
            result["pci"] = pci_metadata(Path("/sys"), args.bdf)
        except (ValueError, FileNotFoundError) as error:
            parser.error(str(error))
    if args.journal == "-":
        result["journal"] = analyze(sys.stdin)
    elif args.journal:
        with open(args.journal, encoding="utf-8", errors="replace") as log:
            result["journal"] = analyze(log)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
