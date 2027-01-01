# ShamaOS generator optimization

[Connected board](evidence/connected-board.html) · [Component sizes](evidence/connected-sizes.csv) · [Before and after](evidence/connected-current.md) · [Speed calculator](evidence/performance.html)

The default generator now searches for a compact, fast implementation.
It compares two CPU/GPU schedules, native gate and register layouts, clock
corridors, memory geometries, and connected motherboard routes. A result
needs physical routing and timing checks before it can replace the reference.
The [routed comparison](evidence/connected-current.md) covers processor
placements, all device contacts, wiring and static clock constraints.
Isolated signal replays and RTL application runs provide additional checks.
A complete in-game boot and sustained whole-machine speed remain unverified.

## Design basis

[Measurements of IRIS and AMOGUS](REFERENCE_LAYOUTS.md) illustrate how
their repeated vertical columns and shared control rows informed this
generator. Their clock rates and capabilities are specific to those machines.

| Source | What ShamaOS uses or tests |
|---|---|
| [CHUNGUS 2](https://github.com/sammyuri/chungus-2-assembler) | Overlapping stages, automatic caches, control terms shared by several instructions, stable flag and counted-loop prediction, independent returns. |
| [MattBatWings and BatPU-2](https://github.com/mattbatwings/BatPU-2) | Reusable arithmetic slices, carry cancellation, isolated register taps, vertical arrays, local decode and shared buses. |
| [Minecraft in Minecraft](https://www.youtube.com/watch?v=-BP7DhHTU-I) | A separate graphics pipeline with private command storage, accelerated rendering and local scanout. |
| [CraftGPT](https://github.com/sammyuri/craftgpt) | Generated repetitive structures, height-aware packing, specialized immutable storage experiments. |
| [Redstone computer lessons](https://www.youtube.com/playlist?list=PL5LiOvrbVo8nPTtdXAdSmDWzu85zzdgRT) and [logic demonstration](https://www.youtube.com/watch?v=jTZaUz8bYW8) | Parallel decode, signal strength storage trials, nearby latches, real input pulses and short feedback paths. |
| MIPS pipeline techniques | Forwarding, interlocks, speculative fetch, branch recovery and memory locality. ShamaOS keeps its own instruction encoding. |

## What the generator can select

### Connected alternatives

The same lowered design can use different connector positions, vertical
storage arrangements, input orientation and clock settings. The eleven
[prewired circuits](../src/shamaos/hardware/data/wired/index.json) contain
the mapped gate connectivity, placement and physical route instructions.
The library compares the mapper output and recipe, then reconstructs and
audits the full hierarchy. A mismatch cannot authorize a different circuit.
The selected design is routed again at generation time.

The [processor history](evidence/processor-layouts.csv) separates the
effects of aligning pins, moving crossings and removing excess space around
inclines. In the earlier interior-row pass 24,901 CPU and 16,401 GPU internal links
became shorter. No data link grew. Rematching added delay on 16 local CPU
clock branches and 12 GPU branches while reducing each processor's common
arrival time. See the [per-processor checks](evidence/interior-rows.json).

A new orientation turns the queue and capture arrays so their narrow edges
face the CPU. The generator rotates dust connections, repeaters and torches
with the individual contacts. The cache and RAM sit along the CPU edge.
The VRAM and command banks sit by the GPU. Matched local buses cross
the processor leads on separate levels. Each driver keeps its own receiving pin. The router can
join opposite ends of one signal in a single column and turn the last climb
toward the receiver, provided the shift stays inside the prior wiring
footprint and every changed path retains or improves its delay.

### Repeated circuits and short connections

The [processor groups](evidence/processor-tiers.json) interleave compatible
circuits and retain every mapped endpoint. Their initial rearrangement
moved some individual transfers farther from their destination. The
[subsequent bus pass](evidence/processor-buses.json) replaced 8,289
long connections with three-block high local crossings. It shortened
19,916 directed paths and preserved the other 55,681. All CPU and GPU
registers retain their matched clocks.

The [16-entry input FIFO](FIFO_ROWS.md) and
[32-slot capture matrix](evidence/capture-matrix-qualification.json)
have independent layouts. The matrix repeats 26 payload slices with
seven levels of control. The [control shelves](../src/shamaos/hardware/clock_shelves.py)
put reset, startup and STEP circuitry below the two columns of timer bits.
The readout at the register file gives the router back the former 512 long
indicator lines. It still connects all 352 Q taps consumed outside the bank.

### CPU, SHA and registers

The reference path and the balanced path share the four-stage 32-bit
[CPU](CPU.md). They use 16 architectural registers with three concurrent
reads and hardwired R0. The balanced path forwards pending scalar values
at the read masks, predicts using stable flags, bypasses return address
setup when the stack is ready, and handles dependent loops without adding
an instruction. The architectural register supplies the hardware loop
count. The predictor checks for the final iteration of an INC, DEC, SUB,
SUBI, SUBIS or CMP loop. It reads the arithmetic inputs before the shared
hash comparison mux, keeping the memory response off the request path. Both instructions retire,
and trap, hold and branch recovery continue to work. With four wait clocks,
the dependent arithmetic test went from 611 to 420 clocks.

The CPU shares an adder for mutually exclusive work, keeps the integer
and Boolean results close to writeback and uses one integrated compression
engine. Fixed rotations use bit connections. The balanced engine groups
carry-save terms by neighboring lanes. A [registered sample](evidence/sha-lanes.json)
went from 156 to 119 chunks, 35,476 to 30,948 blocks and 179 to 157 ticks.
The alternate rotation selector increased both occupancy and delay, so
the balanced path keeps the existing selector.

The [gate mapper](../src/shamaos/compact_data.py) tries prewired reductions,
carry joins and compound Boolean gates on private networks. It checks
each changed truth table, pin delay, fanout, constant, direction and public
boundary. Both native choices start from the same ABC mapping. The extra
folding pass removed 32 CPU and 82 GPU cells in the [balanced maps](evidence/processor-folds.json).
All registers remained. One carry probe used more wiring even though it
needed fewer gates. Both maps remain available for a physical comparison.

The [register pair router](../src/shamaos/hardware/register_pair.py) brings
Q back behind its selector while retaining the independent output. Busy Q
nets can use only the short forward path. Existing MUX, NMUX, AO21, AO22
and lowered enable circuits keep their original gate identities. These
placements have their own physical counts, direction checks and checkpoint
replay. A 32-bit enabled row uses 85 occupied chunks and 6,980 wire and
port blocks, compared with 115 chunks and 15,300 blocks. Its minimum
period is 24 ticks including the register pulse floor.

### Graphics and controls

The [GPU](GPU.md) consumes a 256-command queue independently of CPU
execution. Six-word drawing requests can be submitted from shared RAM.
The four private banks keep pending commands available without competing
for the CPU's application memory. The packed implementation combines
adjacent updates, uses glyph-row masks for both fonts, splits at word
boundaries, clips sprites and lines, and shares coordinate calculations.
The copier records changed words separately for the first two affected
rows and shares a column mask across subsequent changed rows. It can
recopy a clean word on a later changed row but cannot omit a change. The bridge receives scanout row and column coordinates
directly. It retains the full 510 panel connections, independent lamp
latches and stable double-buffer output.

The [input bank](CONTROLS.md) stores simultaneous presses across
27 isolated planes, including reset. Its 1,566 blocks fit in an
8 × 80 × 8 envelope. The capture reader uses local reductions and
the event queue computes admission at the same time as acknowledgment.
The tests exercise held and released keys, simultaneous inputs, Shift,
overflow, urgent eviction and repeated acknowledgments. The keyboard,
controller, Pause, STEP, reset, power and Turbo controls remain accessible.

### Storage and locality

The [memory](MEMORY.md) search compares the original four-block bit pitch
with staggered three-block cells using one, 16 or 32 decoder branches.
The branched versions isolate low-address switching behind a selected
high-address group. All keep direct access and use shared local read,
write and return lines. A two-block trial electrically activated a neighbor
and is excluded. The generator reconnects the two CPU stacks and four GPU
command banks as well as the 106 main banks. The console and display stay
fixed. The staggered geometry leaves room for the northbound control
stairs over VRAM.

The automatic instruction and data caches are independent of the 8 KiB
executable store. Stores, changes of address space, FENCE and CFLUSH
maintain coherence. The optional paired transfers and replacement policy
are documented in [CPU cache trials](CPU.md#automatic-caches).
The [memory columns](COLUMN_MEMORY.md) share row decoding across layers
while keeping each write enable independent. The GPU queue, VRAM adapter,
processor stacks and clock controller are placed with the rest of the board. It scores the actual pin spans of CPU and cache,
the integrated SHA, the GPU and display bridge, and all controller links.

### Wiring, height and clock

The native layout trials mirror cells, reorder electrically equivalent
pins, line up single-destination chains, and route short turns directly.
The template library also supports quarter turns. A gate row uses only
orientations with accessible terminals. Narrow tiers slide into spaces
beside or beneath wider tiers. The motherboard search uses up to eight
conservative height bands per sealed component. It moves entire circuits,
preserves bus indices, and rechecks original pin access, supports and
electrical clearance. The final color and glass passes keep the circuit
blocks and the open display face intact.

The final pass places ordinary data trunks on both sides of an already
clock-matched branch layer. Local circuits leave three blocks between the
wire and the highest gate so torches cannot power a support from below.
A [16-bit registered shifter](../tests/test_parent_trunks.py) checks
all shift amounts and replays the physical contacts. The 32-bit shifter
drops from 441 to 308 chunks, and its static minimum period falls from
432 to 410 ticks. A 233-chunk 32-bit adder trial took 441 ticks. The
selected 212-chunk version needs 340 ticks.

Long motherboard buses can use an additional X plane four blocks below the Z
branches. Explicit descending stairs have a flat lower contact. Clock,
STEP, reset and input handshakes keep their existing routes. On a 16-line
[fixture](../tests/test_layered_trunks.py), both three- and four-block
grids matched every predicted edge. The generator also checks the new
wire union, wire length, delay, setup and hold before choosing the route.

The binary controller now uses 234,395 blocks, including all 64 timer bits
and control circuitry. Inspect the [generated rows](evidence/circuit-views.html).
An earlier controller fold saved 17,162 blocks. All 69 counter
contacts, 78 controller contacts and both ticket registers remain. The
[clock tests](../tests/test_compact_clock_corridors.py) compare all 256
chunk phases and 166 distinct pulse paths. Clock branches share required
delays before extending an entire row. Normal and Turbo use complete
pulses, with safe switching and a separate capture clock. Slow memory
and multicycle operations wait for acknowledgments. The system retimes
the selected counter taps and checks the private banks, display,
feedback and STEP ticket again. See [clock limits](PERFORMANCE.md).

The default Java 1.20.4 grass is at Y −61. Supports start at −60.
The component ceiling is 287, the motherboard can use 301 and 305, and
the device routes can reach 315 and 319. The upper layers are reserved
for the circuitry that must cross the processors and memory.

### Processor connections

The [port shelf](../src/shamaos/port_shelf.py) keeps each processor's
complete interior and reconnects its outer buses. The [measurements](evidence/port-shelves.json)
cover both processor pairs and 17 supporting circuits. The generator sorts
groups by their actual destinations, places the port groups across the
upper front edge, and rebalances clocks after the move. It rejects an
occluded pin, a missing load, a longer clock period or worse hold margin.
These are isolated circuit measurements at each circuit's own origin.
Global translation and surrounding wires can change the final chunk counts.

| Circuit | Contact placement | X × Z chunks | Occupied | Empty | Wire and interface blocks | Local minimum in ticks |
|---|---|---:|---:|---:|---:|---:|
| CPU + SHA core | Ends of the original stacks | 1,911 × 270 | 392,356 | 123,614 | 135,364,563 | 21,209 |
| CPU + SHA core | Elevated front ports | 1,685 × 210 | 307,063 | 46,787 | 106,769,409 | 21,209 |
| GPU | Ends of the original stacks | 758 × 182 | 103,770 | 34,186 | 42,950,100 | 13,003 |
| GPU | Elevated front ports | 733 × 181 | 101,780 | 30,893 | 41,266,660 | 13,003 |

Both CPU rows use the same external 480-bit [register bank](REGISTER_BANK.md).
Both GPU rows use the same four command banks. The comparison excludes those
banks from both sides. The paired core checks cover 2,012 CPU and 1,607 GPU
registers, each with a minimum hold margin of 22 ticks. The two front
shelves remove 30,278,594 wiring and interface blocks. The comparison
counts unchanged native cells on both sides.

The motherboard keeps clock receipts and activity registers on a single
face. The router reserves fixed device contacts and three-sided register
leads before distributing the remaining stairs. It uses the whole contact
inventory to size the search, including small groups below dense upper
layers. It skips only stair rows that intersect a physical keepout. The
[clearance test](../tests/test_shell_columns.py) compares the fast calculation
against every step on 500 generated stairs.

## Experiments retained for comparison

| Candidate | Result and current decision |
|---|---|
| [Four byte carry-cancel sections](evidence/byte-slices.json) | The 32-bit expression fell from 266 to 224 folded cells and from 57 to 44 gate ticks. Balanced synthesis uses four eight-bit sections, with Boolean outputs and a shared adder. |
| [Central 34-output PLA](evidence/pla.json) | The registered execute probe dropped from 481 to 375 chunks and from 624 to 329 ticks. The fetch probe grew from 211 to 231 chunks. The balanced design shares the execute terms and keeps a small independent fetch decoder. |
| [Vertical register bank](REGISTER_BANK.md) | A centered clock and shared taps provide three simultaneous reads. The shared writer includes six local shifts and a trap input. All 17 captured application frames and CPU cycle counts at the frame checkpoints agree with the ordinary register file. The full comparison charges the surrounding wires. |
| Automatic cache fills | The balanced CPU fills adjacent data when decode identifies a legal pair. The optional associative caches add partial fills, unused-line selection and LRU replacement. The instruction cache option reduces the conflict trace from 647 to 159 cycles but costs more gates. |
| [Exact word journal and second control matrix](evidence/journal-trial.json) | The experiment saves 288 cycles on the Editor sequence and zero across the six-app run with selective copying enabled. Its extra address stack and separate fetch matrix remain optional. |
| [Serial payloads and four-bit ROM](evidence/storage-options.json) | The serial miss requires 3,584 ticks plus external logic. A signal-strength constant table needed up to 282 ticks versus 85 for binary. Binary and parallel paths remain active. |
| Serial GPU multiplication | Smaller, but adds up to nine clocks and slows some clipped circles. The packed engine keeps the parallel multiplier. |

These are distinct testable implementations. Keeping an experiment in
the repository does not imply it is used by the generated computer.

## Comparison contract

1. Load the same flash image and check both RTL schedules against the
   same operator actions. The two register-level sessions cover nine
   applications, in-machine editing, assembly, execution, shutdown,
   persistence in the simulated store, monitoring and debugging.
2. Produce protected maps and physical candidates. Keep at most four
   distinct alternatives per component. Search up to eight combined
   assignments including the previous placement. A saved shortlist is
   only a hint. Reopen and audit the geometry and reconnect the survivors.
3. Route the complete shell and device contacts. Recheck clock trees,
   fanout, setup, hold, pulse and storage phase constraints. Reject
   missing or unsafe timing. Compare occupied X/Z columns and the
   enclosing rectangle after all rigid moves and rewiring.
4. Within one schedule the score uses the ratio of clock periods. Across
   schedules it multiplies each workload's measured core cycles by the
   routed Turbo period. Equalize attempt counts before comparing Miner.
   Time has 50% weight. Occupied chunks and enclosing area have 25%
   each. A wider, deeper, more occupied or slower candidate cannot
   displace the working reference. Missing or stale workload evidence
   keeps the safe reference. Redstone activity is reported on matched
   fixtures only. Unknown whole-machine update counts stay unreported.
5. Preserve the 32-bit ISA, both 256-word stacks, 128 KiB RAM, 8 KiB cache,
   256 KiB flash, 32 KiB VRAM, two fonts, 17 sprite pages and the 320 × 180
   display. The original ShamaOS applications, persistent filesystem and
   assembler run as flash software. All run-time computation uses redstone.

## Reproduction and remaining checks

Use [the tutorial](TUTORIAL.md) for the pinned tools. The following
commands read existing reports and check source inputs without writing a world.

```sh
python -m shamaos generate --world build/ShamaOS --check-only
python -m shamaos plan --chunks
python -m pytest -q tests/test_schedule_selection.py tests/test_optimization_measurements.py
```

The [measurement tools](../tools) also support isolated reruns. Use
the pinned interpreted redstone runner in `SHAMA_MCHPRS_RUNNER` for
the activity, storage and datapath probes. The example outputs below
go into a separate report folder. The CPU and GPU here are independent
maps. Only small test circuits and the four adapters are routed.

```sh
python tools/compare_native_layouts.py --engine --report build/checks/native-layouts.json
python tools/measure_routing_activity.py --report build/checks/routing-activity.json
python tools/measure_interfaces.py --report build/checks/interface-maps.json
python tools/measure_processor_folds.py --balanced --route --report build/checks/processor-folds.json
python tools/measure_storage_options.py --contacts --report build/checks/storage-options.json
python tools/measure_controller_routes.py --memory-options --jobs 2 --report build/checks/controller-routes.json
```

The [app checks](COMPACT_RTL.md#reproduce) and [periodic measurement](PERFORMANCE.md)
use `--balanced`. Omit that flag for a reference run or use `--journal`
for the combined control-matrix and sparse-copy experiment. The
[report updater](../tools/update_rtl_evidence.py) verifies the saved
screens, result registers, image, source hashes and paired counts before
publishing the measurements. The [board report tool](../tools/compare_board.py)
checks the route overlay against its model before writing the offline map.

For an explicit complete placement and wiring search without world
emission, use `python -m shamaos generate --world build/ShamaOS --profile compare --route-only`.
This is a large operation. A result would include `layout-comparison.json`,
`wired-footprint.json` and `wired-timing.json` in the build directory.
The report records measured component dimensions, empty columns, wiring
and interface block counts, timing limits, and the selected architecture.

Full literal block verification, save generation,
cold boot, persistence after reopening the save, pulse behavior and
interactive Minecraft performance remain unverified. Run the [acceptance
checks](VALIDATION.md) after generator work and full construction.
