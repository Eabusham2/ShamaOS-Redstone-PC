# Three-port CPU register file

Both [physical emitters](../src/shamaos/hardware/register_bank.py) now
have a matched clock option. A neighboring 32-bit register bank can launch
new data on the same effective edge without overwriting the current
capture. The generator compares the regular registers with a
[shared-write bank](../src/shamaos/hardware/register_partition.py)
on the balanced CPU. The [alternate RTL](../rtl/shama_register_machine.svh)
keeps the same instruction timing and public bus. The register bank has
a dedicated physical interface alongside the CPU. It owns the 512 debug
pins and sends 320 of those lanes to the SHA engine and 32 to the R15
trap path. The generator verifies lane identity before and after shell
partitioning. It accounts for every receiver on the selected clock.

Two matching application sessions are required before trying this alternative.
A source change invalidates their eligibility. The connected comparison
charges the bank and its wires, rechecks timing and retains the ordinary
design if the alternative exceeds the previous dimensions, occupancy or
period. The CPU and bank are colored as one functional unit.

## What the two layouts share

There are 15 writable words of 32 bits. Each bit has one positive-edge
master/slave pair. Three separately masked read buses take the same Q,
so an update cannot leave different read copies out of sync. Each output
also has a separate bypass tap for a pending scalar value. R0 has no
storage. Its 32 debug pins stay low, and reading it leaves every product
on the requested port disabled.

Bit slices repeat vertically every eight blocks. Within a slice the
read taps are six blocks apart. Each output wire is offset by one block
from its read riser, three blocks above the register. A full block
directly after a repeater isolates each Q tap. Replacing that block
with dust at four-column pitch let an adjacent reader energize Q.

A four-by-four spiral distributes the clock through the vertical stack.
Each turn spans eight blocks and contains two refreshers. The original
feed starts at the bottom and uses 21 programmable repeaters on each
slice. With `centered_clock=True`, the edge enters at slice 15 and
travels up and down from there. The longest path crosses 16 turns, so
11 programmable repeaters suffice. Separate delays at the column taps
balance the horizontal distribution.
A four-tick repeater between the master and slave prevents the
falling edge from accepting a new value before the slave locks.

## Electrical boundary

Both variants accept the three one-hot select vectors from
[the CPU](../rtl/shama_cpu.sv), with 15 row terms and one bypass
enable per port. The CPU supplies an already resolved third address
for CH, MAJ and RDPMC, inhibits a stale row during forwarding and keeps
special-operation interlocks. The debug bus is the raw stored tuple
in register order. R1 through R10 feed the existing round logic directly.

The **incoming-vector** circuit takes all 15 already resolved
`incoming[r]` words. The CPU retains its normal write-selection logic.
All bits sample the same edge.

The **shared-write** circuit takes one scalar bus, `round_a`,
`round_e` and the already selected R15 trap or return payload.
Its six shifts are wired physically from the preceding slave Q.
R1 and R5 take the two round results. R2–R4 and R6–R8 take the old
values of R1–R3 and R5–R7 on the same edge. Ordinary writes to other
registers remain independent.

The CPU resolves the enables before the edge. A row accepts at most
one active source from this table.

| Control | D source |
|---|---|
| `keep[r]` | The row's Q, through local feedback |
| `from_bus[r]` | Common 32-bit scalar value |
| `round_write` on R1–R8 | Round results or previous Q |
| `trap_write` on R15 | Trap or return payload |
| All disabled | Zero |

Reset and external jump disable every source. Hold selects each
register's own Q. Round and trap take priority over scalar writes to
their affected rows. The upstream enables must suppress the lower
priority terms. The macro does not decode CPU instructions.

## Original bottom-feed measurements

`register_bank_report()` counts the emitted circuits at origin
`(32, 10, 32)`, with the X/Z chunk phase held constant. Each
candidate includes all supports and its internal clock and data
wiring. The isolated template figures below omit inter-cell routes
and synthesis rewrites. They are a reference for the explicit
bypass-enabled RTL terms, not a measured placed CPU.

| Measurement | Incoming-vector | Shared-write |
|---|---:|---:|
| Width × height × depth | 98 × 258 × 32 | 158 × 258 × 45 |
| Occupied horizontal chunks | 16 | 29 |
| Unique physical blocks | 85,098 | 164,438 |
| Equivalent regular templates | 135,360 | 205,696 |
| Equivalent folded templates | 92,928 | 148,352 |
| Input contacts | 561 | 241 |
| Output contacts including debug | 608 | 608 |
| Master lock, ticks after root edge | 92 | 97 |
| Slave unlock | 94 | 99 |
| Stored Q update | 95 | 100 |
| Debug update | 99 | 104 |
| Longest read-select path, structural ticks | 136 | 139 |

The [in-memory tests](../tests/test_register_bank.py) use the interpreted
MCHPRS runner. They observe all 480 masters, slaves and stored bits
on a common rising edge and check the falling edge separately.
They exercise every scalar destination, three simultaneous reads,
same-register reads, R0, independent bypass, consecutive round shifts,
trap and return payloads, clear and hold. Changing one compensation
delay makes the clock audit fail.

The working fixture gives signals 176 redstone ticks per phase. It
does not establish a minimum clock period. A separate early-launch test
changes the scalar data two ticks after the root rises. The new value
reaches the master before its lock engages and is captured on that
same pulse. This failing example remains a regression test. Merely
lengthening the next period does not prevent this capture.

## Matched clock and contact layout

The bank now reports its internal distribution delay to
`input_clock_loads()`. The common phase is measured at each latch's
clock input C, one tick before its master locks. The shell can delay
neighboring clock branches to the same phase. The [clock boundary
fixture](../src/shamaos/hardware/register_bank_boundary.py) also taps
the physical clock spine to drive 32 folded DFFs. Each launch wire has
two data repeaters for the incoming-vector bank or one for the shared
scalar bus. The test checks the previous word in the bank and the new
word at the DFFs after each edge.

The bottom control taps enter from different sides of their target
blocks. The extra connections use dust and maintain the same select
delay. All 96 read outputs leave the east face. The remaining wires
leave through the north and south faces. The comparison uses the same
origin as the original layout.

| Measurement | Incoming-vector | Shared-write |
|---|---:|---:|
| Width × height × depth | 88 × 258 × 32 | 148 × 258 × 45 |
| Occupied horizontal chunks | 16 | 29 |
| Unique bank blocks | 84,490 | 163,864 |
| Root to C, ticks | 51 | 56 |
| Master lock | 52 | 57 |
| Slave unlock | 54 | 59 |
| Stored Q update | 55 | 60 |
| Debug update | 59 | 64 |
| Longest select path | 136 | 139 |
| Directed paths checked | 4,032 | 6,048 |
| Isolated contact prefixes | 1,169 | 849 |

The [timing model](../src/shamaos/hardware/register_bank_timing.py)
uses four ticks from C to the local slave Q. An ordinary external DFF
launches after seven ticks. The CPU bank's debug wires add four ticks
after Q. The shared-write variant includes five ticks of Q-to-D feedback
and seven ticks on its six inter-register shifts. Each one-hot select,
bypass and data bit retains its own path to the applicable receivers.

`register_timing()` reports the local clock domain, register paths,
constant R0 taps and the weighted input-to-output graph consumed by
the shell. `check_register_boundary()` accepts a launch window for
each active input and a capture window for each nonconstant output.
It returns the earliest and latest arrivals, setup and hold margins,
and missing hold delay for every storage bit and every active output.
The 32 constant R0 pins do not consume a register timing window.

The default comparison uses `matched_windows()` with coincident C
phases and zero external wire delay. It requires a period of at least
151 ticks for incoming vectors or 154 ticks for shared writes. At a
176-tick period the corresponding minimum setup margins are 25 and
22 ticks. Minimum hold margins are 5 and 6 ticks. Actual routes must
supply their own windows. A separate test injects an early source and
checks that even a 10,000-tick period still reports the hold violation.

[Native tests](../tests/test_register_bank_boundary.py) run consecutive
176-tick cycles, launching controller signals seven ticks after the
matched C phase. They cover all 15 scalar destinations, round shifts,
hold, clear and trap replacement. Another test uses the shell clock
matcher to route a bank and an adjacent DFF, checking all 481 loads.
The neighboring 32-bit fixture runs separately with extra settling time.

Pass `check_contacts=True` to `register_bank_report()` to exercise the
router on every bank contact. The checks stop at the branch landings.
Some approaches span thousands of blocks. Their delays and footprint
must be charged when the complete shell is wired. The internal counts
above exclude those approaches and the test-only launch registers.
Accelerated execution and saved-world behavior remain unverified.

## Mapped connection checks

[The routing fixture](../tools/measure_register_harness.py) synthesizes the real
outer CPU interface. It connects the register file to a terminal strip. The
second pass includes the extra 352 taps that supply SHA and the trap frame.
The register leads split left and right along the height of the bank, and
the highest contacts reserve the closest landings first. A wire rising
above a low contact cannot cross a neighboring stair or enter another
component. Delay uses the full directional repeater paths and a shared
clock epoch at the receiving registers.

| Fixture | Paths | Occupied wire chunks | Longest wire in ticks | Matched peer minimum in ticks |
|---|---:|---:|---:|---:|
| One path per register pin | 849 | 23,887 | 825 | 1,079 |
| Including SHA and R15 destinations | 1,201 | 37,596 | 994 | 1,720 |

The [measurements](evidence/register-harness.json) assume a seven-tick
launch from the peer registers and zero additional gate delay inside that
peer. Both hold margins are seven ticks. Real CPU logic and the rest of
the motherboard require a new routed timing result. Reproduce these
checks with the pinned mapper and Python environment.

```sh
python tools/measure_register_harness.py --report build/register-harness.json
python tools/compact_screen.py --register-bank --session --program --output build/register-editor
python tools/compact_screen.py --register-bank --apps --output build/register-apps
```
