# UVM-01 — stock non-replayable fault forwarding gap

Parent source: 775586ef8ba26193326262d3cd4020a4313a0957. Source audit only. No kernel changes.

Exact public NVIDIA/open-gpu-kernel-modules tag 580.178.04:
- [uvm_gpu_non_replayable_faults.c:166–229](https://github.com/NVIDIA/open-gpu-kernel-modules/blob/580.178.04/kernel-open/nvidia-uvm/uvm_gpu_non_replayable_faults.c#L166-L229) checks pending through RM, fetches actual fault packets into buffer, parses faults and classifies fatal type; fetch failure sets global fatal error.
- [uvm_gpu_non_replayable_faults.c:483–536](https://github.com/NVIDIA/open-gpu-kernel-modules/blob/580.178.04/kernel-open/nvidia-uvm/uvm_gpu_non_replayable_faults.c#L483-L536) retains user channel, copies fault packet and forwards to RM ReportNonReplayableFault from delayed kill work.
- [uvm_gpu_isr.c:140](https://github.com/NVIDIA/open-gpu-kernel-modules/blob/580.178.04/kernel-open/nvidia-uvm/uvm_gpu_isr.c#L140) gates non-replayable ISR scheduling on pending query.

Fork static facts:
- kernel-open/uvm_bridge/uvm_bridge.c (HasPendingNonReplayableFaults/GetNonReplayableFaults) forwards device, discards output fault buffer in Get. At 1364–1369 ReportNonReplayableFault discards input packet and passes device alone.
- src/nvidia/kernel/uvm_interface_ffi.rs:1150–1171 FFI only receives device and count, no packet. src/nvidia/src/uvm/interface_dispatch.rs:1213–1224 pending always false for valid device, interrupt service returns OK for valid device; 1525–1537 report returns OK for valid device, get returns zero. Thus stock UVM cannot obtain non-replayable packets via these paths, nor forward the actual fatal packet to real RM handling.
- C005 native replayable worker stops under stock UVM ownership. Its existing RC path is not a substitute for missing stock non-replayable processing; do not wire unrelated native worker to stock fault buffer.
- Need actual fault-buffer ownership, original packet format, size, lifetime/consumption, aperture and engine/channel attribution, lock order and fatal recovery evidence before implementation. This gap is not proof that any such fault happened in C000; the earlier stack is page-tree wait and journals lack detailed trace. Do not invent a fault packet or return fake success, or assume these specific functions caused the hang. Investigate GPU_INTERNAL CE completion separately. Retain safe teardown and no live tests before gate.
