# Whole computer size estimate

[Interactive map](evidence/chunk-map.html) · [All 34 component and total rows](evidence/chunk-sizes.csv) · [Planning inputs and trials](evidence/flash-chunk-estimate.json)

The central estimate is **3,431 × 2,731 chunks**, or approximately
**54,896 × 43,696 blocks** horizontally. The model projects **5,133,717
occupied chunks**. Compared with [4d05d23](https://github.com/Eabusham2/ShamaOS-Redstone-PC/commit/4d05d233fef8b519ba41ba5afde83e744b5d627c),
the enclosing rectangle loses **320 columns and 250 rows**. That saves
**1,811,670** positions inside the rectangle and **1,050,169** occupied
positions. Both layouts use the same density and height assumptions.

The map works offline. Switch between the two estimates at the same scale
and toggle the wiring layer. The red overlay counts a chunk once even
where several wires cross at different heights. The component list includes
the fixed devices and the overlapping totals.

## Where the space went

| Planning metric | Previous | Current | Change |
|---|---:|---:|---:|
| Whole rectangle in chunks | 3,751 × 2,981 | 3,431 × 2,731 | −16.2% by area |
| Occupied chunks | 6,183,886 | 5,133,717 | −17.0% |
| CPU including SHA | 2,475,628 | 2,071,976 | −16.3% |
| GPU | 2,390,142 | 1,769,301 | −26.0% |
| Input queue | 391,573 | 377,664 | −3.6% |
| Empty positions between modules | 652,430 | 604,389 | −7.4% |
| Inter-module wire length in horizontal steps | 33,083,005 | 32,423,324 | −2.0% |
| Chunks touched by inter-module wires | 415,133 | 384,325 | −7.4% |
| Extra chunks beyond occupied logic | 182,845 | 171,058 | −6.4% |
| Wire chunks outside all module outlines | 8,455 | 9,865 | +16.7% |

The CPU still sets the width. It and the GPU account for about 75% of
the estimated occupied chunks before accounting for overlaps. The
[logic changes](COMPACT_WIRING.md#processor-and-input-compaction)
reduce both circuits. Several gate shapes and their local wiring also
became smaller. The model gives no additional discount for the small
circuit measurements below.

The GPU moves 100 chunks closer to the front. The CPU stays 237 chunks
behind the interface. The input queue fits over the counter with the
VRAM controller and the four GPU queue banks alongside it. The inter-module
wiring spans **2,426 × 1,677** chunks, down from 2,450 × 1,777. Its paths
cover 30,808 fewer chunks overall, although 1,410 more lie outside the
new, smaller module outlines. The model includes the same 96,052 steps
for the counter leads in both layouts.

## Current rectangle

| Use of horizontal space | Chunk positions |
|---|---:|
| Component bodies and local wires, counting stacked tiers once | 4,909,967 |
| Additional inter-module wires | 171,058 |
| Fixed devices | 20,627 |
| Additional device wires | 30,569 |
| Contact strip allowance | 1,496 |
| **Occupied** | **5,133,717** |
| Gaps inside component outlines | 3,211,169 |
| Gaps between logic modules | 604,389 |
| Around devices and their connections | 420,786 |
| **Whole rectangle** | **9,370,061** |

The [device fixture](../tools/device_floorplan.py) routes the 1,919 real
device signals against a solid placeholder for the logic. It has 1,996
device contacts, 3,915 endpoints and zero missing shell bits. It uses
1,503 direct columns and matches 23 bus groups. It counts 46,598 wiring
chunks, including overlap with the regular devices. The older 69,711 figure
was a contact-based forecast. Within the isolated test, tightening
matched rows cuts wiring from 49,757 to 46,598 chunks with identical
repeater totals at each receiver.

An earlier test added simulated offsets between 0 and 1,750 ticks to the
shell pins. The 1,996 paths retained their matched arrivals after tightening.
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
| Processing and display | CPU and shared hash engine | 3,431 × 1,001 | 2,071,976 | Model |
| Processing and display | GPU | 3,171 × 925 | 1,769,301 | Model |
| Processing and display | Display bridge | 808 × 236 | 114,895 | Model |
| Processing and display | Clock controller | 1,495 × 429 | 30,000 | Clock allowance |
| Input | Input queue | 1,465 × 427 | 377,664 | Model |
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
| Connections | Between hardware modules | 2,426 × 1,677 | 384,325 | Model |
| Connections | To fixed devices | 477 × 183 | 46,598 | Connector fixture |
| Combined footprints | Cache, RAM and VRAM together | 386 × 20 | 7,330 | Geometry |
| Combined footprints | All four memory fabrics | 388 × 58 | 20,446 | Geometry |
| Combined footprints | All fixed devices | 388 × 134 | 20,627 | Geometry |
| Combined footprints | Logic with internal routes | 3,431 × 2,593 | 5,081,025 | Model |
| Combined footprints | Whole PC | 3,431 × 2,731 | 5,133,717 | Model |

The CPU runs the supervisor, GUI, ShamaFS and assembler from the same
[flash image](FLASH_OS.md). They add no separate hardware rectangles. The
six private storage banks, the 18 hardware modules' case frames and the
colored supports remain in the generator. Actual frame placement and
final route extents depend on the selected physical layout.

## Measured circuits

The two placers received identical ABC data maps. Across ten independent
circuits, occupied chunks fell from **2,915 to 950** and unique blocks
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

To repeat the ten paired tests with Yosys 0.33, unpack the previous sources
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
| Dense | 65% | 2,455 × 3,146 | 3,314,978 |
| Central | 100% | 3,431 × 2,731 | 5,133,717 |
| Spread | 140% | 4,828 × 3,060 | 7,145,176 |

Actual size can fall outside these scenarios. The fixed devices and the
two stored clock templates alone require at least 49,438 occupied chunks
and an enclosure at least 1,494 × 562 chunks at the default origin.
A complete connected placement produces `wired-footprint.json` and
`wired-timing.json`. In-game timing and a full boot remain unverified.
