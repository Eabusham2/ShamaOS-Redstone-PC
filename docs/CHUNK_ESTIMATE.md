# ShamaOS footprint and placement

[Whole PC and component dimensions](evidence/connected-current.md) · [Interactive map](evidence/connected-board.html) · [CSV](evidence/connected-sizes.csv) · [Optimization guide](OPTIMIZATION.md)

## Routed footprint

The selected computer spans **896 × 414 chunks**. The generator counts
**237,912 occupied chunks** and **133,032 empty positions** in that
rectangle. These are X/Z measurements of the routed hardware before
terrain, glass and the spawn platform. A single chunk can carry several
layers of circuitry.

![Measured connected layout](evidence/connected-layout.png)

| Region | X × Z chunks | Occupied | Empty inside this layer |
|---|---:|---:|---:|
| CPU + SHA | 763 × 96 | 65,627 | 7,621 |
| CPU register bank | 10 × 4 | 31 | 9 |
| GPU | 614 × 83 | 44,421 | 6,541 |
| Clock controller | 16 × 16 | 244 | 12 |
| Bus logic | 201 × 21 | 3,139 | 1,082 |
| Input queue | 48 × 232 | 8,782 | 2,354 |
| Input capture | 11 × 79 | 860 | 9 |
| Panel sampler | 11 × 2 | 22 | 0 |
| Input latches | 2 × 1 | 2 | 0 |
| Display bridge | 95 × 18 | 1,252 | 458 |
| 320 × 180 display | 84 × 2 | 108 | 60 |
| Call stack | 99 × 14 | 1,371 | 15 |
| Data stack | 99 × 14 | 1,371 | 15 |
| RAM controller | 52 × 9 | 438 | 30 |
| 128 KiB RAM | 388 × 20 | 7,722 | 38 |
| Cache controller | 37 × 8 | 280 | 16 |
| 8 KiB cache | 387 × 11 | 4,246 | 11 |
| Flash controller | 45 × 12 | 457 | 83 |
| 256 KiB flash | 389 × 30 | 11,583 | 87 |
| VRAM controller | 47 × 11 | 467 | 50 |
| 32 KiB VRAM | 387 × 11 | 4,247 | 10 |
| GPU command bank 1 | 99 × 14 | 1,369 | 17 |
| GPU command bank 2 | 99 × 14 | 1,369 | 17 |
| GPU command bank 3 | 99 × 14 | 1,369 | 17 |
| GPU command bank 4 | 99 × 14 | 1,369 | 17 |
| Motherboard wiring | 859 × 306 | 145,599 | 117,255 |
| Device wiring | 662 × 331 | 43,703 | 175,419 |

The [full comparison](evidence/connected-current.md) includes the clock
and local timing limits. The two wiring layers cover 171,945 unique
chunks. Of those, 85,479 also contain components. The motherboard has
14,697,213 horizontal wire steps. Device links add 4,828,498.
Each horizontal step of a staircase counts once. An empty position within
one component's bounds may contain a different component or wire.

Counting the entire connected system, 12,478 empty positions fall inside
component bounds and 120,554 fall outside them. The clearances include
stairs, space for signal isolation and the operator's viewing area.

## Estimating a board before routing

The following four-column model is useful for estimating a new layout
before it has any routed gates. Its densities and geometry are independent
of the connected results above. [Planning model](evidence/flash-chunk-estimate.json) ·
[Controller fixture](evidence/controller-routes.json) · [Earlier map](evidence/chunk-map.html)

The density model estimates **2,964 × 2,367 chunks** (47,424 × 37,872
blocks in X and Z) for the shared-write candidate. The [earlier
projection](https://github.com/Eabusham2/ShamaOS-Redstone-PC/blob/e8b133fe7c854ac75d2e7bce4aa89cf6f9cfb2e2/docs/CHUNK_ESTIMATE.md)
spanned 2,982 × 2,404. Both include 424 KiB of primary storage. The
modeled rectangle shrinks by 152,940 chunk positions. Substituting four
independently routed controller shapes reduces estimated occupancy from
3,845,698 to **3,769,827 chunks**. These forecasts assume approximate
logic densities. They do not account for the final placement of individual
gates or the measured elevations of the processor contacts.

## Where the model allocates space

| Horizontal measure | Previous model | Current model | Previous with routed controllers | Current with routed controllers |
|---|---:|---:|---:|---:|
| Enclosing rectangle | 7,168,728 | 7,015,788 | 7,168,728 | 7,015,788 |
| Occupied | 3,898,423 | 3,816,788 | 3,845,698 | 3,769,827 |
| Gaps inside logic | 2,372,115 | 2,316,418 | 2,357,141 | 2,297,624 |
| Gaps between logic components | 582,266 | 603,315 | 649,965 | 669,070 |
| Device and approach clearances | 315,924 | 279,267 | 315,924 | 279,267 |
| Total unoccupied | 3,270,305 | 3,199,000 | 3,323,030 | 3,245,961 |
| Inter-module wire steps | 26,013,247 | 25,745,583 | 24,233,795 | 23,485,809 |
| Wire chunks | 290,924 | 292,378 | 255,122 | 263,291 |
| Wire chunks added to logic | 136,308 | 141,642 | 123,034 | 134,093 |
| Wire chunks outside component outlines | 25,991 | 30,577 | 31,372 | 38,382 |
| Device wire chunks added | 26,565 | 24,878 | 26,565 | 24,878 |

The projection with measured controllers uses 747,986 fewer horizontal
wire steps and 59,517 fewer empty positions inside logic. Its inter-module
wires touch 8,169 additional chunks. The model charges the processor
for the bank and a complete 1,201-path harness. It estimates the other
contacts and uses approximate port positions. The [processor data](OPTIMIZATION.md#processor-connections)
show why these approximations differ from physical layouts.

## Placement and timing

The four bank columns hold 30, 30, 30 and 16 banks respectively.
The last four flash banks share the third column with 26 RAM banks.
The fourth column contains two cache, six RAM and eight VRAM banks.
Three-block staggered cells and shorter return lines reduce the fixed
device footprint from 28,725 to 23,323 occupied chunks. The generator
checks the stair from every east- or west-facing console outlet against
the storage height. The default planning phase leaves clearance over
the VRAM bank without moving the keyboard or screen.

The [device fixture](evidence/controller-routes.json) binds all 1,948
external signals to 2,177 device contacts, including 1,504 direct columns.
It checks 23 delay-matched groups. The longest device wire falls from
595 to 577 ticks and wire steps from 6,511,175 to 6,095,551. The fixture
uses a solid logic envelope and zero internal shell delay.

| Isolated adapter | X × Z chunks | Occupied | Circuit blocks | Wiring and ports | Register minimum | Bank fixture minimum |
|---|---:|---:|---:|---:|---:|---:|
| Cache | 36 × 7 | 251 | 118,966 | 108,186 | 269 ticks | 3,205 ticks |
| RAM | 52 × 9 | 430 | 176,226 | 162,596 | 507 ticks | 3,628 ticks |
| Flash | 46 × 12 | 468 | 200,888 | 187,114 | 397 ticks | 3,606 ticks |
| VRAM | 48 × 10 | 456 | 163,899 | 150,996 | 349 ticks | 3,269 ticks |

These values cover registered controller logic and a conservative
address, read and write window for the attached banks. Complete clock
selection also depends on CPU, GPU, data transfers, capture feedback,
display and STEP timing. [Clock selection](PERFORMANCE.md) explains
how those limits are checked.

## Component breakdown in the planning model

The main model keeps the same operator-density assumptions for every
logic component. The table above gives the separate, routed controller
measurements. Components, vertical tiers and crossing wires overlap.
The totals count each X/Z position once.

| Group | Component | X × Z in chunks | Occupied | Basis |
|---|---|---:|---:|---|
| Processing and display | CPU and shared hash engine | 2,964 × 865 | 1,546,072 | Model |
| Processing and display | GPU | 2,744 × 800 | 1,325,301 | Model |
| Processing and display | Display bridge | 578 × 169 | 58,764 | Model |
| Processing and display | Clock controller | 1,276 × 137 | 17,585 | Clock allowance |
| Input | Input queue | 1,238 × 361 | 269,852 | Model |
| Input | Input capture | 1,223 × 357 | 263,204 | Model |
| Input | Control sampler | 58 × 30 | 951 | Model |
| Input | Input latches | 1 × 1 | 1 | Aligned template |
| Memory controllers | Cache controller | 167 × 86 | 7,846 | Model |
| Memory controllers | RAM controller | 196 × 101 | 10,737 | Model |
| Memory controllers | VRAM controller | 179 × 92 | 8,989 | Model |
| Memory controllers | Flash controller | 214 × 110 | 12,824 | Model |
| Private storage | CPU call stack | 14 × 98 | 1,368 | Aligned template |
| Private storage | CPU data stack | 14 × 98 | 1,368 | Aligned template |
| Private storage | GPU queue bank 1 | 14 × 98 | 1,368 | Aligned template |
| Private storage | GPU queue bank 2 | 14 × 98 | 1,368 | Aligned template |
| Private storage | GPU queue bank 3 | 14 × 98 | 1,368 | Aligned template |
| Private storage | GPU queue bank 4 | 14 × 98 | 1,368 | Aligned template |
| Storage and devices | 128 KiB RAM | 387 × 31 | 11,570 | Geometry |
| Storage and devices | 256 KiB flash | 388 × 42 | 16,197 | Geometry |
| Storage and devices | 8 KiB cache | 386 × 16 | 6,170 | Geometry |
| Storage and devices | 32 KiB VRAM | 386 × 14 | 5,399 | Geometry |
| Storage and devices | 320 × 180 screen | 84 × 2 | 108 | Geometry |
| Storage and devices | Keyboard and controller | 14 × 9 | 47 | Geometry |
| Storage and devices | Debug lamps | 9 × 1 | 9 | Geometry |
| Storage and devices | Oscillator | 7 × 4 | 17 | Geometry |
| Connections | Connecting logic | 777 × 227 | 106,370 | Model |
| Connections | Between hardware modules | 1,861 × 1,460 | 292,378 | Model |
| Connections | To fixed devices | 509 × 161 | 43,115 | Connector fixture |
| Combined footprints | Cache, RAM and VRAM together | 387 × 31 | 11,956 | Geometry |
| Combined footprints | All four memory fabrics | 389 × 60 | 23,142 | Geometry |
| Combined footprints | All fixed devices | 389 × 107 | 23,323 | Geometry |
| Combined footprints | Logic with internal routes | 2,964 × 2,256 | 3,767,051 | Model |
| Combined footprints | Whole PC | 2,964 × 2,367 | 3,816,788 | Model |

## Measured circuits

The [13 examples](evidence/native-layouts.json) compare physical
layouts of identical maps. All 766 registers survive. Summing the
selected examples gives **1,324 occupied chunks**, down from 1,756.
Circuit blocks fell from 664,344 to 563,799. Wiring and port blocks
fell from 569,738 to 470,324. Empty positions inside the individual
envelopes fell from 103 to 95.

The interpreted MCHPRS engine checked **716 cases across 34 layouts**,
including every variable shift amount and 32-bit carry boundaries.
The probes allow long settling times. Minimum periods include the
pulse width of each register. They apply only to the tested circuits.

| Registered circuit | Occupied chunks | Wire and port blocks | Minimum period, ticks | Selected |
|---|---:|---:|---:|---|
| `add16` | 139 → 113 | 50,706 → 39,090 | 283 → 234 | local |
| `add32` | 253 → 212 | 125,088 → 102,930 | 385 → 340 | local |
| `add8` | 82 → 65 | 19,070 → 13,036 | 178 → 135 | local |
| `combined8` | 65 → 51 | 7,502 → 5,818 | 53 → 42 | local |
| `enable32` | 115 → 85 | 15,300 → 6,980 | 39 → 24 | local |
| `maj16` | 86 → 62 | 26,364 → 21,856 | 64 → 53 | local |
| `pixel16` | 48 → 36 | 13,568 → 10,242 | 35 → 25 | local |
| `pixel32` | 77 → 51 | 27,618 → 19,856 | 43 → 25 | localized |
| `sel16` | 124 → 85 | 33,732 → 26,262 | 153 → 124 | localized |
| `select16` | 54 → 42 | 12,288 → 10,144 | 104 → 84 | localized |
| `shift16` | 191 → 158 | 61,020 → 54,106 | 219 → 194 | local |
| `shift32` | 441 → 308 | 169,950 → 153,594 | 432 → 410 | localized |
| `xor16` | 81 → 56 | 7,532 → 6,410 | 36 → 27 | local |

The [activity measurements](evidence/routing-activity.json) use identical
input transitions in the interpreted redstone engine. The eight-gate
example needed 584 scheduled ticks compared with 1,228. End-of-tick
state changes fell from 6,216 to 1,932. The five clock samples also
reduced both counts. These measurements exclude initialization and
intra-tick neighbor notifications.

For the same six eight-bit pixel updates, registered mask wiring reduced
scheduled events from 12,742 to 11,061 and end-of-tick changes from
44,928 to 39,250. The busiest tick grew from 198 to 224 changes.
The data do not determine the update rate of a loaded computer.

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

The first command reads the stored projection. The next three recompute
the model, isolated adapters and small registered examples. Set `SHAMA_MCHPRS_RUNNER` to the interpreted binary from
`tests/mchprs_runtime` for the electrical checks. The final command rebuilds the map, component CSV and comparison against the pinned
previous commit. It requires that commit in the local Git history.

```sh
python -m shamaos plan --chunks --manifest build/plan.json
python tools/estimate_chunks.py --register-bank --report docs/evidence/flash-chunk-estimate.json
python tools/measure_controller_routes.py --memory-options --report docs/evidence/controller-routes.json
python tools/compare_native_layouts.py --engine --report docs/evidence/native-layouts.json
python tools/compare_board.py
```

The model keeps 10,882 original FIFO cells per 10,409 weight units,
approximately 35 chunks per modeled controller cell and 45 for larger
logic. The three scenarios vary area, aspect ratio and available height.
They describe sensitivity to these assumptions. They are not guaranteed
bounds.

| Scenario | Relative logic area | X × Z in chunks | Occupied chunks |
|---|---:|---:|---:|
| Dense | 65% | 2,083 × 2,216 | 2,589,891 |
| Central | 100% | 2,964 × 2,367 | 3,816,788 |
| Spread | 140% | 3,908 × 2,494 | 5,290,476 |

The fixed devices and two stored clock templates alone require **39,719
occupied chunks** and at least **1,275 × 243 enclosing chunks** in the
balanced planning candidate. Full routing produces `wired-footprint.json`
and `wired-timing.json`. World construction and in-game acceptance remain
separate steps.
