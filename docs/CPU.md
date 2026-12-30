# CPU Hardware Contract

## Blocks inside the CPU

The CPU district contains:

- instruction fetch/program counter.
- instruction register/decode.
- control ROM/microcontrol where needed.
- sixteen 32-bit architectural registers.
- integer ALU.
- multiply/divide/modulo execution path.
- 32-bit barrel shift/rotate path.
- condition/flags register.
- branch target/select logic.
- call/data stack interface.
- load/store address generator.
- cache/bus interface.
- syscall/trap interface.
- native SHA execution unit.
- performance counters/debug outputs.

## Pipeline/timing

The flash CPU overlaps fetch, decode, execute and writeback. Fetch admits
a legal executable word, decode predicts the next PC, execute resolves
the operation and writeback commits a scalar result. Long arithmetic,
loads and SHA compression use extra cycles. A held memory request owns
the shared bus until acknowledgment. The controller acknowledges input
and performs stores only for an executing, valid instruction.

The reference schedule interlocks register dependencies and predicts backward
branches taken. The default generator compares it with `SHAMA_CPU_BALANCED`,
which combines the following changes and the grouped SHA lanes. Both retain
the same encoding, privilege checks, trap frame and counter definitions.

| Flash CPU define | Effect |
| --- | --- |
| `SHAMA_CPU_BYPASS` | Mask the stale row in the read decoder and select the pending scalar in the last pair on each of the three read ports. Each result bit has three additional local taps. Register zero stays hardwired. SHAROUND, SYS, CFLUSH and IRET still interlock. |
| `SHAMA_CPU_FLAG_HINTS` | Predict from stable flags. If the current operation is writing flags, use branch direction as the fallback. Execute checks the prediction and cancels a wrong successor. |
| `SHAMA_CPU_LOOP_EXIT` | For DEC followed by backward BRS.NE, predict exit when the input is one or use the completed decrement’s Z flag. Both instructions retire and remain separately interruptible. |
| `SHAMA_CPU_RETURN` | Read the legal user return target directly from the selected private stack row during execute. Fetch a resolved call target during the independent stack setup phase. The supervisor keeps its protected RAM stack. |

All schedules share the integer adder for the nonce increment and reuse the
compact writeback selector for a latched scalar. Independent zero and sign
flag enables remove state transition muxes from the final arithmetic pair.
A counter read samples its pre-increment value. Faster execution changes the
elapsed cycle count while preserving the instruction count.

### Automatic caches

The default instruction cache has four direct-mapped pairs with separate
word-valid bits. The tag includes privilege and every offset bit needed by
the larger of the linked firmware and user windows. A separate data word
caches repeated reads, including byte and halfword loads. A completed store
invalidates conflicting data, including partial, SHA and nonce writes.
Writes in the visible program window invalidate user code. Reset, app
replacement, FENCE and CFLUSH invalidate both caches. MMIO bypasses them.
These small buffers are separate from the existing 8 KiB executable store
counted by the FAST meter.

Two additional options can be enabled independently of the schedule.

- `SHAMA_CPU_INSTRUCTION_PAIRS` keeps eight words in two sets with two
  ways each. It fills a matching partial pair first, then an empty way,
  then the least recently used way. The selected way stays fixed through
  bus stalls. The adjacent instruction can refill while an even-addressed
  MUL, DIV or MOD occupies the arithmetic unit.
- `SHAMA_CPU_DATA_PAIRS` holds two fully associative pairs with the same
  replacement policy. Two adjacent LDW instructions can use consecutive
  port transfers if the second instruction dispatches, its base is unchanged,
  the addresses share an aligned pair, and fetch leaves the port free.
  A pending second read continues through execute into load. A miss for
  an isolated word requires just one transfer.

Both refills use two individually acknowledged 32-bit transfers. No port
gets wider. The first word is available on its usual acknowledgment.

### Reproducing the comparisons

Run the [CPU tests](../tests/test_cpu_frontend.py) and the
[pipeline and coherence tests](../tests/test_cpu_pipeline.py) with Icarus
and Yosys. The [variant probe](../tools/measure_cpu_variants.py) compares
instruction entry state with the preceding writeback applied, final state,
stack writes, stores, MMIO and input acknowledgments. It checks each core’s
counters on its own clock. A local Git reference is optional.

```sh
python -m pytest tests/test_cpu_frontend.py tests/test_cpu_pipeline.py
python tools/measure_cpu_variants.py --all --base e8b133f --yosys yosys
```

With four wait clocks per request, the eight programs produced 1,993
matching trace events per configuration. The following values are simulated
CPU clocks from user entry through halt. The last column enables both
optional paired caches on the balanced schedule.

| Program | Reference | Balanced | Balanced with both paired caches |
| --- | ---: | ---: | ---: |
| Independent arithmetic | 354 | 352 | 352 |
| Dependent arithmetic | 611 | 420 | 420 |
| Branches with stable flags | 485 | 352 | 352 |
| Calls and returns | 674 | 544 | 544 |
| Multiply loop | 136 | 134 | 125 |
| Conflicting code addresses | 652 | 647 | 159 |
| Adjacent word scan | 581 | 579 | 517 |
| Repeated adjacent loads | 1,057 | 1,055 | 551 |

The isolated CPU maps at d3992ea used Yosys 0.33, ABC data gates and wide
reduction folding. The later SHA layout changes are measured separately below. The block column sums packed gate and register
templates. Delay counts only combinational gate ticks. Placement, routing,
clock distribution, setup and hold, and Minecraft execution remain outside
this measurement. The balanced and paired options use more template blocks
than the interlocked schedule at the same revision.

| Configuration | Folded cells | Registers | Template blocks | Gate ticks |
| --- | ---: | ---: | ---: | ---: |
| Original e8b133f | 18,047 | 2,466 | 1,044,804 | 274 |
| Reference at d3992ea | 17,895 | 2,458 | 1,035,793 | 239 |
| Balanced | 18,043 | 2,458 | 1,044,282 | 236 |
| Balanced with instruction pairs | 18,103 | 2,465 | 1,045,970 | 234 |
| Balanced with data pairs | 18,542 | 2,576 | 1,074,681 | 234 |
| Balanced with both | 18,590 | 2,583 | 1,075,277 | 240 |

### Shared instruction control option

`SHAMA_CPU_PLA` selects a [combinational control matrix](../rtl/shama_control_pla.svh).
It decodes the high opcode nibble into instruction families and reuses low
nibble terms for the 34 control outputs. AO21 and AO22 gates combine the
common products. Decode and execute can see different instructions on the
same edge, so decode has its own copy supplying just the five fetch controls.
The existing state machine still checks stack bounds, privileges, traps and
multi-cycle completion. The option adds no state or instruction bits.

The [control tests](../tests/test_control_pla.py) prove all 34 outputs against
the existing equations for every opcode byte. The paired CPU simulation
matched 100,000 clocks across all 256 opcode bytes. The [control probe](../tools/measure_control_pla.py)
compares the full combinational decoder and separately routes a registered
fetch example with eight opcode inputs and five outputs.

| Measured path | Distributed | Shared |
| --- | ---: | ---: |
| Decoder folded cells | 170 | 119 |
| Decoder packed template blocks | 6,276 | 4,234 |
| Decoder peak data fanout | 15 | 12 |
| Decoder combinational ticks | 56 | 37 |
| Balanced CPU folded cells | 18,011 | 17,951 |
| Balanced CPU packed template blocks | 1,044,206 | 1,041,211 |
| Balanced CPU combinational ticks | 236 | 228 |
| Registered fetch occupied chunks | 232 | 286 |
| Registered fetch unique blocks | 44,440 | 52,746 |
| Registered fetch minimum period in ticks | 283 | 272 |

Both fetch examples passed static setup and hold checks with 96-cell groups.
The routed example saved eleven ticks but used 54 additional chunks. The
shared decoder therefore remains optional on both schedules.

```sh
python -m pytest tests/test_control_pla.py
python tools/measure_control_pla.py --route
python tools/measure_cpu_variants.py --variant pla --variant balanced --variant balanced_pla --yosys yosys
```

### Carry-cancel ALU option

`SHAMA_CPU_SLICED` selects [four eight-bit sections](../rtl/shama_alu_slices.svh)
on either schedule. The existing subtraction and carry controls feed the
sections. Each section reuses the AND and OR terms for Boolean operations,
parity and lookahead, and computes pair, quartet and byte summaries in
parallel with its incoming carry. Only the next section needs that byte’s
carry output. The second step of compact multiplication and division keeps
its existing adder.

A [native carry gate](../src/shamaos/hardware/logic.py) implements
`C | (A & ~B)`. A is the incoming carry, B cancels it and C is the local
generator. Full-strength repeaters drive the subtract comparator. Two
repeaters delay C to match, and a final repeater restores the joined output
at tick three. The normal and packed layouts occupy 13 × 5 and 8 × 5 blocks
in plan. Their inputs have distinct functions and cannot exchange positions.

[ALU tests](../tests/test_alu_slices.py) prove the 33-bit sum and three
Boolean words for every pair of operands and both carry inputs. The
in-memory MCHPRS test covers all 64 input transitions on both widths in
both orientations, including the output waveform and input isolation.
The pin comparison matched 100,000 clocks on the balanced schedule across
all 256 opcode bytes.

```sh
python -m pytest tests/test_alu_slices.py
python tools/measure_alu_slices.py --pins
python tools/measure_alu_slices.py --native --budget 55 --budget 64
python tools/measure_cpu_variants.py --variant sliced --variant balanced --variant balanced_sliced --yosys yosys
```

Set `SHAMA_MCHPRS_RUNNER` to the project’s redstone test executable for
the physical gate transition checks. The isolated word includes the sum,
carry and three Boolean results. Using the same gate mapping as above,
the sliced version reduces 266 folded cells to 224, packed template blocks
from 13,516 to 11,128 and gate delay from 57 to 44 ticks.

Routing changes the result. The registered byte probe uses the same
17 input and 33 output registers on each side. The two smaller gate
budgets enable mirroring and chain ordering. At 64 cells the router
retained the original arrangement. A single group used the standard
layout. Each row passed its own static setup and hold checks.

| Maximum gates per group | Reference chunks | Sliced chunks | Reference minimum period | Sliced minimum period |
| --- | ---: | ---: | ---: | ---: |
| 55 | 218 | 256 | 255 ticks | 251 ticks |
| 64 | 299 | 331 | 267 ticks | 268 ticks |
| 128 | 413 | 487 | 297 ticks | 376 ticks |

The 55-cell layout saved four ticks while adding 38 occupied chunks.
At the larger budgets both measures grew. The sliced option stays
separate from the default and balanced schedules. These layouts cover
only the registered byte and its connections. They do not establish the
size or clock of the complete CPU.

Architectural requirements:

- deterministic instruction retirement.
- hazards resolved by stall/forwarding or by explicit multicycle control.
- no instruction observes half-written architectural state.
- GPU/cache/flash waits use request/acknowledge or a defined stall protocol.
- SHA high-level instructions may take many internal cycles.

## Register file

There are sixteen 32-bit register numbers. Register `r0` reads as zero
and discards writes. Integer, load and SHA results share the writeback
controls. The CPU reads operands through paired word selectors.
Local enables feed the scalar write path, the fixed SHA lanes and trap state. The
[isolated bank comparison](evidence/cpu-paths.json) measured a peak
data fanout of 33 sinks, down from 256, with the same 27-tick logic delay.
External wiring is measured separately during placement.

## Flags

- Z: zero.
- C: carry/no-borrow convention documented by instruction.
- N: sign bit.
- V: signed overflow.
- VALID: 256-bit hash <= target.

Flags are updated only by instructions specified to do so.

## SHA execution unit internals

Required sub-blocks:

- rotate-right network.
- logical shifts.
- XOR network.
- Ch.
- Maj.
- Σ0 / Σ1.
- σ0 / σ1.
- 32-bit modular adder stages.
- SHA K constant ROM.
- W message-schedule state.
- eight-word working state A..H.
- round counter/control.
- feed-forward add.
- second-pass controller for DSHA256.
- 256-bit target comparator.
- nonce increment path.

The block engine uses a rolling schedule. The round network carries sums
and carry bits separately until a final pair of parallel additions. This
keeps one shared execution unit and the same retirement schedule for the
manual round instruction and the streaming block operations. The
[isolated timing comparison](COMPACT_WIRING.md#shorter-internal-connections)
excludes physical wire delay.

### Round wiring and local carry groups

The [streaming engine](../rtl/sha256_compress.sv) wires each fixed
rotation directly to its parity inputs. Logical shifts tie high lanes to
zero. The balanced CPU also enables `SHAMA_CPU_SHA_LANES`. Each stage
feeds both its sum and its one-bit-shifted carry straight into the next
stage. The round constant arrives at the last stage, giving the ROM time
to settle alongside the earlier operations. All 64 rounds, input ordering,
feed-forward arithmetic, status signals and retirement edges are retained.

`SHAMA_CPU_SHA_PORTS` is a separate experiment. It distributes the manual
and block selects through local repeaters and selects each lane with an
AO22 gate. It reduced peak fanout on the isolated streaming engine but
increased the routed size and delay of the selector sample.

| Isolated streaming engine | Folded cells | Template blocks | Gate ticks | Peak data fanout |
| --- | ---: | ---: | ---: | ---: |
| Reference | 6,345 | 398,743 | 220 | 67 |
| Grouped carries | 6,327 | 399,470 | 200 | 67 |
| Grouped carries and alternate selectors | 6,194 | 397,755 | 202 | 36 |

All three maps have 1,032 registers. The grouped map used 727 additional
template blocks before routing. The [route probe](../tools/measure_sha_lanes.py)
checks two registered subcircuits with identical endpoints and 64-cell
groups. The carry sample includes four adjacent lanes of the five-input
addition, with their four outgoing carries. The selector sample covers the
twelve source bits feeding four consecutive Σ1 outputs. Both samples passed
static setup and hold checks.

| Routed sample | Occupied chunks | Unique blocks | Minimum period in ticks |
| --- | ---: | ---: | ---: |
| Carry group, original | 156 | 35,476 | 179 |
| Carry group, balanced | 119 | 30,948 | 157 |
| Selector, original | 137 | 37,692 | 123 |
| Selector, optional | 148 | 40,898 | 140 |

The [wiring checks](../tests/test_sha_lane_layout.py) prove the four fixed
bit permutations and compare the schedule and visible signals before and
after 1,600 rising edges. The [stream tests](../tests/test_sha_streaming.py)
compare each completed round with the parallel implementation and check
the published digest independently. The routed samples exclude the rest
of the processor and all world wiring.

```sh
python -m pytest tests/test_sha_lane_layout.py tests/test_sha_streaming.py
python tools/measure_sha_lanes.py --route
```

## Debug visibility

Physical debug taps should expose at least:

- PC.
- current opcode.
- selected register values.
- flags.
- CPU state/stall.
- SHA round number.
- SHA busy.
- cache hit/miss or active-state indicators.

These taps support the System Monitor and physical debugging.
