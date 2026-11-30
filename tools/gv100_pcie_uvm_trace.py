#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Summarize existing bridge trace lines; never open a GPU or infer CE completion."""
import argparse
import collections
import json
import re
import sys
import unittest

EVENT = re.compile(r"\buvm_bridge: (RegisterGpu|UnregisterGpu|MemoryAllocSys|MemoryAllocFB|ChannelAllocate|ChannelDestroy|SetPageDirectory|DupAddressSpace|DupMemory|GetExternalAllocPtes|RetainChannel|GetChannelResourcePtes|BindChannelResources)(?=\(|\s|$)")
STATUS = re.compile(r" -> st=0x([0-9a-fA-F]+)\b")
COUNTS = re.compile(r"\bw=(\d+) r=(\d+)\b")


def summarize(lines):
    counts = collections.Counter()
    statuses = collections.Counter()
    last = None
    last_external = None
    pte_replies = 0
    for line in lines:
        event = EVENT.search(line)
        if not event:
            continue
        name = event.group(1)
        counts[name] += 1
        status = STATUS.search(line, event.end())
        value = int(status.group(1), 16) if status else None
        last = {"event": name, "status": value}
        if value is not None:
            statuses[f"0x{value:x}"] += 1
        if name in ("DupMemory", "GetExternalAllocPtes"):
            last_external = dict(last)
            if name == "GetExternalAllocPtes":
                fields = COUNTS.search(line, event.end())
                if value == 0 and fields:
                    pte_replies += 1
                    last_external.update(written=int(fields[1]), remaining=int(fields[2]))
    return {"trace_lines": sum(counts.values()), "event_counts": dict(counts),
            "status_counts": dict(statuses), "last_event": last,
            "last_external_event": last_external, "successful_pte_reply_lines": pte_replies,
            "gpu_completion": "not_observable",
            "scope": "line counts only; may include repeated dumps or multiple sessions"}


class Tests(unittest.TestCase):
    def test_empty(self):
        result = summarize(["unrelated kernel message"])
        self.assertEqual(result["trace_lines"], 0)
        self.assertIsNone(result["last_event"])
        self.assertEqual(result["gpu_completion"], "not_observable")

    def test_before_ptes(self):
        result = summarize(["[1] uvm_bridge: DupMemory(dev=0x1234) -> st=0x0 dup=0x5678"])
        self.assertEqual(result["last_external_event"], {"event": "DupMemory", "status": 0})
        self.assertNotIn("1234", json.dumps(result))

    def test_pte_reply_not_completion(self):
        line = "uvm_bridge: GetExternalAllocPtes(vas=0x1) -> st=0x0 w=512 r=0"
        result = summarize([line, line, "uvm_bridge: ChannelDestroy(ch=0x1)"])
        self.assertEqual(result["successful_pte_reply_lines"], 2)
        self.assertEqual(result["last_external_event"]["written"], 512)
        self.assertEqual(result["last_event"]["status"], None)
        self.assertEqual(result["gpu_completion"], "not_observable")

    def test_failure_and_truncation(self):
        result = summarize(["uvm_bridge: GetExternalAllocPtes(x) -> st=0x56 w=0 r=9",
                            "uvm_bridge: GetExternalAllocPtes(x) -> st=0x0 w=2"])
        self.assertEqual(result["status_counts"], {"0x56": 1, "0x0": 1})
        self.assertEqual(result["successful_pte_reply_lines"], 0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", nargs="?", help="saved text trace, or - for stdin")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        return 0 if unittest.TextTestRunner(verbosity=2).run(
            unittest.defaultTestLoader.loadTestsFromTestCase(Tests)).wasSuccessful() else 1
    if args.trace is None:
        parser.error("provide a saved trace or --self-test")
    if args.trace == "-":
        result = summarize(sys.stdin)
    else:
        with open(args.trace, encoding="utf-8", errors="replace") as trace:
            result = summarize(trace)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["trace_lines"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
