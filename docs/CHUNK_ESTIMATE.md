# Whole computer size estimate

[Interactive board and circuit maps](evidence/chunk-map.html) · [34 component rows](evidence/chunk-sizes.csv) · [Calculation](evidence/flash-chunk-estimate.json) · [Comparison](evidence/processor-comparison.json)

The central estimate is **2,982 × 2,405 chunks** or 47,712 ×
38,480 blocks of horizontal coverage. An estimated **3,929,853
chunks** contain hardware or wiring, counting each X/Z position once
across all heights.

Compared with [8daaf8b](https://github.com/Eabusham2/ShamaOS-Redstone-PC/commit/8daaf8b1fe5af0b0e5928259e2c6ee92c461933b),
the estimate saves **214,026 occupied chunks** and **29,637 horizontal
wire steps**. The rectangle is 46 columns narrower and 61 rows shallower.
This is a 4.0% reduction in bounding area and a 5.2% reduction in occupied
chunks. The estimates use the same density, fill and height assumptions.
Only a complete placement can establish actual dimensions.

## Where the space went

| Measure | Previous | Current | Change |
|---|---:|---:|---:|
| Area of enclosing rectangle | 7,467,048 | 7,171,710 | -4.0% |
| Occupied chunks | 4,143,879 | 3,929,853 | -5.2% |
| Empty positions inside outlines | 2,525,952 | 2,389,347 | -5.4% |
| Gaps between modules | 464,830 | 525,919 | +13.1% |
| Inter-module wire steps in X and Z | 27,751,276 | 27,721,639 | -0.1% |
| Chunks touched by inter-module wires | 314,540 | 309,102 | -1.7% |
| Extra occupied chunks from those wires | 146,317 | 145,039 | -0.9% |
| Wire chunks outside all module outlines | 24,515 | 25,705 | +4.9% |

The CPU starts 229 chunks behind the connector face. The GPU begins
1,478 chunks behind it. The design puts the command banks and VRAM
controller near the GPU above the short section of the clock circuit.
The router tests a partial alignment of the actual GPU and display
contacts and tries reserving the crossing lanes from either side.
See [generator changes](COMPACT_WIRING.md).

In the selected layout, routing the connections separately would touch
375,812 positions. Bundling brings that down to 309,102 at the same
horizontal length. A different candidate used 27,383,664 steps but
touched 347,597 positions. The chosen route saves 38,495 wiring
positions at the cost of 337,975 steps compared with that candidate.

## Current rectangle

| Use of horizontal space | Chunk positions |
|---|---:|
| Component bodies and local wires across all levels | 3,735,673 |
| Additional inter-module wiring | 145,039 |
| Fixed devices | 20,627 |
| Additional device wiring | 27,018 |
| Contact strip allowance | 1,496 |
| Occupied | 3,929,853 |
| Gaps inside component outlines | 2,389,347 |
| Gaps between logic modules | 525,919 |
| Around devices and their connections | 326,591 |
| Whole rectangle | 7,171,710 |

The CPU and its shared SHA unit account for 39.8% of projected occupancy
and the GPU accounts for 33.7%. The CPU uses 47,877 fewer positions and
the GPU uses 164,917 fewer. The latter includes both fonts and the changed-row
copy circuit. Their private banks appear separately below.

Fewer occupied positions do not automatically close every gap. The
estimated empty space inside outlines fell by 136,605 positions. Between
modules, the estimate grew by 61,089 positions as the GPU became narrower
than the longest row. Total unoccupied space fell by 81,312 positions.
The 2,389,347 gaps inside outlines follow from the assumed fill. The
individual circuit maps show actual clearances on smaller examples.

The [device fixture](../tools/device_floorplan.py) routes 1,921 shell
signals to 1,998 contacts, with 1,504 direct columns and 23 matched groups.
It still touches 43,102 chunks, of which 27,018 lie outside the fixed
devices. The fixture uses an empty logic envelope, contacts at Y291 and
zero internal delay. The full machine needs its own timing checks.

## Component breakdown

Component footprints can overlap. The clock includes two stored templates
and the speed selector at their minimum occupancy over 256 alignments plus
the same 1,189-chunk allowance for remaining hardware. The six private
storage banks and input latches use aligned templates. Fixed device counts
come from the regular hardware geometry.

| Group | Component | X × Z in chunks | Occupied | Basis |
|---|---|---:|---:|---|
| Processing and display | CPU and shared hash engine | 2,982 × 870 | 1,565,172 | Model |
| Processing and display | GPU | 2,745 × 801 | 1,326,269 | Model |
| Processing and display | Display bridge | 617 × 180 | 66,924 | Model |
| Processing and display | Clock controller | 1,296 × 146 | 17,974 | Clock allowance |
| Input | Input queue | 1,292 × 377 | 293,725 | Model |
| Input | Input capture | 1,273 × 371 | 285,254 | Model |
| Input | Control sampler | 58 × 30 | 951 | Model |
| Input | Input latches | 1 × 1 | 1 | Aligned template |
| Memory controllers | Cache controller | 218 × 113 | 13,319 | Model |
| Memory controllers | RAM controller | 261 × 135 | 19,104 | Model |
| Memory controllers | VRAM controller | 222 × 114 | 13,780 | Model |
| Memory controllers | Flash controller | 312 × 161 | 27,401 | Model |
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
| Connections | Connecting logic | 783 × 228 | 107,933 | Model |
| Connections | Between hardware modules | 1,907 × 1,488 | 309,102 | Model |
| Connections | To fixed devices | 477 × 171 | 43,102 | Connector fixture |
| Combined footprints | Cache, RAM and VRAM together | 386 × 20 | 7,330 | Geometry |
| Combined footprints | All four memory fabrics | 388 × 58 | 20,446 | Geometry |
| Combined footprints | All fixed devices | 388 × 122 | 20,627 | Geometry |
| Combined footprints | Logic with internal routes | 2,982 × 2,279 | 3,880,712 | Model |
| Combined footprints | Whole PC | 2,982 × 2,405 | 3,929,853 | Model |

The CPU executes the supervisor, GUI, ShamaFS and assembler from the
[flash image](FLASH_OS.md). They need no separate hardware rectangles.
Component cases and colored supports remain enabled in the generator.

## Measured circuits

Each [map](evidence/processor-wiring.json) uses one character per chunk.
G marks a gate or register, W marks wiring and ports only, and a dot
marks an empty position. Each circuit used the same mapped gates for both
placements. The [earlier maps](evidence/optimized-wiring.json) end where
this comparison begins.

All 13 circuits shrank. Across the separate examples the occupied
count fell from **2,273 to 1,918**. Wire-only positions fell from
**1,502 to 1,255** and empty positions from **267 to 186**.
Wire and port blocks fell from 716,206 to 603,438. The savings include
shorter turns within the gate rows and new shapes for the same logical cells.
[Literal route checks](evidence/processor-wire-paths.json) followed the
4,046 source-to-receiver paths inside 31 gate rows before and after
translation. Every path retained its programmed delay after translation.

| Circuit | Occupied chunks | Wiring only | Empty positions | Minimum period in ticks |
|---|---:|---:|---:|---:|
| 32-bit adder | 401 → 363 | 269 → 209 | 61 → 37 | 544 → 490 |
| 32-bit variable shifter | 497 → 484 | 413 → 445 | 105 → 76 | 432 → 432 |
| 32-bit masked pixel write | 79 → 77 | 27 → 27 | 5 → 4 | 43 → 43 |
| 16-bit four-way selector | 134 → 124 | 86 → 76 | 11 → 1 | 166 → 153 |
| 16-bit majority | 96 → 89 | 71 → 66 | 8 → 7 | 64 → 64 |
| 16-bit two-way selector | 57 → 54 | 23 → 22 | 3 → 3 | 105 → 104 |
| 32-bit enabled register | 155 → 115 | 77 → 57 | 1 → 1 | 40 → 39 |
| 16-bit XOR | 96 → 81 | 32 → 27 | 0 → 0 | 37 → 36 |
| 16-bit adder | 229 → 139 | 175 → 93 | 35 → 5 | 359 → 283 |
| 16-bit variable shifter | 270 → 195 | 200 → 134 | 10 → 36 | 240 → 219 |
| 16-bit masked pixel write | 58 → 50 | 20 → 18 | 2 → 1 | 35 → 35 |
| 8-bit adder | 131 → 82 | 79 → 52 | 16 → 8 | 230 → 178 |
| 8-bit combined logic | 70 → 65 | 30 → 29 | 10 → 7 | 54 → 53 |

All 766 registers remain. Every circuit passed static setup and hold checks.
Nine minimum periods fell and four stayed unchanged. The 32-bit shifter
lost 46,280 wiring blocks but increased its wire-only count by 32 because
less wiring now overlaps gate positions. The 16-bit shifter left 26 more
empty positions while saving 75 occupied ones. None of these isolated
results is applied as a multiplier to the whole PC.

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
git archive 8daaf8b src rtl tools configs synth | tar -x -C "$reference"
python tools/measure_logic_area.py --datapaths --baseline-tree "$reference" --report build/processor-wiring.json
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
| Dense | 65% | 2,082 × 2,254 | 2,557,396 |
| Central | 100% | 2,982 × 2,405 | 3,929,853 |
| Spread | 140% | 4,511 × 3,042 | 5,463,197 |

The scenarios show sensitivity to alternative sizes and shapes. They
do not guarantee a range. With the standard geometry the fixed devices
and the clock templates with the speed selector require at least **37,412 occupied
chunks** in an enclosure at least **1,295 × 267 chunks**. A complete
generator run writes `wired-footprint.json` and `wired-timing.json`
before attempting world emission. Native timing, a full boot and
save/reload remain unverified.
