# UVM-01 — selected Intr binder and registration evidence (C068)

## Accepted C067

Operator confirms tests passed after C067 four-target request; accept two new plus two regression core tests, no separate raw counts or exact HEAD supplied. Cumulative 6009 original scoped executions, 50 confirmed core (including confirmations by continuation), 18 host, C042 4350 fault-adapter checks, C051 25 groups. Prior static module gate11/11 stack1000/1024, inactive IBT unchanged. Collector succeeded; no new original execution, module or physical result.

Private helpers-C067.tar.gz read without extraction, 13307 bytes SHA256 c3602ba632125531b919b70c6e5d31432f96fb29dcfa81233d37c079975ecc92. Two unique regular files mode0600. Manifest equals operator summary for all reported fields; one listing 9594 ELF symbol bytes, 1580 lines, 1573 unique increasing addresses from 0xc47f10 through 0xc4a485, all inside declared extent. All seven relocation sites located in the listing. [Collection receipt](checkpoints/C068-C067-xrefs.json), [archive verification](checkpoints/C068-C067-archive.json). Raw listing and binary not published.

## Exact binder evidence

All seven anchor relocations are R_X86_64_32S in _nv005896rm (.text+0xc47f10), not direct calls. The two references to _nv037657rm are distinct branches assigning Intr+310; _nv037659rm relocation at c4889e flows via rcx to +308 at c48825. _nv037665rm -> +338 at c48a9a, _nv037628rm -> +3b0 at c49012, _nv037647rm -> +330 at c49cb1, local .text+0xc4ab20 (_nv037672rm) -> +318 at c4a2f0. Exact relocation addend is 12888864 (0xc4ab20). This is a profile-dependent binder, not a fully initialized object constructor.

First two selector words are zero-extended 16-bit reads from second and third arguments +0x10, respectively. Their upper bits (word >> 5) and low5 bits direct branches. A local restricted static walk of the listing for pairs in 0..95 recovered the pair (0x23,0x02) satisfying all six previously established selected GV100 anchor slots. This is not original ELF instruction emulation, nor a claim of uniqueness over all u16 words. Existing gpu_arch.rs selected GV100 root image includes word 0x23 at offset0x48 (separate object metadata); this is consistent, not proof of actual binder argument provenance. Need actual caller and second selector object before using this profile as live runtime gate.

Predicted selected assignments for all 91 contiguous qword slots from Intr+100 to +3d0 are encoded as symbolic expected target identities in the new instruction oracle. No raw target address used in Rust or production code. Selected critical slots:

| Slot | Original target | Role/evidence |
|---|---|---|
| 100 | _nv037770rm | selected binder slot; body not yet recovered here |
| 108 | _nv037608rm | existing intr_init entry-count provider |
| 1c8 | .text+0xc47c40 | ordered traversal post |
| 250 | .text+0xc47c90 | thermal finish optional callback |
| 2e0 | .text+0xc47cc0 | table nonstall route |
| 2e8 | .text+0xc4aa10 | table stall route |
| 308 | _nv037659rm | dynamic rows |
| 310 | _nv037657rm | table builder |
| 318 | .text+0xc4ab20 | existing constant zero |
| 320 | _nv037667rm | existing table init |
| 330 | _nv037647rm | fixed rows |
| 338 | _nv037665rm | dynamic row wrapper |
| 348 | _nv037760rm | thermal finish update |
| 388 | .text+0xc47cf0 | pre-HAL, actual mask mutation not yet established |
| 390 | .text+0xc4aae0 | auxiliary query |
| 398 | _nv037753rm | thermal finish repeat/value callback |
| 3a8 | _nv037553rm | pending augment |
| 3b0 | _nv037628rm | pending sample |
| 3d0 | .text+0xc4a9f0 | auxiliary pre callback |

Adjacent selector controls show that matching an individual slot is insufficient: 0x22/2 chooses _nv037646rm at +330; 0x24/2 and 0x23/1, /3, /0x22 choose local c4a670 at +310. No claim these are other named architectures.

## Existing initialization path, not a new substitute

Reopened gpu/intr_init.rs. It already implements _nv037522rm construct_engine, _nv037667rm init_interrupt_table (flags3), _nv037777rm pre_init_locked, _nv037772rm init_locked, _nv037773rm init_unlocked. PreInitServices::next_intr_service models _nv030645rm(GPU,&cursor,0x2271cc); after successful build, pre_init clears 0x10c8 bytes Intr+450 (179 x 24) then enumerates actual GPU child slots, calls child's method+18(GPU,child,table), GPU+160 (selected _nv031139rm empty), clears list+15c0. This is the separate actual source-handler registration path, not Intr+430 ordered route vector or Intr+15e8 service list. These algorithms exist with fixture tests and must be reused, not duplicated. Actual GPU child graph, casts and registration callback bodies, initialized Intr object and ownership remain missing; neither fixed PMC routes nor C067 Retained provides them. No production Rust change this checkpoint; intentionally avoid another synthetic owner until lower evidence identifies actual bindings.

## New instruction oracle and selected collection

tools/check_gv100_intr_binding_binary.py runs actual _nv005896rm with explicit fixture selector pair, 8 fill-pattern combinations for object/selector storage. Compares every one of 91 assigned qwords to relocated original symbol/local identity, entire object snapshot and unchanged selector storage. Five adjacent controls check distinct target assignments and unmodified outside slot range. Expected 13 scoped original cases (8 selected +5 neighboring). No fixture of binder body or real hardware, no actual caller provenance. Independent original execution pending; static walk is not a PASS of this oracle.

Extended tools/collect_gv100_intr_xrefs.py with explicit profile group-wait-intr-selected. Collect references to _nv005896rm, _nv037777rm, _nv037522rm including direct and address candidates; 12 mandatory exact selected bodies: _nv037770rm, _nv030645rm, _nv037553rm, locals c47cf0/c47c40/c4aae0/c4a9f0/c47c90, _nv037760rm, _nv037753rm, locals c47cc0/c4aa10. Existing bounded limits remain (512 sites, 32 bodies, 65536 symbol bytes, 1MiB listings). If combined enclosing candidate bodies exceed limits, keep mandatory selected bodies plus all bounded reference metadata, with explicit reason. Mandatory limit/ambiguous symbol fails rather than weakening bounds. Original C067 profile remains default; extra mandatory_targets metadata empty for that profile. No repeat C067 archive or tests. Exact caller and child registration evidence to inspect next; no proof of live HAL, mask immutability, GPU readiness, or deferred ownership. Local Rust/ELF/Unicorn/pyelftools unavailable; new oracle/collector not run locally. UVM/PWR/THERM gates open. No module/GPU/NInfer action.

## Subsequent evidence (C069)

All 13 C068 binder cases passed, all91 slot assignments verified for explicit 0x23/2. Private archive verified; _nv006534rm passes actual class-cast interfaces, not arbitrary GPU ID. Selected pre-HAL constant zero, no mask mutation. Selected child scan returns adjusted interface; actual graph and property binder remain pending. See [C069](UVM-01-INTR-SELECTED-LEAVES.md).
