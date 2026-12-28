# Whole computer size estimate

[Interactive board and circuit maps](evidence/chunk-map.html) · [34 component rows](evidence/chunk-sizes.csv) · [Calculation](evidence/flash-chunk-estimate.json) · [Comparison](evidence/speed-comparison.json)

The central estimate is **3,028 × 2,466 chunks** or 48,448 ×
39,456 blocks of horizontal coverage. An estimated **4,143,879
chunks** contain hardware or wiring, counting each X/Z position once
across all heights.

Compared with [ef3da39](https://github.com/Eabusham2/ShamaOS-Redstone-PC/commit/ef3da39a0673ecfec593f625928c2069f86a8281),
the estimate saves **59,277 occupied chunks** and **1,529,536 horizontal
wire steps**. The new rectangle is 39 columns narrower and 17 rows deeper.
The area shrank by 0.6%. The estimate still depends on the same assumed
density, fill and height. The actual layout needs a complete route.

## Where the space went

| Measure | Previous | Current | Change |
|---|---:|---:|---:|
| Area of enclosing rectangle | 7,511,083 | 7,467,048 | -0.6% |
| Occupied chunks | 4,203,156 | 4,143,879 | -1.4% |
| Empty positions inside outlines | 2,559,803 | 2,525,952 | -1.3% |
| Gaps between modules | 410,779 | 464,830 | +13.2% |
| Inter-module wire steps in X and Z | 29,280,812 | 27,751,276 | -5.2% |
| Chunks touched by inter-module wires | 318,585 | 314,540 | -1.3% |
| Extra occupied chunks from those wires | 143,541 | 146,317 | +1.9% |
| Wire chunks outside all module outlines | 18,725 | 24,515 | +30.9% |

The CPU starts 229 chunks behind the connector face and the GPU starts
1,491 chunks behind it. The VRAM controller and queue banks sit close to
the GPU above the low part of the clock. The routing pass can move a bend
once later wires are in place. See [generator changes](COMPACT_WIRING.md).

In the same layout, the interior routes initially touched 381,173
positions. Bundling brought that down to 314,540 at the same horizontal
length. A separate candidate shortened the wires to 27,475,144 steps,
but touched 358,091 positions. The selected layout saves 43,551 wire
positions over that alternative. Compared with the previous design,
more wire passes outside the smaller module outlines. This adds 2,776
occupied positions after overlap despite the shorter routes.

## Current rectangle

| Use of horizontal space | Chunk positions |
|---|---:|
| Component bodies and local wires across all levels | 3,948,421 |
| Additional inter-module wiring | 146,317 |
| Fixed devices | 20,627 |
| Additional device wiring | 27,018 |
| Contact strip allowance | 1,496 |
| Occupied | 4,143,879 |
| Gaps inside component outlines | 2,525,952 |
| Gaps between logic modules | 464,830 |
| Around devices and their connections | 332,387 |
| Whole rectangle | 7,467,048 |

The CPU and shared SHA account for 38.9% of projected occupancy and the
GPU accounts for 36.0%. Both estimates include local wiring. The model
reduced the CPU by 41,663 positions. The GPU grew by 8,654 with its
second font and changed-row copy path. The connecting logic grew by
29,593 with the new counter banks and status reads. Four smaller
controllers kept the memory capacities unchanged.

The estimated 2,525,952 gaps inside outlines come from the fill
assumptions. The maps below distinguish physical gates from wires and
empty space on isolated circuits. Only a full route would show how much
clearance the entire machine actually needs.

The [device fixture](../tools/device_floorplan.py) routed 1,921 shell
signals to 1,998 device contacts with 1,504 direct columns and 23 matched
groups. Tightening the rows reduced its footprint from 46,275 to 43,102
chunks. Of these, 27,018 lie outside the fixed devices. The fixture used
an empty logic envelope with contacts at Y291 and zero internal delay.
The connected machine still needs timing checks against its own routes.

## Component breakdown

Component footprints can overlap. The clock includes two stored templates
and the speed selector at their minimum occupancy over 256 alignments plus
the same 1,189-chunk allowance for remaining hardware. The six private
storage banks and input latches use aligned templates. Fixed device counts
come from the regular hardware geometry.

| Group | Component | X × Z in chunks | Occupied | Basis |
|---|---|---:|---:|---|
| Processing and display | CPU and shared hash engine | 3,028 × 883 | 1,613,049 | Model |
| Processing and display | GPU | 2,911 × 849 | 1,491,186 | Model |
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
| Connections | Between hardware modules | 1,910 × 1,495 | 314,540 | Model |
| Connections | To fixed devices | 477 × 171 | 43,102 | Connector fixture |
| Combined footprints | Cache, RAM and VRAM together | 386 × 20 | 7,330 | Geometry |
| Combined footprints | All four memory fabrics | 388 × 58 | 20,446 | Geometry |
| Combined footprints | All fixed devices | 388 × 122 | 20,627 | Geometry |
| Combined footprints | Logic with internal routes | 3,028 × 2,340 | 4,094,738 | Model |
| Combined footprints | Whole PC | 3,028 × 2,466 | 4,143,879 | Model |

The CPU executes the supervisor, GUI, ShamaFS and assembler from the
[flash image](FLASH_OS.md). They need no separate hardware rectangles.
Component cases and colored supports remain enabled in the generator.

## Measured circuits

Each [map](evidence/optimized-wiring.json) uses one character per chunk.
G marks a gate or register, W marks wiring and ports only, and a dot
marks an empty position. Each circuit used the same mapped gates for both
placements. The [earlier maps](evidence/internal-wiring.json) end where
this comparison begins.

Ten of the 13 circuits shrank. The other three kept their occupied size.
The sum fell from **2,399 to 2,273**. Wire-only chunks fell from **1,587
to 1,502** and empty positions from **313 to 267**. Wire and port blocks
fell from 723,252 to 716,206. These sums describe separate circuits, each
with its own origin.

| Circuit | Occupied chunks | Wiring only | Empty positions | Minimum period in ticks |
|---|---:|---:|---:|---:|
| 32-bit adder | 417 → 401 | 283 → 269 | 78 → 61 | 558 → 544 |
| 32-bit variable shifter | 497 → 497 | 413 → 413 | 105 → 105 | 432 → 432 |
| 32-bit masked pixel write | 94 → 79 | 36 → 27 | 8 → 5 | 51 → 43 |
| 16-bit four-way selector | 142 → 134 | 91 → 86 | 13 → 11 | 166 → 166 |
| 16-bit majority | 107 → 96 | 79 → 71 | 9 → 8 | 65 → 64 |
| 16-bit two-way selector | 80 → 57 | 43 → 23 | 8 → 3 | 128 → 105 |
| 32-bit enabled register | 155 → 155 | 77 → 77 | 1 → 1 | 40 → 40 |
| 16-bit XOR | 108 → 96 | 36 → 32 | 0 → 0 | 37 → 37 |
| 16-bit adder | 229 → 229 | 175 → 175 | 35 → 35 | 359 → 359 |
| 16-bit variable shifter | 288 → 270 | 218 → 200 | 16 → 10 | 240 → 240 |
| 16-bit masked pixel write | 65 → 58 | 21 → 20 | 4 → 2 | 36 → 35 |
| 8-bit adder | 136 → 131 | 80 → 79 | 25 → 16 | 236 → 230 |
| 8-bit combined logic | 81 → 70 | 35 → 30 | 11 → 10 | 54 → 54 |

All 766 registers remain. The static checks passed for setup and hold,
and no minimum period increased. The 32-bit adder trades 148 additional
blocks for 16 fewer occupied chunks and a 14-tick shorter minimum period.
The full processors still need their own placement and timing analysis.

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
git archive ef3da39 src rtl tools configs synth | tar -x -C "$reference"
python tools/measure_logic_area.py --datapaths --baseline-tree "$reference" --report build/optimized-wiring.json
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
| Dense | 65% | 2,114 × 2,311 | 2,698,701 |
| Central | 100% | 3,028 × 2,466 | 4,143,879 |
| Spread | 140% | 4,541 × 3,108 | 5,749,889 |

The scenarios show sensitivity to alternative sizes and shapes. They
do not guarantee a range. With the standard geometry the fixed devices
and the clock templates with the speed selector require at least **37,412 occupied
chunks** in an enclosure at least **1,295 × 267 chunks**. A complete
generator run writes `wired-footprint.json` and `wired-timing.json`
before attempting world emission. Native timing, a full boot and
save/reload remain unverified.
