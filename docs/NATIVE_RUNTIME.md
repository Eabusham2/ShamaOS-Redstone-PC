# Native world loading and actual redstone execution

The experimental native-world runner loads a saved Java 1.20.4 world into one
connected, always-ticking MCHPRS `World`. It streams every saved Anvil section,
including terrain, and processes the pinned engine's real redstone updates and
scheduled ticks. This gives the project a working import and execution path for
saved fixtures. Complete-machine boot and application acceptance remain pending
the complete connected physical build and its timing tests.

The production capacities are **256 KiB flash, 128 KiB RAM, 8 KiB cache and
32 KiB VRAM**. The small fixtures below test loading and circuit behavior; they
do not replace or reduce those capacities.

## Run the Editor lifecycle across two engine processes

[NATIVE_EDITOR_LIFECYCLE.md](NATIVE_EDITOR_LIFECYCLE.md) documents the integrated
runner. It first independently checks a complete candidate's physical topology
and source/engine identity. It then types and saves text, types and assembles a
program, runs it, shuts down, restores the actual quiescent native snapshot to
Anvil, and starts a fresh engine process to reopen the text through Files.
Saved flash repeaters must retain the new files and all installed contents;
shutdown must clear the full physical cache. Tick budgets must come from
measurement of the candidate.

The runner's bounded fixtures and rejection tests pass. No complete-machine
positive execution has passed yet, and this Editor sequence does not satisfy
the other app, mining, fault, loading and client-view requirements. The full
release acceptance registry remains empty.

## Why the stock MCHPRS server needs a separate loading audit

The pinned upstream revision is
`f9e10d2572116bf5dcb9a36a305f28e40641a61a`. Its production server uses a
`PlotWorld` containing 32×32 chunks, or **512×512 blocks**, and 24 vertical
sections. Reads outside that plot return air and writes outside it are ignored.
Placing a connected machine across separate stock plots therefore does not
establish working connections between those plots.

The stock update loop ticks a plot only while a player is inside it. Its
`always_running` setting prevents the ten-minute unload, but the update loop
still stops ticking when the plot has no players. Faster `/rtps` settings,
larger client view distance and keeping a plot allocated do not fix these two
conditions. These statements refer to this exact pinned source, not every
MCHPRS release or custom server configuration.

Source: upstream [`PlotWorld` constants, block access and update loop](https://github.com/MCHPR/MCHPRS/blob/f9e10d2572116bf5dcb9a36a305f28e40641a61a/crates/core/src/plot/mod.rs).

## Boot and physical console scenario

For a freshly generated candidate, the scenario builder reads the physical
input origin and debug pins from `generated-manifest.json`, then reopens
`world/` and checks the actual Power lever, Editor and Home buttons and 111
visible lamps. For foreground checks the PC lamp at bit 16 must be off.
The CPU reuses the register file for OS calls while this lamp is on. The manifest's debug coordinates identify the input dust. Each
observed lamp lies three blocks north of its corresponding input. Run from the
source checkout for the candidate so the expected executable sizes come from
the same firmware.

```bash
python -m shamaos.native_console_scenario "$candidate" "$scenario" \
  --initial-ticks "$settle" --boot-ticks "$boot" \
  --editor-ticks "$editor" --home-ticks "$home"
python -m shamaos.mchprs_import "$candidate/world" "$stream"
"$SHAMA_MCHPRS_TERRAIN_RUNNER" "$stream" "$scenario" "$maximum_chunks"
```

Supply positive redstone tick budgets for all four phases and a chunk limit
large enough for the import. The pre-power sample expects a clear foreground
app, cache counter, CPU registers r8 and r11, fault, halt and overflow. The next three
samples require Desktop, fresh Editor and Desktop again. Each must have the
exact foreground app ID and cached executable length. Desktop must set r8
to its initial selection of one, and Editor must set r11 to its initial file
type of one. This checks execution after the app switch clears the registers.
Fault, halt and overflow must stay clear at each sample. The runner operates only the
three saved actuators. It uses no external input pads and retains no per-tick
output traces.

Physical timing for these transitions has yet to be measured. The default
nominal divider takes 18,350,080 redstone ticks per architectural cycle.
The end-of-phase checks sample outcomes at the supplied budgets. Tests use
a disconnected console to confirm the real pinned engine toggles the saved
Power lever and rejects a missing CPU at the boot sample. Running on the
complete production circuit, validating visible GUI pixels, and exercising a
Java client with the required chunks ticking are still open gates. The
scenario builder emits only a runner input file.

### Observe the monitor title

Add `--titles` to the console command to check the visible title at four
checkpoints. The initial title field must be blank. Boot must display
`DESKTOP > EDITOR`, the fresh Editor must display `EDITOR > NEW TEXT`, and
Home must restore `DESKTOP > EDITOR`. The flag also works with `--program`.
Allow enough time at each of those checkpoints for the GPU presentation,
display bridge, lamp panel and CPU observations to settle.

The kernel draws 32 characters at logical pixel (4, 4) using the resident
5×7 font and a six-pixel character advance. The check samples all 1,746
lamps from x=3 through 196 and y=3 through 11. This covers each glyph, the
spaces, the remainder of the padded title and a one-pixel border. The
scenario uses the upright 320×180 panel mapping and requires each monitored
lamp to exist and start dark in the saved world. Live status counters lie
outside this crop.

The kernel/GPU test bench checks the crop against accepted display-word
transfers, including a Desktop status refresh and a different Editor menu
selection. The sparse engine tests use static saved lamp fixtures to check
that a stale Desktop, the wrong Editor item or a lit border fails the
corresponding observation. A successful complete-machine run and a Java
client viewing the screen with the required chunks ticking still require
their own evidence.

### Type, assemble and run Z.ASM

The `--program` scenario uses the physical controller and unpressed 8×8
keyboard positions. Before generating it, the helper reads the 256 KiB flash
from all 64 physical banks and requires both `Z.ASM` and `Z.BIN` to be absent.
Start with a closed, powered-off copy and keep this original for comparison.

```bash
python -m shamaos.native_console_scenario "$candidate" "$scenario" --program \
  --initial-ticks "$settle" --boot-ticks "$boot" --editor-ticks "$editor" \
  --home-ticks "$home" --key-ticks "$key" --action-ticks "$action" \
  --run-ticks "$run" --shutdown-ticks "$shutdown"
python -m shamaos.mchprs_import "$candidate/world" "$stream"
"$SHAMA_MCHPRS_TERRAIN_RUNNER" "$stream" "$scenario" "$maximum_chunks" > "$result"
```

After starting Editor, the physical Down and A buttons select New Program. The
keyboard enters Z and the two lines `LDI R1 42` and `HLT`, including their
line breaks. All 14 character boundaries check the Editor's live length in r7.
B opens the actions menu, five Down presses select Assemble and Run, and A
starts the program. The observed lamps must show app 15, 12 cached bytes, a
halted CPU and the complete r1 value 42. Home must return to a running Desktop
with a clear lifecycle error. Switching Power off must clear cache use while
the physical lever, overflow, fault and lifecycle error read zero.

The key budget covers consuming **one** character. The action budget covers
processing one navigation or filename action. Both must allow the stretched
signals to release and the application to consume the event before sampling.
119 ticks is the local keyboard pulse duration. Crossing that threshold alone
establishes no end-to-end timing. The run and shutdown budgets cover assembly,
flash operations, program execution and shutdown, respectively.

### Inspect the saved program files

Keep the original and a separate closed, powered-off save from the same
placement. The following command reads both flash images from their saved
storage repeaters, rejects a pending ShamaFS transaction, and decodes both
with the filesystem reader. It checks the new source and executable types,
lengths, separate extents and exact contents. Its JSON records both physical
flash hashes, the directory extents and the observed bytes.

```bash
python -m shamaos.native_console_scenario --inspect-saved-program \
  "$candidate" "$saved_world" "$new_report"
```

The sparse engine runs on an imported copy. Running a scenario does not
update the original Anvil world. A live Java save or a faithfully restored
native snapshot is required for the disk comparison. The generated clock now
drains its internal ring after both Power and `clock_hold` are low, and the
actual-engine clock tests cover all 70 stop phases plus rapid stop/restart.
The complete machine must still release its shutdown hold and settle every
other circuit. The quiescent-only snapshot writer continues to reject any
remaining scheduled work, including a running internal clock.
Reading a closed Java save tolerates pending ticks and light-only sections
because it observes stored blocks without restoring or advancing the clock.
The file report records a disk comparison. Evidence linking that save to the
particular run, client display and ticking chunks remains a separate gate.

## What the sparse runner does

`python -m shamaos.mchprs_import WORLD OUTPUT.jsonl` independently decodes the
saved `level.dat` and every saved region file. It exports all 24 height sections
for every saved chunk, including all non-air terrain, native block properties
and comparator block entities. Region identity, source hashes and section counts
are recorded. A complete stream is published only after the source files and
region inventory still match their initial snapshots. A source change leaves
an explicitly incomplete `.partial` stream.

The default v2 stream describes a uniform section with its exact block state
and a checked count of either zero or 4,096 non-air blocks. Every height section
still has its own explicit record. Mixed sections retain native palettes and
packed indices. The runner also accepts the original v1 format; the exporter's
`--legacy-sections` option writes its exact original representation while
reusing the all-air packed array. A 257/300-state palette test verifies the
conversion needed when native local palettes exceed the engine's eight-bit
palette limit.

The Rust runner keeps every chunk and section in a map keyed by signed chunk
coordinates. Uniform sections retain their exact state ID until a differing
write requires the pinned engine's native `ChunkSection`; mixed sections use
that native representation immediately. A full `mchprs_world::storage::Chunk`
requested through the engine's compatibility interface becomes authoritative
for every subsequent block and entity read/write. Empty distances from the
origin do not allocate a rectangle of chunks. Every decoded chunk stays loaded throughout the
scenario, regardless of player distance; every scheduled tick runs in one
global queue. Native Y −64…319 is translated consistently by +64 for the engine's
0…383 storage. Native X and Z, including negative coordinates, are preserved.
Unwritten superflat terrain around saved chunks is represented by the declared
flat background, without inventing extra circuitry.

All circuit behavior comes from the pinned `mchprs_redstone` implementation.
The tick queue keeps its stable delay/priority ordering, decrement rules,
duplicate-tick behavior and actual block-update calls. It has not been replaced
with Boolean gates or an instruction emulator. Its storage now uses a deque
and a position-count index, avoiding linear front removal and pending-position
searches. Sorting still occurs once before each tick's decrement; callbacks
append in the original order, including zero-delay work and duplicate positions.
The pinned redstone engine is unchanged.

The [queue equivalence report](evidence/pending-queue-equivalence-2026-11-13.json)
compares the frozen previous runner with the new runner on seven identical saved
fixtures: logic, memory, both console placements, an upright display, and passing
and deliberately too-fast connected pipelines. All **4,713,040 trace samples**
and **11,252 assertions** match, along with every semantic report field. The
quiescent memory snapshots are byte-identical. Six queue unit cases cover stable
priority ties, wrapped storage, callback scheduling, duplicate positions and
comparison with the original vector scheduler over 400 ticks. Small-fixture
wall times vary in both directions; these results establish equivalent behavior,
not a measured complete-machine speed improvement.

The imported-byte and scenario SHA-256 values are computed from the exact byte
streams consumed by the parser. This uses the standard `sha256sum` command with
bounded pipes and does not retain another whole JSON copy. Linux CI supplies
that command. The output also records the engine revision, any registry patch,
source hashes, loaded chunks, decoded/initialized blocks, scheduled ticks,
elapsed times and peak process memory.

The in-process memory sample occurs after assembling the final report and
before writing it to stdout. Complete-process measurements below instead use
an external parent's kernel `wait4` resource data after process exit, including
final trace serialization. The workspace did not provide `/usr/bin/time`;
the benchmark records the equivalent kernel resource measurement explicitly.

The scenario uses real `use_blocks` actions for buttons and levers. Bounded
interface tests may use named external power pads, which must initially be air
and must not overlap each other or overwrite saved circuit blocks. Observable
outputs and actuators must be actual saved non-air blocks; all coordinates must
fit the native world bounds. Empty or unobserved scenarios fail. A scenario with
real tick traces but no assertions reports `executed-trace-only`, so an external
differential checker can compare it without claiming an asserted pass.

Current scope is newly generated native worlds with empty saved block/fluid
tick queues. A played-world save containing pending native ticks is rejected
until an explicit conversion preserves those ticks. Unsupported states,
properties, malformed palettes, incomplete sections, duplicate sections,
changed source files and configured chunk-limit overruns also fail explicitly.
They are never silently omitted. The runner always reports
`complete_machine_runtime_verified: false` for this experimental path.

### Selective tick traces with complete output assertions

A scenario can retain tick samples for a small set of declared output names:

```json
{
  "capture_trace": true,
  "trace_outputs": ["clock", "ready", "read_data0"]
}
```

These fields accompany the existing `outputs`, `initial_ticks` and `steps`.
Every selected name must exist in `outputs`. Omitting `trace_outputs` preserves
the original behavior: `capture_trace: true` records every output, while an
omitted or false `capture_trace` returns the existing empty trace arrays. A
selection with tracing disabled, an empty selection, duplicate names or unknown
names is rejected before circuit initialization. The selection must be an array
of strings; explicit JSON `null` is rejected rather than treated as omission.

Selection controls only retained tick samples. The sampler reads the selected
coordinates directly, so unselected memory bits are not read on each tick just
to discard their traces. Every entry in each step's `expect` still checks its
original declared coordinate, including untraced storage bits. End-of-step
checks, zero-tick boundary checks and `continuous: true` checks keep the same
meaning. The current 8 KiB cache requires checks of all 65,536 bits at each full storage
boundary. The earlier single-bank fixture checked 32,768. Selecting a subset of
clock traces preserves every storage assertion. Continuous assertions still evaluate
every output explicitly requested in that step on every tick.

The report's `trace_capture` records `mode` (`all`, `selected` or `disabled`),
`declared_outputs`, `traced_outputs` and `samples_per_output`. As before, trace
samples cover the execution steps, not the initial settling ticks. A trace-only
scenario remains `executed-trace-only`; selecting a trace does not establish an
asserted pass. Tick scheduling, block updates, source hashing and native
snapshot persistence are unchanged.

### Bounded-memory streamed tick traces

The sparse runner accepts explicit `--trace-jsonl PATH` alongside its existing
world, scenario, maximum-chunk and optional snapshot arguments. The scenario
must select `capture_trace: true` and execute at least one observed step tick.
Without this option, the existing report fields and inline trace arrays retain
their behavior. With it, every selected contact is observed at the same point
after every step tick and written immediately; the runner retains one packed
row, with memory proportional to contact count. There is no tick decimation,
contact clipping, queue drain or additional engine tick. Initial settling ticks
remain outside the observation window and are explicitly counted in the header.

The destination is created exclusively and is never overwritten or removed on
failure. Completed records are flushed as they are written. A failed assertion,
I/O failure or refused snapshot leaves an incomplete trace; absence of a valid
footer must never be treated as success. The complete footer is flushed and the
file synced before the final report binds its whole-file SHA256 and byte count.
Active pending callbacks are allowed in a completed trace and reported exactly;
the existing snapshot path still requires quiescence.

The JSONL schema is `shama-mchprs-trace-jsonl-v1`. Each line is one JSON object,
terminated by a newline, with these exact record shapes:

- The first `kind: "header"` record has `schema`, `encoding: "lsb0-hex"`,
  `source` (the unchanged native import source object), `imported_stream_sha256`,
  `scenario_sha256`, `runner_source_sha256`,
  `runner_source_kind: "named-sparse-harness-v1"`, `engine_revision`,
  `engine_registry`, `engine_registry_patch_sha256`,
  `owned_compiler_patch_sha256`, `owned_sparse_runtime_source_sha256`,
  `requested_backend`, `backend`, `native_to_runtime_translation_y: 64`,
  `trace_mode`, `declared_outputs`, `initial_ticks`, `sample_count`, and ordered
  `contacts: [{"name": "...", "pos": [x, y, z]}, ...]`. Positions use original
  Java coordinates, before the runner's +64 Y translation. An explicit
  `trace_outputs` order is preserved; all-output streaming uses sorted names.
- Each `kind: "sample"` record has exactly `sequence`, `tick`, and `bits`.
  Sequence starts at zero without gaps; absolute tick is
  `initial_ticks + sequence + 1`. Bit `i` is contact `i`, stored least significant
  bit first in byte `i // 8`. Hex is lowercase, two characters per byte; unused
  high bits in the final byte are zero. Every selected contact is present in
  every row.
- The final `kind: "complete"` record has exactly `samples`, `contacts`,
  `observations`, `ticks`, `backend`, `pending_ticks_after_scenario`,
  `has_pending_ticks_after_scenario`, `scheduled_ticks_total`,
  `peak_pending_ticks`, `compiler`, and `snapshot_requested`. Counts must agree
  with the header and every observed row. `compiler` retains the actual backend
  state from the ordinary runtime report, including compiled domain height and
  snapshot-finalization state. No records or bytes may follow this footer.

The local harness source digest binds compile-time files in this order:
`Cargo.toml`, `Cargo.lock`, `src/lazy_storage.rs`, `src/main.rs`, `src/pending.rs`,
`src/snapshot.rs`. SHA256 receives each UTF-8 filename, a NUL byte, its unsigned
64-bit little-endian byte length, and its exact bytes. The existing prepared
runtime source digest and pinned engine/terrain/owned-compiler fields retain
their separate meanings; no engine rules or dependency versions change.

Stream mode returns `traces: {}` and adds
`trace_jsonl: {path, schema, sha256, bytes, header, samples, contacts, observations}`.
Its `trace_capture` keeps the existing mode/count fields and adds
`storage: "jsonl"`. The header in that report must be checked against the
independently pinned world, scenario, harness, engine/backend and ordered contact
inventory before being used as a reader binding.

`shamaos.mchprs_trace.TraceReader` consumes the file without accumulating rows:

```python
with TraceReader(path, expected_sha256=trace_pin, expected_bytes=trace_bytes,
                 expected_header=reviewed_header) as trace:
    for row in trace:
        observe(row.sequence, row.tick, row.bits, row.value("contact_name"))
    assert trace.verified
```

The reader exposes read-only, recursively immutable `header`, ordered
`contacts` as `(name, (x, y, z))` tuples, and `footer` only after verification.
Samples have read-only `sequence`, `tick`, `bits: bytes` and `value(name)`.
`verified` stays false until all records, exact bit lengths/unused bits, counts,
backend state, footer, EOF, expected whole-file digest/length and open-file/path
identity agree. An unconsumed context raises `TraceError`. Duplicate JSON keys,
unknown fields, malformed coordinates, unsupported pins, reordered/missing rows,
truncation, trailing records and same-content inode replacement are refused.
Exact header binding preserves JSON value types recursively: Boolean `true`,
integer `1` and number `1.0` cannot substitute for one another. Object key order
is irrelevant; array/contact order remains exact. Expected bindings must contain
JSON values, and footer counters must satisfy `pending <= peak <= scheduled`.
Neither a trace label nor `verified` grants engine timing, loading, complete-world
runtime or release acceptance; the complete-world release registry remains
closed. The 1,692-label tiny packing check uses aliases on an eight-block
circuit and is not evidence that all machine registers have run.

The focused actual-engine regression is
`tests/test_mchprs_sparse_trace.py`. It compares selected samples with filtering
a full run, preserves complete native-memory boundary assertions and exact
quiescent snapshot states, and requires deliberately incorrect untraced storage
bits to fail at the same boundary or continuous tick. This small-fixture proof
does not establish complete-cache or whole-machine execution.

## Exact superflat terrain registration

The unmodified pinned engine recognizes the generated circuit blocks but does
not register bedrock, dirt or grass. Its unknown raw IDs decode as air, which is
unsuitable for an exact superflat import. The normal sparse runner therefore
rejects those blocks explicitly.

The separate terrain build adds only the three missing block types, using the
native IDs and properties in the pinned engine's bundled official Java 1.20.4
registry:

| Block state | Native state ID |
|---|---:|
| Bedrock | 79 |
| Dirt | 10 |
| Grass, `snowy=true` | 8 |
| Grass, `snowy=false` | 9 |

These are opaque full cubes with normal solid-block redstone behavior. Every
pre-existing implemented state retains its name, ID, properties and material
classification. The registry test compares all **3,327** pre-existing states
between the two compiled engines. Every redstone implementation file is
unchanged. The audited patch, 28-file upstream source manifest and upstream MIT
license are retained in `tests/mchprs_sparse_runtime/`; the preparer verifies
those hashes before building a private engine copy outside the source tree.

Source: upstream [official block-state report](https://github.com/MCHPR/MCHPRS/blob/f9e10d2572116bf5dcb9a36a305f28e40641a61a/mc_data/blocks.json),
[implemented-block registry](https://github.com/MCHPR/MCHPRS/blob/f9e10d2572116bf5dcb9a36a305f28e40641a61a/mc_data/gen_info.yaml),
and [generated block implementation](https://github.com/MCHPR/MCHPRS/blob/f9e10d2572116bf5dcb9a36a305f28e40641a61a/crates/blocks/src/generated.rs).

## Measured saved-fixture evidence

The 2026-11-13 prototype produced these measurements. Native block counts
include saved spawn support and, where specified, the complete saved terrain.
Peak RSS is the externally measured complete spawned-process high-water mark
for these fixtures, not a full-machine estimate. The smallest fixture's total
includes process-launch overhead. Exact hashes, timings, engine patch and scope
are preserved in the [compact checkpoint evidence](evidence/native-runtime-2026-11-13.json).

| Saved fixture | Registry | Loaded chunks | Native non-air blocks | Redstone ticks | Approx. peak RSS |
|---|---|---:|---:|---:|---:|
| Two logic circuits with actual levers | Unmodified | 4 | 101 | 96 | 9.6 MiB |
| Colored console, all 79 actuators | Unmodified | 42 | 13,087 | 23,628 | 27.2 MiB |
| Same console, X−1,000,000/Z+1,000,000 relocation | Unmodified | 42 | 13,087 | 23,628 | 27.3 MiB |
| Upright 8×4 panel, all lamps checked | Unmodified | 8 | 1,451 | 26,624 | 28.3 MiB |
| Three stacked 2-word×32-bit banks, with terrain | Terrain extension | 50 | 72,047 | 6,656 | 52.2 MiB |
| Connected seven-domain sequential fixture, 512-RT half-period | Terrain extension | 90 | 105,336 | 27,648 | 32.6 MiB |
| Same connected fixture, intentionally too-fast 20-RT half-period | Terrain extension | 90 | 105,336 | 11,904 | 18.6 MiB |
| Complete 1,024-row×32-bit bank, with terrain | Terrain extension | 4,630 | 6,732,672 | 81,920 | 351.5 MiB |

The first logic/console/panel imports matched **1,524,328** output tick values
against the existing dense actual-engine harness. The terrain memory import
matched another **1,433,600** tick values against that same dense harness built
with the explicit terrain registry. The distant console preserved all 705,000
of its original output tick values without allocating the empty intervening
coordinate range.

The connected fixture's seven routing domains preserve 18 real parent/child handoffs, original ports,
three constants and two DFFs. Its native positive replay matches all 745,472
dense trace values. The deliberately too-fast replay matches all 304,640 values,
including the eight incorrect pipeline transfers observed by the timing test.
Matching that negative behavior verifies that import did not hide the timing
failure. External driver pads materialize two additional chunks during these two
scenarios.

The complete 4 KiB bank saves 1,991,552 circuit blocks, reopens all 13 native
region files, and imports every saved terrain block plus 32,768 native comparator
entities. Reads and writes exercise the first, middle and last addresses; all
32,768 stored bits are checked after each phase. Its **623,008 assertions** pass
over 81,920 redstone ticks with 4,096-tick local settling phases. The compact and
legacy streams preserve all 111,120 section states and all comparator records,
and both runs execute the same 166,946 scheduled ticks. One external driver-pad
chunk is added during the run. This is a complete bank proof, with whole-machine
timing still an independent gate.

## Preparation and stream-size improvements

The full-bank save and independent native readback took 37.92 seconds in this
workspace. Optimizing empty-section export produced the following measurements:

| Export format | Preparation time | Stream bytes | Exactness check |
|---|---:|---:|---|
| Original v1 writer | 148.09 s | 92,647,448 | Baseline native sections |
| Cached all-air v1 writer | 16.42 s | 92,647,448 | Every byte and SHA-256 unchanged |
| v2 explicit uniform sections | 15.72 s | 36,633,708 | Every imported state and comparator unchanged |

The v2 result is **9.42× faster preparation and 60.46% fewer stream bytes**.
All 24 sections per chunk remain explicit; 106,490 uniform-air sections avoid
repeated arrays of zero indices. The compact full-bank run took 17.42 seconds
including import, initialization, execution and final output: approximately
1.51 seconds for import, 11.62 for native initialization and 4.18 for scheduled
redstone execution. These preparation/import gains do not shorten the circuit's
required redstone settling time or change the simulation queue.

The focused runtime regression has 39 passing Python tests with no skips and two Rust
storage/encoding tests. The original and compact formats are both exercised,
including a uniform non-air section, malformed counts/palettes and invalid
scenario evidence.

The portable benchmark has a separate 31-test guard suite. It rejects disabled
assertions (`python -O`), unsupported memory-accounting platforms, stale or
unverified cached worlds, changed generator sources and changed initial images.
The exact region inventory and file hashes must still match before reuse, and
the exported source hashes must match the previously validated native bank.

The behavioral CI job builds both registry variants, runs the native-import and
scheduled-tick regression without skips, and archives compact reports under
`build/validation`. It also archives the exact private-engine patch/provenance.
Large temporary saved worlds and raw trace files stay outside git.

## Saving actual simulated state

The runner now has a separate, explicit `--snapshot` option. It writes every
loaded section and the actual comparator entities only when its scheduled-tick
queue is empty. An active queue fails the operation before creating a snapshot;
the runner does not discard pending work or advance extra ticks to manufacture a
different save boundary. The snapshot reads each section through the engine's
current block accessor, including its mutation overlay, so it contains completed
redstone updates rather than just the initially imported packed arrays.

`python -m shamaos.mchprs_snapshot` converts this stream into a fresh Java 1.20.4
native world. It requires the exact SHA-256 reported by the runner and the
unchanged original native source. It preserves the source world, refuses an
existing destination, validates all 24 sections per chunk and every comparator,
then independently reopens the new Anvil data before publishing the directory.
After output compaction, readback and provenance writes, it rechecks source
region inventory and all native-source, ownership-source and input-snapshot
hashes/identities immediately before publication. Late source changes leave no
published destination.
Every original saved chunk must remain present; additional chunks created by
actual drive-pad activity are allowed. Source chunk coordinates and output
state/entity digests are held in a private temporary SQLite index, with a 2 MiB
page cache, file-backed temporary work and mmap disabled. Indexed duplicate and
omission checks, ordered full output readback and the original sorted-coordinate
inventory digest are preserved without whole-world Python sets/dictionaries.
The output-region cache retains at most 32 region objects; revisiting an evicted
region reads its persisted header, and every emitted region is compacted once.
The work index lives outside the published save and is removed on success or
failure. Source/provenance metadata still scales with region-file count; these
changes do not establish production-scale restore resource fit.
Failed restores remove only their own
temporary directory. Publication uses Linux `renameat2(RENAME_NOREPLACE)`, which
also rejects a destination that appears after validation; systems or filesystems
without that atomic operation fail explicitly instead of falling back to a
replacing rename.
Unsupported states, stale provenance, missing sections, incomplete streams and
pending ticks are rejected. Comparator output is preserved as its actual integer
strength from 0 through 15; a powered comparator is not assumed to output 15.

When the unchanged source has a recognized generated or installed ownership
ledger, restore also carries its placement masks into
`shamaos/snapshot-ownership.sqlite3`. The additive `ownership` report object
binds these masks to the verified snapshot SHA-256, source level/region/chunk
inventories, and hashes of the source ownership files. The index is streamed by
chunk and has no expected block-state digest. It preserves owned air while
runtime-created chunks remain unowned. The reader and owned schematic exporter
check mask hashes/counts, native-tag agreement and the declared provenance;
missing or corrupt required indexes fail closed. Generic source saves retain
the existing unowned snapshot behavior.

This index proves placement ownership provenance only. Restore never copies or
updates the original generated `expected.sqlite3`, and its changed runtime
states cannot pass initial generated-world validation from this index alone.
Focused synthetic snapshot tests exercise this file contract without running
an engine or claiming fresh-process or complete-machine persistence.

The complete four-word, 32-bit physical-bank test writes two words, saves the
result and starts a new runner process from the new native world. Its **128 stored
bits** are independently checked in native Anvil before that second process
starts. Both set and cleared bits survive. The first process passes **1,932
assertions** and the fresh process passes **1,449** while reading every word.
After clearing the read controls, all **912 sections, 47,598 non-air blocks and
129 comparator entities** match the first quiescent snapshot exactly. A separate
analog circuit retains comparator strength **12**, and a requested snapshot with
pending work fails. The portable suite includes this physical roundtrip and
57 malformed-input, publication-race, chunk-conservation and analog-state guards.

This proves persistence for a complete small physical bank and its saved circuit
state. It does not establish an OS boot, a full-machine save, or preservation of
an active clock's pending events. A larger machine must first reach an explicitly
paused, settled boundary for this snapshot path. Evidence is recorded separately
in `docs/evidence/native-persistence-2026-11-13.json`.

A separate [register-persistence proof](evidence/register-persistence-2026-11-13.json)
covers four native DFF cells with real saved lever controls. The registers retain
the nonzero pattern `1010` while every data input is low. Both stopped-clock
levels pass: the saved slave latches, output wires and controls are checked in
native chunks before reimport; a fresh process holds every section and comparator
state unchanged; a subsequent clock edge captures the inverse pattern. Loading
the unchanged initial world fails the specific retained-bit check. Both cases
pass, and an independent source review found no blocking gap. This remains a
448-block, 16-chunk fixture with no complete-machine or active-tick claim.

```sh
tests/mchprs_sparse_runtime/target/release/shama-sparse-world-check-terrain \
  build/native-world.jsonl /path/to/scenario.json 100000 \
  --snapshot build/settled-state.jsonl
python -m shamaos.mchprs_snapshot build/settled-state.jsonl \
  --source-world /path/to/original-native-world \
  --output build/reopened-native-world \
  --sha256 SNAPSHOT_SHA256_FROM_THE_RUNNER_REPORT
```

## Measured row-tiling tradeoff

An isolated experiment split one complete 4 KiB bank into two, four and eight
shorter row tiles. It emitted the common binary address, data, enable and selected
read-return wiring along with all 32,768 storage bits. The four-tile layout reduced
the bounding perimeter by **46.43%**, but increased occupied chunks from **7,715
to 10,680**, or **38.43%**. Two tiles still added 18.65% occupied chunks; eight
added 77.99%. The shared 32-bit input and output wiring used more front/rear area
than the shorter row trunks saved.

These candidates have zero conflicting block states at shared coordinates, but
have not passed actual-engine timing or retention tests. Their chunk regression
is sufficient to keep them out of the production geometry. The reproducible
emitter is in `experiments/memory_row_tiles`; exact counts and the rejected
tradeoff are in `docs/evidence/memory-row-tiling-2026-11-13.json`. A useful follow-up
would first reduce the cross-tile bus footprint while retaining independent
physical signals and the full capacity.

## Memory measurements and Redpiler

Eagerly materialized pinned `ChunkSection` storage starts with 2,048 bytes of packed data for each
4,096-block section. Twenty-four sections therefore require at least 49,152
packed bytes per allocated chunk, before palettes, objects, block entities or
updates. A changed section can allocate another 8,192-byte mutation overlay.

For the published 200 KiB checkpoint's 23,328 regular occupied chunks, that eager
packed baseline alone is **1,146,617,856 bytes**. Allocating all 86,000 chunks of its
rectangular envelope would instead start at **4,227,072,000 bytes**. These are
source-derived sizes of the earlier eager native representation, not lower
bounds for the exact lazy representation now used by the runner. Synthesized
logic, global routes, active state, tick queues and compiler graphs remain
additional. The complete connected world has not yet been measured.

The historical two-bank, 1,144-cell controller development world contains 1,064,880 section
records, including 895,464 uniform air sections. Avoiding full arrays for those
air sections removes **1,833,910,272 bytes** of packed-array allocation while
retaining every section record. Actual full-controller clock replay initializes
all 56,041,968 non-air blocks and peaks at **1,207,860 KiB** in the passing probe;
its too-fast negative peaks at **1,023,192 KiB**. The
[clock summary](../experiments/memory_controller_runtime/evidence/cache-controller-native-clock-summary.json)
binds the complete world, exact scenarios, lossless traces and runner. These are
controller-clock measurements; no connected-cache or full-machine memory and
speed figure is established.

Source: upstream [chunk/section storage](https://github.com/MCHPR/MCHPRS/blob/f9e10d2572116bf5dcb9a36a305f28e40641a61a/crates/world/src/storage.rs).

Redpiler exposes compilation, tick, actual button/lever-use, flush and reset
operations over a `World`. Its current node discovery scans chunk sections over
one bounding rectangle, so sparse allocation does not remove the cost of a vast
compilation envelope. Compiler graphs and connections across routing subdivisions
also need an independent memory and correctness audit. The local offline probe
could not build Redpiler because its `enum_dispatch` dependency was not cached;
no compiled-Redpiler performance or full-world result is claimed here.

Source: upstream [compiler API](https://github.com/MCHPR/MCHPRS/blob/f9e10d2572116bf5dcb9a36a305f28e40641a61a/crates/redpiler/src/lib.rs)
and [world iteration](https://github.com/MCHPR/MCHPRS/blob/f9e10d2572116bf5dcb9a36a305f28e40641a61a/crates/world/src/lib.rs).

## Reproducing an import

Build the ordinary sparse harness for worlds containing only the pinned
registry's supported blocks:

```sh
cargo build --locked --release --manifest-path tests/mchprs_sparse_runtime/Cargo.toml
python -m shamaos.mchprs_import /path/to/native-world build/native-world.jsonl
tests/mchprs_sparse_runtime/target/release/shama-sparse-world-check \
  build/native-world.jsonl /path/to/native-coordinate-scenario.json
```

For an exact superflat import, prepare the isolated terrain build from the
unchanged pinned MCHPRS checkout. `--build` uses already cached dependencies and
builds both `shama-sparse-world-check-terrain` and the
`shama-dense-world-check-terrain` reference harness from the same audited patch.
The sparse executable records the patch hash; the build provenance also binds
both unchanged harness sources and their original dependency locks. CI obtains
the pinned checkout from Cargo's resolved dependency metadata. Ordinary-registry
runners remain separate binaries and still reject unsupported native terrain.

```sh
python tools/prepare_mchprs_terrain_registry.py \
  --source /path/to/pinned-MCHPRS-checkout \
  --output build/mchprs-terrain --build
```

Terrain-bearing saved-world tests select `SHAMA_MCHPRS_TERRAIN_RUNNER` and
`SHAMA_MCHPRS_DENSE_TERRAIN_RUNNER` explicitly. The
[CI integration review](evidence/terrain-reference-ci-fix-2026-11-13.json)
retains the initial wrong-runner failures and six passing checks after this
reproducible build/selection correction, including both timing cases, ordinary
logic, native memory/entities and registry preservation.

Reproduce both full-bank formats, exact-state comparisons, actual-engine runs
and external process-memory measurements with the portable benchmark. Use an
untracked working directory; the complete saved world and raw results stay
there, while `benchmark-report.json` records the compact evidence. This memory
benchmark uses the POSIX `wait4` interface on Linux or macOS, normalizes peak RSS
to KiB, and records the platform plus original kernel value and units. Cached
preparation is accepted only while all source, image and native-world hashes
match; use a fresh output directory when those inputs change.

```sh
PYTHONPATH=src:tests python tools/benchmark_mchprs_native_bank.py \
  --output build/native-bank-benchmark \
  --runner /path/to/shama-sparse-world-check-terrain
```

The runner accepts a third argument limiting loaded chunks and fails before
exceeding it. Raising that limit is a memory-budget choice, not a way to bypass
capacity or verification. The runtime scenario must address native coordinates;
the runner applies the fixed Y translation internally.
