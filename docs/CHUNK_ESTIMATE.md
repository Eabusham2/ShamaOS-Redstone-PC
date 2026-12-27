# Whole computer size estimate

[Interactive wiring map](evidence/chunk-map.html) · [All 34 rows as CSV](evidence/chunk-sizes.csv) · [Calculation and trials](evidence/flash-chunk-estimate.json)

The central estimate is **3,751 × 2,981 chunks**, with **6,183,886 occupied
horizontal chunks**. The computer loses 220 rows at its original width.
That removes **825,220 positions** from the rectangle. Every module keeps
its previous dimensions and capacity.

The map opens offline. Switch between the two layouts at the same scale
and toggle the projected inter-module wiring. A highlighted position counts
once even if separate wires cross there at different heights.

## Where the space went

The comparison starts at [228c173](https://github.com/Eabusham2/ShamaOS-Redstone-PC/commit/228c173f1fa2b2cb21f917d100bbc47b18e4c5a0).
Only the layout and wiring changed. The same processor, GPU and controller
sizes go into both forecasts.

| Planning metric | Previous | Current | Reduction |
|---|---:|---:|---:|
| Whole rectangle in chunks | 3,751 × 3,201 | 3,751 × 2,981 | 6.9% by area |
| Occupied chunks | 6,258,959 | 6,183,886 | 1.2% |
| Empty positions between modules | 867,877 | 652,430 | 24.8% |
| Wire length between modules in horizontal steps | 37,136,750 | 33,083,005 | 10.9% |
| Chunks touched by inter-module wires | 453,857 | 415,133 | 8.5% |
| Extra chunks beyond occupied logic | 209,372 | 182,845 | 12.7% |
| Wire chunks outside all module outlines | 22,718 | 8,455 | 62.8% |

The inter-module wires reach farther sideways. Their outer span changes
from **2,055 × 1,963** to **2,450 × 1,777** chunks. The new paths share
more space with the circuits below. The CPU still sets the width.
The largest share of occupied chunks remains inside the CPU with its hash
engine and the GPU, about 79% before adjusting for overlap.

One alternative kept the previous component positions and packed the
wires into 385,364 chunks. It needed 2,427,168 more horizontal wire steps
and 193 more rows than the selected layout. The generator weighs both
wire coverage and length along with the area of the whole assembly.

The CPU's connector side moves from 436 to 237 chunks behind the interface.
The GPU's moves from 1,961 to 1,768. The input queue sits above the low
counter. The video controller and four private GPU queue banks use the
space beside the tall reset wiring. The lowest layer stays above the grass.
See [the physical layout checks](COMPACT_WIRING.md#packing-the-connections).

The model now includes the external pin order and 96,052 extra horizontal
steps for the counter wires underneath the raised parts. Scoring the
previous placement with its original port order and this updated method
gives 476,155 wire chunks and 36,631,137 steps. The table above keeps
the figures previously published for that revision.

## Current rectangle

| Use of horizontal space | Chunk positions |
|---|---:|
| Component bodies and local wires, counting stacked tiers once | 5,948,349 |
| Additional inter-module wires | 182,845 |
| Fixed devices | 20,627 |
| Additional device wires | 30,569 |
| Contact strip allowance | 1,496 |
| **Occupied** | **6,183,886** |
| Gaps inside component outlines | 3,880,469 |
| Gaps between logic modules | 652,430 |
| Around devices and their connections | 464,946 |
| **Entire rectangle** | **11,181,731** |

The [device fixture](../tools/device_floorplan.py) routes the 1,919 real
device signals against a solid placeholder for the logic. It has 1,996
device contacts, 3,915 endpoints and zero missing shell bits. It uses
1,503 direct columns and matches 23 bus groups. It counts 46,598 wiring
chunks, including overlap with the regular devices. The earlier 69,711
was a contact-based forecast. Within the new fixture alone, tightening
matched rows cuts wiring from 49,757 to 46,598 chunks with identical
repeater totals at each receiver.

A second test adds simulated offsets between 0 and 1,750 ticks to the
shell pins. The 1,996 paths retain their matched arrivals after tightening.
[The route samples](evidence/wiring-comparison.json) include 23 directed
traces per test. A shared stair tip can be emitted twice as identical
dust and support. The footprint counts its position once.

The fixture assumes zero internal logic delay and contacts at Y291. A
complete board must still pass timing with its actual pins, including
memory, display and input timing. The occupied total conservatively
charges device wires outside the fixed devices even where they could
cross above logic. It excludes terrain, spawn area and save metadata.

## Component breakdown

The component rows overlap. Dimensions are X × Z in chunks. The clock
uses an allowance, the six private stores and input latches use aligned
templates, and fixed device counts come from the regular geometry.

| Group | Component | X × Z chunks | Occupied chunks | Basis |
|---|---|---:|---:|---|
| Processing and display | CPU and shared hash engine | 3,751 × 1,094 | 2,475,628 | Model |
| Processing and display | GPU | 3,686 × 1,075 | 2,390,142 | Model |
| Processing and display | Display bridge | 808 × 236 | 114,895 | Model |
| Processing and display | Clock controller | 1,495 × 429 | 30,000 | Clock allowance |
| Input | Input queue | 1,492 × 435 | 391,573 | Model |
| Input | Input capture | 1,395 × 407 | 342,203 | Model |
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
| Connections | Between hardware modules | 2,450 × 1,777 | 415,133 | Model |
| Connections | To fixed devices | 477 × 183 | 46,598 | Connector fixture |
| Combined footprints | Cache, RAM and VRAM together | 386 × 20 | 7,330 | Geometry |
| Combined footprints | All four memory fabrics | 388 × 58 | 20,446 | Geometry |
| Combined footprints | All fixed devices | 388 × 134 | 20,627 | Geometry |
| Combined footprints | Logic with internal routes | 3,751 × 2,843 | 6,131,194 | Model |
| Combined footprints | Whole PC | 3,751 × 2,981 | 6,183,886 | Model |

The CPU runs the supervisor, GUI, ShamaFS and assembler from the same
[flash image](FLASH_OS.md). They add no separate hardware rectangles. The
six private storage banks, the 18 hardware modules' case frames and the
colored supports remain in the generator. Actual frame placement and
final route extents depend on the selected physical layout.

## Measured circuits

The four-module, eight-register test now uses 70 chunks of inter-module
wiring inside a 39 × 18 enclosure. The earlier routed layout used 95
wiring chunks inside 42 × 19. Its required register interval falls from
514 to 499 redstone ticks. This test deliberately omits the board divider
and still rejects an unsafe fast input clock.

### Earlier gate comparisons

Each row starts from the same small RTL function for all three layouts.
The new wiring column uses the new placer with the prior data gates. The
last layout uses the compact gate set as well. Block and timing columns
compare the first and last layouts. Minimum register intervals come from
the static directed paths. The tests use Yosys 0.33 and no game engine.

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

Run these commands in the installed project. The first reads the saved
forecast only if its source and geometry digest still matches. The second
recomputes the planning model and routes the isolated device connections.
The third runs only the earlier small circuit examples. All three leave the
world untouched.

```sh
shamaos plan --chunks --manifest build/plan.json
python tools/estimate_chunks.py --report build/chunk-estimate.json
python tools/measure_density.py --report build/data-gate-sizing.json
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
| Dense | 65% | 2,619 × 3,379 | 4,002,392 |
| Central | 100% | 3,751 × 2,981 | 6,183,886 |
| Spread | 140% | 4,962 × 3,327 | 8,587,229 |

Actual size can fall outside these scenarios. The fixed devices and the
two stored clock templates alone require at least 49,438 occupied chunks
and an enclosure at least 1,494 × 562 chunks at the default origin.
A complete connected placement produces `wired-footprint.json` and
`wired-timing.json`. In-game timing and a full boot remain unverified.
