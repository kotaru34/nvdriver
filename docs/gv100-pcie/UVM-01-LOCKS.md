# UVM-01 / REC-01 — lock domains, ownership and recovery constraints

Source snapshot: f4a988dafca8ab6c042f3b90f8f886aab3afdd40. Static audit, not a proof of a race in the failed guest. No changes to kernel code.

## Confirmed lock separation

- kernel-open/nvidia/gpu_owner.c:49 declares rm_api; 429–430 implements nv_rs_rm_api_lock/unlock on it. src/nvidia/kernel/uvm_interface_ffi.rs:27–54 uses this lock for UVM_IFACE. Its channel allocation (585–665) calls rmapi_node::uvm_hw_map_range/bind/submit while held. rmapi_node.rs:825–910 directly accesses mutable LIVE_ENGINES.
- kernel-open/nvidia/rmapi_node.c:79 declares a **different** mutex nv_rs_rmapi_lock. Lines 1181–1204 execute ordinary RM ioctls under this lock; src/nvidia/kernel/rmapi_node.rs:1496–1545 obtains mutable LIVE_ENGINES (including interrupt servicing, PMU control, execute_full). C rmapi_node.c:1581–1600 also uses this mutex for RC recovery; Rust rmapi_node.rs:1041 obtains mutable LIVE_ENGINES. No common lock established on these paths. Different locks protecting the same mutable static may permit overlapping mutation, a potential Rust aliasing/data-race hazard as well as register/runlist ordering hazards. Need full caller/activation/IRQ review and exact stock lock hierarchy before selecting a common serialization boundary. Do not simply acquire a second lock or replace either lock mechanically.
- kernel-open/nvidia/uvm_node.c:64–101 uses a third mutex nv_rs_uvm_lock for the native fault worker, releases it before calling RM RC for a cancelled instance, and synchronously cancels work on stop. Crucially uvm_interface_ffi.rs:371–380 stops this native poller when stock UVM takes fault ownership, before acquiring rm_api. Therefore the native RC entry point from that worker is **not established as the fault path in the stock-UVM experiment**. The C bridge's PBDMA/fault poller is separate (uvm_bridge.c:246–305). Need trace stock-UVM callback path and actual non-replayable handling; do not assume extending native RC alone fixes the hang.
- kernel-open/uvm_bridge/uvm_bridge.c:379–429 uses g_bridge_lock for slot publication and free. Allocation (878–900) binds/submits hardware before C slot publication; there is a window in which the channel exists in Rust but no bridge notifier exists. Destruction (919–925) calls FFI then frees backing outside the Rust lock. Module exit (1586–1621) cancels poller but directly frees retained backing; stopping a CPU worker does not prove GPU quiescence. Existing teardown status loss from C004 remains.

## Required invariants for future production-connected fixtures

1. Fault attribution requires live device, full instance identity including aperture (not CHID alone), generation/lifetime and correct TSG scope. Reject stale or ambiguous identity; never broadcast an unattributed error.
2. Publish stable notifier ownership before channel scheduling, ensure writer/reader lifetime and memory ordering, no callback into unloaded bridge. No user pointer or borrowed registry pointer surviving a lock drop without a lease.
3. Preserve exact stock UVM fatal/reboot semantics; distinguish replayable faults from fatal ones. RC notifier status is not a GPU completion event.
4. Failure after hardware publication must keep backing pinned until hardware stop and mapping invalidation proven. Failure of disable/preempt/runlist removal/unbind is not permission to free. Account for module exit, GPU removal, C slot exhaustion and partial allocation.
5. Define single ownership/lock order for LIVE_ENGINES, UVM registry, bridge slot and asynchronous workers. Test contention and cancellation before runtime changes; never wait for work holding a lock that worker needs.

Existing REA reports and exact stock source are prerequisites. No live REA, Rust toolchain or full source checkout in this environment. No claim these are implemented invariants. No disconnected mock presented as a production fix.
