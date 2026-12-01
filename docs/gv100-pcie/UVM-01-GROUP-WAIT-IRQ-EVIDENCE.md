# UVM-01 — original group-wait interrupt entry and evidence acquisition (C055)

## Accepted C054

Operator confirms both targeted fifo_irq_callbacks tests passed, then check_kernel_module.py returns all 11 true with largest stack 1000/1024, inactive IBT (non-ENDBR counters). No raw host counts, exact HEAD or module hash in this receipt; associate with C054 by continuation, not a cryptographic attestation. 28 targeted core, 15 host integration, 2999 scoped original-instruction executions, C042 C fixture 4350 checks, C051 25 C groups. No new GPU experiment, no proof of actual IRQ concurrency, emitted unused Rust callback code, runtime or full validation. Do not repeat accepted tests/build without relevant changes.

## Correct the target, not the hardware policy

Read the saved original 580.178.04 dossier reports/channel-invalidate-rea/_nv028339rm.rea.json, SHA256 of subject 5269a23ffba19a17fe16f076463e7ad4151254659441d1711bee6c6221ff6f4b. These are Ghidra analysis addresses, not ELF offsets.

- PBDMA busy path at 0x66c5c4a–0x66c5c55 loads the retained controller pointer originating from GPU+0x2110; RDI=GPU, RSI=controller, EDX=0, ECX=0; calls 0x690b2f0, resolved in the same dossier to _nv037739rm. Then yield and shared timeout check line 0x4b6.
- Engine busy path 0x66c5db0–0x66c5dba likewise passes GPU/controller and zero/zero to the same entry, then yields/checks timeout line 0x4f7. The saved callee body metadata describes 327 instruction bytes, 357-byte address span, not the body instructions themselves.
- Nonreplayable fault phase is different: _nv059477rm(out,GPU), then the actual GMMU+0x2e0 indirect service call, followed by yield and timeout check line 0x53d. Stable fault sampling may then invoke GMMU+0x408 if service occurred; C043 already adds independent deferred completion. Do not replace this with FIFO PMC-bit acknowledgement.
- fifo_bringup.rs explicitly identifies a missing _nv037737rm service in its earlier startup preempt path. That is a separate call-site claim and is not evidence that _nv037737rm is the direct _nv028339rm callee. Earlier C050–C054 descriptions used it as shorthand; correct the group-wait target to _nv037739rm. Relationship of the two wrappers remains unverified.
- Existing gpu/stall_scope.rs implements a PMU-scoped one-pass traversal; its fixture oracle compare_original_scoped_pmu_dispatch expects 56 rows, not evidence of full group-wait dispatch. PMU WAIT_SOURCES [0xe,2,1,7] is not the selected group-wait scope. Do not merely substitute a different mask or reuse StormGuardedServicer. Existing registered-service ordering, connected checks, augment, thermal, diagnostic and context restoration need to be compared to actual wrapper. No new dispatcher implementation before its evidence.

## Offline evidence acquisition

Direct REA MCP unavailable in this session. Existing saved call-site dossier and source are accessible, but the full target body is not established by them. GitHub default-branch search returned no matches and targeted dossier paths were absent; this is not proof that no other archived evidence exists. Use the existing tested digest-pinned private collector, extended with group-wait-irq profile: exact named _nv037739rm and _nv037737rm, candidate shared traversal helpers _nv013843rm, _nv013844rm, _nv037731rm (documented in stall_scope.rs), and _nv059477rm from the fault path. Inclusion does not assert the candidates are direct callees. No symbol offsets guessed; select exact .text FUNC symbol and size, reject ambiguity, enforce size bounds, include relocation-bearing objdump output and per-file SHA256, recheck original digest, exclusive private archive creation. No native execution, hardware access, arbitrary kernel reading, or raw proprietary listing committed.

Analyze returned archive privately: verify manifest/profile/digest, member count, listing hashes and bounds; map direct calls and indirect slots, branch conditions, context entry/exit, original mask semantics, status/diagnostic ordering, and distinguish group wait vs startup vs fault dispatch. Collect only newly missing helpers after that. Then build scoped instruction oracle with explicit fixture callees before implementing actual selected original algorithms. Existing C051–C054 ownership code remains inactive; no live call or change to GPU policy. No further speculative wrappers. UVM/PWR/THERM gates remain open.

## Subsequent collection receipt

Exact C055 operator manifest received, six named functions, original digest matches, 2482 ELF symbol bytes. See [C055 manifest](checkpoints/C055-irq-collection-manifest.json). Archive not yet accessible; no listing verification or body analysis. Do not recollect.

## Subsequent archive verification (C056)

Private archive verified; actual wrapper relationship and source dispatch described in [original IRQ dispatch](UVM-01-ORIGINAL-IRQ-DISPATCH.md). New scoped instruction oracle pending. No new hardware evidence.
