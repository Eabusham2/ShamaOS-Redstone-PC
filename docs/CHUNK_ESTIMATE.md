# Whole computer size estimate

[Interactive map](evidence/chunk-map.html) · [All 34 rows as CSV](evidence/chunk-sizes.csv)

Download the HTML and open it locally to compare the layouts at the same
scale. Select any component for dimensions or search the table by name.

The current central estimate is **3,751 × 3,201 chunks** with **6.26 million
occupied horizontal chunks**. The enclosing rectangle is **41.0% smaller** than
the prior flash design at [e142f99](https://github.com/Eabusham2/ShamaOS-Redstone-PC/commit/e142f997a2546e13324461a794f40b6378d9581b).
Projected occupancy falls **26.6%**. The estimate keeps the earlier
logic density assumptions. It gives no additional discount for the
[smaller routed examples](#measured-circuits) below.

## Where the space goes

The model puts **77.7% of occupied chunks** in the CPU, SHA engine and GPU,
including their local wires. The GPU shares raster arithmetic and reads its
command tags in groups. The CPU loads the shared SHA schedule directly.
The two processors keep the full register, address, command and display
interfaces. See [the hardware changes](COMPACT_WIRING.md).

The model fits complete stacks into rows using real connectivity and
estimated pin positions. The current layout fits the width of the CPU
and routes 2,153 of 3,047 inter-component trunks between landing rows.
Turning the memory banks puts them behind the console. The planning model
includes 27 extra rows for their northern stair approaches.

| Rectangle breakdown | Horizontal chunk positions |
|---|---:|
| Component bodies and local wires, counting stacked tiers once | 5,962,149 |
| Additional positions used by inter-component wires | 209,372 |
| Fixed devices | 20,627 |
| Additional positions used by device wires | 64,891 |
| External contact strip allowance | 1,920 |
| **Estimated occupied positions** | **6,258,959** |
| Unoccupied inside component outlines | 4,348,638 |
| Unoccupied between component outlines | 867,877 |
| Unoccupied alongside the devices and their approach corridors | 531,477 |
| **Entire rectangle** | **12,006,951** |

Interior gaps are estimated from historical fill ratios. Their individual
locations are unknown. Some space is necessary for electrical isolation,
the steps above rising dust, clock matching, contact access and the
operator's view. A chunk with several active layers counts once.

## Comparable estimates

| Component | Previous X × Z | Current X × Z | Previous occupied | Current occupied | Reduction |
|---|---:|---:|---:|---:|---:|
| CPU and shared hash engine | 4,050 × 1,181 | 3,751 × 1,094 | 2,885,648 | 2,475,628 | 14.2% |
| GPU | 4,864 × 1,419 | 3,686 × 1,075 | 4,163,100 | 2,390,142 | 42.6% |
| Between hardware modules | 2,487 × 3,362 | 2,055 × 1,963 | 607,554 | 453,857 | 25.3% |
| To fixed devices | 480 × 675 | 480 × 402 | 85,315 | 69,711 | 18.3% |
| All fixed devices | 147 × 402 | 388 × 134 | 20,627 | 20,627 | 0.0% |
| Whole PC | 4,864 × 4,181 | 3,751 × 3,201 | 8,530,425 | 6,258,959 | 26.6% |

The model's signal paths between modules drop from 44,477,292 to
37,136,750 horizontal steps. The paths share positions with logic.
Their added footprint drops from 286,831 to 209,372 chunks.
The physical generator compares complete routed alternatives, including
register timing, before selecting a floorplan.

## Component breakdown

Model values are rounded to whole chunks for reproducibility. The clock
uses an allowance, and the private stores and input latches use aligned
templates. Geometry rows count fixed devices with local wiring. Components
and routes overlap, so the individual rows cannot be added together.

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
| Connections | Between hardware modules | 2,055 × 1,963 | 453,857 | Model |
| Connections | To fixed devices | 480 × 402 | 69,711 | Model |
| Combined footprints | Cache, RAM and VRAM together | 386 × 20 | 7,330 | Geometry |
| Combined footprints | All four memory fabrics | 388 × 58 | 20,446 | Geometry |
| Combined footprints | All fixed devices | 388 × 134 | 20,627 | Geometry |
| Combined footprints | Logic with internal routes | 3,751 × 3,036 | 6,171,521 | Model |
| Combined footprints | Whole PC | 3,751 × 3,201 | 6,258,959 | Model |

The CPU runs the supervisor, GUI, ShamaFS and assembler from the same
[flash image](FLASH_OS.md). They add no separate hardware rectangles. The
six private storage banks, the 18 hardware modules' case frames and the
colored supports remain in the generator. Actual frame placement and
final route extents depend on the selected physical layout.

## Measured circuits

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

Run these commands in the installed project. The first two produce
planning reports without mapping the computer. The third maps and routes
only the small examples above. All three leave the world untouched.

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
| Dense | 65% | 2,619 × 3,406 | 4,078,107 |
| Central | 100% | 3,751 × 3,201 | 6,258,959 |
| Spread | 140% | 4,962 × 3,354 | 8,665,696 |

Actual size can fall outside these scenarios. The fixed devices and the
two stored clock templates alone require at least 49,438 occupied chunks
and an enclosure at least 1,494 × 562 chunks at the default origin.
A complete connected placement produces `wired-footprint.json` and
`wired-timing.json`. In-game timing and a full boot remain unverified.
