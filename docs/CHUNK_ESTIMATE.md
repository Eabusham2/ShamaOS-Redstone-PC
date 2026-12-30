# ShamaOS footprint and placement

[Interactive map](evidence/chunk-map.html) · [34 sizes](evidence/chunk-sizes.csv) · [Planning model](evidence/flash-chunk-estimate.json) · [Controller routes](evidence/controller-routes.json) · [Optimization guide](OPTIMIZATION.md)

The projected computer spans **2,969 × 2,382 chunks**, or 47,504 × 38,112
blocks in X and Z. The [previous design](https://github.com/Eabusham2/ShamaOS-Redstone-PC/blob/e8b133fe7c854ac75d2e7bce4aa89cf6f9cfb2e2/docs/CHUNK_ESTIMATE.md)
spanned 2,982 × 2,404. Both have 424 KiB of primary memory. The rectangle
shrinks by **96,570 chunk positions**. The complete PC has not been placed.

Using the four independently routed controller shapes, the projected
occupancy falls from **3,845,698 to 3,811,615 chunks**. The remaining
logic still uses estimated dimensions and pin positions. The direct
density model, which also estimates the controller shapes, puts the
current total at **3,866,065 chunks**. Compare like columns below.

## Where the space went

| Horizontal measure | Previous model | Current model | Previous with routed controllers | Current with routed controllers |
|---|---:|---:|---:|---:|
| Enclosing rectangle | 7,168,728 | 7,072,158 | 7,168,728 | 7,072,158 |
| Occupied | 3,898,423 | 3,866,065 | 3,845,698 | 3,811,615 |
| Gaps inside logic | 2,372,115 | 2,349,528 | 2,357,141 | 2,336,398 |
| Gaps between logic components | 582,266 | 576,743 | 649,965 | 644,323 |
| Device and approach clearances | 315,924 | 279,822 | 315,924 | 279,822 |
| Total unoccupied | 3,270,305 | 3,206,093 | 3,323,030 | 3,260,543 |
| Inter-module wire steps | 26,013,247 | 25,587,656 | 24,233,795 | 23,723,877 |
| Wire chunks | 290,924 | 291,777 | 255,122 | 252,488 |
| Wire chunks added to logic | 136,308 | 139,264 | 123,034 | 124,148 |
| Wire chunks outside component outlines | 25,991 | 28,278 | 31,372 | 33,682 |
| Device wire chunks added | 26,565 | 24,878 | 26,565 | 24,878 |

In the controller-based calculation, 46.1% of the rectangle remains
empty. Gaps inside logic fell by 20,743 chunks. The new wiring uses
509,918 fewer horizontal steps and touches 2,634 fewer chunks overall.
It adds 1,114 more positions outside the occupied circuit bodies because
its overlap with those bodies is smaller. Electrical isolation and rising
wires require some of the open space.

The CPU and integrated SHA shrink by 13,890 occupied positions in this
model. The packed GPU grows by 41,121 as it gains parallel drawing and
word-level update logic. Input capture, the queue, bridge, banks, clock
and device wiring account for most of the savings. The complete generator
compares both CPU/GPU schedules against their actual surrounding routes
before it can select a winner.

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
| Cache | 36 × 7 | 251 | 118,966 | 108,186 | 269 ticks | 53,380 ticks |
| RAM | 52 × 9 | 430 | 176,226 | 162,596 | 507 ticks | 55,695 ticks |
| Flash | 46 × 12 | 468 | 200,888 | 187,114 | 397 ticks | 55,884 ticks |
| VRAM | 48 × 10 | 456 | 163,899 | 150,996 | 349 ticks | 53,699 ticks |

These values cover registered controller logic and a conservative
address, read and write window for the attached banks. Complete clock
selection also depends on CPU, GPU, data transfers, capture feedback,
display and STEP timing. [Clock selection](PERFORMANCE.md) explains
how those limits are checked.

## Component breakdown

The main model keeps the same operator-density assumptions for every
logic component. The table above gives the separate, routed controller
measurements. Components, vertical tiers and crossing wires overlap.
The totals count each X/Z position once.

| Group | Component | X × Z in chunks | Occupied | Basis |
|---|---|---:|---:|---|
| Processing and display | CPU and shared hash engine | 2,969 × 866 | 1,551,223 | Model |
| Processing and display | GPU | 2,792 × 814 | 1,371,837 | Model |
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
| Connections | Between hardware modules | 1,889 × 1,459 | 291,777 | Model |
| Connections | To fixed devices | 509 × 161 | 43,115 | Connector fixture |
| Combined footprints | Cache, RAM and VRAM together | 387 × 31 | 11,956 | Geometry |
| Combined footprints | All four memory fabrics | 389 × 60 | 23,142 | Geometry |
| Combined footprints | All fixed devices | 389 × 107 | 23,323 | Geometry |
| Combined footprints | Logic with internal routes | 2,969 × 2,271 | 3,816,328 | Model |
| Combined footprints | Whole PC | 2,969 × 2,382 | 3,866,065 | Model |

## Measured circuits

The [13 examples](evidence/native-layouts.json) compare two layouts
of the same mapped circuits. All 766 registers survive. The selected
circuits occupy **1,580 chunks**, down from 1,756. They use 630,592
blocks instead of 664,344. Wiring and port blocks fell from 569,738 to
535,602. The sum of unoccupied positions inside their envelopes rose
from 103 to 116. The 32-bit adder accounts for 12 of the additional
positions, where shorter wiring left its outer dimensions unchanged.

The interpreted MCHPRS engine checked 544 input cases across all 26
physical layouts, including every variable shift amount and 32-bit carry
boundaries. The checks allowed long settling times. The minimum periods
below come from static timing including the minimum pulse width of each
register. These isolated results do not establish whole-machine timing.

| Registered circuit | Occupied chunks | Wire and port blocks | Minimum period, ticks | Selected |
|---|---:|---:|---:|---|
| `add16` | 139 → 139 | 50,706 → 48,634 | 283 → 278 | local |
| `add32` | 253 → 241 | 125,088 → 120,874 | 385 → 374 | local |
| `add8` | 82 → 82 | 19,070 → 18,202 | 178 → 175 | local |
| `combined8` | 65 → 65 | 7,502 → 7,430 | 53 → 53 | local |
| `enable32` | 115 → 86 | 15,300 → 6,980 | 39 → 24 | local |
| `maj16` | 86 → 62 | 26,364 → 22,048 | 64 → 53 | local |
| `pixel16` | 48 → 48 | 13,568 → 13,440 | 35 → 34 | local |
| `pixel32` | 77 → 77 | 27,618 → 27,618 | 43 → 43 | dense |
| `sel16` | 124 → 123 | 33,732 → 33,376 | 153 → 152 | local |
| `select16` | 54 → 54 | 12,288 → 12,288 | 104 → 104 | dense |
| `shift16` | 191 → 159 | 61,020 → 57,742 | 219 → 207 | local |
| `shift32` | 441 → 363 | 169,950 → 159,438 | 432 → 428 | local |
| `xor16` | 81 → 81 | 7,532 → 7,532 | 36 → 36 | dense |

The [activity measurements](evidence/routing-activity.json) use identical
input transitions in the interpreted redstone engine. The eight-gate
example needed 584 scheduled ticks compared with 1,228. End-of-tick
state changes fell from 6,216 to 1,932. The five clock samples also
reduced both counts. These measurements exclude initialization and
intra-tick neighbor notifications.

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
python tools/estimate_chunks.py --report docs/evidence/flash-chunk-estimate.json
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
| Dense | 65% | 2,073 × 2,231 | 2,529,716 |
| Central | 100% | 2,969 × 2,382 | 3,866,065 |
| Spread | 140% | 3,928 × 2,513 | 5,387,863 |

The fixed devices and two stored clock templates alone require **39,719
occupied chunks** and at least **1,275 × 243 enclosing chunks** in the
balanced planning candidate. Full routing produces `wired-footprint.json`
and `wired-timing.json`. World construction and in-game acceptance remain
separate steps.
