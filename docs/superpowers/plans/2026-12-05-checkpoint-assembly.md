# Checkpoint Assembly Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans. Steps use checkbox syntax for tracking.

**Goal:** Assemble trusted, fully audited local component checkpoints through the existing full-system preparation and resource gates.

**Architecture:** Add a Python-only logic-factory seam to system_build.prepare_system; its default preserves current synthesis. Prepare a private operational driver that serially seals ordinary components, uses existing qualified control factories, and binds the complete mapped shell through prepare_bounded_logic. Do not add a new public CLI requirement or publish a world.

**Tech Stack:** Existing Python 3.12 environment, bounded_checkpoint and bounded_system.

**Spec:** docs/REQUIREMENTS.md and docs/BOUNDED_BACKEND.md.

## Global Constraints

- Preserve 96 KiB RAM, 4 KiB cache, 8 KiB execution, 200 KiB flash, 16 KiB VRAM, 320x180 display and all nine applications.
- Preserve source, mapped-file and geometry pins; audit complete components serially with seal_partition. Reuse cannot trust acceptance labels.
- The same prepare_system external ports, fabrics, global nets, conservative resource preflight, exact union, final world gates and empty release acceptance registry remain required.
- Never load real large graphs, execute real component placement, touch cloud Git metadata, send process signals, or monitor CI for this task.
- Extend existing tests only. No new test files or evidence archives. No dependencies.
- Work only in /private/tmp/shama-completion-linked-20261205, current base 649ea1ea113c3c2799bc8f571cbe1ff35fc258f3. Root owns committing/pushing.

## Review Focus

- Default callers must retain their existing synthesis behavior.
- Factory errors must stop preparation rather than fall back to rebuilding components.
- Incomplete or mismatched shell bindings must fail through the original strict shell check.
- Insufficient disk must prevent exact-union/world emission with checkpoint logic too.
- Specialized clock/startup placement must retain its native qualification checks.

---

### Task 1: Connect trusted checkpoints to full system preparation

**Files:** Modify src/shamaos/system_build.py and tests/test_bounded_system_backend.py. Update docs/BOUNDED_BACKEND.md for the Python-only seam. Private operational driver goes under /private/tmp/shama-checkpoint-assembly-20261205, outside the repository.

**Interfaces:** Extend prepare_system(config, *, build_dir='build/physical', yosys='yosys', logic_factory=None). When present, call the factory with the same keyword arguments currently passed to _prepare_partitioned_logic; use its complete logic through the unchanged remainder of prepare_system. The private driver uses seal_partition and prepare_bounded_logic, with existing qualified factories for specialized control components. It must be prepare-only by default; real artifacts cannot load without explicit launch.

- [x] Add meaningful tests in the existing backend test file for the default path, factory failure propagation, complete sealed tiny-pipeline parity, strict shell rejection and preflight rejection before exact union. Reuse existing fixture/test helpers.
- [x] Run the new cases before implementation and observe the missing seam fail.
- [x] Implement the minimal seam and private driver; avoid duplicating core placement/routing algorithms or adding public CLI/config formats.
- [x] Run the focused backend tests with actual native fixture coverage and zero unexpected skips. Existing private sparse runner is available; coordinate with root before native cases so only one native world job runs.
- [x] Review diff for preservation of the original gates; write concise task report and return to root for independent review. Do not commit until root coordinates staging.

### Task 2: Ingest separately pinned placement and graph/plan artifacts

**Design:** Finished frozen workers emit an ordinary `EgressCluster` pickle and a separate `(Graph, plan)` pickle, so the existing complete-`BoundedPartition` loader cannot consume them. Add `seal_placement(artifact, *, expected_sha256, mapped, mapped_sha256, graph_plan, graph_plan_sha256, top, surface_y, maximum_y, emitter_source_sha256, cache)`. Keep `seal_partition` unchanged for the seven legacy whole-partition artifacts. Both APIs share one complete audit, cell-index and geometry-only projection path; neither writes another whole-partition pickle.

**Approaches:** Optional mode arguments on `seal_partition` would mix two payload contracts. A separate loader and a shared sealing implementation keeps the legacy contract clear without duplicating audits. Root accepted the separate API on 2026-12-05.

**Constraints:** All public changes/tests for this task use `/Users/eyadabushama/.codex/worktrees/separate-placement-seals-20261205/ShamaOS-Redstone-PC`, branch `codex/separate-placement-seals-20261205`, base `f220675`. The earlier private linked checkout is frozen for an active clock producer and must remain untouched. Modify only `src/shamaos/bounded_checkpoint.py`, existing `tests/test_bounded_system_backend.py`, this plan and `docs/BOUNDED_BACKEND.md`; adapt the existing private assembly driver after API checks. Root owns commits/pushes. No large inputs, real recipe, native jobs, CI, signals, new test files or evidence archives.

**Audit/memory contract:** Verify every input pin and current BOOT/emitter pins before any pickle decode. Decode only the pinned ordinary two-item bundle, release its cached Graph before fresh `Graph.read` of the actual pinned map and before placement loading, and independently audit the complete plan against that fresh graph. The map may be relocated byte-for-byte; the dead producer path is not authoritative. Load only an ordinary complete EgressCluster, use the actual BoundedPartition class audit for conservation, original ports, planned clocks, routing and full world-height checks, and retain source-end guards. Hold the serial lease through the audit/projection, release the fresh graph/plan before returning the file-backed facade, and continue forbidding Graph in geometry caches. Never translate or alter input geometry.

**Interfaces:** The private `PartitionRecord` gains optional `graph_plan: PinnedFile | None`. Ordinary records with it call `seal_placement` using the explicitly derived local envelope; ordinary records without it keep `seal_partition`. Qualified control records keep their production factories and reject an ordinary checkpoint/graph-plan bundle.

- [x] Extend the existing test file with real tiny mapped pipeline/placement ingestion, relocated-map parity, cached/fresh graph lifetime checks, bad/missing pins before decode, malformed payload/top/envelope rejection, incomplete-plan and missing-cell/port/clock rejection, end-source guards and serial-lease/projection checks.
- [x] Run the new tests before implementation and confirm the absent ingestion API fails.
- [x] Implement the separate loader and shared strict audit/projection path; run the new cases plus the existing non-native checkpoint/API cases.
- [x] Adapt and graph-free check the private driver's optional bundle pin and ordinary/qualified routes, preserving default preparation and the seven legacy paths.
- [x] Update the backend documentation and review the final diff; report exact focused checks and return to root for independent review before commits.

**Review focus:** A valid partial cached Graph claiming the full map hash must not replace actual-map conservation; missing map/bundle/placement pins must stop before unpickling; late source changes must fail; cached Graph lifetime must end before fresh map/placement loads; no Graph may enter the returned geometry projection.

**Ledger:** Read the complete existing seal implementation and backend test file. No AGENTS.md applies. The isolated worktree started clean. Execution is authorized by root's detailed task and accepted design; no additional design/commit approval is inferred. Focused tiny-map and existing non-native API tests replace broad/native baselines under root's explicit scope.

**Validation:** The new ingestion case first failed because `seal_placement` was absent. All 22 initial ingestion cases then passed, followed by 41 new and existing non-native checkpoint cases. Final source review found that the existing logical `audit_plan` omits container-hash/encoding metadata: a new wrong-plan-map-hash case reproduced acceptance of a mismatched source pin. The separate loader now requires all fresh map-source fields except the relocatable path to match; that case and the complete focused selection pass: **42 passed, 22 deselected, no skips**, using `PYTHONPATH=src:tests PYTHONPYCACHEPREFIX=/private/tmp/shama-separate-seals-pycache-20261205 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 /private/tmp/shama-ci-check-0da3255/bin/python -m pytest tests/test_bounded_system_backend.py -k 'checkpoint and not run_the_complete_saved_pipeline' -q -o addopts=`.

**Private preparation check:** Syntax and metadata-only review passed with an audit hook denying every pickle/JSON/JSONL open and subprocess/signal action: four separate-bundle records, all ordinary legacy records, and the qualified factory inventory remain prepare-only; malformed bundle pins and a bundle on a qualified component are refused. No attempted input/job action occurred and no recipe was launched. The exact original private driver was preserved as `checkpoint_assembly.py.pre-separate-placement`, SHA256 `c10378c5c1ff04b60ef27ecf266a58da5d29056312c1347068e347bd52c6773e`, without rewriting historical reports. Public/private source changes are frozen for root review; no commit/push or real worker input was used.
