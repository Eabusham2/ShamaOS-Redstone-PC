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
| `SHAMA_CPU_LOOP_EXIT` | Resolve BRS.EQ and BRS.NE directly after INC, DEC, SUB, SUBI, SUBIS or CMP. The hint works in either direction and uses the saved Z flag if the producer has already completed. |
| `SHAMA_CPU_RETURN` | Read the legal user return target directly from the selected private stack row during execute. Fetch a resolved call target during the independent stack setup phase. The supervisor keeps its protected RAM stack. |
| `SHAMA_CPU_EXEC_MATRIX` | Share 31 execute controls across arithmetic, Boolean, shift and other instruction families. Fetch has its own five control terms. |
| `SHAMA_CPU_ARITHMETIC_FETCH` | Start fetching a sequential instruction during a 16-cycle multiply, divide or modulo operation, including across an instruction-line boundary. |
| `SHAMA_CPU_PAIR_READ` | Issue a matching second word on the existing memory port when decode accepts the adjacent load and no instruction fetch owns the port. |

All schedules share the integer adder for the nonce increment and reuse the
compact writeback selector for a latched scalar. Independent zero and sign
flag enables remove state transition muxes from the final arithmetic pair.
A counter read samples its pre-increment value. Faster execution changes the
elapsed cycle count while preserving the instruction count.

The architectural register supplies the loop count. A subtract or
comparison with no incoming borrow reaches zero when its operands
match. Increment reaches zero on an all-ones input. The loop predictor
uses the ordinary register and immediate lanes before the live hash
comparison input enters the ALU. Reading the final ALU propagate bits
here would create a physical feedback path from returned memory data
to the address of the same transaction. The [request check](../src/shamaos/hardware/bus_isolation.py)
traces all 33 response bits against all 38 address and request control
bits. The [system check](../src/shamaos/bus_dependencies.py) then checks
combinational paths across the original mapped components. The final
routed analysis includes the wire delays and clock phases.
The [counter tests](../tests/test_cpu_frontend.py) cover six producer
opcodes, both conditional exits, stalled reads and interrupts. A hot
single-word instruction stream can already retire one instruction per
active edge. Fusing a decrement with its branch would remove a Step,
debug and interrupt boundary. Both remain independently visible.

### Automatic caches

The default instruction cache has four direct-mapped pairs with separate
word-valid bits. The tag includes privilege and every offset bit needed by
the larger of the linked firmware and user windows. The reference schedule
keeps a separate data word. The balanced CPU uses one aligned two-word
line with a common tag and individual valid bits. Either half can fill
first. A completed store
invalidates conflicting data, including partial, SHA and nonce writes.
Writes in the visible program window invalidate user code. Reset, app
replacement, FENCE and CFLUSH invalidate both caches. MMIO bypasses them.
These small buffers are separate from the existing 8 KiB executable store
counted by the FAST meter.

On a data hit the resident word goes straight to writeback. If the next
instruction is already decoded, its fetch can use the free bus on the
same edge. An interrupt suppresses that handoff. Stores invalidate at the
owner’s latched address, keeping fetch arbitration off the invalidation
path. For two consecutive LDWs, the compact refill checks a common base,
unchanged address register, aligned data pair and identical signed
displacement group. It can advance bit 2 directly. All other accesses
keep the normal load path.

Two additional options can be enabled independently of the schedule.

- `SHAMA_CPU_INSTRUCTION_PAIRS` keeps eight words in two sets with two
  ways each. It fills a matching partial pair first, then an empty way,
  then the least recently used way. The selected way stays fixed through
  bus stalls. It supports the same overlapping MUL, DIV and MOD fetches.
- `SHAMA_CPU_DATA_PAIRS` holds two fully associative pairs with the same
  replacement policy. Its full signed displacement check also accepts
  adjacent loads with an unaligned base and aligned effective address.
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
python tools/measure_cpu_variants.py --variant balanced --variant both --variant instruction --variant data --yosys yosys --report build/cpu-schedules.json
```

With four wait clocks per request, the [eight programs](evidence/cpu-schedules.json)
produced 1,993 matching trace events per configuration. The following
values are simulated CPU clocks from user entry through halt. The last
column enables both optional associative caches on the balanced schedule.

| Program | Reference | Balanced | Balanced with both associative caches |
| --- | ---: | ---: | ---: |
| Independent arithmetic | 354 | 352 | 352 |
| Dependent arithmetic | 611 | 420 | 420 |
| Branches with stable flags | 485 | 352 | 352 |
| Calls and returns | 674 | 544 | 544 |
| Multiply loop | 136 | 125 | 125 |
| Conflicting code addresses | 652 | 647 | 159 |
| Adjacent word scan | 581 | 517 | 517 |
| Repeated adjacent loads | 1,057 | 425 | 425 |

The sequential scan still reads all 64 words. The repeated pair reads
twice and hits locally 126 times. The two-way instruction option helps
conflicting addresses, but adds 18 gate ticks to the balanced CPU map.

The isolated maps use Yosys 0.33, ABC data gates and wide reduction
folding. The block column sums packed gate and register templates. Delay
counts only combinational gate ticks. Placement, routing, clock distribution,
setup and hold, and Minecraft execution remain outside this measurement.
The balanced CPU spends 34 extra registers on the second data word and
refill control. Compared with the previous balanced design, it saves 80
folded cells and 26 gate ticks. Isolating the prediction path and adding
cache state cost 3,741 more template blocks overall. The separate
[processor folding report](evidence/processor-folds.json) applies further
compound gate reductions to the production compilation unit.

| Configuration | Folded cells | Registers | Template blocks | Gate ticks |
| --- | ---: | ---: | ---: | ---: |
| [Previous balanced at 8117b6a](https://github.com/Eabusham2/ShamaOS-Redstone-PC/blob/8117b6ac41a6609b0ad4af604b2ea21b66a671ba/docs/CPU.md) | 18,011 | 2,458 | 1,044,206 | 236 |
| Reference | 17,911 | 2,458 | 1,037,493 | 238 |
| Balanced | 17,931 | 2,492 | 1,047,947 | 210 |
| Balanced with two-way instruction lines | 17,992 | 2,499 | 1,050,308 | 228 |
| Balanced with two-way data lines | 18,262 | 2,576 | 1,068,558 | 217 |
| Balanced with both | 18,329 | 2,583 | 1,071,126 | 232 |

### Shared instruction control

The balanced schedule uses a [combinational control matrix](../rtl/shama_control_pla.svh)
in execute. `SHAMA_CPU_PLA` explicitly applies the matrix to both stages.
The matrix decodes the high opcode nibble into instruction families and reuses low
nibble terms for the 34 control outputs. AO21 and AO22 gates combine the
common products. Decode and execute can see different instructions on the
same edge. The execute stage uses 31 controls. Fetch uses five, of which
two have the same role as the execute stage’s extension and memory terms.
The existing state machine still checks stack bounds, privileges, traps and
multi-cycle completion. The option adds no state or instruction bits.

The [control tests](../tests/test_control_pla.py) prove all 34 outputs against
the existing equations for every opcode byte. The paired simulation
checks CPU state and memory transactions with and without the fetch
matrix. The [control probe](../tools/measure_control_pla.py)
compares the full combinational decoder and separately routes both stages
with eight registered opcode inputs and all of their registered outputs.

| Measured path | Distributed | Shared |
| --- | ---: | ---: |
| Decoder folded cells | 170 | 119 |
| Decoder packed template blocks | 6,276 | 4,234 |
| Decoder peak data fanout | 15 | 12 |
| Decoder combinational ticks | 56 | 37 |
| Registered fetch occupied chunks | 211 | 231 |
| Registered fetch unique blocks | 38,610 | 46,646 |
| Registered fetch minimum period in ticks | 209 | 232 |
| Registered execute occupied chunks | 481 | 375 |
| Registered execute unique blocks | 167,710 | 127,152 |
| Registered execute minimum period in ticks | 624 | 329 |

All four [routed examples](evidence/pla.json) passed static setup and hold
checks with 96-cell groups. The execute matrix saves 106 occupied chunks
and 295 ticks on its registered probe, with 30 ticks of hold margin.
The independent fetch equations save 20 occupied chunks and 23 ticks.

```sh
python -m pytest tests/test_control_pla.py
python tools/measure_control_pla.py --route
python tools/measure_cpu_variants.py --variant pla --variant balanced --variant balanced_pla --yosys yosys
```

### Carry-cancel ALU

The synthesized balanced CPU uses [four eight-bit sections](../rtl/shama_alu_slices.svh).
`SHAMA_CPU_SLICED` selects the same structure in RTL simulations on
either schedule. The existing subtraction and carry controls feed the
sections. Each section reuses the AND and OR terms for Boolean operations,
parity and lookahead, and computes pair, quartet and byte summaries in
parallel with its incoming carry. Only the next section needs that byte’s
carry output. The second step of compact multiplication and division uses
the sum-only section. It can omit unused Boolean taps. When the operands
disagree, the next carry equals the current carry. When they agree, their
common value determines the next carry. A locally generated carry takes
priority even when the byte cancels its input.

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
python tools/measure_alu_slices.py --native --budget 64 --budget 55 --pins --word-engine
python tools/measure_cpu_variants.py --variant sliced --variant balanced --variant balanced_sliced --yosys yosys
```

Set `SHAMA_MCHPRS_RUNNER` to the project’s redstone test executable for
the physical gate transition checks. The isolated word includes the sum,
carry and three Boolean results. Using the same gate mapping as above,
the sliced version reduces 266 folded cells to 224, packed template blocks
from 13,516 to 10,264 and gate delay from 57 to 44 ticks.

Routing changes the result. The registered byte probe uses the same
17 input and 33 output registers on each side. Both gate budgets enable
mirroring and chain ordering. Each row passed its own static setup and
hold checks.

| Maximum gates per group | Reference chunks | Sliced chunks | Reference minimum period | Sliced minimum period |
| --- | ---: | ---: | ---: | ---: |
| 55 | 191 | 179 | 232 ticks | 165 ticks |
| 64 | 206 | 213 | 209 ticks | 259 ticks |

The 55-cell layout saves 12 occupied chunks, 4,832 blocks and 67 ticks.
At 64 cells the same change costs seven chunks and 50 ticks. The
[registered word trials](evidence/byte-slices.json) provide a separate
test of the full carry chain. Each uses 96-cell groups, two 32-bit inputs
and a 33-bit result. The independent Boolean outputs are unused here.

| Registered word | Occupied chunks | Unique blocks | Static minimum period | Hold margin |
| --- | ---: | ---: | ---: | ---: |
| Built-in sum | 1,190 | 288,298 | 444 ticks | 19 ticks |
| Sum-only carry groups | 576 | 221,097 | 506 ticks | 29 ticks |
| ALU carry groups | 1,183 | 306,274 | 487 ticks | 26 ticks |

All three word layouts passed the same 20 interpreted MCHPRS input
cases with extended clock phases. The sum-only layout saves 614 chunks
at this cut while increasing the static minimum period by 62 ticks.
These results demonstrate why the complete processor comparison must
include its surrounding routes and timing. The small circuits do not
determine the clock period or occupied chunks of the connected machine.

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

The [shared-write register bank](../src/shamaos/hardware/register_partition.py)
places 15 writable words in 32 vertical slices, with three simultaneous
reads. A hardwired zero supplies the sixteenth word. Each bit has a
dedicated scalar write lane, six short SHA shift connections, and access to
the trap and return state. Debug reads expose the raw storage before
forwarding. On the [standalone fixture](evidence/register-harness.json)
the 148 × 258 × 45 block bank touches 28 horizontal chunks. Its 849
surface contacts and 352 direct CPU taps require substantial surrounding
wiring. The generator charges those leads to the motherboard exactly once.

The [opposing gate rows](../src/shamaos/hardware/register_rows.py) also
align a four-input product with four source registers and a destination
register. Raising the clock contact two blocks keeps it off the gate's
rear output line. The registered AO22 probe drops from 41 to 24 ticks
and from 2,988 to 2,800 blocks. Its occupied footprint stays at 21 chunks.
The [electrical test](../tests/test_facing_register_rows.py) checks all
16 input combinations through two active clock edges for AO22, AOI4 and OAI4.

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
to settle alongside the earlier operations. The message schedule produces
its last new word on round 47. During rounds 60 through 63, the same adder
can retire four upper digest words while another lane retires the lower
words. This removes one full adder. The two final additions of each round
continue to run in parallel. All 64 rounds, input ordering, feed-forward
arithmetic, status signals and retirement edges are retained.

`SHAMA_CPU_SHA_PORTS` is a separate experiment. It distributes the manual
and block selects through local repeaters and selects each lane with an
AO22 gate. It reduced peak fanout on the isolated streaming engine but
increased the routed size and delay of the selector sample.

| Isolated streaming engine | Folded cells | Template blocks | Gate ticks | Peak data fanout |
| --- | ---: | ---: | ---: | ---: |
| Reference | 6,354 | 399,739 | 220 | 67 |
| Grouped carries | 6,092 | 389,582 | 201 | 65 |
| Grouped carries and alternate selectors | 5,948 | 389,204 | 198 | 51 |

All three maps have 1,032 registers. The grouped map saves 10,157
template blocks before routing. The [route probe](../tools/measure_sha_lanes.py)
checks two registered subcircuits with identical endpoints and 64-cell
groups. The carry sample includes four adjacent lanes of the five-input
addition, with their four outgoing carries. The selector sample covers the
twelve source bits feeding four consecutive Σ1 outputs. Both samples passed
static setup and hold checks.

| Routed sample | Occupied chunks | Unique blocks | Minimum period in ticks |
| --- | ---: | ---: | ---: |
| Carry group, original | 169 | 33,087 | 167 |
| Carry group, balanced | 119 | 30,292 | 155 |
| Selector, original | 125 | 32,478 | 105 |
| Selector, optional | 133 | 35,186 | 115 |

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
