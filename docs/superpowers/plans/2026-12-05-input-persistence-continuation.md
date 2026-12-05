# Input Persistence Continuation Implementation Plan

> **For agentic workers:** Use superpowers:subagent-driven-development or superpowers:executing-plans. Steps use checkbox syntax for tracking.

**Goal:** Prepare and check a genuine reopened input-component continuation from verified nonzero saved state, preserving the captured input/ACK pipeline and FIFO history.

**Architecture:** Extend the existing chronological reference with strict reconstruction from physical semantic Q state. Add an explicit persistence predecessor mode and a separate reopen preparation/review API that derive state and saved lever levels from the revalidated predecessor/restore chain. Keep the current cold lifecycle unchanged by default, use the existing streaming trace reader and grade every actual register and original contact.

**Tech Stack:** Existing Python/Icarus input oracle, native input lifecycle, snapshot bridge and trace reader; no new dependency.

**Spec:** docs/REQUIREMENTS.md, docs/NATIVE_INPUT_LIFECYCLE.md. The current bridge explicitly leaves genuine second-process replay open; finishing persistence requires more than a cold all-zero restart.

## Design decisions and authorization

Resetting the oracle or accepting a caller seed would erase the saved state being tested. Reconstructing the existing reference from independently matched snapshot Q bits preserves its one-epoch captured bundle and history. Root selects this approach under the user's standing instruction to implement the remaining work autonomously with Sol 6.1 agents.

## Global constraints

- Preserve RTL SHA c55581cc8c399d5ca5460a70bc807fe54554e7cd7c7cdcdf9233e25f4ff0eba9, the actual 15386-cell map, all515 DFFs,16x26 FIFO bits,53 capture bits and92 ports.
- Preserve12 RT setup,12 RT hold,35/35 RT phases,70 RT period and actual C+7 Q checks. Public probe phase remains an explicit uncalibrated setting.
- Production APIs accept verified file chains, never a caller state dictionary. Internal reference tests may use physical-state fixtures but cannot issue native acceptance.
- Preserve all515 semantic Qs, capture_epoch, previous matrix/controller/ACK state, shift and overflow. count_storage encodes a one-hot occupancy with its empty bit complemented; it is not a binary count or thermometer code.
- All physical changes use saved original-input levers/use_blocks. No host Q initialization, internal drives, dropped contacts/rows, weakened source/world checks or trace materialization.
- Distinguish checked replay state/epochs from proof that a second OS process ran. Any process-independence claim requires independently bound launch evidence; otherwise keep it explicitly false. Component, whole-machine and release qualification stay false.
- No large maps/scenes, placement, synthesis, native engines, queued controls or CI polling in this source task. One bounded existing-file RTL comparison is permitted. No new test files or evidence archives; Root owns commits/pushes.

## Review focus

- Nonempty FIFO, duplicate payloads, urgent selection and exact/held/stale ACK behavior must continue identically after reconstruction.
- The captured53-bit bundle represents pending combinational work; reconstructing the reference must neither drop nor apply it twice.
- Nonzero initial Q and saved actuator/facade levels must be checked before the first new clock; cold-zero assumptions must not leak into replay.
- Equal counts cannot replace exact lane/history/state checks. Reject malformed complemented one-hot occupancy and nonzero unused lanes.
- Snapshot, trace, save, re-export and source mutations must fail through final return; old receipts or labels cannot replace revalidation.

## Execution ledger

- Base: c6c85ec0c9073a2d30464aadd9e59518fd6d2564; one inline task, no shared-task interface conflicts.
- Ruling: this approved plan and the requested private report carry the ledger; no extra worktree, subagents, commits or broad suite run are created, as Root explicitly owns those actions.
- Reference boundary: saved Q is the visible physical epoch; the existing Queue holds one logical epoch ahead. Reconstruct FIFO/history, apply the saved capture once using the unchanged chronological algorithm, retain the saved physical state, then consume new raw epochs.
- Process independence will remain explicitly false: this source API has no independently bound launch authority, and no PID labels will be invented.

### Task 1: Implement and verify the continuation path

**Files:** Modify src/shamaos/native_input_lifecycle.py only where shared reference/checker support is necessary; create src/shamaos/native_input_replay.py if a separate cohesive reopen API keeps that module readable. Extend existing tests/test_input_eviction.py; update docs/NATIVE_INPUT_LIFECYCLE.md and this plan. Do not change Rust, RTL, worldio or generic snapshot restoration.

**Interfaces:** Preserve existing default prepare_input_lifecycle/review_input_lifecycle/restore_input_lifecycle behavior. Add prepare/review reopen APIs consuming predecessor contract/result, verified restore receipt and independently supplied runtime pins. A production persistence predecessor must deliberately end occupied through real directed inputs; the existing default1185-epoch cold/reset/drain test remains unchanged. Exact API/schema names may be chosen coherently by the implementer and documented.

- [x] Add meaningful failing existing-file tests for reconstructing partial/full physical state with nonzero captured ACK/history and exact continuation versus uninterrupted source RTL/reference.
- [x] Implement strict physical-state reconstruction and occupied predecessor/replay vectors, preserving the captured pipeline, unused lanes and all original defaults.
- [x] Prepare and review a source/snapshot/stream-bound reopen scenario with all1692 contacts, nonzero initial Q, saved actuator levels, complete timing/state/public checks and final identity guards. Reject forged/missing predecessor chains before any actual map/scene access.
- [x] Run focused new/affected checks and one bounded existing-file source-RTL state comparison; preserve unsupported-host unit test coverage without claiming Windows native support.
- [x] Freeze hashes and a concise report for independent review. Root verifies and commits the completed source change. Real production placement/execution and full-machine acceptance remain separate unfinished work.

### Task 1 source verification

- Observed RED: missing physical reconstruction/occupied/replay interfaces, including duplicate/held ACK capture cases; later observed RED for a replay export comparison that ignored a changed level digest.
- GREEN: strict reconstruction, pending Shift, full retained FIFO, warm all-contact checks, seed/chain rejection and complete export checks.
- One bounded source-RTL run passed across 1,220 occupied predecessor plus 69 continuation epochs, all 515 state bits and 37 public bits, without any DUT state seed. No second RTL run was performed.
- Ruling: production revalidation independently repeats snapshot restore and canonical body comparison. Native save paths/region serialization can differ, but copied level configuration, complete physical body and matched semantic state cannot.
- Ruling: the explicit predecessor provides low clock and deasserted reset at the saved boundary. Unsupported clock/reset boundaries are refused rather than changed silently.
- No actual full map/scene, synthesis, engine, CI, launch/PID proof or queue/control operation was used. Tiny actual engine evidence reported separately by Root is not promoted to this component.
- Final focused selection: 110 passed, 7 deselected in 9.93 seconds; one separately permitted source-RTL comparison passed in 4.84 seconds. Python compilation and whitespace checks passed. Source is frozen for Root's independent review; no commit/push was performed.

### Consolidated closure fix wave

- Accepted review: `/private/tmp/shama-input-persistence-continuation-independent-review-20261205.md`, SHA f2dad6c2a54b0b2eba17cc7b22d7e1dc3199b4d4b2232d7cadc55f880f4a274e.
- Observed 13 RED guard/publication regressions before changes: original/earlier world and file windows, all five replay-owned same-byte replacements, late output mutation/replacement, and outputs within immutable worlds.
- Retained exact original-world inventory/stamps from verified fresh restoration, compared them with receipt claims, and kept both worlds through final return.
- Kept opening identities/expected bytes for predecessor and replay-owned contract/result/scenario/oracle/trace files. New canonical outputs retain their opening descriptor identity and precomputed SHA/size.
- Substantive hashing is followed by a metadata-only closure over both worlds and all files; public prepare/review perform that pass after their final substantive checks. No late rebaselining or native/process gate changes.
- Targeted closure selection: 17 passed. Root owns the combined 110-fast-plus-new run once after this fix. No further RTL, engine, large scene or CI run was performed.
