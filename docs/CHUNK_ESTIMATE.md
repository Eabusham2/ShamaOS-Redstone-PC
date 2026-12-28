# Whole computer size estimate

[Interactive board and circuit maps](evidence/chunk-map.html) · [34 component rows](evidence/chunk-sizes.csv) · [Calculation](evidence/flash-chunk-estimate.json) · [Comparison](evidence/datapath-comparison.json)

The central estimate is **3,067 × 2,449 chunks**. That corresponds to
49,072 × 39,184 blocks of horizontal chunk coverage. An estimated
**4,203,156 chunks** contain hardware or wiring, with each X/Z position
counted once across all heights.

Against [97d51e8](https://github.com/Eabusham2/ShamaOS-Redstone-PC/commit/97d51e8592e6d6de7464dcfef646e64f70413db9),
the estimate saves **240 columns, 147 rows and 556,240 occupied chunks**.
The previous rectangle was 3,307 × 2,596 chunks. Both estimates use the
same density, fill and height assumptions. The final size still depends on
full placement and timing.

## Where the space went

| Measure | Previous | Current | Change |
|---|---:|---:|---:|
| Area of enclosing rectangle | 8,584,972 | 7,511,083 | -12.5% |
| Occupied chunks | 4,759,396 | 4,203,156 | -11.7% |
| Empty positions inside outlines | 2,935,004 | 2,559,803 | -12.8% |
| Gaps between modules | 522,987 | 410,779 | -21.5% |
| Inter-module wire steps in X and Z | 30,349,018 | 29,280,812 | -3.5% |
| Chunks touched by inter-module wires | 331,030 | 318,585 | -3.8% |
| Extra occupied chunks from those wires | 147,638 | 143,541 | -2.8% |
| Wire chunks outside all module outlines | 15,252 | 18,725 | +22.8% |

The processor starts 203 chunks behind the interface in the central
model. The GPU starts 1,476 chunks behind it. The display and flash row leaves a
separate strip for shared CPU requests. All four GPU command banks move
toward their word contacts together. See the [generator changes](COMPACT_WIRING.md#shorter-processor-data-paths).

The planner considered a shorter path of 29,090,024 horizontal steps
over the clock shelf. It touched 351,785 chunks. The chosen path takes
190,788 additional steps to use 33,200 fewer chunks than that alternative.
Relative to the previous planner revision the chosen path is both
shorter and smaller. It crosses 3,473 more positions outside the reduced
module outlines. Most connecting wires overlap existing logic.

## Current rectangle

| Use of horizontal space | Chunk positions |
|---|---:|
| Component bodies and local wires across all levels | 4,010,518 |
| Additional inter-module wiring | 143,541 |
| Fixed devices | 20,627 |
| Additional device wiring | 26,974 |
| Contact strip allowance | 1,496 |
| **Occupied** | **4,203,156** |
| Gaps inside component outlines | 2,559,803 |
| Gaps between logic modules | 410,779 |
| Around devices and their connections | 337,345 |
| **Whole rectangle** | **7,511,083** |

The CPU and SHA account for 39.4% of projected occupancy and the GPU
for another 35.3%. Each component includes an allowance for local wires.
The estimated 2,559,803 empty positions inside the outlines come from
the assumed fill rate. A full route is needed to distinguish required
clearance from removable gaps. The small circuit maps below count actual
gates and wires independently.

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

| Group | Component | X × Z in chunks | Occupied | Basis |
|---|---|---:|---:|---|
| Processing and display | CPU and shared hash engine | 3,067 × 894 | 1,654,712 | Model |
| Processing and display | GPU | 2,903 × 847 | 1,482,532 | Model |
| Processing and display | Display bridge | 617 × 180 | 66,924 | Model |
| Processing and display | Clock controller | 1,296 × 146 | 17,960 | Clock allowance |
| Input | Input queue | 1,292 × 377 | 293,725 | Model |
| Input | Input capture | 1,273 × 371 | 285,254 | Model |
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
| Connections | Between hardware modules | 2,124 × 1,485 | 318,585 | Model |
| Connections | To fixed devices | 477 × 171 | 43,022 | Connector fixture |
| Combined footprints | Cache, RAM and VRAM together | 386 × 20 | 7,330 | Geometry |
| Combined footprints | All four memory fabrics | 388 × 58 | 20,446 | Geometry |
| Combined footprints | All fixed devices | 388 × 122 | 20,627 | Geometry |
| Combined footprints | Logic with internal routes | 3,067 × 2,323 | 4,154,059 | Model |
| Combined footprints | Whole PC | 3,067 × 2,449 | 4,203,156 | Model |

The CPU runs the supervisor, GUI, ShamaFS and assembler from the same
[flash image](FLASH_OS.md). They add no separate hardware rectangles. The
six private storage banks, the 18 hardware modules' case frames and the
colored supports remain in the generator. Actual frame placement and
final route extents depend on the selected physical layout.

## Measured circuits

Each isolated example was mapped once, then physically routed by both
generator revisions. The [chunk maps](evidence/internal-wiring.json)
use one character per horizontal chunk. G marks a native gate or register,
possibly with wiring. W contains only wires, terminals and their supports.
A dot marks an empty position in that circuit's bounding rectangle.

Across the 13 independent examples, **wiring-only chunks fell from
4,263 to 1,587**, and empty positions fell from **1,036 to 313**.
The same tests used 723,252 wiring and port blocks, down from 1,269,774.
Adding the occupied counts gives 5,347 before and 2,399 after. These
sums describe separate test circuits, each with its own origin.

| Circuit | Occupied chunks | Wiring only | Empty positions | Minimum period in ticks |
|---|---:|---:|---:|---:|
| 32-bit adder | 1,387 → 417 | 1,244 → 283 | 504 → 78 | 833 → 558 |
| 32-bit variable shifter | 1,333 → 497 | 1,104 → 413 | 139 → 105 | 699 → 432 |
| 32-bit masked pixel write | 438 → 94 | 372 → 36 | 94 → 8 | 47 → 51 |
| 16-bit four-way selector | 373 → 142 | 317 → 91 | 95 → 13 | 245 → 166 |
| 16-bit majority | 150 → 107 | 116 → 79 | 6 → 9 | 64 → 65 |
| 16-bit two-way selector | 126 → 80 | 84 → 43 | 30 → 8 | 124 → 128 |
| 32-bit enabled register | 171 → 155 | 85 → 77 | 1 → 1 | 36 → 40 |
| 16-bit XOR | 119 → 108 | 39 → 36 | 1 → 0 | 38 → 37 |
| 16-bit adder | 337 → 229 | 277 → 175 | 41 → 35 | 431 → 359 |
| 16-bit variable shifter | 476 → 288 | 332 → 218 | 54 → 16 | 307 → 240 |
| 16-bit masked pixel write | 178 → 65 | 130 → 21 | 32 → 4 | 38 → 36 |
| 8-bit adder | 154 → 136 | 110 → 80 | 28 → 25 | 249 → 236 |
| 8-bit combined logic | 105 → 81 | 53 → 35 | 11 → 11 | 55 → 54 |

Each circuit retained all its registers and passed setup, hold and period
checks at the configured core period. Four minimum periods increased by
one to four ticks. The enabled register used 1,024 more wire and port
blocks while occupying 16 fewer chunks. The majority circuit had three
more empty positions. Complete processor timing and density remain open.

### Earlier register and bus samples at 97d51e8

The paired-input gate drives the same 320 display column registers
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

To reproduce the 13 measured comparisons, unpack the earlier generator
in a temporary directory. The reference must be trusted because its
Python implementation is executed on the same isolated circuits.

```sh
reference="$(mktemp -d)"
git archive 97d51e8 src rtl tools configs synth | tar -x -C "$reference"
python tools/measure_logic_area.py --datapaths --baseline-tree "$reference" --report build/internal-wiring.json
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
| Dense | 65% | 2,141 × 2,295 | 2,725,779 |
| Central | 100% | 3,067 × 2,449 | 4,203,156 |
| Spread | 140% | 4,567 × 3,079 | 5,869,151 |

The scenarios show sensitivity to alternative sizes and shapes. They
do not guarantee a range. With the standard geometry the fixed devices
and two stored clock templates alone require at least **37,398 occupied
chunks** in an enclosure at least **1,295 × 267 chunks**. A complete
generator run writes `wired-footprint.json` and `wired-timing.json`
before attempting world emission. Native timing, a full boot and
save/reload remain unverified.
