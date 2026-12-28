# Whole computer size estimate

[Interactive board map](evidence/chunk-map.html) · [All 34 rows as CSV](evidence/chunk-sizes.csv) · [Calculation and layout trials](evidence/flash-chunk-estimate.json) · [Circuit checks](evidence/packing-comparison.json)

The central estimate is **3,307 × 2,596 chunks**. This corresponds to
52,912 × 41,536 blocks of horizontal chunk coverage. The model projects
**4,759,396 occupied chunks**, counting each X/Z position once across
all levels.

Compared with [052d279](https://github.com/Eabusham2/ShamaOS-Redstone-PC/commit/052d279ced8beb183fceff48450fa2111469e803),
the layout saves 124 columns, 135 rows and **374,321 occupied chunks**.
Both estimates use the same logic density, fill and height assumptions.
The full placement has yet to establish the physical dimensions.

## Where the space went

| Planning metric | Previous | Current | Change |
|---|---:|---:|---:|
| Enclosing rectangle in chunks | 3,431 × 2,731 | 3,307 × 2,596 | −8.4% by area |
| Occupied chunks | 5,133,717 | 4,759,396 | −7.3% |
| CPU including SHA | 2,071,976 | 1,924,398 | −7.1% |
| GPU | 1,769,301 | 1,669,733 | −5.6% |
| Clock allowance | 30,000 | 19,534 | −34.9% |
| Input queue | 377,664 | 332,633 | −11.9% |
| Input capture | 342,203 | 331,692 | −3.1% |
| Display bridge | 114,895 | 76,010 | −33.8% |
| Empty positions between logic modules | 604,389 | 522,987 | −13.5% |
| Horizontal wire steps between modules | 32,423,324 | 30,349,018 | −6.4% |
| Chunks touched by inter-module wires | 384,325 | 331,030 | −13.9% |
| Chunks added beyond occupied logic | 171,058 | 147,638 | −13.7% |
| Wire chunks outside every module outline | 9,865 | 15,252 | +54.6% |
| Chunks touched by device wires | 46,598 | 43,022 | −7.7% |

The CPU sets the width. Its connector face moves from 237 to 203 chunks
behind the interface. The GPU moves from 1,668 to 1,572. The
[clock and routing changes](COMPACT_WIRING.md#folded-clock-and-shorter-buses)
reduce the inter-module wire span from 2,426 × 1,677 to **2,181 × 1,581**.
The wires touch 53,295 fewer chunks overall, although 5,387 more lie
outside the smaller component outlines.

An alternative retained the compact clock shelf with the GPU in its
original alignment. That trial used 29,924,389 wire steps and covered
369,029 wire chunks. The selected placement uses 424,629 more steps
than that alternative to save 37,999 wire chunks at the same enclosing
area. The generator measures each candidate again on the real wires
and checks setup, hold and register periods before accepting it.

## Current rectangle

| Use of horizontal space | Chunk positions |
|---|---:|
| Component bodies and local wires, counting stacked tiers once | 4,562,661 |
| Additional inter-module wires | 147,638 |
| Fixed devices | 20,627 |
| Additional device wires | 26,974 |
| Contact strip allowance | 1,496 |
| **Occupied** | **4,759,396** |
| Gaps inside component outlines | 2,935,004 |
| Gaps between logic modules | 522,987 |
| Around devices and their connections | 367,585 |
| **Whole rectangle** | **8,584,972** |

The [isolated device test](../tools/device_floorplan.py) routed all
1,919 external signals to 1,996 device contacts. It included 1,503 direct
columns and 23 matched groups. Within the new layout, tightening
the wire rows reduced the footprint from 46,181 to 43,022 chunks.
Of those, 26,974 are outside the fixed devices. The test used an
empty logic envelope with contacts at Y291 and zero internal delay.
The connected machine must still verify the actual logic, clock,
display, input, storage and memory return timing.

## Component breakdown

The rows below overlap. The model includes local wiring in each
component. For the clock it uses the two stored templates' minimum
occupancy over 256 alignments plus the same 1,189-chunk allowance for
remaining hardware as the previous estimate. The six private storage
banks and input latches use aligned templates. Fixed device counts come
from the regular hardware geometry.

| Group | Component | X × Z chunks | Occupied chunks | Basis |
|---|---|---:|---:|---|
| Processing and display | CPU and shared hash engine | 3,307 × 965 | 1,924,398 | Model |
| Processing and display | GPU | 3,080 × 898 | 1,669,733 | Model |
| Processing and display | Display bridge | 657 × 192 | 76,010 | Model |
| Processing and display | Clock controller | 1,330 × 215 | 19,534 | Clock allowance |
| Input | Input queue | 1,375 × 401 | 332,633 | Model |
| Input | Input capture | 1,373 × 400 | 331,692 | Model |
| Input | Control sampler | 58 × 30 | 951 | Model |
| Input | Input latches | 1 × 1 | 1 | Aligned template |
| Memory controllers | Cache controller | 313 × 162 | 27,461 | Model |
| Memory controllers | RAM controller | 350 × 181 | 34,380 | Model |
| Memory controllers | VRAM controller | 319 × 165 | 28,507 | Model |
| Memory controllers | Flash controller | 391 × 202 | 42,860 | Model |
| Private storage | CPU call stack | 18 × 98 | 1,662 | Aligned template |
| Private storage | CPU data stack | 18 × 98 | 1,662 | Aligned template |
| Private storage | GPU queue bank 1 | 18 × 98 | 1,662 | Aligned template |
| Private storage | GPU queue bank 2 | 18 × 98 | 1,662 | Aligned template |
| Private storage | GPU queue bank 3 | 18 × 98 | 1,662 | Aligned template |
| Private storage | GPU queue bank 4 | 18 × 98 | 1,662 | Aligned template |
| Storage and devices | 96 KiB RAM | 386 × 18 | 6,558 | Geometry |
| Storage and devices | 200 KiB flash | 387 × 37 | 13,116 | Geometry |
| Storage and devices | 4 KiB cache | 386 × 20 | 7,328 | Geometry |
| Storage and devices | 16 KiB VRAM | 386 × 19 | 6,943 | Geometry |
| Storage and devices | 320 × 180 screen | 84 × 2 | 108 | Geometry |
| Storage and devices | Keyboard and controller | 14 × 9 | 47 | Geometry |
| Storage and devices | Debug lamps | 9 × 1 | 9 | Geometry |
| Storage and devices | Oscillator | 7 × 4 | 17 | Geometry |
| Connections | Connecting logic | 667 × 195 | 78,340 | Model |
| Connections | Between hardware modules | 2,181 × 1,581 | 331,030 | Model |
| Connections | To fixed devices | 477 × 171 | 43,022 | Connector fixture |
| Combined footprints | Cache, RAM and VRAM together | 386 × 20 | 7,330 | Geometry |
| Combined footprints | All four memory fabrics | 388 × 58 | 20,446 | Geometry |
| Combined footprints | All fixed devices | 388 × 122 | 20,627 | Geometry |
| Combined footprints | Logic with internal routes | 3,307 × 2,470 | 4,710,299 | Model |
| Combined footprints | Whole PC | 3,307 × 2,596 | 4,759,396 | Model |

The CPU runs the supervisor, GUI, ShamaFS and assembler from the same
[flash image](FLASH_OS.md). They add no separate hardware rectangles. The
six private storage banks, the 18 hardware modules' case frames and the
colored supports remain in the generator. Actual frame placement and
final route extents depend on the selected physical layout.

## Measured circuits

The new paired-input gate drives the same 320 display column registers
and contributes to the retained-record path in the input queue. The word
examples below keep their respective register counts. The two-bus comparison moves whole groups of
terminals. It checks the direction and delay of each emitted repeater.

| Routed sample | Occupied chunks | Unique blocks | Minimum period or longest path in ticks |
|---|---:|---:|---:|
| Four-bit register word | 45 → 29 | 5,616 → 3,838 | 62 → 50 |
| Eight-bit register word | 86 → 59 | 10,782 → 7,404 | 63 → 50 |
| Sixteen-bit register word | 137 → 118 | 33,206 → 14,556 | 92 → 50 |
| Two eight-bit buses | 179 → 137 | 18,432 → 14,336 | 83 → 61 |

The register periods come from static setup, hold and clock checks.
The last row reports the maximum directed path. Some individual legs
become longer. The sixteen-bit word occupies fewer chunks and blocks
but spans 31 columns, up from 26. Its depth drops from six to four.
The [records](evidence/packing-comparison.json) give both dimensions
and all sixteen bus delays.

### Earlier paired placements at 052d279

At the earlier checkpoint the two placers received identical ABC data
maps. Across ten independent circuits, occupied chunks fell from **2,915 to 950** and unique blocks
from **474,540 to 155,278**. All 258 registers remain. These are sums
over ten individual tests, each with its own origin. Every circuit passed
the static setup, hold and clock-period checks.

| Circuit | Registers | Occupied chunks | Unique blocks | Minimum period in ticks | New hold margin in ticks |
|---|---:|---:|---:|---:|---:|
| 4-bit adder | 13 | 137 → 77 | 22,292 → 10,034 | 153 → 106 | 31 |
| 8-bit adder | 25 | 390 → 154 | 66,388 → 36,020 | 273 → 249 | 27 |
| 8-bit XOR | 24 | 162 → 40 | 23,704 → 6,432 | 53 → 38 | 17 |
| 16-bit XOR | 48 | 401 → 119 | 57,510 → 13,568 | 54 → 38 | 17 |
| 8-bit selector | 25 | 166 → 62 | 25,454 → 9,938 | 83 → 72 | 34 |
| 16-bit selector | 49 | 621 → 126 | 117,222 → 30,792 | 146 → 124 | 23 |
| 8-bit enabled register | 8 | 100 → 35 | 14,234 → 5,058 | 38 → 37 | 26 |
| 32-bit enabled register | 32 | 623 → 171 | 87,682 → 19,674 | 38 → 36 | 26 |
| 4-bit mixed logic | 11 | 97 → 61 | 17,890 → 8,100 | 107 → 63 | 23 |
| 8-bit mixed logic | 23 | 218 → 105 | 42,164 → 15,662 | 114 → 55 | 23 |

The [paired layout records](evidence/logic-layout.json) include the mapped
gate counts, heights and enclosing dimensions. These comparisons isolate
changes in routing and cell geometry. Separate [processor comparisons](evidence/logic-comparison.json)
cover changes in the RTL and gate count. Some individual processor paths
take more logic ticks, so whole-machine timing still needs qualification.

### Earlier gate comparisons

These earlier comparisons end at the starting point of the table above.
The middle column isolates a prior routing revision. The right column
adds the native data gates. Block and timing values compare the first
and last layouts.

| Routed circuit | Registers | Prior chunks | New routing only | New routing and gates | Unique blocks | Minimum register period in ticks |
|---|---:|---:|---:|---:|---:|---:|
| 4-bit adder | 13 | 528 | 304 | 137 | 66,666 → 22,292 | 441 → 153 |
| 8-bit XOR | 24 | 547 | 234 | 162 | 85,334 → 23,704 | 117 → 53 |
| 8-bit selector | 25 | 482 | 249 | 166 | 74,744 → 25,454 | 188 → 83 |
| 8-bit enabled register | 8 | 260 | 142 | 100 | 40,808 → 14,234 | 67 → 38 |
| 4-bit mixed logic | 11 | 183 | 104 | 97 | 28,894 → 17,890 | 112 → 107 |

The [measurement records](evidence/data-gate-sizing.json) include separate
32-bit mapping examples, register counts and hold margins. The measured
reductions are specific to these circuits.

## Reproduction

The first command uses the saved forecast if its source and geometry
digests match. The second recomputes it from the connected RTL hierarchy
and the isolated device fixture. Neither writes a world.

```sh
shamaos plan --chunks --manifest build/plan.json
python tools/estimate_chunks.py --report build/chunk-estimate.json
```

To compare the current placer with the historical reference on the ten
small maps using Yosys 0.33, unpack the previous sources
in a temporary directory. The tool maps each example once and verifies
that both placers read the same bytes. The reference directory must be
trusted because its Python code runs locally.

```sh
reference="$(mktemp -d)"
git archive 4d05d23 src rtl tools configs synth | tar -x -C "$reference"
python tools/measure_logic_area.py --baseline-tree "$reference" --report build/logic-layout.json
```

The [recorded estimate](evidence/flash-chunk-estimate.json) binds the
[calculator](../tools/estimate_chunks.py) to its hardware source digest.
Its scale is fixed at 10,882 original FIFO cells per 10,409 weight units.
It uses approximately 35 occupied chunks per modeled controller cell and
45 per modeled larger logic cell. A memory counts once per instance. The
mapper can simplify or replace multiple operations in a single cell.
The scenarios vary area, aspect ratio and assumed height.

| Scenario | Relative logic area | Enclosing X × Z chunks | Occupied chunks |
|---|---:|---:|---:|
| Dense | 65% | 2,309 × 2,456 | 3,092,705 |
| Central | 100% | 3,307 × 2,596 | 4,759,396 |
| Spread | 140% | 4,495 × 2,740 | 6,639,496 |

The scenarios show sensitivity to alternative sizes and shapes. They
do not guarantee a range. With the standard geometry the fixed devices
and two stored clock templates alone require at least **38,972 occupied
chunks** in an enclosure at least **1,329 × 336 chunks**. A complete
generator run writes `wired-footprint.json` and `wired-timing.json`
before attempting world emission. Native timing, a full boot and
save/reload remain unverified.
