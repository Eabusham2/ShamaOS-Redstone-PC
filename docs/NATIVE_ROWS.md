# Local data buses and stacked register rows

The native layout search can change gate orientation, regroup bit lanes,
and reroute signals within an existing gate row. The arithmetic, graphics
and control cells keep their mapped identities. [The comparison
tool](../tools/compare_native_layouts.py) starts each pair from identical
mapped logic. Its [results](evidence/native-layouts.json) cover isolated
registered circuits. The connected system still needs its own clock and
size comparison.

## Short local data buses

A gate may drive several inputs in its own row. Sending all the taps to a
common upper wiring plane costs a pair of staircases at each contact. The
[local bus planner](../src/shamaos/hardware/leaf_bridges.py) looks for a
shorter connection in the strip between the gates and the front ports.

* Each tap has an isolating repeater and a three-step stair. The shared
  east-west wire passes three blocks above the flat terminal leads.
* The driver can feed sinks on both sides. Each side gets its own
  repeaters. The planner counts the four dust positions up to the rail
  and three more on each descent. It keeps each run within twelve dust
  positions and keeps the taps themselves clear of repeaters.
* The emitter writes each shared rail once. Timing follows the specific
  segment from the driver to each sink. A longer leg on another branch
  cannot add delay to a nearby receiver.
* The search checks support, stair headroom and neighboring wires. It can
  reallocate other stair entrances, or keep them fixed in a crowded row.
  A final pass after clock matching keeps the original clock program,
  all remaining row positions and the occupied chunk boundary. It rejects
  a replacement that increases any of the affected data delays.

The original row remains available. An accepted early trial has to
reduce blocks, fit the size comparison, and keep the longest and total
wire delays within the original limits. The parent reroutes the complete
surrounding connections before accepting a changed row.

## Opposing register and gate faces

For a masked pixel operation the input registers hold the old pixel, the
new pixel and the mask. A fourth register receives the selected bit.
The [row builder](../src/shamaos/hardware/register_rows.py) aligns their
data contacts with the selector and keeps all four independent clock
loads. It also recognizes two-input Boolean and parity lanes.

The registers sit six blocks apart. Each upper gate turns through 180°
and reflects horizontally so its input order still matches the register
row. Its pins face north, ten blocks from the register pins and three
blocks higher. The result returns to the next D contact. Input and
output buses continue south under the elevated gates. The generator
rematches the clock wires, checks the active contacts, and charges the
entire supporting structure to this candidate.

A programmable clock entering a stack can sit above the center of the
rows, with a narrower tier between two wider ones. Where a rising wire
sticks out beyond the stack, the router can try the opposite direction
and replace at most one extra straight connection per crossing. The
router tries to remove surplus clock delay space only after matching
the actual recomputed paths. Failed matches retain the padded option.

## Grouping private operations

Before refining individual cuts, the [partition
planner](../src/shamaos/hardware/partition_density.py) tries grouping
complete connected sets of gates and registers. It ignores broadcasts
when forming these sets and counts them again at every actual boundary.
The candidate must fit the existing cell, routing and port budgets,
reduce crossings, and avoid increasing the largest terminal count.

For example, 32 masked bits require 160 mapped cells. Equalizing the
cell counts at 54, 54 and 52 divides two five-cell lanes. Grouping whole
lanes gives 55, 55 and 50, leaving only the four clock links between
groups. All 128 registers and 129 input and output contacts remain.

## Checks without a world build

Use the pinned interpreted MCHPRS test runner for the electrical cases.
The [bus tests](../tests/test_leaf_bridges.py) cross an independent wire
beneath a two-sided bus, check actual repeater direction and timing at
each tap, and replay the saved routes. The [register
tests](../tests/test_facing_register_rows.py) cover gate truth tables,
two consecutive clock edges in an eight-bit masked operation, the clock
fanout, the physical block inventory and the 32-bit partition boundary.
The eight-bit register test also exercises two rising edges 25 ticks
apart, including a separate run with the GPU's colored supports and glass.

In an equal-clock comparison, six eight-bit masked updates took 3,600
interpreted ticks on each layout. The probe sampled every placed position
after each tick and excluded initialization. It also checked the output
after each pair of clock pulses. Aggregate switching decreased, though
more blocks could switch in one tick.

| Eight-bit masked operation | Dense | Facing rows |
|---|---:|---:|
| Occupied chunks at the fixture origin | 51 | 24 |
| Placed blocks | 7,754 | 6,266 |
| Scheduled redstone callbacks | 12,742 | 11,061 |
| End-of-tick state changes | 44,928 | 39,250 |
| Peak changes in a tick | 198 | 224 |

The pulse test uses `SHAMA_MCHPRS_CASED_RUNNER` for the optional glass
case. Run the activity test with pytest's `-s` option to print the counts.

```sh
python -m pytest -q tests/test_leaf_bridges.py tests/test_facing_register_rows.py
python tools/compare_native_layouts.py --engine --report build/checks/native-rows.json pixel16 pixel32 xor16 add16 add32 shift32
```

The circuit probes run in memory. Static timing limits and measured
changes on these examples cannot establish complete CPU or GPU timing,
world loading or an in-game frame rate.
