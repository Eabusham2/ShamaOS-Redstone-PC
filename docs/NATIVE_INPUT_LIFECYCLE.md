# Full production input lifecycle checker

`shamaos.native_input_lifecycle` prepares a physical component scenario and
reviews its native trace. It does not launch synthesis, placement, an engine or
a worker. The current implementation has source and synthetic checker tests;
**no complete input placement or full 515-register native acceptance receipt has
been produced by this work.**

The production gate pins `rtl/shama_input.sv` SHA-256
`c55581cc8c399d5ca5460a70bc807fe54554e7cd7c7cdcdf9233e25f4ff0eba9`
and mapped JSON SHA-256
`43137796420f87fc257b674c71d60a20d4c1895902856e98094ddd4eef4591e2`.
It requires 15,386 mapped cells, 515 actual DFFs, sixteen 26-bit FIFO lanes,
53 capture bits and the 92 original port bits. Semantic bits are resolved from
the actual mapped netnames to actual placed register Q pins; callers cannot
supply a substitute semantic probe list.

## Preparation after actual placement

Root schedules the real placement/native work separately. After the complete
placement is accepted, `load_input_binding(source, mapped, placement_result)`
returns `(binding, files)`. It uses the existing
`shama-full-production-input-placement-v1` result, its complete checkpoint digest,
`all-register-pins.json`, and original-I/O facade port coordinates. It streams
the checkpoint through SHA-256 and never unpickles geometry. The production map
is read only on this explicit call; importing the module reads no map or scene.

`input_actuator_placements(binding)` yields 55 initially off floor levers and
their stone supports, one block south of the original public input dust
contacts. Save these with the actual complete component, using the normal
collision, complete-world structural/readback and export audits. No internal
register is initialized by the host. All clock, matrix, controller, reset and
ACK/payload changes use these saved levers and `use_blocks`; the scenario has
an empty `inputs` map and no `drive` operations. This preserves compatibility
with the compiled backend. This fixture checks the component boundary; it does
not replace physical console or SoC wiring acceptance.

Export that saved world with `shamaos.mchprs_import.export_world`. Prepare before
execution, passing independently obtained runner provenance:

```python
from shamaos.native_input_lifecycle import prepare_input_lifecycle

prepared = prepare_input_lifecycle(
    source_path=source, mapped_path=mapped,
    placement_result_path=placement_result,
    world_path=world, world_stream_path=world_stream,
    runtime_pins=runtime_pins,
    scenario_path=scenario, contract_path=contract,
    public_probe_offset_rt=23,
    backend="compiled", lead_in_rt=140, tail_rt=2100,
)
```

`runtime_pins` must contain `runner_source_sha256`,
`runner_source_kind="named-sparse-harness-v1"`, `engine_revision`,
`engine_registry`, `engine_registry_patch_sha256`,
`owned_compiler_patch_sha256`, `owned_sparse_runtime_source_sha256`,
`requested_backend`, and `backend`. For compiled execution, the last two are
`compiled` and `compiled_direct`. Obtain these pins from the independently
prepared harness/engine; copying them from an eventual result is not provenance.

The required `public_probe_offset_rt` argument declares when to observe the
37 public bits after each actual receiving C. For example, an explicit value
of `23` requests C+23; it does not assert a measured 23-RT route delay. There
is no production default. The current checker supports a probe within C+7
through C+69; later epoch alignment is unsupported and remains unqualified.
This setting is outside the unchanged DFF timing gates.

Preparation verifies the saved off levers and original input dust, all production
and placement files, the checker source, and the exact scenario. It independently
re-exports the actual saved world with the existing canonical `export_world`
decoder into a new temporary directory, then compares every byte of the supplied
stream through its sections, comparator entities, completion footer and EOF.
It retains stable source/file identities until the comparison ends. Header-only
or substituted bodies cannot borrow correct saved region/level hashes. The
canonical export totals and exporter source digest are bound into the v2
contract and later compared with the actual import's chunk, section-height,
nonair, uniform-section and comparator inventory. Temporary exports are cleaned
up on both success and failure; caller streams are never overwritten. This uses
bounded reads and the existing one-chunk export decoder, with temporary disk
space for one complete canonical stream.

Both contract/scenario destinations must be new files. Preparation emits
`native_acceptance=False`.

## Actual execution and review

Run the prepared native sparse harness against the saved-world stream and exact
scenario with its `--trace-jsonl` option and an absolute new trace path. Root owns
that launch and its resource clearance. Keep the actual report JSON. Then:

```python
from shamaos.native_input_lifecycle import review_input_lifecycle

receipt = review_input_lifecycle(contract, native_result)
```

The default directed stream has 1,185 raw epochs and 85,190 sampled redstone
ticks, including settling. All 1,692 contacts are retained: 1,545 D/C/Q probes,
92 original ports and 55 saved actuators. `trace_outputs` explicitly selects
every output in deterministic name order. Headers are reconstructed from the
pre-run contract, actual saved-world provenance and actual coordinates, rather
than trusted from the native report.

The chronological queue model is shared with the existing source/mapped FIFO
regression. The directed cases include eleven simultaneous arrivals, full
capacity, urgent priority and one newest-ordinary eviction, urgent-only overflow,
ordinary overflow, exact/held/changed/repeated/malformed/stale ACKs, identical
payloads, controller snapshots, ambiguous matrix chords, both complete key banks,
held Shift, occupied reset, and full drain/refill slot reuse. Each commanded raw
53-bit capture bundle must arrive intact at the actual receiving D pins. A
different physical alignment or incoherent ACK payload leaves the declared
scene unqualified; the checker does not retime its commands after the run.

All 55 original input facade waveforms are graded against the continuously
checked saved actuator waveforms. Each changing channel's first edge measures a
causal transport phase; every later edge and every intervening level must match
the complete actuator waveform at that same phase. Missing, extra, glitch,
noncausal and partial-tail waveforms fail. Constant channels must retain their
exact level; the complete production stimulus requires nonvacuous changes on
all 55 channels. Clock facade and receiving C edges must also have a complete
causal uniform phase relationship. Raw commanded facade changes must reach the
receiving setup aperture. These are measured waveform relationships over this
saved-lever scene, with no assumed facade delay or silent pulse retiming; they
are not a general calibration of external console/SoC paths.

Every actual receiving clock must agree across all 515 DFFs, with exactly
35 RT high, 35 RT low and a 70-RT period. Every D aperture retains at least
12 RT setup and 12 RT hold. Each Q must equal its actual sampled D at C+7 RT,
with no extra Q transitions. All 515 state bits, including every unused FIFO
lane, are compared with the chronological oracle at C+7. All 37 public bits
are compared at the caller's explicit pre-run probe phase. That scoped
observation is neither measured/calibrated public facade latency nor full
public-transport qualification. Saved actuator levels
are checked continuously against the commanded physical uses. Missing rows,
contacts, epochs, public samples, end hold coverage, extra clocks and nonzero
pending native ticks are rejected.

The default 140-RT lead-in and 2,100-RT tail are requested settling budgets,
not measured startup/transport guarantees. With 35 low ticks after the lead-in,
the first saved clock-high action is observed at `lead_in_rt + 36` under the
runner's post-action tick indexing. Actual receiving C may arrive later; its
phase is measured from the observed waveform. No startup qualification follows
from the requested wait.

Trace rows are consumed once with `mchprs_trace.TraceReader`; memory is bounded
by contacts, current register state/apertures and the fixed directed vectors.
The checker never collects a long trace iterator, expands all waveforms or
combines executions. A receipt is withheld until footer, EOF, full trace digest,
file identity and report/footer backend/quiescence agree. Pinned source,
placement, inventory, world and scenario files are rechecked before return.

## Scope of a receipt

`full-input-native-lifecycle-epoch-passed` means the declared production
receiving-register/FIFO epoch and original-input waveform transfer were checked,
with public samples observed only at the declared probe phase. Public facade
transport qualification remains false. It keeps
`qualified_input_component=False`, `native_acceptance=False` and
`whole_machine_verified=False`: complete saved structural readback, cold
power/reset, fresh-process persistence, physical console routes and all
SoC/MMIO/service handoffs remain additional gates. Whole-PC placement, global
timing and complete-world runtime remain separate as well.

`check_legacy_input_samples` supports only small existing Boolean-array reports
(at most 4,096 ticks and two million Boolean values). It always returns
`native_acceptance=False` and `trace_verified=False`. Synthetic sample tests and
the 515-state Icarus comparison never pass through the production file reviewer
and cannot produce a native acceptance receipt.

## Quiescent snapshot restore bridge

After an actual predecessor run was requested with the runner's `--snapshot`
option, the restore-only bridge is:

```python
from shamaos.native_input_lifecycle import restore_input_lifecycle

restored = restore_input_lifecycle(
    predecessor_contract, predecessor_native_result,
    destination=fresh_native_world,
    world_stream_path=fresh_reopened_stream,
    receipt_path=fresh_restore_receipt,
)
```

All three destinations must be new and outside the original world; stream and
receipt also stay outside the restored world. The bridge revalidates the
complete predecessor contract, production model/trace receipt and entire pinned
trace before restoring. The trace footer must explicitly report that a snapshot
was requested at its quiescent boundary. Snapshot SHA/size, source, scenario,
engine/backend/patch provenance, exact executed tick, zero pending state and
complete world inventory must agree with that predecessor. A caller's pass
label or state dictionary cannot replace those checks.

The existing `restore_snapshot` decoder restores to private staging and checks
every native chunk/section and exact comparator entity strength. Before native
save publication, every saved contact is compared with the final fully verified
trace row: all 515 D/C/Q triplets, all 37 public bits, all 55 original input
facade bits and all 55 saved actuators. The actual contact types are dust and
levers, so the bridge reads their explicit saved power properties; it refuses
unsupported contacts requiring neighbor-powered-block inference. It never
simulates a parallel physics model or writes host-selected internal state.

The fresh save is independently re-exported with the canonical exporter and
its complete contents/counts verified again. Original and restored complete file
inventories, snapshot/trace identities and source hashes are bound in the
restore receipt. Exact comparator strengths remain in the native save. The
semantic Q view is derived only from matched final observations and preserves
nonzero `count_storage`; no reset-to-zero or caller seed is applied. If the
existing restorer supplies a separately verified `restore.ownership` object,
that object is retained as placement ownership provenance only. Generic
snapshots do not acquire an ownership claim or an initial-state acceptance
digest through this bridge.

This operation returns `input-native-save-reopened-unqualified`, with
`native_persistence_verified=False`, `fresh_process_replay_prepared=False`,
and input-component/full-machine/public-transport qualification false. It
launches no engine and prepares no replay scenario. A genuine second process
and trace, whose initial state is derived from this verified predecessor/snapshot
chain, are still required to establish actual input persistence. The current
raw lifecycle's cold-start assumptions are not silently reused for a nonzero
restored state.

Existing destinations are never overwritten. Integrity/contact failures during
staging publish no native save. If later re-export or receipt I/O fails after
successful save publication, the fresh native save can remain, but no verified
bridge receipt is issued and it remains unqualified.

Expected save file hashes are anchored in verified staging before publication;
the published world must keep that inventory and the same file identities.
Only the moved root directory's rename ctime is normalized. The stream's
expected SHA/size come from the verified canonical export, not a late read of
published bytes. Hardlink creation/removal may change ctime, while content,
inode, size and modification time must stay fixed. These expected content pins
are retained through final receipt publication and cross-checked with the
export's level/region hashes and matched contacts. Changes or replacements
cause refusal rather than a new baseline. Checks run immediately before and
after linking the receipt; a failed publication removes only the bridge's own
fresh receipt link. Internal identity guards are not serialized as state seeds.

## Occupied predecessor and reopened continuation

The default lifecycle still uses the unchanged 1,185-epoch empty/reset terminal
sequence. To deliberately preserve work for a continuation, pass
`terminal_mode="occupied"` to `prepare_input_lifecycle`. The occupied v3 scene
uses the same saved levers and complete directed lifecycle, then leaves all
sixteen FIFO lanes occupied, Shift and sticky overflow set, and a held valid ACK
with nonzero capture/history. Its final clock is low; the other saved lever
levels stay as physically driven. The v3 contract and scenario bind that exact
terminal mode. `review_input_lifecycle` and the restore bridge revalidate it
through the same source, map, timing, snapshot and complete-contact gates.
The current occupied profile is 1,220 epochs; its continuation is 69 epochs.
The default empty profile remains 1,185 epochs.

After a genuine occupied predecessor and verified restore receipt exist:

```python
from shamaos.native_input_replay import prepare_input_replay, review_input_replay

prepare_input_replay(
    predecessor_contract, predecessor_result, verified_restore_receipt,
    runtime_pins=independently_prepared_second_runner_pins,
    scenario_path=new_scenario, contract_path=new_replay_contract,
    public_probe_offset_rt=23,
)
# Root/operator separately executes the actual runner on the bound reopened
# stream and exact new scenario, retaining its complete streaming result.
checked = review_input_replay(new_replay_contract, actual_second_result)
```

These production APIs accept file chains, never a caller Q/state dictionary.
They re-run the predecessor review, independently restore the original reported
snapshot, and compare the actual reopened canonical contents with that freshly
validated reference. The copied level/source configuration and complete body
must agree; distinct save paths or region serialization timestamps do not
authorize changed states. Existing restore inventory/contact/Q claims must
match recomputed results. All predecessor, snapshot, trace, source, save and
stream pins/identities remain guarded through final return. Missing or forged
chain labels fail before loading a production map or scene.

The reference reconstructs all 515 physical semantic bits. `count_storage` is
strictly complemented one-hot occupancy, with zero unused FIFO lanes. Saved
capture/history, previous ACK, matrix/controller history, modifier and overflow
are retained. The saved capture is applied exactly once to obtain the pending
logical update; the first new raw epoch becomes the next capture rather than
dropping or double-applying the old one. The continuation exercises held,
changed-payload, exact and stale ACKs, surviving/urgent records, drain/refill,
matrix/Shift and late reset after retained-state behavior has been checked.

Replay has zero hidden initial ticks. Its first requested hold checks every
one of the 1,692 saved contacts, including nonzero Q and current D, public
facade and saved actuator levels, before any new stimulus. New actions toggle
the saved lever levels; no cold-zero restart or internal drive occurs. Receiving
Q remains unchanged until actual C+7. All 515 state bits, every original
waveform, complete 35/35/70 clock, 12/12 apertures, and the explicitly scoped
public probe remain checked by the shared streaming verifier. This continuation
interface requires a verified low-clock, reset-deasserted boundary, which the
occupied predecessor deliberately supplies; unsupported boundaries fail without
silently changing saved state.

`input-replay-epoch-passed-process-unqualified` means a bound replay recording
passed these source/state/timing checks. It keeps process independence and
native persistence explicitly false: this API has no independently bound launch
authority and invents no PID proof. Component, whole-machine and release
qualification also stay false. Actual full 515-register execution and genuine
fresh-process persistence evidence remain separate from source-RTL comparisons
or Root's independent tiny one-chunk engine fixture.

Replay closure retains both native worlds: the original save inventory and
opening identities come from the independently verified fresh restore, and
the reopened save retains its own verified inventory/identities. The restore
receipt's original-world inventory must match that recomputed authority.
Neither world is replaced by a later observed baseline.

All predecessor files and all replay-owned contract, result, scenario, checker
source and trace files retain expected SHA/size and opening identities. After
substantive hashing and contact/export checks, a metadata-only closing pass
checks both complete world inventories and every file signature. The new replay
trace remains guarded after potentially lengthy predecessor/world checks.
If role paths alias, every insertion must agree with the first retained opening;
a same-byte replacement between aliased opens is refused before binding rather
than overwriting that immutable baseline.

Prepared scenario/contract pins are computed from their exact canonical bytes
before creation. The opening file descriptor's inode and written signature are
retained through publication and final closure. Outputs must be distinct and
outside both immutable worlds. A late content change or byte-identical
replacement causes refusal; preparation never adopts a late contract hash or
returns a stale scenario pin. These guards remain private evidence machinery,
not state seeds or new native/process qualification.
