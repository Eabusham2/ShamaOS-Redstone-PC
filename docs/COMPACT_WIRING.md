# Reducing the wiring and logic footprint

The [connected measurements](evidence/connected-current.md) count the
mapped components, fixed devices and actual wired paths. The [map](evidence/connected-board.html)
separates component and wire coverage, including their shared X/Z positions.
The earlier [density forecast](CHUNK_ESTIMATE.md#estimating-a-board-before-routing)
and individual circuit studies below preserve their original scope.

## Current routing changes

The [balanced search](OPTIMIZATION.md) compares measured CPU/GPU schedules
and complete connected physical candidates. It preserves one-bit pin identities
when merging gates, placing register feedback, moving tiers and assigning
two levels of data wiring. The selected shared-register design has 2,012
register bits inside CPU + SHA, 480 writable bits in the three-port bank and
1,607 register bits inside the GPU. These totals describe distinct physical
groups. The [processor comparison](evidence/processor-layouts.csv) records the
complete CPU and GPU bodies before alignment with the motherboard.
The [matched circuit tests](evidence/native-layouts.json) cover 766 registers
across 13 isolated examples in two configurations. The
[device fixture](evidence/controller-routes.json) binds 1,948 signals to
2,177 contacts and matches 23 bus groups.

### Local interconnect

The GPU and CPU each occupy 346 vertical levels. Placing one whole processor
on top of the other would exceed the available 380 levels. Instead, the
generator uses the full internal height of each and shares the space between
them. The cache sits below the eight VRAM banks. The two adapters sit at the
north edge, high enough to run their approaches over storage. The low
memory buses use a separate pair of planes, and the processor
connections continue upward to the motherboard. Moving this group requires
a new proof of all 162 storage contacts and 170 inclines.

The [side connector](../src/shamaos/hardware/side_ports.py) rotates all
physical block states and ports before computing chunk coverage. The
[paired-column router](../src/shamaos/hardware/column_pairs.py) can put a
single-receiver connection in the same X column at both ends. The
[final pass](../src/shamaos/hardware/through_rows.py) can turn an incline
toward its receiver when the existing wiring footprint covers the new path.
Both verify physical separation, every changed repeater delay and protected
clock and input arrivals.

The [startup checks](evidence/raw-clock/board-start.json) replay actual return
paths with the divider opportunities and the remote ticket supplied at their
contacts. [Clock evidence](evidence/raw-clock/qualification.json) includes
failed settings as well as the selected local controller. There is no
whole-PC runtime claim.

## Earlier 106-bank layout

The [106-bank comparison](evidence/memory-comparison.json) uses `ce55caa`
as its reference. See [the map](evidence/chunk-map.html) for the 13 isolated
circuits and four memory controllers. That GPU had 1,668 register bits before mapping, including five bits
for the additional sprite pages. Its CPU had 2,469 bits including SHA.

The router keeps only the necessary subgroups behind a shared parent.
For small groups it tests up to ten combinations of complete leaves.
Each signal or port that crosses another level needs two more contacts.
The VRAM controller gives its busiest group a direct path. A shorter VRAM
adapter can fit above a GPU command bank in a simple row. The clock placement
also tries separating them so each can have its own south-facing stairs.

The memory outputs use the available west-side space for diagnostic exits.
That leaves more east-side slots for the longest writes. In the 106-bank
device test, the longest connection changed from 673 to 595 ticks with all
23 bus groups matched. The shell is represented by a solid box with zero
internal delay. This test excludes the rest of the PC's timing.

## Earlier CPU, GPU and wiring changes

The [prior comparison](evidence/processor-comparison.json) uses
`8daaf8b` as the reference. It records 19 isolated paths.
The CPU kept 2,469 register bits including the integrated SHA, pipeline
and automatic caches. The GPU had 1,663, excluding its four command banks.

### Shorter internal connections

The CPU uses local word enables, a shared address check and paired paths
for device replies. SHA carries and sums travel in parallel before the
last addition. The GPU shares clipping and traversal logic and puts
related command tags and pixel choices together. The largest register
control load in the isolated CPU bank fell from 256 to 33 sinks. Peak
fanout across the pre-mapping GPU fell from 111 to 81.

| Isolated path | Gates | Input connections | Longest logic delay in ticks |
|---|---:|---:|---:|
| Integer ALU and shifts | 1,522 → 1,380 | 3,576 → 3,399 | 157 → 154 |
| Load and input responses | 385 → 238 | 989 → 679 | 60 → 55 |
| SHA round | 1,870 → 1,421 | 3,942 → 3,171 | 247 → 133 |
| SHA round with both final additions | 2,350 → 1,887 | 4,892 → 4,070 | 283 → 181 |
| SHA schedule | 775 → 529 | 1,635 → 1,111 | 124 → 101 |
| GPU clipping and traversal | 1,831 → 1,613 | 4,182 → 3,647 | 225 → 192 |
| GPU command tags | 1,261 → 1,039 | 2,676 → 2,459 | 29 → 24 |
| Scroll mask | 243 → 131 | 583 → 327 | 41 → 34 |
| Display output | 196 → 69 | 430 → 177 | 21 → 19 |

The [CPU comparison](evidence/cpu-paths.json) checked 100,000 edges
including all 256 opcode bytes. The [GPU comparison](evidence/gpu-paths.json)
checked 91,075 edges across three configurations including the production
320 × 180 panel and 256-command queue. These tests compare behavior with
the prior RTL. Run `python tools/compare_processor_cycles.py` from a
checkout containing the reference commit and test dependencies to repeat
the comparisons with identical headers. The tool uses Icarus and the local
Git objects. It creates temporary testbenches and never starts a world build.

The mapped circuits in the table overlap. Their gate delays exclude
connections, setup and hold, so they cannot set the system clock.

### Choosing physical gates and routes

* The gate order favors connections whose other ends are already nearby.
  Congested rows can reverse direction or add a six-block landing strip.
* The folded selector puts both data inputs and the control within seven
  columns. A MUX shrinks from 75 to 48 blocks with the same six-tick path.
  XOR and XNOR use the space above their input lanes. A five-column
  register puts both clock branches in its center and keeps its two latches.
* Reversing an eight-register feedback row put its contacts on the
  accessible side. The [joined circuit](../tests/test_shared_data_lanes.py)
  then used 36 occupied chunks, 5,848 blocks and a 38-tick minimum period.
  The corresponding separate gates used 57, 10,926 and 62 respectively.
* The generator reroutes the surrounding group of up to four children.
  A smaller gate body can block the next set of stairs or lengthen a
  handoff. The original group remains available when that happens.
  The root check includes complete register timing. Intermediate checks
  bound the parent wiring and leave end-to-end validation to the full route.
* The GPU, bridge and private command banks can move closer to their
  corresponding data contacts. The router tries allocating rows from either
  side of the paired layout. It checks the real shelf and reset-rail bounds.
* On each clock change the generator rebinds the tap and time publications.
  It reapplies shorter bus and clock routes when the connected checks allow.
  Core branches stay synchronous for the shared bus and manual Step. The
  input mailbox has a separate, locally selected capture clock.

The [13 routed circuits](CHUNK_ESTIMATE.md#measured-circuits) dropped from
818,250 to 698,714 unique blocks, including 112,768 fewer wire and port
blocks. The [path check](evidence/processor-wire-paths.json) also translated
every gate row and walked a total of 4,046 paths in each position.
No measured minimum register period rose.

### Previous controller and routing work

The [preceding comparison](evidence/speed-comparison.json) covers the
automatic caches, second font, changed-row copy and speed selector.

The generator groups 352 activity and status registers with their update
logic. This removes 576 modeled signal crossings. The STEP and clock
crossings remain separate. See [clock selection and
performance](PERFORMANCE.md) for the register and transaction constraints.

For an eligible pair of data endpoints, the router can shift the middle
of the wire while retaining its two ends, total length and track pitch.
It tries wide spans first and revisits each bend with later wires present.
The new trial only wins with a smaller union of occupied chunks. Fixed
clock and control paths stay in place. The router checks actual receiver
delays again after moving the stairs. A [12-wire example](../tests/test_cross_row_routes.py)
drops from 281 to 249 projected chunks, with the protected wire fixed.

## Shorter processor data paths

The [comparison](evidence/datapath-comparison.json) and
[archived circuit maps](evidence/internal-wiring.json) describe the earlier
change from 97d51e8 to ef3da39. The layout uses the [original tutorial notes](REFERENCE_VIDEOS.md)
on register selection, local enable lines, shared ALU paths and separate
scanout. The general-purpose CPU still executes ShamaFS, the assembler
and the GUI from flash.

### Inside the CPU and GPU

Each CPU read port selects adjacent register words in pairs.
It shares word enables, groups scalar results and reads performance counters
through a separate decode. The SHA engine distributes hold, advance and
seed controls by word. A bit with a zero initial value needs two data gates.
When the initial value is one, a second term shares the hold path. The
CPU and SHA together keep all 2,082 bits of register state in this count.

The GPU reuses traversal registers across mutually exclusive drawing
operations. It keeps complete MMIO arguments, 256 commands, command tags,
and both buffers. Dirty rows and cursor moves share write decoding.
A separate read path serves scanout. The GPU register count drops from
1,747 to 1,662, excluding the separately counted private command banks.

The CPU and GPU mapper combines private AND and OR trees with up to eight
inputs. A central output tap limits either arm to four gaps. Every compacted
cell retains its boundary loads and passes a bitwise truth-table comparison
for every input assignment. The mapper rejects a combination if any
boundary input would gain logic delay. Clock, reset, protected and shared
nets remain boundaries.

### What the isolated maps measured

| Data path | Mapped cells | Data pin loads | Peak fanout | Longest logic path, ticks |
|---|---:|---:|---:|---:|
| CPU arithmetic and writeback | 2,654 → 2,449 | 6,864 → 6,562 | 65 → 64 | 166 → 162 |
| CPU counters and snapshots | 1,167 → 800 | 2,362 → 1,872 | 224 → 32 | 42 → 33 |
| CPU register reads | 1,559 → 987 | 4,444 → 3,911 | 32 → 32 | 45 → 28 |
| CPU register writes | 1,658 → 1,410 | 3,670 → 3,153 | 264 → 41 | 39 → 31 |
| CPU scalar selection | 1,344 → 1,110 | 3,556 → 3,147 | 35 → 34 | 68 → 57 |
| Capture reader, four bits and all handshakes | 692 → 565 | 1,350 → 1,223 | 104 → 104 | 37 → 35 |
| Display row and word decoder | 179 → 93 | 381 → 231 | 9 → 7 | 102 → 55 |
| Event destination | 103 → 78 | 247 → 224 | 17 → 17 | 23 → 20 |
| GPU arguments | 788 → 547 | 1,595 → 1,370 | 256 → 32 | 24 → 16 |
| GPU clip and cursor state | 734 → 425 | 1,473 → 1,040 | 180 → 32 | 24 → 22 |
| GPU command tags | 1,347 → 1,284 | 2,818 → 2,723 | 16 → 16 | 35 → 29 |
| GPU dirty rows and cursor | 1,803 → 1,248 | 3,777 → 3,402 | 184 → 28 | 82 → 58 |
| GPU pixel editor | 224 → 179 | 569 → 458 | 42 → 33 | 63 → 50 |
| GPU register reads | 954 → 407 | 2,323 → 1,585 | 33 → 32 | 39 → 34 |
| SHA digest storage | 804 → 567 | 1,641 → 1,408 | 256 → 35 | 21 → 20 |
| SHA result read | 335 → 173 | 833 → 665 | 33 → 32 | 22 → 14 |
| SHA working state | 1,539 → 943 | 3,333 → 2,366 | 258 → 32 | 22 → 18 |

These are separate circuit extracts. Some of them share logic. Summing
them would double count it. The scalar and writeback rows start at
4cc5e20. Dirty rows, clip and argument storage start at f533289. The
other rows start at 97d51e8. The records also show the intermediate
four-input mapping of each updated processor circuit. Raw counts of RTL
pins can increase because the register controls are explicit. The table
measures their mapped loads.

The input queue selects adjacent events together. The capture reader
shares the one-hot selection of two consecutive samples. The capture
probe keeps all 32 handshakes and four of the 26 payload bits. The display
bridge uses a base-four address calculation and one-hot word selection.
The queue's reset and acknowledgement paths gained six and four ticks
in separate checks. The capture payload path gained one. These logic-only
delays still require full external timing checks.

The final CPU and SHA matched the reference at 100,000 clock edges in
each of two runs, one behavioral and one using the native cell truth
tables. Both covered all 256 opcode bytes. The GPU comparison covered
90,941 simulated clocks across three resolutions and queue depths.
The [streaming checks](../tests/test_sha_streaming.py) cover 54 messages
in each implementation, including rehashing, reset and stalls.

### Physical routing

Five-column binary cells and six-column registers keep one clear block
between adjacent pins where their geometry permits. A rising approach
climbs twice along Z before turning across a neighboring input. Its
first and last diodes, flat repeater positions, dust strength, support
and climb headroom are checked. Single data contacts on stacked word
slices can continue straight at their current height. Remaining stairs
choose a side that leaves these wires clear. Clock branches stay on
their own tracks.

The generator compares both orders of a packed row with the same
reference. Wide buses try placing half the inputs on each side of the
center pin. A trial must pass the routed block, footprint, boundary and
clock checks. The [13 small placements](CHUNK_ESTIMATE.md#measured-circuits)
retain the same mapped circuits on both sides. They measure the effect of
the geometry alone.

The inter-component search can keep the CPU request bus beside the video
bus, align the GPU between the centers of the CPU's internal and external
connections, and bring all four private command banks closer without
leaving the VRAM strip. Each bank retains its level and bit order.
Other layouts remain available when a connection or clock check fails.
The router also tries signal order when assigning equally long pairs to
populated columns. Every signal keeps its own isolated wire.

### Clock controller

| Stored geometry | 97d51e8 | Current |
|---|---:|---:|
| X × Z in blocks | 21,261 × 3,418 | 20,709 × 2,314 |
| Maximum X × Z in chunks over 256 offsets | 1,330 × 215 | 1,296 × 146 |
| Counter including reset receipt, blocks | 1,690,198 | 1,683,254 |
| Controller wrapper, blocks | 184,270 | 146,326 |
| Minimum combined occupied chunks | 18,345 | 16,771 |
| Maximum combined occupied chunks | 20,492 | 18,009 |

The [counter conversion](../tools/fold_counter.py) removes 552 more
columns from 180 internal gaps containing 1,971 short links. Folding the
long delay lines removes 270 more rows. The divider contact at bit 17
stays fixed. The [wrapper conversion](../tools/fold_clock_control.py)
shortens three flat sections by 834 rows. It keeps all 2,235 repeaters
and separates them with dust. STEP matching compares the new wrapper
against the pinned original and checks every other row, every contact
and each chain of diodes. The programmed raw period and high phase remain
70 and 35 redstone ticks.

The templates exclude the separate startup, release and STEP children.
The controller estimate includes the previous 1,189-chunk allowance
for the other hardware. Native waveform and full-machine verification
remain open. The original STEP fixture is a reference for the earlier
geometry.

To regenerate the controller assets in a separate directory, run

```sh
mkdir -p build
python tools/fold_counter.py --output build/folded_counter.blocks.xz
python tools/fold_clock_control.py --output build/folded_clock_control.blocks.xz
cmp build/folded_counter.blocks.xz src/shamaos/hardware/data/folded_counter.blocks.xz
cmp build/folded_clock_control.blocks.xz src/shamaos/hardware/data/folded_clock_control.blocks.xz
```

## Folded clock and shorter buses

This section records the earlier change that ended at 97d51e8.

The [comparison with 052d279](evidence/packing-comparison.json) covers
the CPU, GPU, input, display and interconnect. The design follows the
[original tutorial notes](REFERENCE_VIDEOS.md), especially the shared
ALU controls, decoded register enables and separate display buffer in
[MattBatWings’ computer series](https://www.youtube.com/watch?v=hAZEXqWLTmY).
The 32-bit instruction set, 16 general-purpose registers, 64-bit time
counter and 320 × 180 double buffer keep their existing interfaces.

### Clock

The [counter conversion](../tools/fold_counter.py) starts from the pinned
counter and reset receipt. It removes 240 blocks from each of eleven
gaps east of the divider tap and folds the long delay lines across their
own levels. It preserves the 64 publications, reset ticket, divider bit 17,
70-tick raw period setting and 35-tick high phase setting. The clock
wrapper, startup, release and STEP circuits use their original assets.

| Clock measurement | Before | After |
|---|---:|---:|
| Enclosing X × Z in blocks | 23,901 × 6,837 | 21,261 × 3,418 |
| Largest enclosing X × Z in chunks across alignments | 1,495 × 429 | 1,330 × 215 |
| Counter blocks including the reset receipt | 2,088,968 | 1,690,198 |
| Minimum occupied chunks of the stored templates | 28,811 | 18,345 |
| Maximum occupied chunks of the stored templates | 38,501 | 20,492 |

The two template projections include the clock wrapper. The new projection
also includes the reset receipt that used to be a separate overlay. The
rest of the controller requires its other three children. The planner
accounts for them with a separate allowance.

The [clock checks](../tests/test_folded_counter.py) rebuild the decoded
records from the original assets, check for duplicate positions and verify
the 69 exposed counter contacts. Each of 117 longitudinal lines and 33
digit links retains its individual repeater sequence. The 252,895 diodes
in those routes keep their original delay settings. The conversion checks
signal reach, corners, horizontal separation and the unchanged first and
last refreshes. These are static checks. The old native observations apply
to the original circuit. The new clock still needs a live timing run.

### Processing, display and input

The CPU shares temporary storage between transfer and arithmetic states
that cannot occur together. Its constant lookup uses eight banks of eight
words. Two adjacent bank outputs feed one positive sum-of-products gate.
The [same physical gate](../src/shamaos/hardware/logic.py) selects retained
or incoming data for clocked display columns and event records. The
[structural test](../tests/test_shared_data_lanes.py) exercises all 64
constant addresses. Independent tests compare the 64-round results with
the existing reference implementation.

The GPU shares coordinate state, staging and byte-address logic. It groups
dirty rows and cursor state near their selection signals. Input capture
uses the phase boundary between adjacent mailbox flags to locate the next
write. The producer keeps all 32 samples of 26 bits and both synchronizer
stages. The queue keeps all 16 events. Only the final reachable slots
need the extra selection for a priority eviction.

| Registers before technology mapping | Previous bits | Current bits |
|---|---:|---:|
| CPU and SHA | 2,120 | 2,082 |
| GPU | 1,802 | 1,747 |
| Input capture | 1,234 | 1,156 |
| Input queue | 344 | 344 |
| Display bridge | 331 | 331 |

The following measurements use isolated maps with Yosys 0.33.
Timing excludes wire and register delays. The CPU and GPU probes
include the same private gate merging on both sides. The circuits
overlap and cannot be added together.

| Isolated function | Mapped cells | Maximum logic ticks |
|---|---:|---:|
| CPU arithmetic and writeback | 3,069 → 2,654 | 163 → 166 |
| CPU wide operation | 1,726 → 1,606 | 151 → 155 |
| SHA constants | 379 → 350 | 33 → 21 |
| GPU dirty rows and cursor | 1,986 → 1,804 | 87 → 82 |
| GPU staging and address | 411 → 213 | 63 → 60 |
| Event admission | 654 → 439 | 83 → 85 |
| Record movement | 57 → 38 | 18 → 14 |
| Capture writer, one payload bit per slot | 613 → 499 | 29 → 21 |
| Capture sampler | 320 → 298 | 16 → 21 |

The CPU arithmetic, event admission and raw sample paths are longer in
isolation. Their clocked interfaces preserved the tested edge behavior.
The complete placement must still check real setup, hold and return times.
[The connected RTL runs](COMPACT_RTL.md) reproduced the previous 16
screen captures, register result and controller reports.

### Placement and wiring

The shorter counter allows the VRAM controller and command queue to
sit six chunks closer to the front. The placer includes the whole
overhang behind the counter when checking neighboring stacks. A second
[video placement](../src/shamaos/compact_placement.py) brings the GPU
and the front group toward the median CPU output column. Reserving
neighboring strips for the two video faces prevents the stairs from all
competing for the same landing. The original placement stays available.
The [two-bus test](../tests/test_cross_row_routes.py) followed every
directed wire and reduced the longest path from 83 to 61 ticks.

The memory approach uses each tile's actual height. All four storage
systems move twelve chunks closer to the console while keeping the
same bank order and alignment. The [device fixture](../tools/device_floorplan.py)
now checks 1,948 external signals against 2,177 device terminals. The
[component table](CHUNK_ESTIMATE.md#component-breakdown) distinguishes
these physical device counts from estimates of the unplaced logic.

## Packing the connections

The default generator keeps the devices and logic on separate routing
planes. Components move as complete circuits. The comparison records
the occupied chunks, the enclosing area, the wire footprint and the
number of emitted wire placements after each candidate is routed. A
candidate must improve the combined cost without increasing any of
those four amounts over the previous qualified layout. It must preserve
clock domains, maintain a nonnegative hold margin and require no longer
register interval.

* [Stack placement](../src/shamaos/infill_placement.py) groups components
  with similar depths and moves the widest circuit with the most external
  connections toward the front. Narrow tiers can sit above wide ones to
  shorten climbs. A low front component may fit beneath the local gates.
* [Counter clearance](../src/shamaos/hardware/clock_control.py) comes
  from the stored clock blocks, raised reset line and actual child bounds.
  The eastern outlet runs stay low until the edge of the upper tier.
  A second option uses the western space for the VRAM controller and
  GPU queue banks without moving or clipping the reset wiring.
* [Data paths](../src/shamaos/hardware/bundle_routes.py) may run through
  the same horizontal chunks on separate redstone lines. The emitter
  retains a four-block rise between routing planes. Three blocks between
  parallel paths leave clearance over a neighboring climbing wire.
  Clock, STEP, reset and programmed handshake wires keep their assignments.
* A second sweep starts with neighboring contacts on the same face. It can
  move two-terminal bends along the existing grid. The router compares
  the occupied union of every option, including the unmodified grid.
* [Device columns](../src/shamaos/hardware/device_columns.py) join the
  320 data, 180 row-select and 1,003 diagnostic connections without an
  extra upper crossover for each bit. The screen selectors rise along
  the edge at their original tap heights. The diagnostic row splits
  toward both sides, with the highest signals closest to the panel.
* [Memory and control wires](../src/shamaos/hardware/device_rows.py)
  retain each receiver's repeater sum after the timing pass. The router
  can spend saved ticks on the shorter private run. A delay setting
  cannot exceed that branch's previous maximum. Memory read enables
  get their own approaches before the bank stairs turn back alongside
  the storage. The isolated connector check uses 232 turns and 16 blocks
  of approach distance. Input contacts sit beside the console, with
  memory returns on the west and write lines toward the east. All 26
  keyboard and controller signals reached the isolated receiver at 338
  ticks. The [arrival comparison](evidence/packing-comparison.json) checks
  all 1,996 receiver paths before and after tightening the device rows.

The [clock tests](../tests/test_clock_placement.py) compare the protected
regions to every stored block. The [column tests](../tests/test_device_columns.py)
follow repeater direction and delay through both turns, across direct
joins, and through ordinary crossovers. The [routing comparisons](CHUNK_ESTIMATE.md)
identify which results use actual wires and which depend on the modeled
logic locations.

## Earlier processor and input compaction at 052d279

[The comparison](evidence/logic-comparison.json) uses the previous
[4d05d23](https://github.com/Eabusham2/ShamaOS-Redstone-PC/commit/4d05d233fef8b519ba41ba5afde83e744b5d627c)
layout as its baseline. The CPU and compressor use 2,120 register bits
before technology mapping, down from 2,248. The GPU uses 1,802, down
from 1,972. The input queue retains all 344 bits of state.

* The [CPU](../rtl/shama_cpu.sv) shares arithmetic, register writeback,
  shift controls and address checks. The [hash engine](../rtl/sha256_compress.sv)
  uses the tail of the word schedule for padding, reads the next digest
  from the same port as the CPU and uses two adders for the final state
  updates. All 64 rounds remain. The standalone compression interface
  still accepts an entire input block and saves its initial state.
* The [GPU](../rtl/shama_gpu.sv) reuses pixel traversal counters and shares
  scroll alignment and address selection. Full-width checks happen before
  narrowing stored coordinates. The [font](../src/shamaos/font5x7.py)
  selects five bits directly from each seven-row glyph and blanks the
  eighth row and non-ASCII bytes. The test checks all 2,048 addresses.
* The [event queue](../rtl/shama_input.sv) recognizes two pairs of priority
  codes and expands the controller nibble at the bus. It retains 16 complete
  logical events, including the ten controller levels and the full 26-bit
  acknowledgment check. Capture still buffers 32 level changes.

### Isolated paths

Each row describes a circuit on its own. The CPU samples start at
`42b3a9b`, immediately after the streaming change. The mapped CPU and GPU
columns include the [private data reductions](../src/shamaos/compact_data.py).
The event queue uses its own mapping. These paths overlap and the tick
counts exclude routing. The two RTL implementations matched on the CPU
outputs for 100,000 simulated edges and on the GPU outputs for 90,941
edges across three display and queue configurations.

| Path | Mapped gates before → after | Longest logic path in ticks |
|---|---:|---:|
| CPU arithmetic and writeback | 4,435 → 3,069 | 216 → 163 |
| CPU address checks | 413 → 260 | 57 → 49 |
| CPU wide operation | 2,630 → 1,726 | 204 → 151 |
| CPU register bank | 2,351 → 1,658 | 34 → 39 |
| CPU result selection | 2,227 → 1,679 | 58 → 65 |
| GPU notification text | 676 → 421 | 48 → 33 |
| GPU scroll | 344 → 272 | 30 → 30 |
| GPU rectangle and clipping | 815 → 595 | 74 → 71 |
| GPU memory address | 247 → 118 | 46 → 58 |
| GPU font | 787 → 579 | 91 → 57 |
| Event priority | 413 → 174 | 38 → 27 |
| Event symbol expansion | 41 → 22 | 25 → 16 |

The CPU register bank, result selector and GPU memory address logic
take more ticks in isolation. The affected RTL still presents its outputs
on the same clock edges. The full connected placement must meet setup,
hold, transfer and clock constraints before world emission.

### Local wires and cells

The [dense placer](../src/shamaos/hardware/partition_placement.py)
compares the original gate order with a walk from receivers back to
their drivers. The walk ranks the alternatives by wire span, long
connections and the peak number of crossing tracks. Only a routed
candidate can replace the original. It must fit the existing bounds,
use fewer blocks and keep occupied chunks, total delay and the largest
branch delay from increasing.

A single group can own a port directly when it contains the complete
connection. The [planner](../src/shamaos/hardware/partition_density.py)
balances the remaining groups within the same signal and contact limits.
The local router moves data tracks into free rows while keeping clock
tracks, branch directions and programmed repeaters fixed. The saved layout
records both the physical gate shapes and any individual row offsets.

The smallest binary gates and registers occupy seven columns. A three-
or four-input bus takes ten or thirteen. The CPU and GPU maps can use
one such bus in place of a tree of private gates. The fold preserves
every boundary load, checks the delay from each input and excludes
clock, reset, guard, public and shared intermediate signals. Before
publishing each map the generator compares the original tree's truth
table with that of the actual replacement pins. A wrong polarity or a
changed input load stops the rewrite. The receipt counts verified
assignments. An independent check of the sampled paths above covered
8,312 assignments across 663 merged gates, including overlapping samples.
The [transition tests](../tests/test_data_reductions.py) cover all input
changes, including simultaneous changes on four pins.

The [ten routed examples](CHUNK_ESTIMATE.md#measured-circuits) start
from identical gate maps and isolate the layout work. A separate
eight-bit AND example exercises both the new layout and the map fold.
It uses 24 occupied chunks instead of 30. In that example shorter paths
and fewer chunks require 416 more individual blocks. The processor
estimates use the same pre-mapping density model as before.

## Earlier logic changes from e142f99 to 4d05d23

| Item | Previous | At 4d05d23 |
|---|---:|---:|
| CPU and compressor register bits before technology mapping | 3,016 | 2,248 |
| GPU register bits before technology mapping | 2,363 | 1,972 |
| Isolated GPU tag path, mapped cells | 4,178 | 1,383 |
| Largest data fanout on that tag path | 512 | 16 |
| Tag logic depth in redstone ticks | 59 | 41 |
| 32-bit adder, mapped cells | 579 | 206 |
| 32-bit XOR, mapped cells | 160 | 32 |
| 32-bit selector, mapped cells | 97 | 32 |
| Isolated input reader, mapped cells | 2,666 | 2,144 |
| Reader logic depth in redstone ticks | 38 | 37 |

The CPU streams the first sixteen words directly into the SHA schedule.
At this checkpoint the hash phase held the initial state stable until the final
addition. The single-round instruction shares the idle engine. The standalone
compression interface retains its own input copy for callers that change
their input buses during a request.

The GPU shares two coordinate adders across drawing operations, derives
scroll addresses from the active command and keeps the last fence result
in the fence counter. Each group of sixteen queue tags selects locally.
A dedicated bit captures the high tag when the bank address launches.
The 128 payload bits and the clip tag retain all 256 entries. This adds
one staging register to the isolated tag path. The GPU as a whole saves
391 register bits. The [queue tests](../tests/test_private_gpu_queue.py)
cover partial groups, all 256 entries, simultaneous traffic and reset.

The [native data cells](../src/shamaos/hardware/logic.py) include balanced
selectors, parity and compound operations. Static timing follows the
third and fourth data inputs as well as the first two. A pin named C
is a clock only on an edge-triggered cell. The [transition checks](../tests/test_native_data_gates.py)
use a bounded redstone model. The same model drives a full adder through
its outer contacts and two registers across separate rows. The
[measurement records](evidence/data-gate-sizing.json) include cell and pin
counts, plus register timing for the five routed examples.

The placer groups gates by signal crossings and uses available height
for logic and I/O rows. Adjacent gates and aligned contacts can bypass
the upper track layer through isolated repeater pairs. Other wires can
climb toward their destinations in either X direction. A local candidate
can redistribute tap delays if the longest and total delays do not grow.
The generator checks the resulting register timing after clock matching.
An [isolated 64-register row](../tests/test_leaf_density.py) fell from 249 to
179 occupied chunks and from 46,122 to 17,302 unique blocks.

At the whole-machine level, the [row search](../src/shamaos/band_placement.py)
swaps and packs intact stacks, then refines their positions against actual
pin distances. Memory turns behind the console, preserving the exact 79-bank
storage layout in a rotated frame. The [memory checks](../tests/test_transverse_storage.py)
cover all 459 memory contacts, cell addressing, two-way data paths and
fallback to the original orientation.

## Earlier wiring checkpoint

The following tables compare `f6f73ac` with `e142f99`. Their [comparison
data](evidence/compact-wiring.json) records the older source digests,
cell inventories and size calculations.

### Earlier logic changes

| Circuit | Quantity checked | f6f73ac | e142f99 |
|---|---|---:|---:|
| CPU, excluding the internals of its hash unit | Yosys operators before gate mapping | 6,969 | 1,603 |
| SHA compression | Multiplexer bit lanes after memory expansion | 7,195 | 3,556 |
| Input event queue | Register bits | 488 | 344 |
| Capture reader, 32 slots × 26 bits | Isolated mapped cells including 127 registers | 2,813 | 2,666 |
| Capture reader | Longest logic-only path in redstone ticks | 65 | 38 |
| Display bridge | Register bits | 619 | 331 |
| Display bridge | Largest number of logic inputs driven by one bit | 320 | 36 |
| Memory adapters | Internal address terminals | 128 | 54 |
| Interconnect with opaque component ports | Combinational gates | 1,981 | 1,171 |

Yosys 0.33 reads the connected design with `proc` and `opt -fast`. Counts
of operators and register bits depend on how arrays are expressed. The
CPU and compressor now expose registers that were previously inferred
memories. The capture reader and connecting logic use more simple source
operations in exchange for fewer gates. The gate comparisons use the same
`synth/redstone.ys` library on both revisions. The [reader fixture](../tests/test_capture_reader.py)
exposes the 832 stored data bits and the 32 token lines at its boundary.
It includes the synchronizer, pointer, acknowledgments and output register.
The longest logic-only path sums the project gate delays without routing.

#### CPU and SHA

The processor uses three shared register reads and a single writeback
path for scalar instructions. Register zero stays constant. Parallel SHA
round updates, trap entry, register restoration and both user stacks retain
their own enables. The compressor advances a 16-word window with fixed taps
and reloads it completely on every start. These changes preserve the
32-bit ISA, both native message lengths and the software implementation.
[Operand proofs](../tests/test_cpu_compaction.py) and [schedule tests](../tests/test_compact_sha.py)
cover register aliasing, starts during busy periods, reset and standard digests.

#### Input and display

The queue retains a ten-bit controller snapshot and a seven-bit symbol
per slot. Arrow and controller symbols use disjoint codes. The CPU still
receives the complete 26-bit event. Only the selected slot expands.
The separate capture ring retains all 32 complete samples and both stages
of the clock crossing. Each reader address selects one native guard per
lane. A synchronized toggle authorizes the output register update.
[Input tests](../tests/test_input_compaction.py) exercise every key, incorrect
acknowledgments and wraparound through every mailbox.

The display bridge builds the next row in the column registers while all
panel rows are locked. The first word clears untouched slots, including
for sparse rows. The completed data is stable at the final beat, throughout
a stall, on the commit pulse and through relock. The row strobe fans out
through twelve groups, each with at most sixteen guarded outputs.
[The bridge test](../tests/test_display_compaction.py) covers skipped slots,
reset, alternating polarity, row holds and the guarded output network.

#### Address and return wiring

The CPU checks full 32-bit addresses. The shell selects a device, then
sends the word number to it. Cache receives 10 bits, RAM 15, flash 16
and VRAM 13, including the VRAM rejection bit. The byte strobes stay
independent. The CPU backing alias and the cache use the same low word
bits. Only the flash block number needs a translated address on an OS
fetch. Exclusive device selects allow parallel return paths. The four
32-bit panel meters share hold and update enables within each word.

The [address comparison](../tests/test_word_links.py) covers every address,
device-ready combination, write mask, privilege and flash guard setting.
The source and mapped shell verify pin widths and bus order. External
interfaces now have 1,948 pins, including all 410 memory connections
and 510 panel connections.

### Earlier placement and clocks

The placer revisits stack positions after every neighbor has an assigned
location. It tests the wire-distance minima and the edges of free gaps.
It leaves every stack intact, preserves the height limits and cannot extend
the rectangle in X or Z. A second placement option fits shorter groups
above the low counter. Its control towers and reset wiring keep their
original space. A 128-block band on each side of the counter terminals
stays reserved. All 69 counter contacts and the internal clock templates
remain unchanged.

Data wires may turn into the gap between component rows. Each trial keeps
the existing escape columns, checks all stair positions and headroom
together and compares the actual repeater delay to every receiver.
Clock, STEP, reset and input handshakes stay fixed during this pass.
A separate clock pass can reuse newly available rows. It restores the
original delay at every receiver using the private branches and the
shared trunk. Additional trunk repeaters use a single tick only where
all downstream taps require it. No private branch inherits a longer
repeater setting from another branch.

| In-memory wiring fixture | f6f73ac | e142f99 |
|---|---:|---:|
| 32 signals with two receivers each, emitted wire and support placements | 150,304 | 88,968 |
| Same circuit, occupied XZ chunks | 1,166 | 682 |
| Same circuit, longest wire with alternating driver directions | 226 ticks | 143 ticks |
| Clock feeding 17 registers, unique wire and support positions | 1,456 | 760 |
| Arrival including the two receiver tails | 82 and 82 ticks | 82 and 82 ticks |
| STEP with a short receiver tail, emitted placements | 2,924 | 2,516 |
| STEP with a long receiver tail, emitted placements | 6,828 | 6,004 |

The [data](../tests/test_cross_row_routes.py) and [clock](../tests/test_short_clock.py)
checks trace the emitted directed repeaters and compare their delays to
the route reports. The two STEP cases retain matching C and D arrival
times of 172 and 1,269 ticks respectively. Both retain a 28-tick return.
The final selector rejects increases in occupied chunks, wire placements,
enclosing area or critical register interval. The production divider
remains at bit 17. These measurements establish neither full-machine
clock timing nor a viable Minecraft execution speed.

## Reproduction

Run the small checks from the checkout with Icarus Verilog and Yosys 0.33.

```sh
pytest -q tests/test_gate_turns.py tests/test_level_exports.py tests/test_wide_reductions.py tests/test_cpu_locality.py tests/test_cpu_result_bus.py tests/test_gpu_locality.py tests/test_io_locality.py tests/test_folded_counter.py
```

The earlier grouped checks are also available.

```sh
python tools/check_compact_rtl.py
python tools/estimate_chunks.py --report build/chunk-estimate.json
python tools/measure_density.py --report build/data-gate-sizing.json
python -m pytest -q tests/test_cpu_packing.py tests/test_gpu_packing.py \
  tests/test_input_packing.py tests/test_folded_counter.py tests/test_shared_data_lanes.py \
  tests/test_cpu_core_area.py tests/test_sha_streaming.py \
  tests/test_gpu_core_area.py tests/test_data_reductions.py tests/test_narrow_logic.py \
  tests/test_internal_routes.py tests/test_shell_partition.py \
  tests/test_cpu_compaction.py tests/test_compact_sha.py \
  tests/test_cpu_sha_window.py tests/test_gpu_density.py tests/test_private_gpu_queue.py \
  tests/test_native_data_gates.py tests/test_band_placement.py tests/test_transverse_storage.py \
  tests/test_partition_density.py tests/test_leaf_density.py tests/test_dense_routes.py \
  tests/test_input_compaction.py tests/test_capture_reader.py tests/test_display_compaction.py \
  tests/test_word_links.py tests/test_clock_placement.py \
  tests/test_cluster_placement.py tests/test_cross_row_routes.py \
  tests/test_short_clock.py tests/test_infill_placement.py \
  tests/test_device_columns.py tests/test_bus_timing.py tests/test_shell_placement.py
```

The [two connected RTL workflows](COMPACT_RTL.md) cover all nine apps.
They use passive bank models and a shorter test divider. Full physical
routing, native pulse and skew checks, and a Minecraft boot still require
a separate run.
