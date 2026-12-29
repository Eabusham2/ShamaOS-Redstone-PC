# ShamaOS footprint and bank placement

[Interactive layout](evidence/chunk-map.html) · [34 sizes](evidence/chunk-sizes.csv) · [Planning data](evidence/flash-chunk-estimate.json) · [Before and after](evidence/memory-comparison.json)

The estimated footprint is **2,982 × 2,404 chunks**, or 47,712 ×
38,464 blocks of horizontal coverage. The prior [79-bank design](https://github.com/Eabusham2/ShamaOS-Redstone-PC/commit/ce55caab5e43041890efc26319a326b4f1578b17)
needed 2,982 × 2,405 chunks under the same assumptions. The new design
adds 108 KiB while reducing the enclosing rectangle by one row. Neither
forecast counts a completed Minecraft world.

## Where the space went

The second column uses the previous design. The third repeats its density,
height and placement assumptions on the current design. The fourth substitutes
the dimensions and occupied counts of four independently routed controllers,
then repeats the layout search. CPU, SHA, GPU, input, display bridge and shell
dimensions still depend on the model in both current columns.

| Horizontal measure | Previous | Same model | With controller measurements |
|---|---:|---:|---:|
| Enclosing rectangle | 7,171,710 | 7,168,728 | 7,168,728 |
| Occupied chunks | 3,929,853 | 3,898,423 | 3,845,698 |
| Internal gaps | 2,389,347 | 2,372,115 | 2,357,141 |
| Gaps between logic components | 525,919 | 582,266 | 649,965 |
| Gaps around fixed devices and approaches | 326,591 | 315,924 | 315,924 |
| Total unoccupied | 3,241,857 | 3,270,305 | 3,323,030 |
| Wire steps between modules | 27,721,639 | 26,013,247 | 24,233,795 |
| Chunks touched by inter-module wiring | 309,102 | 290,924 | 255,122 |
| Additional positions used by that wiring | 145,039 | 136,308 | 123,034 |
| Wires outside module outlines | 25,705 | 25,991 | 31,372 |
| Additional positions used by device wiring | 27,018 | 26,565 | 26,565 |

The like-for-like calculation saves **31,430 occupied positions**. It has
17,232 fewer gaps inside the component outlines. The smaller controllers
also leave 56,347 more positions between modules. Overall unused positions
increase by 28,448. Keeping the CPU and GPU widths, clock clearances and
isolated wire lanes means the remaining space is not a single free rectangle.

The GPU grows by 4,447 occupied chunks in this model. Five added register
bits select the new sprite pages. Its extra storage is counted separately.
The CPU and SHA occupy roughly 40.1% of projected occupancy and the GPU
34.1%. The complete 320 × 180 panel and all six private stores remain.

## Placement and timing

The four memory systems use [106 full banks](MEMORY.md) and 424 KiB.
The first two columns contain 30 flash banks each. RAM occupies 26 levels
above four flash banks in the third and six levels between cache and VRAM
in the fourth. The 32-block inset in the third column separates the two
decoder paths. The seven groups occupy five distinct X/Z tile origins.
The controller footprints in the diagram are separate from these arrays.

The controller-based projection stacks cache, RAM and flash control beside
the display bridge. The VRAM controller and four GPU command banks can take
separate landings on the low clock shelf. Keeping them in one narrow
column had excluded this option. With measured controller sizes, the
selected route touches **255,122 chunks** and uses
**24,233,795 horizontal steps** between modules.

The [device test](../tools/device_floorplan.py) connects **1,948 external
signals to 2,177 device contacts**. It includes 1,504 direct columns, 23
matched groups and 97 folded memory stairs. The 106-bank comparison moves
diagnostic exits west and reserves east-side positions for distant writes.
It reduces the longest device wire from 673 to 595 redstone ticks. The new
device routing still takes 6,511,175 steps, up from 6,006,303 on the
smaller 79-bank configuration. Across both wiring groups the like-for-like
model saves 1,203,520 steps.

The [controller check](evidence/controller-routes.json) uses a placeholder
for the unplaced logic, contacts at Y291 and zero internal shell delays.
It matches 410 source memory signals to 638 physical memory contacts
after fanout and reversed readback. Every read, full-write and masked-write
phase meets the same 71,680-tick test period, including the conservative
bank reserve. The program checks the real system timing separately when
generating a complete machine.

| Controller | Isolated X × Z | Occupied | Empty | Local minimum ticks | Bank paths | Minimum fixture ticks |
|---|---:|---:|---:|---:|---:|---:|
| Cache | 36 × 7 | 251 → 251 | 1 → 1 | 269 → 269 | 78 | 53,895 |
| RAM | 52 × 9 | 473 → 430 | 57 → 38 | 438 → 507 | 184 | 56,205 |
| Flash | 46 × 12 | 618 → 468 | 118 → 84 | 405 → 397 | 292 | 56,460 |
| VRAM | 48 × 10 | 655 → 456 | 159 → 24 | 369 → 349 | 84 | 54,214 |

Both columns in each pair use the expanded memory layout. Across the four
isolated controllers, occupied positions fall from 1,997 to 1,605
and internal gaps from 335 to 147. They use 87,942 fewer
wire and port blocks. All 235 registers and 2,721 original receiver paths
remain. RAM's local minimum period increases by 69 ticks. The combined
RAM controller and bank timing bound falls by 22 ticks in the fixture.
The [paired data](evidence/controller-grouping.json) includes the grids
and alternative placements. No game speed has been inferred from them.

## Component breakdown

Rows can overlap in X/Z. The measured regular-component union counts these
overlaps once. The table matches the same-density calculation and the
downloadable CSV. The separate table above gives direct controller
measurements. The clock allowance includes both folded templates at their
best alignment plus 1,189 chunks for remaining circuitry.

| Group | Component | X × Z in chunks | Occupied | Basis |
|---|---|---:|---:|---|
| Processing and display | CPU and shared hash engine | 2,982 × 870 | 1,565,113 | Model |
| Processing and display | GPU | 2,750 × 802 | 1,330,716 | Model |
| Processing and display | Display bridge | 617 × 180 | 66,924 | Model |
| Processing and display | Clock controller | 1,296 × 146 | 17,974 | Clock allowance |
| Input | Input queue | 1,292 × 377 | 293,725 | Model |
| Input | Input capture | 1,273 × 371 | 285,254 | Model |
| Input | Control sampler | 58 × 30 | 951 | Model |
| Input | Input latches | 1 × 1 | 1 | Aligned template |
| Memory controllers | Cache controller | 167 × 86 | 7,846 | Model |
| Memory controllers | RAM controller | 196 × 101 | 10,737 | Model |
| Memory controllers | VRAM controller | 179 × 92 | 8,989 | Model |
| Memory controllers | Flash controller | 214 × 110 | 12,824 | Model |
| Private storage | CPU call stack | 18 × 98 | 1,662 | Aligned template |
| Private storage | CPU data stack | 18 × 98 | 1,662 | Aligned template |
| Private storage | GPU queue bank 1 | 18 × 98 | 1,662 | Aligned template |
| Private storage | GPU queue bank 2 | 18 × 98 | 1,662 | Aligned template |
| Private storage | GPU queue bank 3 | 18 × 98 | 1,662 | Aligned template |
| Private storage | GPU queue bank 4 | 18 × 98 | 1,662 | Aligned template |
| Storage and devices | 128 KiB RAM | 387 × 38 | 14,271 | Geometry |
| Storage and devices | 256 KiB flash | 388 × 53 | 20,057 | Geometry |
| Storage and devices | 8 KiB cache | 386 × 20 | 7,713 | Geometry |
| Storage and devices | 32 KiB VRAM | 386 × 18 | 6,942 | Geometry |
| Storage and devices | 320 × 180 screen | 84 × 2 | 108 | Geometry |
| Storage and devices | Keyboard and controller | 14 × 9 | 47 | Geometry |
| Storage and devices | Debug lamps | 9 × 1 | 9 | Geometry |
| Storage and devices | Oscillator | 7 × 4 | 17 | Geometry |
| Connections | Connecting logic | 777 × 227 | 106,370 | Model |
| Connections | Between hardware modules | 1,900 × 1,481 | 290,924 | Model |
| Connections | To fixed devices | 510 × 175 | 49,019 | Connector fixture |
| Combined footprints | Cache, RAM and VRAM together | 387 × 38 | 14,656 | Geometry |
| Combined footprints | All four memory fabrics | 389 × 74 | 28,544 | Geometry |
| Combined footprints | All fixed devices | 389 × 121 | 28,725 | Geometry |
| Combined footprints | Logic with internal routes | 2,982 × 2,279 | 3,841,597 | Model |
| Combined footprints | Whole PC | 2,982 × 2,404 | 3,898,423 | Model |

## Measured circuits

Each [routed example](evidence/memory-wiring.json) uses the same mapped
gates and signal endpoints on both sides. G marks a gate or register,
W marks wiring and ports only, and a dot marks an empty chunk. The
[earlier measurements](evidence/processor-wiring.json) end at the starting
point for this comparison.

The 13 circuits retain 766 registers. Five need fewer occupied chunks,
ten need fewer wire and port blocks, and all meet or improve their prior
minimum period. Occupied chunks fell from **1,918 to 1,756**, wire-only
positions from **1,255 to 1,129**, and gaps from **186 to 103**. Wiring
and port blocks fell from 603,438 to 569,738. The 32-bit adder is one
chunk wider and three rows shallower. The [literal path checks](evidence/memory-wire-paths.json)
followed 4,046 receiver paths in 31 gate rows and repeated them after
translation. These examples are separate from the PC density model.

| Circuit | Occupied chunks | Wiring only | Empty positions | Minimum period in ticks |
|---|---:|---:|---:|---:|
| 32-bit adder | 363 → 253 | 209 → 135 | 37 → 34 | 490 → 385 |
| 32-bit variable shifter | 484 → 441 | 445 → 402 | 76 → 27 | 432 → 432 |
| 32-bit masked pixel write | 77 → 77 | 27 → 27 | 4 → 4 | 43 → 43 |
| 16-bit four-way selector | 124 → 124 | 76 → 76 | 1 → 1 | 153 → 153 |
| 16-bit majority | 89 → 86 | 66 → 63 | 7 → 6 | 64 → 64 |
| 16-bit two-way selector | 54 → 54 | 22 → 22 | 3 → 3 | 104 → 104 |
| 32-bit enabled register | 115 → 115 | 57 → 57 | 1 → 1 | 39 → 39 |
| 16-bit XOR | 81 → 81 | 27 → 27 | 0 → 0 | 36 → 36 |
| 16-bit adder | 139 → 139 | 93 → 93 | 5 → 5 | 283 → 283 |
| 16-bit variable shifter | 195 → 191 | 134 → 130 | 36 → 7 | 219 → 219 |
| 16-bit masked pixel write | 50 → 48 | 18 → 16 | 1 → 0 | 35 → 35 |
| 8-bit adder | 82 → 82 | 52 → 52 | 8 → 8 | 178 → 178 |
| 8-bit combined logic | 65 → 65 | 29 → 29 | 7 → 7 | 53 → 53 |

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

These commands report planning figures and check isolated controllers
without placing the full computer or opening a world.

~~~sh
shamaos plan --chunks --manifest build/plan.json
PYTHONPATH=src python tools/estimate_chunks.py --report build/chunk-estimate.json
PYTHONPATH=src python tools/measure_controller_routes.py --estimate build/chunk-estimate.json --report build/controller-routes.json
~~~

For the smaller registered examples, use a trusted source checkout with
the reference commit. The comparison executes the placement code from both
revisions.

~~~sh
reference="$(mktemp -d)"
git archive ce55caa src rtl tools configs synth | tar -x -C "$reference"
PYTHONPATH=src python tools/measure_logic_area.py --datapaths --baseline-tree "$reference" --report build/memory-wiring.json
~~~

The model keeps the scale of 10,882 original FIFO cells per 10,409 weight
units. It uses approximately 35 occupied chunks per modeled controller
cell and 45 for larger logic. The three profiles vary area, aspect ratio
and height assumptions. They do not define a guaranteed range.

| Scenario | Relative logic area | Enclosing X × Z chunks | Occupied chunks |
|---|---:|---:|---:|
| Dense | 65% | 2,082 × 2,253 | 2,558,472 |
| Central | 100% | 2,982 × 2,404 | 3,898,423 |
| Spread | 140% | 3,945 × 2,536 | 5,436,779 |

The fixed devices and clock templates alone require at least **45,510
occupied chunks** in a rectangle at least **1,295 × 266 chunks**. Only
the full generator can establish the final footprint and connected timing.
Its reports are `wired-footprint.json` and `wired-timing.json`. Native
clock behavior, boot and saved-world persistence remain unverified.
