# Reducing the wiring and logic footprint

The [current size estimate](CHUNK_ESTIMATE.md) covers all 18 hardware modules,
the connecting logic, fixed devices and wires. The model keeps the earlier
density coefficients so the following small circuit measurements can be
read independently of the whole-machine forecast.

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
  memory returns on the west and write lines toward the east. This
  arrangement delivers all 26 keyboard and controller signals at 357 ticks
  in the zero-offset connector fixture.

The [clock tests](../tests/test_clock_placement.py) compare the protected
regions to every stored block. The [column tests](../tests/test_device_columns.py)
follow repeater direction and delay through both turns, across direct
joins, and through ordinary crossovers. The [routing comparisons](CHUNK_ESTIMATE.md)
identify which results use actual wires and which depend on the modeled
logic locations.

## Logic changes since e142f99

| Item | Previous | Current |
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
The current hash phase holds the initial state stable until the final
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
interfaces still have 1,919 pins, including all 383 memory connections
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
python tools/check_compact_rtl.py
python tools/estimate_chunks.py --report build/chunk-estimate.json
python tools/measure_density.py --report build/data-gate-sizing.json
python -m pytest -q tests/test_cpu_compaction.py tests/test_compact_sha.py \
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
