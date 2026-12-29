# Compact bounded physical backend

The compact generator connects nine principal modules, two input modules,
one physical latch bank and six dedicated storage banks to the SoC shell.
An additional internal group carries the shell's combinational logic.
Each child exposes physical contacts in its original bus order. The four
specialized clock circuits remain inside the clock-control module.

The shipped `configs/default.toml` selects this path for `shamaos generate`.
The Python API retains its earlier defaults for callers without that command
configuration. Use `--logic-backend flat` for the earlier single-plane method.

```sh
python -m shamaos generate --world build/bounded-world \
  --config configs/default.toml --logic-backend bounded \
  --manifest build/bounded-generated-manifest.json
```

This command attempts the complete machine and can fail on placement, clock
matching, routing, height, resources, or native-world validation. It does not
publish a release, assert a playable machine, or bypass an acceptance gate.
Complete production placement, native timing and boot in one saved Minecraft
computer remain unverified.

## What the compact command does

The input-only check is `shamaos generate --world build/ShamaOS --check-only`.
It checks Yosys 0.33 and its mapping library, validates the firmware against the compiled-in
boot parameters, checks the memory and screen contract and reports free space.
The ordinary command runs these stages when invoked.

1. Map the hardware and the shell, preserving the four named children of
   clock control. Data partitions have native parity, selector and compound
   gates. For CPU and GPU maps only, the mapper can fold private data
   trees into buses of three to eight inputs. The wider buses tap the
   middle to limit the longest dust path. The mapper preserves all boundary
   pins, checks the gate delay from each one and verifies every input
   assignment on the proposed gate. The receipt ties the
   input and output maps to the selected layout sources. Clocks and
   protected nets stay intact. A four-bit slice of the capture reader
   with all 32 handshakes fell from 37 to 35 logic ticks.
   The mapper records the input and output digests in the map index.
   For a large shell, place its ordinary
   combinational gates as an internal group. Flattening that group must
   reproduce every original bit, cell and connection. The sequential cells,
   owner clock receipt, STEP ticket and clock island stay in the shell.
2. Place complete groups from one block above grass through Y287. Try
   five-column binary gates, six-column registers and six-column write
   guards where they fit. A crowded stair can take its first two steps
   along Z before turning into the allocated column.
   Keep the wider shapes available for fallback. A port with all local
   contacts can join their group directly. Try a second gate order that
   puts data drivers close to their receivers. The candidate has to fit
   the height limit and pass block, footprint and delay checks. Single
   data contacts can continue at their existing height across a stack.
   Point-to-multipoint nets and clock pins retain their own branches.
   Aligned data contacts may share a short
   wire with a repeater at each end. Clock branches retain their own
   programmable tracks. A short transition to a shared track reserves six blocks to
   turn, two for a private repeater run and four to reach the trunk.
   Check the register timing of each candidate before accepting it. Retry
   a failed compact layout with the original spacing. For the cache, RAM,
   flash and VRAM controllers, compare all viable layouts and retain the
   smallest by occupied chunk count. The two-clock input bridge is checked
   against its allowable timer taps and measured again at the selected tap.
3. Order components by their connected terminals. Compare the previous
   row, stacked and folded placements with stacks that can cross the old
   I/O strip. Only the actual native gates occupy that central space.
   The tighter stacks keep four empty blocks between columns and two
   between tiers. Narrow tiers can slide toward their connected pins.
   A second row reserves space for the outgoing stairs at each height.
   The folded clock assets and startup circuit move as a unit. A candidate
   groups whole stacks around the busiest connections. It fits smaller stacks
   against occupied edges, keeps the front escape lanes clear, and reuses
   the same physical routing and timing checks before selection. After all
   neighbors have positions, the next trial moves whole stacks into open
   gaps. The row search then moves whole stacks between rows. It sends
   one additional candidate to the router only if the bounding area
   decreases without increasing the total pin distance.
   An alternate trial uses the space above the low end of the clock
   counter while leaving the control towers and terminal strip clear.
4. Use Y301 and Y305 as upper limits for shell wiring. Lower both planes
   together when the tallest component leaves room, preserving 14 blocks
   from its highest block to the first plane. Raise the local gate row
   with the stacks so that its signals avoid a trip back to ground level.
   Move the front pin strip to six blocks below the first plane. Preserve
   the four-block pin pitch and bit order. Try both stair directions and
   share approach lanes where the geometry permits. Count the complete
   path from each exterior clock contact to its registers.
   Match receiver delays with actual repeater settings. The STEP comparison
   uses the phase offsets of the checked clock island and the one-tick
   owner C-to-Y tap. It still needs electrical waveform verification.
5. Compare actual occupied chunks, enclosing area and wire placements.
   Before replacing a viable prior layout, require all three measures
   to stay equal or decrease. Reject a longer critical register path
   on any clock. If the prior layout fails timing, check the remaining
   layouts in preference order. When none pass, stop before world output.
   On the winning layout, try data trunks inside the gap between rows.
   Keep a direct route only if its receivers have no greater wire delay.
   The clock can then use freed lanes with the original delay at every tap.
   Both trials reuse the component projections and repeat the selection
   and timing checks. See [the fixture measurements](COMPACT_WIRING.md).
6. Place the memory banks across the back of the console, turning the
   storage cells, controls, return wires and decoder ports together. Use
   the original north/south arrangement if the new device routes or memory
   and display timing fail. Both layouts reuse the same sealed logic.
   Move the assembled logic toward the devices using their actual pin
   positions. Compare a nearby alignment that minimizes the stored clock
   footprint and try closing the remaining gap. Recompute the routes
   and repeater delays before scoring the complete machine.
   If the smaller alignment fails memory or display timing, check the
   original alignment again before continuing. The footprint report records
   the reason for rejecting the trial.
   Use Y315 and Y319 for the final crossings. Match parallel
   keyboard, display and memory wires within their signal groups, respecting
   the reversed drivers on shared read-return buses. A complete shell exposes
   1,948 external bits and 2,177 device contacts. The row index, commit,
   input busy and SHA busy lamps fit in the existing flag row on the diagnostic panel.

## Storage and timing

The first connection uses the fastest tap allowed by local register,
selector and mailbox timings. Tap 17 is the slowest fallback. A tap change
rebinds the actual leads and restores shorter routes where they still fit.
Each trial checks shell paths, STEP, memory, display and both pulse
settings. If no complete profile passes, the generator blocks emission.
See [clock selection and limits](PERFORMANCE.md).

The CPU has separate 256 × 32-bit CALL and PUSH stores. Four banks hold
the 128-bit GPU payload of each command. Its clip flag stays in the GPU.
These six stores use 379 distinct signals. The CPU runs the assembler from
flash and uses a 4 KiB RAM page temporarily while the application is
in cache. The 256 shared label and definition slots fit in that page, including
token slices and the lookup index. The same CPU handles app switching,
graphics requests and ShamaFS. See [the supervisor layout](FLASH_OS.md).

The CPU checks 32-bit addresses, then the shell routes a local word
number to the chosen device. The four adapter links use 55 word address bits
in total. The source checks all 410 physical memory signals.

The main memory adapters latch an address at edge 0, enable reading at
edge 1 and sample the return at edge 3. A full write uses a guarded commit
from edge 2 to 3. A partial write first merges the returned bytes, then
commits from edge 4 to 5. The controller holds address and data for one
more edge. The timing check includes every physical contact, both directions
of the transaction and a conservative local bank reserve. The current cache
uses two independently decoded selects. The single-bank constant-high select
and domain-6 clock reservation belong to the prior mapping.

All 26 keyboard and controller lines are sampled at the original 70-tick
raw period. A 13 × 106 × 10 block bank holds each press until the receiving
register returns a receipt. Each of its 27 channels has its own feedback
loop. The reset channel waits three acquisition edges and the other 26
wait two. The planner selects a counter tap for the 32-entry transition
buffer and checks the outward and returning wires. If the return needs
more time, it selects a slower producer tap and routes those connections again.
The consumer, the 16-event FIFO and the CPU use the same core clock.
The CPU registers the acknowledgement with the entire event value.
The receiver checks a 12-tick setup and 12-tick hold aperture on all 27
lines. See [controls](CONTROLS.md) for pulse separation and overflow.

The display bridge accumulates the ten words in one 320-bit register row.
The column pins can change during staging while all lamps are locked.
Only a complete row reaches the unlock strobe.
One guarded output per row prevents an address transition from driving
the panel without a commit pulse. The calculation includes the tower
torches, row-bus repeaters, and pixel lock path for every lamp. The next
row cannot replace data on the relock edge.

## Size and timing reports

`shamaos plan --chunks` reports the fixed devices and a separate lower bound
for the whole PC. In a source checkout it also shows the saved [planning
estimate](CHUNK_ESTIMATE.md) when its digest matches the hardware, geometry
and planner. The manifest keeps these figures in `planning_estimate`.
The default origin and grass level give these fixed counts.

| Fixed device | X × Z in chunks | Occupied chunks |
| --- | ---: | ---: |
| Screen | 84 × 2 | 108 |
| Walkable controls and pulse circuits | 14 × 9 | 47 |
| Debug wall | 9 × 1 | 9 |
| Oscillator | 7 × 4 | 17 |
| Cache | 386 × 20 | 7,713 |
| Main RAM | 387 × 38 | 14,271 |
| Flash | 388 × 53 | 20,057 |
| VRAM | 386 × 18 | 6,942 |
| **Fixed device union** | **389 × 121** | **28,725** |

Cache, VRAM and RAM have separate data and address lines but share horizontal
space at different heights. Flash has three tile groups. RAM shares the
third column with flash and the fourth with cache and VRAM. Adding individual counts would
count some columns more than once. A north-facing stair layout budgets 448
blocks between logic and transverse storage. The default facing columns
start at 16 blocks by turning low stairs back along the bank edges. The
router checks the actual outlets, climbs and clock clearance. Setting `memory_across = false` in
`[generator]` selects the 163 × 397 north/south layout directly.

The folded clock controller has a 20,709 × 2,314 block X/Z envelope.
The generator reads the [packed counter](../src/shamaos/hardware/data/folded_counter.blocks.xz)
with its reset receipt and the [shorter wrapper](../src/shamaos/hardware/data/folded_clock_control.blocks.xz).
STEP matching checks the wrapper's contacts, unchanged turns and diode
sequences against the original asset. The planner includes the new selector leads when it unions both packed
templates at all 256 chunk alignments. They occupy at least 16,785 chunks. A chunk boundary and
at least four clear blocks separate the logic envelope from the devices
in Z. Longer approaches are allowed when the wiring requires them. At the default
origin that gives **a minimum of 45,510 occupied chunks** and **a minimum
enclosing rectangle of 1,295 × 266 chunks**. The rectangle includes empty
space. Actual placement of the remaining hardware and wiring determines
the final size. The compiler compares complete projected footprints
before accepting a different alignment.

The machine command uses `build/physical` by default. Its component archive
stores each cluster's local geometry with a separate compressed record.
Repeated descendant contacts are inherited only after an exact comparison.
Replay checks the original inputs and the assembled hierarchy. Source,
geometry or policy changes may require a new layout. The compiler does not
automatically import unrelated experimental checkpoints.

* `wired-footprint.json` includes each actual component, the combined logic
  and the projected whole PC. The total uses the X/Z union. The bounding
  rectangle includes gaps. Terrain and the spawn platform are excluded.
  The `layout_comparison` section records routed candidates before device
  alignment. `device_clearance_blocks` measures the distance between the
  two closest Z coordinates, including one endpoint. The number of empty
  blocks is one less. `device_wire_comparison` and `alignment_comparison`
  describe alternative connections when those trials are available.
* `wired-timing.json` includes repeater sums, gate-delay estimates, direct
  and multi-component synchronous paths, clock domains, memory phases and
  display margins. The generator stops before writing the world on a
  detected static timing violation. Asynchronous crossings, startup, pulse
  behavior and electrical operation still require native verification.

## Restarting one large placement

Use a persistent directory with local storage for each component. Keep its
mapped JSON, plan and placement files together across restarts. The following
example uses the display bridge. Supply the SHA-256 of the original
mapped file and keep the plan digest printed by the first command.

```sh
python -m shamaos.placement_restart plan build/display.json build/display --top shama_display_bridge --map-sha256 MAP_SHA256
python -m shamaos.placement_restart place build/display.json build/display --top shama_display_bridge --map-sha256 MAP_SHA256 --plan-sha256 PLAN_SHA256
```

The second command saves complete local subtrees and prints the digest of
`placement/frontier.json` after each atomic update. To resume, repeat the
same placement command with `--resume-sha256 FRONTIER_SHA256`. Use the same
`--shorter-row` setting on both runs. That optional flag tries a checked
south row before the original packing choices. Use only trusted local
checkpoints and preserve the emitter source version that created them.

The placement worker checks file digests before decoding, reconstructs the
complete graph from the mapped file, audits the plan, and replays the clock
matching on each restored subtree. It keeps completed siblings on disk while
working on missing siblings. A checkpoint can contain the root before its
final audit. Only `placement/complete.json` records that the whole partition
passed graph, I/O, height and planned clock checks. Its placement record
and the separate graph/plan file can then be used with `seal_placement`.
Electrical timing and whole-machine operation remain separate checks.

For a separate layout trial, give `plan` a `--port-budget` up to the 128
boundary terminals per leaf. This can group more original pins without
changing the 64-cell logic limit. Use `--stacked-logic` on `place` to try
vertical stacks inside the reserved height before wider layouts. Use
`--group-port-nets` to put the driver of an I/O-only connection beside
its sinks. Independent pairs can then reuse the same track. Port names,
bit order, unused contacts and constant ties remain in the plan. Use
`--clock-only-padding` to keep data tracks in place when a clock needs more
delay. A collision in that candidate triggers the original uniform padding.
Each option is off by default. Resume with exactly the same placement options.

Compare both occupied chunks and the enclosing width and depth, since
reducing the block count can still make a component wider. Recheck data
arrival times after any change to the physical wires, including cases where
the clock wires themselves stay identical.

Large protocol-5 geometry checkpoints (128 MiB or more) are read twice.
The first pass marks referenced objects. The second can release temporary
objects instead of retaining a full deserialization table. This reduces
peak memory during loading at the cost of a second sequential read. The
decoded circuit still has to fit in memory.

### Placing independent groups on a memory-limited host

Use `shamaos.placement_parts.split_plan` with the same mapped file, plan
bundle, top and digests as the restart worker. Choose `max_leaves` to limit
the work per job and pass the integer IDs of independently authenticated
roots in `retained`. The resulting `parts.json` covers the remaining leaves.
Each job keeps the original source of each signal, its local sinks, crossing
contacts, routing domains and height reserved for all ancestors. Record the
index digest before distributing the jobs.

Run `place_job(index, digest, cid, directory)` in an independent output
directory per job. It matches the clocks and publishes the subtree plus
a JSON receipt. Record each receipt digest as it is published. Pass those
pinned receipts and retained roots to `join_jobs` with the same layout
options. This reopens the complete map and plan, checks every subtree
against them, wires the parents, then repeats the complete component audit.
Use the normal restart procedure if interrupted after a parent checkpoint.
Job receipts alone cannot be used as completed components.

When trying multiple positions for one child, the parent routes to its
translated contacts and checks the complete child envelope. The child's
internal clock distances are invariant under translation. Only the winning
offset moves the interior tiles. All saved subtrees contain fully resolved
coordinates.

## Production integration

`system_build._prepare_partitioned_logic` retains the complete synthesis inputs
and exact shell blackbox inventory. Its bounded branch calls
`bounded_system.prepare_from_artifacts`. Both backends use the same complete
clock-control island through `system_build.place_flat_partition` and
`hardware.clock_control.place_clock_control`, also used by synthesis CI.
Its four children are the raw counter, counter-reset receipt, startup and STEP.
The startup child is checked against the 52,074 block states and 21 named signal
positions measured in the native engine. Translation and a cell-name-only
change are allowed when they preserve that complete geometry. A different
repeater delay, route, gate or signal position requires a new physical timing
qualification; a matching logic graph alone cannot reuse the measurement.
The bounded implementation is installable under `src/shamaos` and does not
import experiment modules.

Complete ordinary bounded partitions can also be assembled from verified local
checkpoints with `bounded_checkpoint.seal_partition`, which accepts an ordinary
complete `BoundedPartition` pickle. Workers that retain a placement-only
`EgressCluster` pickle and a separate `(Graph, plan)` pickle use
`bounded_checkpoint.seal_placement(artifact, *, expected_sha256, mapped,
mapped_sha256, graph_plan, graph_plan_sha256, top, surface_y, maximum_y,
emitter_source_sha256, cache)`. Both APIs audit one complete component in each
fresh process, including original ports and fresh clock matching, before
creating its placement-only cache. The returned
facade releases that graph and plan. It retains ports, bounds, routing contacts,
appearance metadata and a disk-backed native-cell index; emission loads one
placement tree at a time. A partially consumed stream prevents another component
load until it is closed.

Separate placement ingestion requires all three input digests and an explicit
top and above-grass envelope. It releases the bundle's cached Graph before
reading a fresh complete Graph from the actual pinned map, then audits the
retained complete plan against that graph before loading the placement. A
byte-identical relocated map works without the original producer path; all other
plan-source metadata must match the freshly read map. A cached
graph's claimed map hash, a plan summary, or an acceptance flag cannot establish
actual mapped-cell or original-port conservation. Ingestion never translates or
repairs geometry and does not write another whole-partition pickle.

Checkpoint recovery requires the producer's artifact, mapped-file and, for a
separate placement, graph/plan-file digests, plus `emitter_source_pins` from its
verified frozen `src/shamaos` directory.
The fixed contract hashes native cells, route emitters and hierarchy emission.
Planner-only changes can remain compatible when those exact emitters agree;
changed geometry sources are rejected. Current audit sources, mapped input,
artifact and cache files remain pinned throughout use. A saved acceptance label
cannot replace the fresh complete audit. These are trusted local producer
checkpoints, rather than a format for untrusted pickle input.

By default the producer and reader must have identical emitter pins. For
the retained layouts from `904c929`, `5d0eab8`, `d409ad2`, `3805719` and
`41c7ec3`, pass the
frozen producer's `src/shamaos` directory as `producer_package` alongside
the original pins. This import path checks both versions against the exact
reviewed emitter files and compares all five placement definitions. The
review covers the coordinate storage change, planner changes and clock
analysis and the external constant and display monitors. The two literal LocalTile emission methods
are unchanged. The package remains pinned during subsequent reads and all
normal graph, port, geometry and clock checks still apply.

The facade uses the existing `prepare_bounded_logic` seam and preserves resource
preflight, exact child-and-shell union, global routing and world-write gates.
Its cache needs disk space, and sealing still needs one whole component plus
the clock audit's working state. The saved three-cell pipeline and one-cell
shell check ordered geometry, translated interfaces, native execution and the
excessive-clock-rate failure control. Large-component memory, full-machine
timing and runtime remain separate checks. Specialized clock-control adapters
continue to use their existing streamed assets.

Python callers can pass `logic_factory` to
`system_build.prepare_system(config, *, build_dir="build/physical", yosys="yosys",
logic_factory=None)`. The default still synthesizes the complete configured
backend. An explicit factory receives exactly the existing preparation keywords:
`root`, `build`, `base_origin`, `yosys`, `minimum_build_y`, `logic_backend` and
`bounded_options`. It returns complete logic with the normal ports, manifest and
placement stream. Factory exceptions propagate; preparation never retries through
synthesis after a checkpoint failure. This is a Python seam, with no new CLI flag
or configuration format.

A trusted local factory must serially call `seal_partition` or `seal_placement`
for each complete ordinary component and bind every shell macro through
`prepare_bounded_logic`.
Specialized clock/startup/STEP components retain their existing qualified
factories and native geometry checks. `prepare_system` then constructs the same
controls, memory backbones, display connections, global nets and routing contract.
Checkpoint logic still requires `finalize_prepared_system`: a proven disk failure
stops before exact union, and global emission remains blocked until the complete
logic keepout has been measured. Neither this seam nor a private operational
driver grants whole-machine or release acceptance.

`synthesize_partition` writes the four original child maps next to the wrapper
map. `synthesize_soc_shell` derives a blackbox interface from that mapped
wrapper, preserving `CORE_DIV_BIT=17` before Yosys parameter derivation. The
shell binder rejects other divider parameters and passes the island's actual
access faces, literal obstacles and child keepouts to the router. The island
publishes `step_issue_ticket` from the actual local issue-register D. The native
tag register samples that value at `bus_owner_receipt.Y`, the isolated tap on
the actual receiving owner clock, and returns `step_delivered_ticket`. The
owner's original C/D/Q/Y bindings are retained. Source and remote C/D transport
must preserve each issued edge's identity; equal logical nets do not prove
physical latency. The qualified reference fixture uses a declared finite
divider-bit-17 boundary and separately cut forward, tag-clock, data and return
paths. Natural divider timing and the complete routed shell remain open.
Both flat and bounded resource accounting count the additional native
publication and receipt cells, not only mapped cells.

`BoundedPartition` retains every original cell, signal, constant and original
port bit. Its facade is a physical part of the emitted hierarchy, rather than
a renamed map of buried leaf terminals. Shell macro bindings reject missing,
extra or misdirected ports, altered widths, unsupported constants and missing
implementations. The shell preserves original bit order, including intentional
permutations and constant-valued outputs.

Fresh placement requires clock matching and propagates insufficient private
branch capacity as an error. Reused placed objects are checked again: a
metadata-only clone of the complete hierarchy recomputes the required repeater
overrides, and the accepted object must contain exactly that matching. The
check does not mutate the accepted object. Its scope is the original input or
generated clock source through the graph routes to registers; facade input
delivery adds a common prefix, and engine timing remains a separate check.

General partitions first try a shorter exterior wiring apron derived from the
children's actual height. Placement and clock matching retain their existing
guards; a placement or private clock-capacity failure retries the conservative
geometry once. Graph, pin and facade audit failures still stop generation. The
named startup, STEP and cache layouts keep their separately qualified policies.

Compact placement aligns child faces, tries two horizontal rows with a real
192-block delivery corridor, and moves exterior contacts near the median X
coordinate of the connected child terminals. An unsuccessful placement or
clock match retries the conservative layout. Literal collision, isolation,
original-I/O conservation and clock-capacity checks still decide acceptance.

General complete partitions size their horizontal wiring banks from the actual
whole-domain and original-I/O terminal loads. The planner first preserves
qualified one-bank and two-bank choices. Larger graphs select the candidate
hierarchy needing the fewest banks, each limited to 4,096 terminals. The
independent plan audit recounts every bank's domains and I/O. Physical placement
reserves an unstacked child row, separate X-column bands and a measured delivery
courtyard, all above grass. The standalone bounded-world exporter uses the same
automatic sizing.
Exact sparse 32×32 occupancy masks retain wires, support states and stair
headroom across all banks. This fallback can increase a particular parent's
area; it is not a measured whole-computer size reduction. Pinned cache,
startup, STEP and reset-receipt placements retain their one-bank policies.

The fresh CPU mapping from `5fb2357` has 378,958 cells, 1,367 original port
bits and 379,189 signals. Its complete binary-cut plan needs five banks at
the busiest parent. Independent reconstruction preserves all signals, 23,739
clock leaves and 1,205,823 signal-tree links. The busiest bank loads are
3,308, 3,308, 3,308, 3,433 and 3,351 terminals. A five-bank native fixture checks
all 32 input patterns, saved-world readback, an isolated cut delivery wire and
an excessive sampling rate. The complete CPU's placement, timing and footprint
remain under validation.

Compact routing places staircase columns near their actual terminals and reuses
delivery lanes across disjoint horizontal spans. Each bank keeps a separate
trunk band, including after data-only branches move closer to their landings.
Shared occupancy and headroom checks still cover all banks. Unsuitable layouts
retry the conservative geometry. A saved two-bank pipeline falls from 11,976
to 5,952 unique circuit blocks with matching dense/sparse execution and its
timing failure control. Separate one-, two- and five-bank native cases check
all 1,024 ten-bit input patterns and isolated severed deliveries. These are
component measurements; the complete CPU and PC still need their own results.

The earlier native row used each cell template's width plus eight blocks
of clearance. The dense profile tries two clear columns between gate
outlines. Independent parallel branch columns can share one empty column
while perpendicular trunks still need three blocks of pitch. A rejected
local escape or clock layout can retry with wider spacing. Named clock and cache policies keep their qualified uniform layouts.
Two sampled real CPU leaves shrink from 57,936 to 47,156 and from 59,758 to
53,150 unique blocks. Native register, constant-pin, repeated-port and timing
controls cover the changed rows. These samples do not establish the complete
CPU footprint.

All components remain above the protected grass surface and inside Minecraft
coordinates and height. Children are positioned using their actual envelopes;
there are no fixed-size partition slots. Shell routing receives each child's
full obstacle volume and opens only the actual exterior terminal faces.

## Resource and global-routing gates

The bounded hierarchy does not expose fictitious flat nets or routing planes
to satisfy the old estimator. `resource_accounting` has an explicit bounded
branch, and generation proceeds in two phases:

1. The normal capacity/storage checks and conservative regular-component,
   shell-route and global-route disk lower bounds run first. A proven disk
   failure stops before whole-logic exact-union measurement or world writing.
   Local placement's necessary collision and isolation checks still run while
   the hierarchy is constructed.
2. If those lower bounds fit, `finalize_prepared_system` streams every bounded
   child, facade and shell block through an external-sort literal union. It
   rejects conflicting states, counts actual occupied chunks and blocks, and
   derives the complete logic envelope. It then recomputes the disk gate with
   those measured values.

The measured envelope, every actual top-level contact, and its support/dust
obstacles are merged into the existing regular-component routing contract.
The global router cannot run on an unmeasured bounded hierarchy. Its escape
paths may enter the logic envelope only at the declared exterior contacts.

Reports retain `whole_machine_exact_chunks: null`: exact logic occupancy is
not the union of logic, all regular components and global wires. The disk
minimum uses the maximum of applicable overlapping bounds instead of adding
the same chunks twice. The report also retains the regular-fabric and global
route bounds and distinguishes shell/global single-net timing bounds from
unverified internal and whole-machine timing.

The intermediate report is
`bounded-resource-preflight-before-union.json`; the normal final report is
`mapped-resource-preflight.json`. Native save/readback, appearance handling,
runtime requirements, and release acceptance remain in the existing pipeline.

## Configuration

The CLI flag overrides an explicit configuration choice. The `[generate]`
table chooses the shipped compact command. A custom `[generator.bounded_logic]`
table selects the earlier configurable bounded path without automatic
component checkpoints. For example, this keeps the earlier layout options.

```toml
[generator]
logic_backend = "bounded"

[generator.bounded_logic]
cell_budget = 64
boundary_budget = 128
domain_budget = 128
arity = 4
cache_compaction = 1
maximum_partition_y = 285
component_gap = 128
shell_branch_y = 300
shell_trunk_y = 304
shell_front_clearance = 96
# shell_track_base_z may be an explicit integer for a bounded test layout.
# Omitting it preserves the existing external router's track selection.
```

Unknown settings and noninteger values are rejected. A taller child envelope,
insufficient separation, insufficient shell clearance, or impossible clock
matching is not silently relaxed.

Within the bounded backend, `cache_compaction = 1` is the default. It selects
the compact routing policy only for `u_cache` with the complete one-bank
`shama_cache_adapter` interface. The cache retains cell/boundary/arity values
64/128/4, keeps the original I/O leaves near the root, and uses a cache-specific
domain budget of 256; the generic domain budget remains 128. The effective
cache budgets are recorded even when another `domain_budget` is configured.
Changing the global cell budget, boundary budget or arity requires
`cache_compaction = 0` to deliberately use the unverified generic cache layout.

The installable `hardware.cache_layout` helper reserves 160 blocks for
clock-bearing groups in the guarded controller. The earlier unguarded policy
reserved 128 blocks by default and 160 for domain 6 and its siblings. Domain
IDs depend on the mapped graph. Each placement records its effective
reservations and must pass the physical clock matcher. Experimental wrappers are not imported by production.
Other partitions and the optional flat backend retain their existing paths.
This policy does not assert native timing or whole-machine acceptance.

## Tested scope

`tests/test_bounded_system_backend.py` exercises the production backend and
finalization hooks using a complete, deliberately small mapped top. Synthesis
is replaced in this fixture by complete known mapped artifacts; the test does
not synthesize or run the full ShamaOS machine. The child contains three real
native cells and the shell adds one, retaining a reversed output bus and
constant ties. The production global router carries both clock and data from
external drive stations through the complete logic keepout.

The fixture writes native Anvil chunks, checks every literal block after
reopening, imports all saved terrain and circuitry, and runs the actual pinned
redstone engine. It occupies 796 saved chunks with 19,104 native sections. At
a 512-redstone-tick clock half-period, all twelve tested register transfers
succeed with no clock skew. At a 20-tick half-period, six missed transfers are
detected. That negative case remains a required test; eventual settled output
alone is insufficient.

The suite also checks exact graph/bus/constant inventory, missing or modified
clock matching, source-package independence, CLI/default selection, early disk
rejection, strengthened post-measurement disk rejection, and full-envelope
global-routing clearance. Existing flat resource, synthesis, interface-routing
and world-generation regressions remain required.
Its Python factory cases retain the actual flat synthesis path, propagate a
checkpoint error without resynthesis, bind the complete sealed pipeline behind
the full external machine interface, reject incomplete or altered shell macros,
and stop checkpoint exact-union/global emission after a proven disk failure.

## Remaining full-machine gates

The historical two-bank 8 KiB connected cache fixture has accepted geometry:
37,102,012 unique blocks across 192,026 occupied chunks. Its retained
[geometry checkpoint](../experiments/memory_controller_runtime/evidence/connected-cache-union-checkpoint.json)
records that historical scope. The earlier one-bank 4 KiB controller and
exterior wires occupied 15,645,176 blocks across 67,206 chunks. That unguarded
mapping contained 1,178 cells, 182 original terminals and 115 register clocks.
[Retained one-bank geometry and inputs](../experiments/memory_controller_runtime/current_four_kib/README.md)

The guarded one-bank controller includes a registered write output and its
own clock-routing policy. The [physical cache workflow](CACHE_VALIDATION.md)
regenerates the guarded layout and checks it with the complete bank, decoder
and connecting wires. Its saved-world clocks, transactions and persistence
are pending.
All complete production partitions must then be
generated, joined and timed, including generated clocks and input pulse
capture. Whole-machine loaded/ticking coverage and native boot, applications,
save, shutdown and reopen remain unproved. The opt-in backend supplies the
missing production integration seam; it does not change those completion
requirements or mark the finished world ready for release.
