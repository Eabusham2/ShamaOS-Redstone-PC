# Whole computer size estimate

The compact flash design is estimated at **about 5,210 × 4,890 chunks**
with **about 11 million occupied horizontal chunks**. The enclosing
rectangle also includes gaps. A chunk containing several vertical layers
counts once. The production layout still has to pass routing and timing.
Only the resulting `wired-footprint.json` can establish the actual size.

The previous accelerator model at `7e3eae0` projected about 31 million
occupied chunks in a 20,300 × 4,500 envelope. The new projection is about
**64% lower in occupied chunks** and **72% smaller in enclosing area**.
Depth increases while width decreases. These percentages combine the
software migration, CPU and GPU changes and the new layout search.

## Component breakdown

Model rows show the calculation to whole chunks for reproducibility.
They are approximate. The six private banks and the latch use aligned
templates. The clock uses an allowance for the clock island. Geometry
rows count the fixed device footprints, including local wiring. Internal
and external routes overlap other components, so adding these rows would
overcount the machine.

| Group | Component | X × Z chunks | Occupied chunks | Basis |
|---|---|---:|---:|---|
| Processing and display | CPU and shared hash engine | 5,212 × 1,520 | 4,779,305 | Model |
| Processing and display | GPU | 4,864 × 1,419 | 4,163,100 | Model |
| Processing and display | Display bridge | 1,401 × 409 | 345,605 | Model |
| Processing and display | Clock controller | 1,495 × 429 | 30,000 | Clock allowance |
| Input | Input queue | 1,663 × 485 | 486,481 | Model |
| Input | Input capture | 1,562 × 456 | 429,502 | Model |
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
| Storage and devices | 96 KiB RAM | 18 × 386 | 6,558 | Geometry |
| Storage and devices | 200 KiB flash | 37 × 387 | 13,116 | Geometry |
| Storage and devices | 4 KiB cache | 20 × 386 | 7,328 | Geometry |
| Storage and devices | 16 KiB VRAM | 19 × 386 | 6,943 | Geometry |
| Storage and devices | 320 × 180 screen | 84 × 2 | 108 | Geometry |
| Storage and devices | Keyboard and controller | 14 × 9 | 47 | Geometry |
| Storage and devices | Debug lamps | 9 × 1 | 9 | Geometry |
| Storage and devices | Oscillator | 7 × 4 | 17 | Geometry |
| Connections | Connecting logic | 846 × 247 | 125,866 | Model |
| Connections | Between hardware modules | 3,211 × 4,025 | 967,247 | Model |
| Connections | To fixed devices | 480 × 675 | 85,315 | Model |
| Combined footprints | Cache, RAM and VRAM together | 20 × 386 | 7,330 | Geometry |
| Combined footprints | All four memory fabrics | 58 × 388 | 20,446 | Geometry |
| Combined footprints | All fixed devices | 147 × 402 | 20,627 | Geometry |
| Combined footprints | Logic with internal routes | 5,212 × 4,488 | 10,934,967 | Model |
| Combined footprints | Whole PC | 5,212 × 4,894 | 11,033,367 | Model |

Boot and lifecycle services, GUI routines, ShamaFS and the assembler are
programs within [the same flash system file](FLASH_OS.md). They require
no additional hardware footprints. The assembler uses the RAM under cache
in place of two private banks. All 18 hardware modules retain the casing
and support color pass.

## How to reproduce the estimate

Install the project and Yosys 0.33, then run the following from the
checkout. The first command reports the fixed devices. The second reads
the full source hierarchy and computes the whole-machine estimate. Both
stop before technology mapping, physical placement and world generation.

```sh
shamaos plan --chunks --manifest build/plan.json
python tools/estimate_chunks.py --report build/chunk-estimate.json
```

The [recorded JSON](evidence/flash-chunk-estimate.json) includes the RTL
source digest, hardware inventory, operator weights, layouts and assumptions.
The [estimator](../tools/estimate_chunks.py) counts variable operand bits and
estimates the relative costs of switches, registers, arithmetic and memories.
It normalizes those costs to the earlier 10,882-cell input FIFO measurement.
It uses about 35 occupied chunks per modeled controller cell and about 45
per larger logic cell, based on earlier isolated layout trials. The actual
CPU and GPU can map very differently. In particular, later gate optimization
may simplify constant inputs and wide selection networks.

The estimator uses the generator's owner ordering and vertical stacker,
then fits the stacks around bus connections. It assumes central contact
strips and four-block pitch, unions estimated route rows, discounts overlaps
using assumed logic density, and includes the 1,919 external connections.
It assumes this candidate will pass physical checks. In the real generator,
a longer critical path or an increase in occupied chunks can disqualify it.

| Scenario | Assumption about logic area | Enclosing X × Z chunks | Occupied chunks |
|---|---:|---:|---:|
| Dense | 65% | 5,134 × 3,568 | 7.00 million |
| Central | 100% | 5,212 × 4,894 | 11.03 million |
| Spread | 140% | 6,894 × 5,527 | 15.23 million |

The scenarios also vary aspect ratio and height. They illustrate sensitivity
to the assumptions. Actual placement may fall outside this range.

## Routed comparison on a small circuit

The [four-component regression](../tests/test_shell_placement.py) routes
the same eight registers and checks every clock arrival. With 110 extra
blocks of initial spacing per component, the new trial reduces occupied
chunks from 1,020 to 913 and wire placements from 46,280 to 34,832.
The calculated minimum register period falls from 591 to 561 ticks.
With the original spacing, the trial would increase occupancy from 856 to
913 despite using less wire, so the generator rejects it. These checks
exercise the choice between layouts. They do not measure the full PC.
