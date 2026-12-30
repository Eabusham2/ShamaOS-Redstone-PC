# Three-port CPU register bank experiment

Both [physical emitters](../src/shamaos/hardware/register_bank.py) remain
disabled. Their internal latch clocks arrive together, but a two-tick hold
at the external clock input can capture the following value. Integrating
either circuit would require matching the clock and data routes with the
surrounding CPU and checking setup and hold on every path.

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

The clock climbs a four-by-four spiral with two refreshers per turn.
Each turn rises eight blocks. Twenty-one programmable repeaters on
each slice compensate for the difference in climb time. Separate
delays at the column taps balance the horizontal distribution.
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

## Local measurements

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
same pulse. The clock path must therefore participate in the global
clock balance before either layout can be selected. External
routing of the bottom control pins, accelerated execution and
saved-world behavior also remain unverified.
