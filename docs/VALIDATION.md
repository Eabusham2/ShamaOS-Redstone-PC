# Validation and release gates

The requirement IDs in [REQUIREMENTS.md](REQUIREMENTS.md) distinguish executable
software/RTL, local physical circuits, saved-world fidelity, complete physical
connectivity/timing, and a fully running Minecraft world. A green result at one
level must not be presented as a result at another.

## Current memory and placement checks

The [106-bank profile](MEMORY.md) provides 128 KiB of RAM, 8 KiB of
executable cache, 256 KiB of flash and 32 KiB of VRAM. The [connected
sessions](COMPACT_RTL.md) use those capacities and the shipped supervisor.
The [sprite program](evidence/sprite-pages/pages.json) additionally checks
the first and last sprite pages, every intervening image, all output
pixels and Home. The [controller report](evidence/controller-routes.json)
uses the same generator policy as the four production adapters. Its external
paths assume zero delay inside the unplaced shell. The earlier tests below
retain the geometry and capacities they actually exercised.

## Generator compatibility

[Issue #1](https://github.com/Eabusham2/ShamaOS-Redstone-PC/issues/1) reports
two failures on Windows. The [option tests](../tests/test_yosys_portability.py)
check the ABC command with and without support for `-fast`. The [register
tests](../tests/test_sequential_lowering.py) exercise the reported
`$_SDFFE_PP0P_` cell through both physical backends, including the enabled
register's synchronous reset priority. The current flash design also removes
the standalone filesystem circuit from the production partitions.

The [Windows preflight](https://github.com/Eabusham2/ShamaOS-Redstone-PC/actions/runs/52681420660)
exposed a path mismatch. The checkout had all 25 required RTL sources, but
Windows separated path components with backslashes and the required list used
forward slashes. The generator now uses repository-style paths in its source
inventory and in Yosys scripts. The Windows check exercises an editable install,
an empty destination with spaces and real ABC mapping of a small register circuit.

The [failing push run](https://github.com/Eabusham2/ShamaOS-Redstone-PC/actions/runs/52422535588)
had a separate Icarus 12 problem. Evaluating `$bits(byte_address)` in a
parameter override produced a two-bit child port. All 15 flash cases and both
SoC elaboration checks failed on that revision. The wrappers now use integer
constants to size both ends of each link. The compact cache, RAM, flash and
VRAM adapters receive 13, 17, 18 and 15 address bits respectively. Full
byte-addressed ports retain all 32 bits for range checks.

The [address test](../tests/test_compact_memory_rtl.py) drives each bit into
the actual child port. Both the word and byte versions fail on the old RTL
with Icarus 12 and pass with the correction. The flash and adapter suites
were also checked with Icarus 13. The connected app sessions were replayed
with Icarus 12. The separate periodic Miner measurement used Icarus 13
after the Icarus 12 measurement reached its 900-second timeout.

These are source and isolated circuit checks. The Windows instructions
include [a preflight for an empty destination](TUTORIAL.md#check-the-failures-in-issue-1-without-creating-a-world).
A successful full Windows generation and boot still require verification.

## Automated evidence

| Layer | What executes | Important coverage | Limit |
|---|---|---|---|
| Host models and firmware | The shipped assembler/firmware on CPU, GPU and filesystem reference interfaces | Complete source round trips, full buffers, editing/navigation, persistence, independent SHA, bounds and failure behavior | Reference service interfaces are not physical circuits. |
| CPU RTL | Icarus runs the actual CPU with instruction fetches, byte strobes, wait states and SHA blocks | Arithmetic/flags/branches/stacks, faults, negative offsets, byte preservation, counters, SHA primitives/native hashes, actual software/native SHA comparison | Memory device responses are testbench models. |
| GPU RTL differential | Actual command engine against full reference frames | All primitives, clipping, text/glyphs, dirty rows, cursor overlays, queue depths/backpressure, native-resolution last pixel, VRAM/display stalls | This does not exercise a complete placed lamp panel. |
| Services/filesystem/input RTL | Actual hardware state machines and explicit bus stalls | Owned handles, allocator cleanup, queued keys and held acknowledgements, directory rules, full disk/table, journal recovery, save refusal and shutdown | Flash is represented by an exact byte-addressed test memory. |
| Integrated SoC RTL | CPU, native SHA, GPU, input, services, filesystem, kernel and assembler running shipped code | Boot, pause/step, universal Editor, X.TXT creation/ABC entry, dirty save, memory cleanup, paused shutdown, cache-cleared reboot, Explorer-to-Editor handoff and reopened bytes | Broad failure cases use bounded fast memory models; this is not generated-world execution. |
| Production-controller SoC RTL | The same SoC with its actual cache/RAM/flash/VRAM adapters, binary row addresses and physical bank control pins | Full lifecycle, typed assembly/run and heap-backed self-replacement at 96 KiB RAM; delayed pin-level reads and persistent writes on all four fabrics | Bank-cell storage is modeled; redstone cells and full-world timing require separate proof. |
| Real synthesis | Installed Yosys/ABC and Icarus equivalence | ABC option compatibility; DFF/DFFE/SDFF/SDFFE/SDFFCE polarities, reset values, edge behavior and priority; real primitive-bank differential traces | Mapping a netlist does not establish electrical/timing correctness of all routes. |
| Actual redstone fixtures | Pinned MCHPRS redstone engine, emitted blocks and scheduled neighbour/tick updates | Gate/DFF traces; complete clock pulses at all phases; buttons/keys; preloaded compact memory read/write/retention/isolation; complete 320×180 panel; representative routed signals/fanout/sequential circuits | Small fixtures do not prove complete-world loading or global clock skew. |
| Native world backend | Java NBT/Anvil files written, reopened and independently decoded | Exact states, coordinate/height checks, conflicting-write rejection, save/readback integrity, corruption detection and a saved-block runtime fixture | File fidelity is not proof of OS execution in that save. |

The integrated lifecycle scenario is a behavioral integration test, not a
pre-recorded UI animation. It drives the actual input path and verifies data
written by the filesystem across shutdown/reboot. Its historical successful run
with the production adapters required **8,603,261 testbench clock cycles** at
96 KiB RAM and 250 KiB flash. Observed write commits were 18,188 cache, 39,485
RAM, 1,373 flash and 180,435 VRAM, with delayed reads covered on every fabric. Those are simulator
transactions and cycles, not Minecraft speed. Subsequent revisions must rerun
the scenario rather than inheriting that result.

That same 250 KiB production-controller checkpoint passed typed assembly/save/run in
**9,640,839 cycles**. A separate **5,137,683-cycle** case allocates the complete
84 KiB generic heap, writes a new program into its RUN pages, self-replaces,
executes the marker, compares both code copies and checks every released heap
word before returning Home. It directly guards against cleanup erasing the
staged source before the loader reads it.

The historical 200 KiB flash, 8 KiB cache checkpoint passed **all 19 integrated cases with zero skips**
in 1,897.783 seconds. Its production-controller lifecycle takes **8,602,153
cycles**, typed assembly/save/run **9,639,349 cycles**, and heap-backed
self-replacement **5,137,201 cycles**. Lifecycle commits are 18,188 cache,
39,485 RAM, 1,359 flash and 180,397 VRAM writes. The retained
[checkpoint report](evidence/soc-200-journal-2026-11-13.json) includes the exact
compiled source hashes, flash image hash, test names and observed output.
These are RTL simulation measurements, not physical-world execution speed.
All eight malformed boot cases and RAM/heap/cache/VRAM/protected-flash recovery
also passed on that revision.

### Bounded history-save recovery

The earlier record-journal regression used a complete 200 KiB image and
passed 76 filesystem/Miner/controller cases without skips. It retains every
256×128-byte record, checks all slots and wraparound, and interleaves state saves.
Every one of the 264 acknowledged transaction-write prefixes is recovered by
the independent host reader, while RTL reset tests cover staging, commit,
in-place replay, generation update and clearing. Recovery interrupted again
must be idempotent. Invalid checksum/payload/identity/generation, reused file
slots and overlapping extent owners fail before any target write. Protected
images can finish committed recovery but reject new history saves.

That test image allocated 162,304 bytes. The current installed image allocates
168,960 bytes of its 262,144-byte flash. The journal stores its 128-byte payload
and 24-byte descriptor in existing metadata. [Current flash allocation](evidence/software-usage-current.json)

[FILESYSTEM.md](FILESYSTEM.md) documents the order and [MINER.md](MINER.md) links the reproducible matched
controller benchmark. Additional comparison/control logic still needs the exact
candidate synthesis measurement.

The earlier 96 KiB map regression exercised 49,152-, 49,153- and 65,535-byte source
assembly/save/run flows and the 16,380-byte hardware-assembler output boundary.
It checks every app's workspace/heap exclusion, both ends of the 8 KiB RAM
executable backing, cache flush/clear, kernel/metadata retention and graceful
heap exhaustion. A staged launch from an allocated RUN page must preserve its
code until loading completes, then clear the entire released allocation.

Failed-close modal tests check the safe initial choice, Left/Right selection,
Enter/A confirmation, Escape/B cancellation, unrelated queued keys, shutdown
and a blocked Miner save followed by explicit discard to Explorer. Pixel and
kernel tests verify selection redraw/fences and preserve every VRAM word,
unfinished back frame and drawing setting.
The queued-fault regression places an invalid BLIT after a long draw and before
a pending warning: the old implementation reported readiness without rendering
the notice. Waiting for old work to drain before submitting the current notice
fixes the reproduction; choice changes and cancellation during that wait are
also checked.

## Actual runtime harness

`tests/mchprs_runtime/Cargo.lock` pins the dependency graph. MCHPRS is pinned to
`f9e10d2572116bf5dcb9a36a305f28e40641a61a`. The harness instantiates emitted Java
blocks, applies their initial neighbour updates, operates real buttons/levers or
drives documented fixture pins, and advances the engine's scheduled ticks. A
trace can assert transitions throughout a hold period as well as final values.
It contains no replacement implementation of the tested gates or memory cells.

The harness now reads JSON through a buffered stream and resolves each block
state as its placement is parsed. It preserves every property, placement order,
initial update and scheduled tick, but avoids holding both a complete JSON
string and millions of property maps beside the live world. Nineteen complete
trace comparisons match the previous runner, including all 16 support colors
and saved/reopened memory, display and 79-control input fixtures. A deliberate
wrong-output case still fails with the same diagnostic. The unchanged two-bank
full-depth fixture completes at about 928 MiB peak resident memory in the
recorded local run, instead of being killed for memory exhaustion.

Set `SHAMA_MCHPRS_RUNNER` to the built executable. The ordinary Python developer
suite can explicitly skip unavailable external tools. The required CI behavioral
job installs Icarus/Yosys, builds the pinned runner, and rejects any skipped
required test. Optional Amulet conversion is isolated in its own real-backend job.

### Measured physical fixture contracts

`tests/test_mchprs_runtime.py` checks the following against actual scheduled
redstone updates, and rejects conflicting block placements before simulation:

- Technology DFF pins require at least 12 redstone ticks per clock half-period,
  8 ticks of data setup and 2 ticks of hold. Falling-edge data changes do not
  leak through the two storage repeaters.
- The emitted gated clock produces complete 35-tick high and low phases at all
  70 possible power-change offsets. A cold disabled clock stays low, including
  after its signal travels through a long external route. Hold keeps cleanup
  clocked after the power request is removed.
- The earlier run operated all 79 original console actuators in the engine.
  The added speed lever needs a fresh native test. Real stone
  buttons produce continuous 94-tick controller pulses; all 64 matrix keys and
  the dedicated Shift produce 119-tick row/column pulses with at least 101 ticks
  of native overlap. The 30-output routed console now checks all 79 actuators
  through 81 steps / 121,532 redstone ticks. Its minimum measured row/column
  overlap is 81 ticks, above the required 80: one raw period plus local setup/hold.
- Four nearby independent routes, three-way fanout across different heights,
  and forced west-side escapes preserve their signals. A placed/routed DFF and
  a lowered five-cell enabled register capture, hold and overwrite correctly
  when the test allows complete route propagation.
- A vertical debug wall and an 8×4 display preserve independent lamp values
  through their routed interfaces. Display data approaches from the front;
  interior row selectors approach from the side instead of crossing other rows.
- A three-level partition/shell/global register fixture captures and holds data,
  including a constant-one macro input, over 136,064 simulated ticks. Partition
  tracks use Y=286/290, shell tracks Y=300/304, and global tracks Y=314/318.
  Internal top-port connections leave north; the enclosing connections enter
  from the south, beyond the lower tier's branch starts.
- All external faces of a thirty-layer memory tile are connected in a real
  engine fixture: thirty bank selects, row/data/read/write inputs and read
  returns. First/middle/last-bank reads and a write/hold sequence pass over
  85,128 ticks. The literal fixture and its routes fit Y=-60..318 above the
  classic-flat grass. This fixture has four words and eight bits per bank;
  it does not establish full-size row-interface timing.
- The highest shared-RAM return at Y=306 also passes actual external routing,
  despite lying only one block below its local control ceiling. Both Y=298
  flash and Y=306 RAM return fixtures complete 17 steps / 85,128 redstone ticks
  with read/write/hold checks. Their million-block cases stream every literal
  placement to the engine, retaining exact state-conflict and height checks.
- The local binary decoder checks all 1,024 row addresses. Production memory
  interfaces expose ten address pins instead of 1,024 global row-select pins.
  External escape planning includes the complete decoder/control geometry.
- The earlier mixed cache2/VRAM4/RAM24 fixture has independent bank/control/read-return
  paths. The prior descending-return saved fixture reopened **522,568 unique circuit blocks** and passed
  **84 steps / 43,520 redstone ticks**, with native blocks at Y=-60..307 above
  preserved grass. This uses a reduced number of rows per bank; full 1,024-word
  storage and full-address decoding are separately exercised.
- Upward read-return columns preserve all bits while replacing the long
  descending tail. A two-bank 1,024×32 fixture checks all **65,536 stored bits**
  through **44 steps / 114,960 redstone ticks**. A separate 30-bank, two-row,
  32-bit fixture checks all 1,920 bits through 257 steps. Both use opposite-value
  reads with read continuously asserted, explicit clear/hold boundaries and
  first/last writes. The production/partial/saved-world memory batch passes
  62 cases without skips; timing remains fixture-specific.
- Exact partial flash tests cover the final 512×32-bit bank: all 16,384 bits
  are checked after each of 19 steps / 81,920 redstone ticks. A partial-stack
  return uses full-length buses, retaining 12,288 bits across 39 steps / 163,840
  ticks. A 512-row decoder exercises all 1,024 binary addresses, including high
  values that must select no row. Saved/reopened partial-bank fixtures preserve
  the same states; controller byte/halfword/word boundaries are checked separately.
- The complete upright 320×180 panel receives 24 captured real GPU/bridge
  dirty-row writes spanning top/bottom, odd/even rows and checkerboard/all-one/
  all-zero data. All **57,600 lamps** are checked after each of **73 actual-engine
  steps / 75,776 redstone ticks**. The panel contains 57,600 storage repeaters,
  uses 2,371,162 unique placements and occupies 108 horizontal chunks. Separate
  saved/readback tests cover 8×3, 8×4 and full-height 8×180 panels, including
  polarity, row order and preserved ground. Reduced-width/full-height and
  full-width/reduced-height cases also exercise 70-tick setup/commit intervals;
  those timings do not certify a full-machine refresh rate.
- All 16 support-concrete colors preserve powered-support and latch behavior in
  actual MCHPRS tests. Colored memory, display and all 79 console actuators are
  saved, independently reopened and exercised. The transform leaves coordinates,
  block count and every non-stone functional state unchanged; see
  [component colors](APPEARANCE.md).
- The bounded experimental local router reuses real isolated tracks and matches
  private clock paths without adding blocks. A 14-cell register pipeline passes
  140-redstone-tick cycles; two stacked 8+6-cell tiles pass 180-tick cycles, with
  zero observed register-clock skew, at least 10 ticks of setup and 171 of hold.
  The single-tile 70-tick and stacked 170-tick negative controls lose transfers;
  the latter also reduces observed hold to one tick. These timing-sensitive
  small-circuit tests do not change the production divider or certify arbitrary
  mapped logic.
- A 47-cell real mapped assembler state cut spans three bounded tiers while
  preserving all original ports, drivers/sinks, constants and both clock leaves.
  At 400-tick half-periods it loses zero of 192 register transfers; at 100 ticks
  it loses 26 despite zero observed clock skew and complete pulse widths. All
  seven boundary outputs eventually settle correctly in both cases, so settled
  outputs alone would miss the too-fast cycle error. See
  [ROUTING_PROGRESS.md](ROUTING_PROGRESS.md) for provenance and remaining
  production hierarchy, timing and loading work.

The router uses a separate endpoint landing plane and reserves stair headroom.
Directional repeaters refresh junctions as well as straight runs. The caller
must supply component obstacles for peripheral ports; an empty obstacle set
cannot prove that an otherwise valid route avoids an existing device. Internal
netlist routing supplies the emitted cell geometry. Dense placement that cannot
be isolated fails explicitly instead of accepting overlapping wires.

Global interconnect now supplies each peripheral's intended access face,
small exact terminal neighborhoods, complete memory-tile/display/console envelopes,
and the selected grass surface's minimum build Y. A stair must leave its native
envelope before rising and cannot enter another tile. These checks operate on
terminal count and tile bounds, without materializing storage billions of times.
The complete 993-signal diagnostic wall and 500-terminal upright screen have
separate escape-planning regressions. Dense tall south-facing interfaces can
search one six-block corridor per endpoint instead of stopping after 128. Every
candidate still passes collision, electrical-neighborhood, envelope and height
checks. This does not infer full-wall electrical behavior or complete-system
route closure from escape geometry.

The console's 80 activation positions occupy 16×16 X/Z blocks. A separate
literal-geometry test proves a connected player deck, two-block headroom and
ordinary steps from above-grass supports. The final backend has **13,260 emitted
placements / 13,012 unique blocks / 47 occupied chunks**, while all 80 actuators
remain in the same 16×16 activation area. A connected nearby lip provides a
standing eye at (967.5,-53.38,64.5). A conservative unit-cube ray model sees all
57,600 lamps past the native console, debug/clock and thirty console export
paths. A 1920×1080, 16:9, 70° vertical-field projection contains the whole 958×359
visible face, with lamp widths of about 1.41–1.86 pixels. This is deterministic
geometry evidence, not an actual Minecraft-client screenshot or a complete
route/view acceptance result. The logical image remains 320×180; 3×2 physical
pixel spacing stretches it horizontally.

These are fixture contracts, not a measured full-SoC frequency. The enabled
register fixture deliberately waits thousands of ticks for its long routes.
Full clock-tree skew, minimum data-path delay, maximum combinational delay,
matrix overlap after global routing and loaded/ticking chunks still require
validation on the exact complete placement.

The compact generator searches the taps of a 70-tick raw clock.
A ceiling of bit 17 limits the Turbo interval to 18,350,080 ticks.
The two modes use the same high phases. A rejection on setup, hold,
memory phases or the STEP receipt cannot be fixed by selecting Turbo.
The [tests](../tests/test_clock_profile.py) verify the tap binding,
selector leads, both mode counts, switching during pulses and rejection
of unsafe timing alternatives. Complete native qualification remains open.

## CI jobs and artifacts

Routine pushes to main and pull requests run one Linux job with HDL benches,
firmware checks and a small placement and routing selection. A newer quick run
can replace an older one on the same ref. For the full matrix, choose **Actions
→ CI → Run workflow** on the desired ref, or push a commit to main whose
message includes `[full-synth]`. Full runs have their own queue. A successful
quick run cannot satisfy the release checks.

The full run includes the following checks.

- Python 3.11/3.12 host tests on Linux and Windows plus CLI image/plan smoke tests.
- Real Amulet conversion of functional block-state properties, using system
  CMake for its native dependency build.
- HDL benches for SHA, memory controllers, input, GPU, services, filesystem,
  assembler and integrated compile.
- Three required regression jobs collect the same complete suite. `components`
  runs circuit/host tests and reconstructs the saved-world fixtures.
  `system-lifecycle` and `system-other` divide the tests in
  `tests/test_soc_integration.py`, including real memory
  adapters, editing, assembly, execution, persistence and resource failures.
  The split avoids the measured 75-minute timeout of the combined job.
- The required `behavioral-and-redstone` aggregate checks all three source commits,
  identical complete collections, disjoint selections and exactly one passing
  setup/call/teardown for every collected test. Missing reports, skips,
  collection failures and interrupted runs fail the gate. It also reconciles
  all three JUnit files against the exact selected test identities and retains the
  combined `behavioral-results.xml` in `shamaos-tested-fixture-<commit>`.
- Every physical SoC partition,
  a reconnected shell, exact port widths and canonical capacities.

Artifacts include the exact commit in their names and source hashes in world
reports. A report from a modified working tree explicitly says so. Never attach
a previous commit's green run as evidence for a later release.

Each partition retains a small progress file identifying its last completed
test even when execution is interrupted. Native engine build and runtime tests
run in `components`. The two system jobs install the HDL tools their simulations
use. Default host test runs may still skip unavailable optional dependencies.
All required regression partitions reject skips.

## Full physical synthesis

`full-physical-partitions` synthesizes every direct `shama_soc` partition.
`full-physical-synthesis` downloads those mapped outputs, constructs the shell
with the real partition port positions and checks all connections/capacities.
Enabled/reset flops are lowered with their original semantics; unsupported
asynchronous forms fail explicitly.

This gate proves that the complete design maps and reconnects at the netlist/port
level. It does **not** prove that all emitted blocks are collision free, that
unrelated dust cannot couple, that every sink receives sufficient pulse width,
or that a Minecraft world containing it has booted. Those claims need the next
gates.

## Full-world acceptance still required

A release world must provide evidence of:

1. Actual default-capacity emission, exact saved-file readback, and no conflicting
   placements across regular fabrics, every technology cell and every route.
2. Driven-net continuity, fanout, electrical isolation and sequential timing on
   the complete placed design, including setup/hold and clock-distribution skew.
3. A documented loaded/ticking-chunk arrangement and measured host memory/disk
   requirements for the exact generated world and runtime.
4. First boot to the native 320×180 Desktop, physical keyboard/controller input,
   reset, pause/manual stepping and inspectable diagnostics.
5. In-world create/edit/save/reopen/assemble/run, all app launch/exit paths,
   owned-memory release, failed-save handling and orderly power cycles.
6. Native and software miner agreement with recorded header/target/hash vectors,
   editable configuration, stop/resume and history persistence after reboot.
7. Published world/source checksums, source revision, generator/runtime versions,
   actual clock/loading settings and passing CI for that exact revision.

Capacity, runtime and timing flags must remain false/unverified until those
checks actually run. A storage-only disk lower bound or nonzero route count must
never be substituted for them.

## Focused local commands

```bash
pytest -ra
pytest tests/test_cpu_rtl.py tests/test_gpu_execution.py tests/test_hardware_assembler.py tests/test_hardware_numeric_literals.py
pytest tests/test_soc_integration.py
pytest tests/test_mchprs_runtime.py tests/test_memory_density.py
pytest tests/test_native_world.py tests/test_world_generation.py tests/test_world_resources.py
shamaos generation-preflight --config configs/default.toml --report build/resource-preflight.json
```

Repeated tests should resolve a concrete changed behavior or remaining risk.
Adding more compile-only checks does not compensate for missing full-world
runtime evidence.
