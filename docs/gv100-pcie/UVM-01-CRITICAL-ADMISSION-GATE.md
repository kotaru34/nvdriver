# UVM-01 — critical source registrations and diagnostic experiment gate (C075)

## Verified evidence

C074 operator reports production module static 11/11 PASS, largest stack 1000/1024, inactive IBT counters 1703 functions without endbr, 10809 data relocs to code and without endbr, 10607 interior relocations. Parameter uvm_admission_trace present via modinfo. No module hash or exact raw HEAD in receipt, attributed to C074 by continuation. No physical load or runtime parity implied.

Private C073 archive received: 26841 bytes, SHA256 57980941e78f7f42b056485e9e6ba6f140d9cf7b9701037b450cd8edd475d6d5. 28 unique regular entries mode0600, all 27 listing hashes, line counts and sorted unique in-range instruction addresses verified (3089 instructions, 15687 symbol bytes). Manifest 150 original cases matches previously accepted operator report. No new oracle count; cumulative 7796 original, 56 core, 18 host. No raw disassembly committed.

## Critical registration implementations

All offsets below derived from private original listings. RDX is table base, each record 24 bytes, first pointer at +0, second at +8, flag byte at +16. These are service **interface references**, not arbitrary callable addresses. Intr+450 association must come from actual caller, not simply equate RDX to Intr. Duplicate nonzero entries emit diagnostics then overwrite, not an ordinary checked failure.

- OBJFIFO _nv028127rm: _nv031426rm(GPU) resolves a GPU; GPU+22d8 OBJFIFO pointer is sampled, if nonnull calls resolver again and loads OBJFIFO+108; writes same service reference to both pointers and byte1 flag in record key4 and 64 consecutive records from 0x5c to 0x9b. Null initial OBJFIFO yields zero reference, still sets flag. Original relies on stable GPU identity across resolver calls.
- OBJUVM _nv059796rm: writes first pointer for key0x3c from receiver+108 (or null); leaves second pointer/flag untouched. OBJGMMU _nv029528rm similarly first pointer key0x4b from receiver+170.
- KernelCE _nv039827rm: second pointer for key=(u16(receiver+230)+0xf) modulo 65536, receiver+108, flag0. OBJCE _nv019064rm: first pointer for key=(u32(receiver+464)+0xf) modulo 2^32, receiver+190, no flag write. Actual indices constrained by initialized object; not safe unchecked arbitrary indexing.
- KernelGraphics _nv041047rm: first pointer for key=u32(receiver+1b8)+0x9c, second for key=u32(receiver+1b8)+0x54, flag0 for second; re-reads index and reference after first write. Graphics _nv033461rm first pointer for key=u32(receiver+1600)+0x54, receiver+1a8.
- KernelGmmu _nv040903rm: first-pointer loop across three u16 keys from .data+40580 or +40586, alternate selected only GPU+e01 nonzero, _nv030875rm true and GPU+5468 nonzero. Actual key bytes absent from disassembly, not guessed. If GPU+e01 zero after loop, first+second for key0x2e (offset450/458), flag0, first for keys0x3d/0x3f (offset5b8/5e8). Interface receiver+108 or null; no service execution. The original loop writes relative to supplied table, not a confirmed Intr member offset.
- Pmu metadata receiver at root+8 uses actual table .rodata+4dc8a38 (C073 correction confirmed).
- DPAUX/GPIO peripheral details deferred. No need for more broad collection now. These registrations establish precise table mutations but not live owner graph or cause of tracker hang. Do not copy raw pointers or create dummy service objects.

## New offline log reader

tools/gv100_uvm_admission.py decodes C074 numeric flags/statuses, preserves unknown/missing observations and poll ambiguity, refuses malformed/over-cap records as clean result. Assumes caller supplies one module lifetime; cannot detect all mixed/duplicated logs or correlate channel/runlist across events. Does not read device nodes, infer CE completion or modify any state. Local self-tests 5/5 PASS; exact tested Git blob ae1b9e0a3c412bcffa6d7fbee15192ec63eab07d. No kernel changes since C074.

## Actual next step, not another registration oracle

Need refresh integration gate on C074 production change. Run host-only 26-step validation, no live module load; then separate GPU-free nested EDU and empty-target validation on current artifacts per existing tools. Prior C022 cumulative 30/30 belongs to earlier artifact; do not silently transfer full gate to new module. Keep jobs low; NInfer remains running on stock. Do not run full no-arg validate_all.sh on AI VM. Do not rerun prior 7796 individual binary cases.

After gate and exact current artifact hash, verify ABI, staging and MOK, health/recovery and review actual PWR/THERM exposure before deciding on a narrowly scoped physical diagnostic. This is not permission to load the driver or repeat known managed hang. Do not use prior historical clock override blindly. PWR/THERM remain unresolved; no stress or OC. Need specific operator approval after a reviewed safe test and recovery plan. Target test is minimal, not NInfer benchmark.

For an approved future diagnostic only: start log collection before experimental module initialization; enable main uvm_admission_trace=1 and bridge debug_trace=1, use stock UVM uvm_debug_prints=1; do not enable built-in tests. Preserve exact load lifetime, BEGIN/PASS boundaries from existing smoke, and bounded USERD snapshots from independent session. Save raw logs locally under restrictive permissions. Feed a saved lifetime log to python3 tools/gv100_uvm_admission.py FILE and tools/gv100_pcie_uvm_trace.py FILE. First missing software admission observation or exhausted/error poll is a high-priority investigation lead; all green observations still leave DMA, actual CE completion and error visibility unresolved. Stop on first anomalous result or hang; never manufacture completion or free partially published hardware resources.

No physical changes. Prioritized user objective is stable PCIe UVM and NInfer, not general RM reconstruction.
