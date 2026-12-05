# Streaming Native Traces Implementation Plan

> **For agentic workers:** Use superpowers:executing-plans for this scoped implementation. Root owns independent review and commits.

**Goal:** Keep every selected native contact on every existing observed scenario tick without retaining a tick-sized trace or final JSON in RAM.

**Architecture:** Add explicit `--trace-jsonl PATH` to the sparse runner. Stream one compact LSB-first hexadecimal sample record per existing post-initial scenario tick, with an exact provenance/contact header and complete count/backend-state footer. The ordinary JSON path stays unchanged. A context-managed Python iterator checks a caller-pinned whole-file digest/byte count and exact expected header, validates every record and identity, and grants `.verified` only after footer and EOF.

**Tech Stack:** Existing Rust/serde/serde_json/sha256sum and Python standard library. No dependency, engine, tick/physics or release-registry changes.

**Spec:** Root's authorized streaming-trace task and `docs/NATIVE_RUNTIME.md` selective-trace/snapshot contract.

## Global constraints

- Work only in the B65 `separate-placement-seals-20261205` worktree; the original linked clock checkout and all existing binaries/prepared sources stay frozen.
- Own sparse `main.rs`, new `mchprs_trace.py`, existing sparse-runtime tests and focused runtime docs only. No new test files or evidence archives.
- Header binds exact source/world/scenario/local harness/engine/backend pins and ordered native Java coordinates. Observation sequence is zero-based; absolute tick is `initial_ticks + sequence + 1`.
- No sample/contact loss, queue drain, hidden ticks, geometry/world clipping, internal-state seeding, qualification by labels, or complete-world validator registration.
- Exclusive output creation; incomplete output survives failure. Final report binds actual trace bytes, digest and schema. Strict readers reject duplicate keys/records, gaps/reordering/truncation, wrong bits/counts/provenance/backend/coordinates and changed file identity.
- Native verification is limited to <=4 chunks, about <=4k nonair, <=256 MiB child RSS, <=30s each. Build only in a new private target, jobs=1, after checking >=8 GiB free disk. No CI, worker signals, commits or pushes.

## Approach and interface

A full trace in final JSON remains the compatibility path. Optional streaming removes only its retained arrays; it does not change any observations or assertions. JSONL was chosen over a new binary format because each record remains inspectable and can be strictly checked without another dependency.

`TraceReader(path, *, expected_sha256, expected_bytes, expected_header)` is a context manager/iterator. It exposes immutable `.header`, ordered `.contacts`, `.footer` after verification and `.verified`. Each `TraceSample` has `.sequence`, `.tick`, `.bits: bytes` and `.value(name)`. The oracle must consume the reader completely before accepting its result; unconsumed context exit fails.

## Tasks and review focus

- [x] Add existing-file unit cases for every reader integrity boundary, partial-consumption refusal and bounded memory; observe the absent reader fail, then implement it.
- [x] Add sparse runner writer/argument tests and small native parity cases; preserve the default report and snapshot/backend refusals. Implement no-overwrite streaming, exact bit packing, source binding and durable footer/digest publication.
- [x] Check free disk and prepare/build the unchanged pinned engine in a fresh private directory/target with jobs=1; run only tiny bounded fixtures and focused unit tests.
- [x] Document the exact wire schema and iterator, coordinate it with the input oracle, review the diff and return frozen source/test results to root before commits.

**Review focus:** An apparently complete footer with a wrong expected digest, reordered samples, malformed unused bits, a replaced same-content inode, forged engine/backend pins, or early consumer exit must never grant verification. Native parity must include a real saved actuator and preserve live pending work and every default trace value.

**Initial ledger:** Read the complete sparse runner and existing sparse-runtime test file. The authorized task supplies the design constraints; no additional approval gate is needed. Initial-tick settling remains explicitly declared but outside the legacy observation window, as confirmed by root. At task start, no builds/native runs had occurred.

**Validation:** The new reader first failed with its missing module. New Rust writer/CLI tests first failed on the missing writer/schema/parser; after implementation both pass (20 unrelated Rust tests filtered). Read-only reader properties also received an observed RED/GREEN case. Final focused Python run: **43 passed, 44 deselected, no skips** in 2.83s (`pytest tests/test_mchprs_sparse_runtime.py -k stream_trace -q -o addopts=` with the new private runner bindings). It includes 34 reader cases and 9 tiny native cases. The reader's 10,000-sample memory case stays below 2 MiB traced Python allocations. All native child invocations enforce 30s and measured <=256 MiB RSS on one-chunk/eight-nonair saved fixtures. They cover interpreted/compiled sample parity, all 1,692 ordered labels, live pending work, identical quiescent snapshots, incomplete output after assertion/snapshot refusal, no overwrite, explicit capture and no-owned-feature/invalid backend refusals.

**Build/source scope:** Checked >=8 GiB free before each Cargo operation, used jobs=1/offline/locked and new private targets. Copied the independently pinned f9e + terrain8eb + owned e83 engine into `/private/tmp/shama-streamed-native-traces-20261205`; old prepared sources and 4d/c667/f810 binaries were never written. The owned and no-owned-feature binaries live in different new targets, so neither overwrites the other. Pinned-engine dead-code/default-feature warnings remain unchanged. There are no dependency/version, snapshot, physics or release-registry changes. The 1,692 labels alias the same tiny saved circuit and establish packing/stream integrity only. Root receives source/binary pins outside the repository and owns independent review/commits.

**One strict-reader review fix wave:** Read the full private review. Six new negative cases reproduced acceptance of nested `3700.0`/`3700`, Boolean/integer aliases, normalized non-JSON expected binding types and an impossible pending peak. Header comparison now checks recursive exact JSON types (finite scalars, string object keys, ordered arrays, object key order ignored), without granting the report header authority. Footer validation enforces `pending <= peak <= scheduled`. A positive reordered-object-key case preserves compatibility. One complete focused run after the fix passed **50 cases, 44 deselected, no skips** in 1.45s, including all original 43 checks and the unchanged tiny native binaries. No Rust source, engine, binary, build, sampling, file identity, EOF/hash or immutable-reader contract changed. Preserve the original `ready-source-pins.json`; the replacement pin record identifies this reader-only wave for the same reviewer's scoped closure.
