# UVM-01 — original CPU mapping and memory descriptor lifetime (C027)

Evidence [A] operator-provided private GNU objdump and nm listings from the previously pinned 580.178.04 object, [S] exact-tag public source / fork source, [I] interpretation. All instruction addresses below are section-relative, not Ghidra runtime addresses. No original execution. No raw proprietary dump committed.

## Exact helper identities
For the call/jump relocations with R_X86_64_PC32 section-symbol addends in C026/C027, target = addend + 4 (the four-byte displacement precedes next RIP). Operator symbol table resolves:
| Target | Symbol | Size | Scope |
|---|---|---:|---|
| b1f30 | _nv046824rm | 0x1b4 | allocator, from C026 caller |
| b2870 | _nv019353rm | 0x9e | dummy condition helper, from C026 caller |
| b73a0 | _nv046868rm | 0xc5 | dummy release, from C026 caller |
| b0ff0 | _nv021889rm | 0x4b | descriptor removal helper called by MemoryFree |
| b1040 | _nv046809rm | 0xbd | C026 later-generation cleanup call |
| b1c10 | _nv029327rm | 0xf0 | C026 handle lookup call |
| b1d30 | _nv046831rm | 0x1f9 | C026 later-generation mapping call |
| b6ed0 | _nv046836rm.cold | 0x24 | CPU-map null descriptor cold branch |
| b1d00 | _nv046831rm.cold | 0x24 | cold partition of later-generation map helper |

The names and sizes are verified by the supplied nm table; semantic labels for unread bodies are from call sites/source only. Do not equate exact symbol identity with complete function analysis.

## CPU map (_nv046836rm)
Public counterpart [nvGpuOpsMemoryCpuMap, nv_gpu_ops.c:6554–6640](https://github.com/NVIDIA/open-gpu-kernel-modules/blob/580.178.04/src/nvidia/src/kernel/rmapi/nv_gpu_ops.c#L6554-L6640).
- b6f37–b6f59 rejects null VA-space/output with 0x1f, allocates a 72-byte mapping descriptor, returns 0xffff if that allocation fails.
- b6f5f–b6f9f performs lookup under read lock of allocations at VA-space +0x18; releases lock before RM mapping. Descriptor +0x50 is physical child handle; +0x48 is allocated length (source corroboration).
- b6fb8–b700e maps page size 4 KiB to flag 0x100, 2 MiB to 0x400, otherwise zero; length zero defaults to descriptor size. RM API table obtained with interface 1; slot +0x70 = MapToCpu, offset zero, actual session/subdevice/child handle and length. Flags are specific to this RM call, not Linux mmap flags or GPU PTE bits. No derivation of CPU pointer from GPU VA.
- b7013–b70b2 checks map status, creates CPU-address-keyed descriptor and inserts under CPU-mapping write lock (+0x28); output CPU pointer is written only if insertion succeeded. Failure paths free the host mapping descriptor. Both public source and the visible binary path do not show explicit unmap on insertion failure; do not conclude the mapping is reclaimed or copy that failure behavior into raw page ownership. Cold partition b6ed0 not yet read.
- Existing oracle tools/check_uvm_gpu_ops2_binary.py defines RM API slot 14/17 as MapToCpu/UnmapFromCpu; RmApi in src/nvidia/src/uvm/gpu_ops.rs:115–139 already has corresponding methods and a CpuMapping token, but the live UVM interface path below does not use this allocator contract.

## CPU unmap (_nv046837rm)
Public counterpart [nvGpuOpsMemoryCpuUnMap:6642–6679](https://github.com/NVIDIA/open-gpu-kernel-modules/blob/580.178.04/src/nvidia/src/kernel/rmapi/nv_gpu_ops.c#L6642-L6679).
- b7140–b717a returns for null owner/pointer or failed lookup under CPU-mapping read lock. b7188–b71c3 calls RM API +0x88 (UnmapFromCpu) using physical handle, stored CPU address, flags zero and process identity.
- b7200–b721b reports/asserts nonzero return then branches back to bookkeeping cleanup (b71c5–b71ec): write lock, unlink, free CPU mapping descriptor. Source corroborates. A returned unmap error is not proof of unmap or GPU quiescence. Underlying RM ownership still needs tracing; do not infer safe raw backing release from this wrapper.

## Memory free (_nv046838rm)
Public counterpart [nvGpuOpsMemoryFree:6683–6705](https://github.com/NVIDIA/open-gpu-kernel-modules/blob/580.178.04/src/nvidia/src/kernel/rmapi/nv_gpu_ops.c#L6683-L6705).
- b7251–b7273 removes GPU-VA-keyed allocation descriptor under allocations write lock, via newly resolved _nv021889rm.
- b7277–b72ce checks/asserts descriptor and both handles, calls RM API +0x18 (Free) for child physical handle then virtual handle; b72d2 frees bookkeeping object. Does not directly release raw physical pages. Free status not checked at this caller; no conclusion about hardware mapping invalidation or last-reference lifetime.
- Public nvGpuOpsGpuMalloc:5157–5205 first allocates physical object, then virtual object referencing it, then DMA maps, unwinds partial allocations on failure. C026 caller of _nv046824rm is consistent; exact helper body still pending. Underlying Free/descriptor retention and scheduler quiescence remain unresolved.

## Critical fork finding: do not reuse current FB allocation as a BAR1 mapping
Source at parent 24ba83b35f26289ceb8d43bff577d1de43033c57:
- kernel-open/uvm_bridge/uvm_bridge.c:692–713 calls nv_rs_uvm_iface_memory_alloc_fb then allocates ordinary CPU RAM with kvzalloc; stores CPU buffer in bridge registry. No actual framebuffer mapping in this path.
- src/nvidia/kernel/uvm_interface_ffi.rs:304–320 forwards to iface.memory_alloc_fb only. src/nvidia/src/uvm/interface_dispatch.rs:1048–1108 assigns software GPU VA and MemoryAllocSlot, flags is_vidmem, synthetic handle; no hardware VRAM allocator invocation. Contiguous reported gpu_phys_offset derived from low bits of GPU VA is not evidence of physical backing.
- interface_dispatch.rs:1373–1402 returns gpu_va as CPU mapping token, rejects zero length (unlike original) and CPU unmap validates VA-space existence only. C bridge:851–878 ignores pageSize, prefers registered CPU buffer, otherwise converts token directly to pointer. Thus existing FB alloc/CPU map cannot furnish a real dummy BAR1 mapping. CPU dereference of an unbacked token is potentially unsafe; do not use it as an MMIO pointer.
- C bridge:833–838 frees CPU buffer before software slot release; Rust FFI 359–362 and dispatch 1120–1128 remove bookkeeping only. No demonstrated GPU mapping invalidation or quiescence for that free. SYS path separately uses CPU page addresses and FFI mapping, not proof of device DMA ownership.
- Existing real VRAM/BAR1 code and original reports exist (kernel/vram.rs, kernel/bar1_bringup.rs, mmu/bar1_setup.rs, reports/native-vram-owner-rea and gpu-bar1-setup-original.json); review/reuse them in next engineering step rather than invent a new heap, dummy pointer or MMIO flush.

No proof of historical UVM hang cause. Candidate architecture: real owner-backed physical allocation, virtual handle/mapping and separate CPU mapping lease, published only after map and registry success; per-VA-space dummy reference shared among channels, explicit safe rollback and quiescence. These are design requirements, not implemented behavior. C004/C005/C025 lock/ownership constraints apply. Avoid changing valid placement or memory mapping until exact helper and real runtime adapter contracts established.
