# GV100 PCIe fork — current checkpoint

**Checkpoint C054 — 2026-12-01.** Repository kotaru34/nvdriver; development branch gv100-pcie-support. Exact experimentally tested upstream base: 4472b75ccd698fb96b6a3077d283e5a18cd63610. C007 adds bridge instrumentation; C026 adds narrow early UVM channel-parameter validation (target compile/ABI PASS C027), not a managed-memory fix. C001 adds a source audit and offline trace tool; see [C001](checkpoints/C001.md) and [UVM-01 audit](UVM-01-AUDIT.md).

## Resume here (including fresh chats)

Read root AGENTS.md, this file, BASELINE.md, REPRODUCE.md, docs/KERNEL_COMPAT.md and the relevant upstream HANDOFF.md sections, then inspect current branch history/diff against the base. Root AGENTS describes a different eight-GPU machine and REA MCP environment. Do NOT assume its BDFs, credentials, paths, permissions, reboot policy or hardware apply to our single V100 PCIe. Preserve applicable exact-logic and validation discipline. No direct access to the physical VM or upstream REA MCP is established; use repository reports, source, offline tests and operator-provided evidence. Do not pretend to have executed hardware or REA tools.

Goal: upstream-compatible robust support for Tesla V100 PCIe, initially 32 GB (10de:1db6/10de:124a). Work in small reviewable commits; keep upstream master untouched. Prefer board-specific discovery rather than globally replacing SXM2 constants. Defaults safe, no overclock or unrestricted power. Retain ECC and stock package compatibility. All logs in public repo must be sanitized: no private IPs, hostnames, tokens, credentials, private signing keys, proprietary blobs, or raw dumps. Preserve upstream attribution; check applicable per-file/project license and redistribution rights before release packaging. Do not publish extracted firmware.

## Current live state and evidence

The physical GPU has recovered under stock 580.178.04 after a full VM Stop → Start. Last confirmed action: stock managed test passed with NInfer and its two helpers stopped; service restart was instructed, not confirmed. The fork regression SM70 smoke compiled at C023; C024 records exact source/binary hashes; C025 confirms both SM70 cubins; not executed. C025 real pinned firmware preflight 6/6 PASS. C021 executed compat32 and all empty-target software controls successfully in nested KVM (C022 evidence); main hash matches C011. Cumulative 30/30 via alternate route, not one original full validation run or physical GPU parity. All prior physical outcomes are in BASELINE.md; procedure and lessons are in REPRODUCE.md. No need to re-run established passing checks until a relevant change requires regression validation. Record actual new results, never assume.

## Work queue and exit gates

| ID | Priority | Status | Exit criterion |
|---|---|---|---|
| UVM-01 | P0 | Open | Root-cause external map tracker hang; bounded explicit/managed tests on both stacks, correct results, no new hangs |
| PWR-01 | P0 | Open | Real board identification/limits and independently verified 250 W hardware enforcement on tested PCIe SKU |
| PWR-02 | P0 | Open | Correct hardware sensor discovery and calibrated telemetry; unavailable reported honestly, no estimated values masquerading as measurements |
| THERM-01 | P0 | Open | Confirm protection/thermal behavior before sustained workloads |
| ABI-01 | P1 | PASS (scoped static ABI; C027 UVM 8/8, modeset 13/13) | Portable strict Noble variable __versions parser plus synthetic tests; no weakening of CRC checks |
| INST-01 | P1 | Firmware 6/6 PASS; signed stage/MOK and rollback pending | Firmware preflight, Secure Boot/signing, isolated install/rollback; no stock package overwrite |
| REC-01 | P1 | Open | Safe cleanup, guest shutdown and restart regression |
| NVML-01 | P1 | Partial | Board-aware status and truthful unsupported capabilities; NInfer helper API audit |
| CUDA-02 | P1 | Blocked by safety | cuBLAS/SM70 tensor validation and NInfer correctness/stability, then comparison |
| CLK-01 | P2 | Blocked | Verified runtime clock/voltage control, stock defaults, optional HBM2 OC only after prior safety gates |
| REL-01 | P2 | Blocked | Published compatibility matrix, source/firmware policy, test evidence, review and release |

## Next engineering task (UVM-01)

C054: [checkpoint](checkpoints/C054.md), [FIFO IRQ callbacks](UVM-01-FIFO-IRQ-CALLBACKS.md). C053 2/2 host PASS (11 filtered), module gate 11/11 PASS, stack1000/1024. Stable allocation combines actual FifoIngress/CheckedIrq callbacks with mandatory checked provider, MSI/MSI-X only, no automatic rearm, retain on failed close/drain/free. Two targeted integration tests and compile pending. Original dispatcher and live runtime not implemented.

C053: [checkpoint](checkpoints/C053.md), [checked FIFO IRQ ingress](UVM-01-FIFO-IRQ-INGRESS.md). Operator C052 both host tests PASS and production gate 11/11 PASS, stack 1000/1024. Independent FIFO ingress uses actual FIFO IRQ spinlock and checked MMIO, fixed-route alias completeness and retained pending work; checked external service outside raw lock, no automatic rearm. Two targeted tests and production module gate accepted C054. No live callback or hardware action.

C052: [checkpoint](checkpoints/C052.md), [checked Rust IRQ owner](UVM-01-RUST-IRQ-OWNER.md). Exact C051 25/25 C scenario groups PASS and actual production gate 11/11 PASS, 1000/1024 stack. CheckedIrq retains actual GPU/probe key, C binding and stable callback owner through failed close and external deferred drain. Two targeted integration tests and production module gate accepted C053. No live caller or GPU action.

C051: [checkpoint](checkpoints/C051.md), [checked IRQ owner](UVM-01-CHECKED-IRQ-OWNER.md). Exact C049 2/2 host PASS (13 filtered each). Actual C IRQ checked transitions and explicit close slot, common successful arm rollback joins shared INTx too; 5 new fixture groups + 20 affected legacy cases and production build accepted C052. No new live caller or hardware action.

C050: [checkpoint](checkpoints/C050.md), [runtime/IRQ admission audit](UVM-01-RUNTIME-IRQ-ADMISSION.md). Operator C049 production module gate 11/11 PASS, largest stack 1000/1024; IBT gate inactive. Two C049 host results subsequently accepted C051. Static audit of current GV100 teardown boundary, foreign IRQ bind and quiesce failure. Documentation only; no hardware action. Next checked IRQ ownership/transition fixtures after host evidence.

C049: [checkpoint](checkpoints/C049.md). Actual C048 0/2 PASS: first test compared inactive original PBDMA scratch lanes as if count-valid; second blocked by poisoned fixture mutex. Corrected host oracle contract, plus strict 100-byte retained-vs-fresh Rust comparison and explicit CE2 inactive-lane check. No production changes. Both host tests accepted C051; production module gate reported PASS in C050 (context attribution).

C048: [checkpoint](checkpoints/C048.md), [retained FIFO topology](UVM-01-RETAINED-TOPOLOGY.md). Actual C047 1/1 PASS, 11 filtered. Actual FIFO stage now uses one retained GPU-owned cache, scoped reentrancy gate and fresh early-stage epoch, no stale publication. Two targeted host tests failed/blocked at C048; corrected C049 contract accepted C051. Changed production module gate reported PASS C050. NVDEC temporary path unchanged; no live UVM use or GPU action.

C047: [checkpoint](checkpoints/C047.md), [canonical runtime timeout owner and IRQ audit](UVM-01-RUNTIME-TIMEOUT-OWNER.md). Actual C046 3/3 PASS. Scoped installed View-backed TimeoutGpu, mandatory real journal service; one new host test accepted C048. At C047 temporary bring-up cache was not a retained runtime cache; raw IRQ callback alias and parked rm_api join require separate design. No live caller or GPU action.

C046: [checkpoint](checkpoints/C046.md), [thread timeout adapter](UVM-01-THREAD-TIMEOUT.md). Actual C045 3/3 PASS. Actual existing Entry/ThreadServices bound to selected OS timeout Io; mandatory live GPU state and journal provider, GPU timer unsupported. Three new host tests accepted C047. No live integration or hardware action.

C045: [checkpoint](checkpoints/C045.md), [bound group wait](UVM-01-BOUND-GROUP-WAIT.md). C044 3/3 PASS. Scoped binding of actual published topology, prestarted timeout Session and Ring, one platform borrow, explicit unresolved service callbacks, mandatory Ring deferred gate. Three composed tests accepted C046. No live provider or GPU action.

C044: [checkpoint](checkpoints/C044.md), [group topology](UVM-01-GROUP-TOPOLOGY.md). Actual C043 6+12 PASS. Selected topology from existing published cache with owner, capacity, row/tag validation and read-only status methods. Three new tests accepted C045, no live provider or GPU action.

C043: [checkpoint](checkpoints/C043.md), [deferred completion](UVM-01-DEFERRED-COMPLETION.md). Actual C042 C fixture 4350 checks and 3/3 Rust host tests PASS. Mandatory checked deferred/IRQ completion after stable sample; actual Ring retains notification failure and acknowledges local pending only after explicit IRQ check. Affected core tests accepted C044 (18/18); no live provider or GPU action.

C042: [checkpoint](checkpoints/C042.md), [PF fault pointer provider](UVM-01-FAULT-POINTER-PROVIDER.md). C040 5/5 and C041 3/3 Rust PASS. Added read-side capability on existing Linux/GPU-retained fault owners, 20-bit decoded GET/PUT with state and range gates. Three actual host integration tests accepted C043. No live caller or GPU action.

C041: [checkpoint](checkpoints/C041.md), [fault counter and owner](UVM-01-FAULT-COUNTER.md). C040 original counter archive verified 1/1; exact wrap-generation semantics corroborated by public same-version source. Reused actual Ring epoch and added opt-in live pointer observation capability, three tests accepted C042; C040 five tests also accepted C042. No real backing read provider or live integration, no hardware action.

C040: [checkpoint](checkpoints/C040.md), [bounded group wait](UVM-01-GROUP-WAIT-LOOP.md). Actual C039 4/4 Rust and 1952/1952 original predicate cases PASS, cumulative original 2999. Staged bounded selected wait orchestration with terminal errors and exact timeout reread distinction; five new Rust tests accepted C042. Counter helper archive accepted C041. No live provider or hardware action.

C039: [checkpoint](checkpoints/C039.md), [group wait observations](UVM-01-GROUP-WAIT.md). Actual C038 retirement progress tests 3/3 PASS. Exact saved original selected PBDMA/engine predicates and fault sample order implemented in safe FIFO core. Four Rust tests and 512+1440 original predicate oracle accepted C040. No full wait/provider or live integration, no hardware action.

C038: [checkpoint](checkpoints/C038.md). C037 failed compilation because safe core forbids unsafe_code (one declaration, eight test blocks). Corrected metadata-only API to safe Rust, preserved algorithm and test assertions, unchanged crate policy; any future real kernel provider must enforce ownership at its own boundary. Target tests accepted C039 (3/3 PASS); no hardware action.

C037: [checkpoint](checkpoints/C037.md), [retirement progress](UVM-01-RETIREMENT-PROGRESS.md). Actual C036 snapshot tests 3/3 PASS. Staged single-channel retirement on actual registry, selected original six-bit operation order, provider errors retain pending state and CHID. Legacy parent/slot deletion blocked while staged; no live caller or final release. C037 target compilation failed before tests; corrected C038, no hardware action.

C036: [checkpoint](checkpoints/C036.md), [retirement snapshot and lock boundary](UVM-01-RETIREMENT-SNAPSHOT.md). Actual C035 87/87 PASS; total 1047 original allocator/finalizer scenarios with fixtures. Added checked non-destructive runlist snapshot to real registry, three targeted Rust tests accepted C037 (3/3 PASS). Existing live path intentionally unchanged pending checked scheduler, lifetime and common lock. No hardware action.

C035: [checkpoint](checkpoints/C035.md). Actual C034 oracle failed in finalizer phase with original lower-free assertion 0x6e5 after early phase completed; likely reused Unicorn translated block bypassed newly installed hook. Independent CPU instance per phase, exact diagnostic sites and contextual traceback; no weakened checks. Target rerun 15+72 accepted C036, no runtime driver or hardware change.

C034: [checkpoint](checkpoints/C034.md), [zero-ref finalization and ownership integration](UVM-01-FINALIZATION.md). Actual C033 archive 2/2 verified, descriptor field/entry contract corrected; HAL cleanup traced. Existing native DMA/VRAM pin primitives identified with integration limitations. New original early-free/finalizer oracle (15+72 expected), local syntax/CLI/case counts PASS, actual C034 execution failed in finalizer phase; see C035. No new collector request, driver-runtime patch or hardware action.

C033: [checkpoint](checkpoints/C033.md), [descriptor retention audit](UVM-01-DESCRIPTOR-RETENTION.md). Actual private C031 archive verified 5/5 against prior receipt; generic map bookkeeping distinct from GPU descriptor lifetime. Original root memdescFree deferred branch corroborated in saved exact-digest REA and public GV100 USERD submem retention. Existing runlist preempt subset is not TSG preempt/submit. New two-target descriptor-retirement collector profile, 6/6 local fixture tests; target collection accepted C034. No runtime patch or hardware action.

C032: [checkpoint](checkpoints/C032.md), [channel retirement audit](UVM-01-CHANNEL-RETIREMENT.md). Operator bookkeeping collection manifest 5/5 matches requested targets; archive accepted C033; no repeat collection. New source evidence: lower scheduler polls can exhaust and return OK; parent destroy can bypass hardware retirement; shared internal VA cursor lacks documented range check. 12/12 static anchor matches, no runtime source or hardware change. Next inspect actual existing archive and original scheduler/descriptor lifetime before selecting common owner/lock and production-connected failure tests.

C031: [checkpoint](checkpoints/C031.md), [resource ownership boundary](UVM-01-RESOURCE-OWNERSHIP.md). Actual C030 lower wrapper oracle 504/504 PASS; total 960 original wrapper scenarios with fixtures, no GPU ownership proof. Reviewed resource Free/dup and original PMA scrub fixture limits. Bounded bookkeeping collector profile, 5/5 local fixture tests; target collection manifest received C032, archive accepted C033. No runtime change or repeated validation.

C030: [checkpoint](checkpoints/C030.md), [physical/virtual parameter contract](UVM-01-ALLOC-PARAMS.md). Actual C029 collector archive verified; three original helper bodies analyzed, physical allocator _nv046773rm resolved; extra proprietary physical-handle bookkeeping found. New lower wrapper oracle 448+56 expected, syntax/CLI only, target pending. No runtime patch or hardware action.

C029: [checkpoint](checkpoints/C029.md), [runtime ownership integration](UVM-01-RUNTIME-OWNERSHIP.md). Actual original wrapper oracle 456/456 PASS in isolated Python environment; no physical allocation or quiescence proof. Ordinary RM map_video is userspace BAR1 offset, not UVM kernel mapping lease. Bounded three-function ELF evidence collector, 3/3 local fixtures; target collection pending. No driver change or repeated tests.

C028: [checkpoint](checkpoints/C028.md), [binary helper graph and runtime ownership](UVM-01-ALLOCATOR-HELPERS.md). All nine private helper bodies analyzed; confirmed allocator rollback, dummy condition/release, DMA map flags. Existing PRAMIN owner is not BAR1 pointer, internal top VRAM outside low identity mapping. New targeted original-instruction wrapper oracle prepared (432+8+16 expected, local syntax/CLI only, target pending). No new driver source or physical action.

C027: [checkpoint](checkpoints/C027.md), [CPU mapping and memory lifetime](UVM-01-MAPPING-LIFETIME.md). Actual C026 bridge build/ABI 8/8 PASS. Original map/unmap/free bodies inspected and anonymous helper identities resolved. Fork FB allocation is RAM shadow, CPU map may return GPU VA token; not a real BAR1 mapping. Further helper bodies and existing VRAM/BAR1 ownership review before implementing. Docs only, no new runtime tests or hardware action.

C026: [checkpoint](checkpoints/C026.md), [binary allocator audit](UVM-01-ALLOCATOR-BINARY.md). Actual private original allocator/destructor disassembly analyzed, confirms dummy BAR1 and notifier allocation, scheduler status checks. Narrow early C bridge validation; local production guard 125 cases PASS, target C module build and ABI pending. Main unchanged. Next inspect original allocation/map/free helper bodies; no physical action.

C025: [checkpoint](checkpoints/C025.md), [allocator audit](UVM-01-ALLOCATOR.md). Actual SM70 cubins 2/2 and firmware 6/6 PASS. Public stock allocator, dummy BAR1 retain/release requirement and saved _nv028267rm status checks anchored; missing original allocator/destructor binary body evidence. No runtime patch or hardware experiment. Continue targeted local static analysis, not repeated validation.

C024: [checkpoint](checkpoints/C024.md), [stock channel placement/correlation](UVM-01-CHANNEL-PLACEMENT.md). SM70 smoke compilation accepted; no execution. Exact stock GPFIFO/GPPUT placement and Volta ESCHED 40-bit limit differ from fork unconditional sysmem; actual failure cause unknown. Offline tracker-to-C007 snapshot correlation, 7/7 fixtures. Cumulative 30/30 and scoped ABI unchanged. Continue exact allocator/descriptor analysis; optional read-only cubin and firmware preflight; no physical action.

C023: [checkpoint](checkpoints/C023.md). Real modeset compile and enhanced ABI gate 13/13 PASS; ABI-01 scoped exit met. Cumulative 30/30 unchanged. UVM-01 resumed: strict offline C007 snapshot comparison, local six test groups PASS. No real snapshots yet, no driver changes or physical experiment. Next compile existing SM70 smoke only and continue exact CE/ownership analysis. No repeated passing gates.

C022: [checkpoint](checkpoints/C022.md). Actual C021 empty-target nested KVM PASS, all six exits 0, clean unload, no oops, cumulative 30/30 via alternate route. Added strict modeset provider binary CRC/identity checks and compile-only route reusing retained C011 module; six helper fixtures PASS, actual modeset build and 13 checks pending. No new physical GPU action. Do not repeat unchanged validation.

C021: [checkpoint](checkpoints/C021.md). Actual C020 nested KVM preflight 8/8 PASS, both artifact hashes and kernel match. New execution bundle reuses verified C020 archive and serial receipt; guest checks read-only signing policy and fresh preflight, explicit operator approval flag, strict host result gate. Nine fixture tests PASS; actual empty-target load pending. Cumulative 29/30 unchanged. No physical GPU action.

C020: [checkpoint](checkpoints/C020.md). Reuse verified nested KVM/EDU artifacts instead of provisioning another full VM. Added diskless preflight-only runner and private initramfs builder; fixture 8/8 and local Debian chroot runtime smoke passed. Target Ubuntu nested preflight pending; no module load or GPU test. Cumulative 29/30 unchanged. Prepare and run using C020 commands; actual live requires separate approval.

C019: [checkpoint](checkpoints/C019.md). Operator compat32 build passed; main hash unchanged. Live runner failure recording hardened, mock tests 8/8; no new load or GPU experiment. Prepare separate GPU-free matching-kernel VM, copy and verify exact artifacts, run read-only preflight and return JSON. Actual live requires separate approval. Cumulative 29/30 unchanged.

C018: [checkpoint](checkpoints/C018.md). Real KVM normal and strict-IOMMU EDU both PASS, 4/4 IRQ-mode executions and RMAPI 457 each. C017 corrected expectation confirmed, EDU module hash unchanged. Cumulative 29/30 via alternate local route; only isolated live pending. GPU-free read-only preflight added and integrated before live insmod, fixture 5/5. Prepare static compat32 and separate VM; no load until specific approval. No driver changes or physical test.

C017: [checkpoint](checkpoints/C017.md). Both EDU modes fail old assertion line 318 for 0x208f; errno may be stale. Upstream f002da37 added constructor, exact public stock registration/constructor supports NV_OK; change only test expectation and capture actual RM status, keep 457 checks. Fragment fixture accepted 0/rejected three nonzero statuses. Rebuild only userspace C binary, new bundle, normal EDU rerun; IOMMU only after pass. No driver change or physical GPU run.

C016: [checkpoint](checkpoints/C016.md). Actual KVM normal EDU boot completed, both IRQ modes and all reported kernel assertions accepted; RMAPI userspace failed (missing two PASS records, failure marker). Local initramfs booted, 27/30 cumulative evidence via alternate prep, not full gate. Normal guest FAIL, IOMMU not run. Obtain existing serial.log RMAPI failure line/errno before changes or rerun. No driver changes or GPU run.

C015: [checkpoint](checkpoints/C015.md). QEMU 8.2.2 installed/available; edu and intel-iommu devices listed, ordinary user can access /dev/kvm. Actual KVM execution and initramfs preparation not yet evidenced. Run normal EDU then IOMMU only on success, using exact prepared bundle. No driver changes.

C014: [checkpoint](checkpoints/C014.md). Operator checked AI VM prerequisites: QEMU missing from PATH, static BusyBox present, /dev/kvm exists but ordinary user lacks access, matching boot image root-only. Explicit setup steps documented; no changes or guest runs yet. EDU on current VM without passthrough, separate GPU-free VM for future live load. No driver changes.

C013: [checkpoint](checkpoints/C013.md), [isolated EDU route](EDU-LOCAL.md). Both C012 target reruns passed; cumulative 26/26 selected host steps (not single run), guest Rust codegen 6/6 maxframe 984 bytes. New unprivileged QEMU prep/runner fixture-tested 4/4, actual target initramfs/QEMU runs pending prerequisites. Full gate and hardware safety remain open; no passed tests to repeat.

C012: [checkpoint](checkpoints/C012.md). Target host-only actual 24 PASS / 2 FAIL / 4 SKIP, 918 Rust tests passed. Timeout fixture 8/8 but missing rg blocks negative tests; replace with grep -E. Guest build failure log pending; independent hardcoded rustup path defect fixed and synthetic verifier tested. Rerun only failed steps, retain C011 evidence. No hardware run.

C011: [checkpoint](checkpoints/C011.md). Real target UVM bridge full build and 8/8 strict ABI checks passed (76/76/76). No repeat needed. Host-only validation route added (26 selected, 4 explicit skips; runner fixture 4/4, actual gate pending), native QMD header pinned and vendored. Full 30/30, PWR/THERM and hardware approval remain open.

C010: [checkpoint](checkpoints/C010.md). Generated UTS_RELEASE correct; old main Module.symvers missing/empty; target object pass retained. UVM gate now checks actual binary export CRCs against sidecars, synthetic Kbuild integration eight checks pass, deliberate binary-only CRC corruption fails. Fresh compile-only main build in detached worktree needed, then full bridge ABI gate. No new driver source changes or hardware approval.

C009: [checkpoint](checkpoints/C009.md). Actual C007 bridge object compile on Ubuntu 6.8.0-147-generic passed; all four source hashes independently matched. New optional --verify-abi full isolated build/check route synthetic-tested, target full link and CRC pending retained exact main artifacts. Kbuild release 6.8.12 vs headers directory needs actual UTS_RELEASE/vermagic comparison. No hardware run.

C008: [checkpoint](checkpoints/C008.md), [isolated compile](UVM-01-COMPILE.md), [InfoROM cache audit](PWR-01-INFOROM.md). Compile-only helper validated on real headers with synthetic fixtures; actual target bridge object build pending operator result. GpuProps cache discards decoded PWR; exact original board acquisition and semantic policy proof needed. No new kernel logic or power changes.

C007: [checkpoint](checkpoints/C007.md), [channel diagnostic](UVM-01-CHANNEL-DIAG.md), [power audit](PWR-01-AUDIT.md). Read-only CPU USERD snapshot implemented, host fixture and minimal kernel getter build pass; full bridge build/ABI/gate pending. No new hardware run authorized. Use exact CE/GPFIFO/root evidence and reviewed diagnostic experiment plan; power-policy contradictions and SXM2 calibration gaps now anchored. No changes to electrical policy.

C006: [checkpoint](checkpoints/C006.md), [stock fault path](UVM-01-FAULT-PATH.md), [installation preflight](INSTALL-PREFLIGHT.md). Real Noble parser counts and control CRC match C000; no repeat needed. Stock non-replayable fault bridge drops packets/returns zero or OK; exact ownership/CE failure investigation remains P0. Read-only preflight added, 6/6 synthetic groups; real pack/stage pending. Full validate_all includes module load (empty target), requires isolation and approval, not an offline-only gate.

C005: [checkpoint](checkpoints/C005.md) and [lock/ownership audit](UVM-01-LOCKS.md). Distinct RM and UVM lock domains access LIVE_ENGINES; native fault worker is stopped when stock UVM takes fault ownership. Confirm actual stock-UVM fatal path and serialization/lifetime before runtime patch. Parallel ABI checks now fail closed on absent/conflicting CRCs and compare each consumer separately, 11/11 offline groups pass. Stock-only real parser check pending; no GPU action required.

C004: [checkpoint](checkpoints/C004.md). Retained journals -5..-1 have no recognized fault candidates, Rust log lines on -2/-1, no bridge trace. No further historical scan needed now. RC fault handler only searches user RM channel table, separate UVM registry and notifier lack established linkage; teardown ignores preemption status, so do not simply publish errors or free live DMA. Continue exact identity/lifetime/lock evidence and production-connected offline fixtures. Parallel ABI-01 shared ELF CRC reader implemented and synthetic-tested; actual stock/bridge artifact regression pending.

C003: read [checkpoint C003](checkpoints/C003.md). Operator confirmed stock nvidia, 47-bit DMA masks, no guest IOMMU group. Historical boot -1 had no bridge trace and one broad candidate IOMMU line; corrected Default/fault false match. Re-scan retained candidate boots with updated evidence tool. Exact public stock RC notifier allocation, ownership and recovery semantics now anchored in C003; trace fork's separate UVM channel registry to real fault identity before code. No new GPU experiment requested.

C002: read [exact stock ordering and evidence request](UVM-01-ORDERING.md) and [checkpoint](checkpoints/C002.md). The failed invocation waits for page-tree preparation BEFORE external PTE fetch/write; focus on CE progress/error notification and DMA ownership, not speculative external PTE changes. Obtain read-only current guest metadata and historical log summary if retained; no new GPU test. Continue exact stock allocation/RC source and production-connected offline fixtures.

C001 completed the initial live bridge source reading and confirmed several static gaps; none is proven to cause the PCIe hang. Resume from UVM-01-AUDIT.md (offline diagnostic and next gate). Prioritize retained failed PCIe logs, exact stock mapping/root/status evidence and offline fixtures; do not repeat C001 source discovery or unchanged failed workloads. The original task description below is retained for scope.

Read reports/gv100-page-root.txt (existing exact completion/submission findings), analysis/closed-driver-580/uvm.md, HANDOFF.md stock UVM add_gpu notes, kernel-open/uvm_bridge/uvm_bridge.c, src/nvidia/src/uvm/interface_dispatch.rs and actual backing kernel handlers. Trace the stock external allocation mapping from uvm_page_table_range_vec_init through tracker/channel enqueue, CE pushbuffer, page-table mapping, semaphore and CPU visibility. Identify which previously verified stock register test does/does not exercise the failing path. Compare actual channel/PTE/GPFIFO semantics, ownership and memory ordering, not just symbol CRCs. Establish source-backed hypothesis before code. Design offline reproduction or a bounded diagnostic with clear failure markers; do not return fake completion or suppress wait. Request physical test only when useful, with explicit recovery plan. Do not repeat unchanged known-hanging workload.

In parallel, audit PWR-01/02 source references in BASELINE.md. Separate board profile, policy reporting, sensor discovery and physical enforcement. No change to power/voltage registers based on guessed I2C locations. No stress/benchmark until PWR/THERM gates satisfied.

## Checkpoint contract

Before any hardware test and at end of every coherent change/session, update STATUS.md (latest) and append immutable dated docs/gv100-pcie/checkpoints/CNNN.md for substantial milestones. Each checkpoint includes parent/tested commit(s), files changed, hypotheses vs confirmed facts, exact commands and outputs or sanitized evidence paths, test environment, validation results including failures/not-run, blockers, current hardware/stock/service state (or unknown), rollback instructions, next step and acceptance criterion. Never claim unrun tests pass. Keep baseline immutable; record corrections in new checkpoints. Commit checkpoint before asking operator to test; then record results in a follow-up commit. Use git history to recover if chat context disappears.

A new chat can start with: "Continue kotaru34/nvdriver branch gv100-pcie-support. Read AGENTS.md, docs/gv100-pcie/STATUS.md and linked baseline/runbook/checkpoints, inspect recent git history. Resume next open task without repeating verified experiments; do not touch hardware without operator approval. Update checkpoint after work."
