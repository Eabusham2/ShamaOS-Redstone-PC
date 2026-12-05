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
