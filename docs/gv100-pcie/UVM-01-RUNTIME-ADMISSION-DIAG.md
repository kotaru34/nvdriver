# UVM-01 — refocus on real channel admission (C074)

C073 operator reports original thunk oracle PASS 150/150 (138 vtable including Pmu, 6 report seeded, 6 fixture only). 27 function manifest entries, omitted empty. No archive supplied; no independent body inspection or listing hash verification. Cumulative 7796 scoped original cases, 56 core, 18 host. No physical result. Do not repeat C073. Retain all earlier algorithms, but stop peripheral registration research unless a concrete critical-path dependency requires it.

## Direct runtime findings

At parent fc9f0f8ee49b9e1e1e173869053c0d47a37f5f43, kernel/uvm_interface_ffi.rs memory_alloc_sys returns NV_OK when the software allocation succeeded even if no valid root or uvm_hw_map_pages returned None (potential partial writes). ChannelAllocate returns NV_OK with default runlist/chid and shadow doorbell when hardware admission is skipped; ignores GPFIFO map result and registry channel_set_hw result. Actual bridge returns CPU USERD/GPFIFO and selects shadow doorbell when BAR0 absent. kernel/rmapi_engine.rs bind and enable return OK even though wr32 ignores transport error; runlist vector push may fail, begin can fail, submit result ignored. runlist_submit waits up to 50000 polls then returns OK even on exhaustion; rd32 suppresses transport errors. These are concrete status/observability gaps, not proof of the historical UVM hang. Mapping functions themselves return Some after unchecked bus/TLB flushes. Existing C007 snapshot sees USERD GET/PUT, not execution completion. C027/C029 already identified physical/VA ownership and rollback gaps.

## Production-connected diagnostic, default off

Added internal C diagnostic function in existing uvm_iface_exports.c, not exported, no change to 76 UVM FFI exports or stock ABI. Module parameter uvm_admission_trace default false, mode0600. At most 1024 records per main-module lifetime, even across parameter toggles. No raw DMA addresses, GPU VAs, kernel pointers or user data. No new GPU access: observe existing map/registry/bind/enable/runlist results and the exact existing runlist poll read return. No behavior changes to return codes, writes, poll limit, fallback, resource release or ownership. The logging itself can change timing and the existing diagnostic cap may omit later records; absence of a log is not proof of success. Generic runlist poll also logs for RM calls when enabled. EDU guest diagnostic no-op. Build/codegen not yet tested.

Record format: nv_rs_uvm_admission: event=N subject=N value=0xN.

| Event | Subject | Value |
|---|---|---|
| 1 SYS software allocation succeeded | number of supplied pages | bit0 length nonzero, bit1 page list present/count positive, bit2 VAS lookup, bit3 GPU/root gate, bit4 map returned Some |
| 2 channel software allocation succeeded | runlist high32, CHID low32 (returned identities, possibly synthetic) | bit0 backing args, bit1 TSG info, bit2 GPU/root gate, bit3 GPFIFO VA+CHID, bit4 map Some, bit5 bind returned instance, bit6 registry recorded hardware, bit7 CHID present in scratch, bit8 real BAR0 pointer selected, bit9 scratch at capacity (not proof truncation) |
| 3 bind | CHID | returned status |
| 4 enable | CHID | returned status |
| 5 runlist cache | GPU id high32, runlist low32 | 1 retained count matches supplied, 0 mismatch |
| 6 runlist begin | same | returned status |
| 7 runlist submit | same | returned status |
| 8 runlist poll | same | bit0 observed pending bit clear (possibly failed transport), bit1 any read failed; 0 means loop exhausted without reported read failure, 2 means exhausted with failure, 3 ambiguous clear with failure, 1 observed clear without reported read failure |

Expected channel bits0–8 all set (0x1ff), bit9 separately noted; this is only observed software admission, not hardware completion. Bind/enable return zero is particularly weak; raw MMIO writes still unchecked. Do not classify successful GPFIFO fetch or semaphore release from these diagnostics. Multi-GPU correlation limited by channel subject lacking GPU id, intended single-card test. No new runtime graph/callback provider claimed.

## Next exit criterion

Build only first, check module gate and parameter presence; no load. Review original critical registration implementations from existing C073 archive if operator supplies it; prioritize KernelGmmu, OBJGMMU, KernelCE, OBJCE, OBJFIFO, OBJUVM, KernelGraphics, no further unrelated GPIO/display research. Use actual UVM path to define bounded corrective action; do not immediately return error after partially programming hardware, because C bridge frees CPU backing on error and existing teardown loses status. Before any physical run explicitly approve staged diagnostic experiment with recovery plan; PWR/THERM gates still prohibit stress. Distinguish initial channel admission from CE execution, semaphore visibility and error propagation; use existing USERD snapshot and stock UVM tracker debug output. If evidence points elsewhere pivot accordingly. Goal is working managed smoke, not maximizing oracle count.
