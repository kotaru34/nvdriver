# UVM-01 — exact stock ordering and DMA/error visibility (C002)

Date: 2026-11-30. Parent 9583934627d241acbb7da172f22f2d94705a7019. No driver implementation changed. Source-only comparison, not new REA or hardware evidence.

## Narrowed failure interval

Exact public NVIDIA/open-gpu-kernel-modules tag 580.178.04 inspected through GitHub. Source links:
- [uvm_map_external.c:91–132](https://github.com/NVIDIA/open-gpu-kernel-modules/blob/580.178.04/kernel-open/nvidia-uvm/uvm_map_external.c#L91-L132): pte_buffer_init allocates CPU buffer and sets attributes; it does not call RM GetExternalAllocPtes.
- [uvm_map_external.c:375–508](https://github.com/NVIDIA/open-gpu-kernel-modules/blob/580.178.04/kernel-open/nvidia-uvm/uvm_map_external.c#L375-L508): range validation, CPU PTE-buffer initialization, page_table_range_vec_init, THEN map_rm_pt_range (uvm_pte_buffer_get at line 321; GetExternalAllocPtes at line 187). The failed stack is in page_table_range_vec_init, BEFORE requesting/writing external-allocation PTEs for that invocation. Do not treat a PTE reply from an earlier mapping as evidence for the failed one. Earlier work can still be outstanding.
- [uvm_mmu.c:1534–1578](https://github.com/NVIDIA/open-gpu-kernel-modules/blob/580.178.04/kernel-open/nvidia-uvm/uvm_mmu.c#L1534-L1578): try_get_ptes under tree lock; allocates missing directory outside lock and retries. [1800–1856](https://github.com/NVIDIA/open-gpu-kernel-modules/blob/580.178.04/kernel-open/nvidia-uvm/uvm_mmu.c#L1800-L1856): iterates asynchronous table range allocations, then waits. [1368–1378](https://github.com/NVIDIA/open-gpu-kernel-modules/blob/580.178.04/kernel-open/nvidia-uvm/uvm_mmu.c#L1368-L1378): waits for tree tracker with lock held. Lines 47–65 prefer GPU_INTERNAL channel for non-SRIOV page-tree operations.
- [uvm_tracker.c:280–351](https://github.com/NVIDIA/open-gpu-kernel-modules/blob/580.178.04/kernel-open/nvidia-uvm/uvm_tracker.c#L280-L351): spin timeout-retry prints pending pushes; it is not an abort deadline. Tracker checks channel errors/global status. Do not patch this to claim completion.
- [uvm_channel.c:2057–2130](https://github.com/NVIDIA/open-gpu-kernel-modules/blob/580.178.04/kernel-open/nvidia-uvm/uvm_channel.c#L2057-L2130): zero notifier status means NV_OK; nonzero yields ECC or RC error; error is propagated globally. [uvm_common.h:80–106](https://github.com/NVIDIA/open-gpu-kernel-modules/blob/580.178.04/kernel-open/nvidia-uvm/uvm_common.h#L80-L106): debug/error macros conditional on debug prints. Missing logs do not prove no error.
- [uvm_channel.c:984–1075](https://github.com/NVIDIA/open-gpu-kernel-modules/blob/580.178.04/kernel-open/nvidia-uvm/uvm_channel.c#L984-L1075) and [uvm_gpu_semaphore.c:726–775](https://github.com/NVIDIA/open-gpu-kernel-modules/blob/580.178.04/kernel-open/nvidia-uvm/uvm_gpu_semaphore.c#L726-L775): barrier and semaphore tracking independently reconfirmed, as in previous upstream report.

## New fork-side evidence

At source parent, kernel-open/uvm_bridge/uvm_bridge.c lines 132–140, 370–390, 900: channel notification is a zeroed embedded NvNotification. Whole-file search for error_notifier finds declaration and returned pointer, no explicit live writer. Poller lines 246–305 handles PBDMA SW_METHOD, logs selected other intr0 only with debug_trace, forwards replayable fault ISR, but does not publish this channel's error notifier. This is a plausible missing error-propagation path (not proof hardware fault occurred). Need exact stock notifier ownership, channel identity, error code/ordering, and upstream RC path before a fix; no guessed notifier values, no timeout-as-success, no raw MMIO changes.

DMA ownership: reports/dma-ownership.txt and dma-linux-bridge.txt already document a core Manager and Linux coherent backend. kernel-open/nvidia/dma_adapter.h declares actual coherent DMA allocation/map/unmap/release and checked synchronization, opaque tokens, PCI lease, lifetime rules. It is not a drop-in for UVM: bridge must provide live CPU pointers to stock UVM; backend intentionally avoids exporting them and ordinary CPU access is quiescence-gated. Current bridge uses kvzalloc/alloc_pages_exact + CPU physical address and frees backing directly. A future adapter must bind correct device, use device DMA identity, retain lifetime until actual CE stop and unmap/TLB completion, preserve CPU/GPU sharing semantics and handle partial initialization without freeing live pages. No blindly switching all allocations to coherent API or adding streaming sync after the fact. Need exact stock allocator evidence and real device DMA domain before claiming this explains PCIe.

## Read-only operator evidence request

Historical failed logs and guest IOMMU state were not retained in available prior context. On the existing stock-driver Ubuntu VM (not Proxmox host), do not open GPU devices, stop services or change module state. If checkout is clean, fetch and fast-forward only the dedicated fork branch (or use a separate clone). Run:

    python3 tools/gv100_pcie_evidence.py --bdf 0000:01:00.0
    sudo journalctl --list-boots
    sudo journalctl -k -b -1 -o cat --no-pager | python3 tools/gv100_pcie_evidence.py --journal -

Select the actual failed boot index instead of -1 if different; if no retained journal, report unavailable rather than repeating workload. Pipeline output only; do not share raw kernel logs. Current PCI metadata does not establish old DMA addresses, group presence does not establish translated mapping, no group does not exclude host VFIO IOMMU. Marker counts are candidates, not unique events or proof of absence. Existing bridge trace is optional and may have been off. No need to rerun previously passed smoke. If metadata/log is insufficient, continue offline exact allocator/RC analysis and plan bounded diagnostic, not unchanged hardware replay.

## Next engineering gates

1. Check operator evidence and record sanitized aggregate in follow-up; narrow DMA vs channel fault path. Exact 580.178.04 stock alloc/CPU map/channel teardown and RC notifier evidence needed before changes. Reuse existing DMA fixtures and manager where applicable, do not claim new physical coverage from existing tests.
2. Build production-connected offline fixtures for address provenance and failure retention; do not represent a disconnected model as a fix. Map failures, runlist errors and pending hardware must not be reported as success or released unsafely.
3. Before any new hardware run, full 30/30 gate and explicit approval under REPRODUCE.md. No stress, power/clock change or repeated managed hang.

C001 source gaps remain valid; direct external PTE generation is lower priority for this exact stack than the page-tree prep/CE/error paths. PWR/THERM gates remain open.
