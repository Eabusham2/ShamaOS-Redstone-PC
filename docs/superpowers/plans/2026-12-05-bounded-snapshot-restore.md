# Bounded Snapshot Restore Implementation Plan

> **For agentic workers:** Use superpowers:executing-plans to implement this task. Steps use checkbox syntax for tracking.

**Goal:** Restore complete quiescent snapshots without retaining a Python entry for every source/output chunk or region.

**Architecture:** A private temporary SQLite inventory stores source coordinates and output state/entity digests. Indexed lookups reject duplicate output chunks and omitted source chunks; ordered cursors preserve independent full readback and the existing inventory digest. Bound the output region cache and compact each emitted region once. Retain the existing public API, exact native states and publication checks.

**Tech Stack:** Python standard-library SQLite, existing Anvil reader/writer and pytest.

**Spec:** docs/REQUIREMENTS.md, docs/NATIVE_RUNTIME.md; the user's existing instruction to finish the machine with bounded host resources and preserve all features.

## Design decisions

Python dictionaries grow with the whole world. Enforcing sorted input would avoid some bookkeeping but reject currently supported valid snapshots and would not preserve independent post-write verification. A temporary indexed database preserves arbitrary input order and exact validation with bounded working memory. Root selects this internal implementation under the user's standing autonomous implementation instruction.

## Global constraints

- Do not change source/engine/timing/capacity gates or issue runtime/release qualification.
- Keep the ownership compatibility author's files frozen until that change is reviewed and committed.
- Use one temporary database outside the published save; delete it on success and failure. Set a bounded SQLite cache, file-backed temporary work and no mmap.
- Keep at most 32 output region objects; one chunk/region decode and its fixed palettes remain bounded as before.
- Source/export provenance still retains metadata proportional to region files; this change bounds chunk bookkeeping and cached region objects, without claiming constant memory for the whole restore.
- Preserve the exact SHA-256 of compact JSON sorted source coordinates, original chunk counts, all comparator strengths, ownership masks and no-replace publication.
- Extend existing tests only. No engine, synthesis, large placement, queue or CI launch.

## Review focus

- Duplicates across separated input groups must fail; runtime-created extra chunks remain supported.
- Missing original chunks must fail even when counts coincide with different output coordinates.
- Negative and arbitrary input coordinates must retain the original sorted inventory digest.
- Temporary database, journal and native partial output must clean up after exceptions.
- Late source mutations must still be caught after compaction/readback.

### Task 1: Replace whole-world restore bookkeeping

**Files:** Create src/shamaos/snapshot_inventory.py; modify src/shamaos/mchprs_snapshot.py after the ownership commit; extend tests/test_native_snapshot_fastpaths.py and existing synthetic cases in tests/test_mchprs_snapshot.py; update docs/NATIVE_RUNTIME.md.

**Interfaces:** Internal SnapshotInventory(path) owns a fresh SQLite database. add_source(x,z), has_source(x,z), record_output(x,z,fingerprint,entity_digest), missing_source_count(), source_count, output_count, source_digest(), and outputs() replace the existing sets/dictionary. outputs() streams (x,z,fingerprint,entity_digest) in coordinate order. close() releases its handle; ExitStack and TemporaryDirectory own cleanup. Input coordinates/digests are already validated by the snapshot decoder.

- [x] Add existing-file cases for arbitrary signed source ordering/digest parity, duplicate output refusal, omitted-source rejection despite equal counts, and streamed output readback; confirm missing helper fails.
- [x] Implement the helper with primary-key tables and bounded SQLite settings, then run those cases.
- [x] After ownership closure/commit, integrate source enumeration, membership, output records/readback/counts/digest, and the 32-entry region cache. Add an actual tiny multi-region eviction/revisit restore and failure-cleanup regression; confirm the old unbounded path fails the resource assertion.
- [x] Run affected synthetic snapshot and fast-path tests. The separate bounded actual-native roundtrip was run after source commit `c6c85ec`, as recorded below.
- [x] Obtain focused independent review and run required checks. Root is committing the complete change with the portable existing snapshot tests. Complete-machine and production-scale resource acceptance remain open.

**Initial evidence:** Both new helper cases failed on the missing module, then passed. A real tiny restore with 44 chunks across more than 32 output regions failed the resource assertion with 45 live region objects (limit 34, including current readback objects). A separate 50,000-row synthetic inventory write/digest/readback checked all rows and no omitted sources, with 18,994 bytes peak traced Python allocation, a configured 2,048 KiB SQLite cache and mmap disabled. This measures inventory bookkeeping only, not whole-world restore RSS or production performance.

**Integration evidence:** After ownership commit `bc12404`, all 68 affected existing-file synthetic snapshot/fast-path cases passed in 4.16 seconds, with zero skips. This includes region eviction/revisit, missing original coordinates despite unchanged counts, separated duplicate runtime chunks, SQLite write failure cleanup, analog strengths, exact canonical output, ownership and final source-mutation refusal. No runtime or release acceptance flag changed.

**Final review and platform checks:** Independent review found no blocker and passed all seven new cases, including the revised host/unsupported-publication variants. Root's integrated selection with portable ownership snapshot tests passed 78 cases in 4.83 seconds, with zero skips. The tests inspect actual verified staging before calling the real publisher, so unsupported hosts retain explicit refusal and cleanup. Source compatibility checks also reconfirmed all 15 fixed emission pins and unchanged planner/lowering sources against the three frozen 83-file CPU/GPU/FS/ASM producer trees; no large artifacts were decoded.

**Separate tiny native verification:** Two fresh interpreted engine processes each ran a one-chunk, eight-nonair-block lever/wire/lamp fixture for 18 redstone ticks. Root restored each genuine zero-pending snapshot with the new disk inventory; read the on-state directly from native blocks before reopening; then the second process switched it off. Both restores retained eight owned blocks. Measured peak RSS was 3,391,488 and 3,407,872 bytes, below the 256 MiB check; each process had a 30-second timeout and four-chunk import ceiling. This exercises the real saved-state path, not the full515-register input component, production-scale memory fit or the complete computer. No complete-machine acceptance flag was issued.
