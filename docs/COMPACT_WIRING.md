# Reducing the wiring and logic footprint

The [current size estimate](CHUNK_ESTIMATE.md) covers all 18 hardware modules,
the connecting logic, fixed devices and wires. The following comparisons
use the previous flash design at `f6f73ac` as the baseline. They cover
different stages of the design. Only the small routing circuits below have
literal wire counts. [Comparison data](evidence/compact-wiring.json) includes
the source digests, cell inventories and size calculations.

## Logic changes

| Circuit | Quantity checked | Before | Current |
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

### CPU and SHA

The processor uses three shared register reads and a single writeback
path for scalar instructions. Register zero stays constant. Parallel SHA
round updates, trap entry, register restoration and both user stacks retain
their own enables. The compressor advances a 16-word window with fixed taps
and reloads it completely on every start. These changes preserve the
32-bit ISA, both native message lengths and the software implementation.
[Operand proofs](../tests/test_cpu_compaction.py) and [schedule tests](../tests/test_compact_sha.py)
cover register aliasing, starts during busy periods, reset and standard digests.

### Input and display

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

### Address and return wiring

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

## Placement and clocks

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

| In-memory wiring fixture | Before | Current |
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
python -m pytest -q tests/test_cpu_compaction.py tests/test_compact_sha.py \
  tests/test_input_compaction.py tests/test_capture_reader.py tests/test_display_compaction.py \
  tests/test_word_links.py tests/test_clock_placement.py \
  tests/test_cluster_placement.py tests/test_cross_row_routes.py \
  tests/test_short_clock.py
```

The [two connected RTL workflows](COMPACT_RTL.md) cover all nine apps.
They use passive bank models and a shorter test divider. Full physical
routing, native pulse and skew checks, and a Minecraft boot still require
a separate run.
