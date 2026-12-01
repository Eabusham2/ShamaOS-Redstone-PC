# STEP storage and admitted core pulses

## Current production controller

The STEP button clocks a one-slot request register. The divider's low phase
allows the physical grant latch to follow that request. Its high phase holds
the grant identity until the actual generated core clock reaches the delivery
register. This removes the wide counter predecessor decode. A button held
through delivery creates a single request. A new press after delivery can
request another pulse during the high phase.

Both production placement backends preserve the 19-cell STEP layout and its
two register pin locations under translation. The native check joins that
layout to the production 29-cell startup island with physical power, divider,
grant, reset and clock-return wires. It constructs an above-grass world,
independently reads its 91,250 blocks across 728 occupied chunks, exports all
saved sections and executes the pinned terrain engine.

During 98,000 redstone ticks the setup admitted seven full 2,100-tick pulses
across twelve divider opportunities, including one unpaused pulse. The run
also exercised 69 raw reset pulses, a stopped and restarted raw clock, held
and high-phase presses, and reset with a pending request. Every edge of the
actual core output arrived at the STEP register clock 218 ticks later. The
seven request edges and 76 delivery edges met the required eight-tick setup
and two-tick hold. All Q transitions matched the captured D exactly seven
ticks after each clock. The final event queue was empty.

```sh
PYTHONPATH=src python experiments/step_control_timing/check_receipt.py \
  /tmp/shama-step-world --runner "$SHAMA_MCHPRS_TERRAIN_RUNNER"
```

The [recorded measurements](evidence/step-receipt.json) bind the particular
geometry, scenario and engine. The test drives raw clock, divider and buttons
at boundary terminals. Whole-machine routes from the real console and counter,
and onward to every CPU and peripheral clock, still require timing closure.

## Earlier failures

The original 43-cell STEP control is the complete fan-in of the mapped grant and its three registers, cut at the 23 actual shell boundary bits. A single 119-redstone-tick STEP input produced 23 separate 70-tick requests before any consume was possible. The test uses a compact placement of the original cells.

A 40-cell candidate stores the set reason from its physical clock gate. Joined to the production 29-cell startup island and five wired interconnects, it held one press across a raw-clock stop and restart. The named controller emitted one complete 2,100-tick divided pulse and suppressed the second. The same recording shows the request clearing at tick 22,935, before the applied counter reached its predecessor at 23,216.

The decisive control stops all further counting at `0x1fff9`. The normal core clock stays low and the startup reset remains released, yet the write gate still clears the request. The published counter inputs and raw clock are external stimuli for this bounded world. The archive contains the actual two cold Anvil worlds, native streams, mapped source, scenarios and full per-tick outputs. All three finite cases ended with zero scheduled events.

Run the independent offline review from the repository root.

```sh
python experiments/step_control_timing/review_predecessor.py
```

For a fresh physical replay, specify the pinned terrain runner. The verifier checks its SHA-256, runs three fresh imports and compares every observed tick.

```sh
python experiments/step_control_timing/review_predecessor.py --runner "$SHAMA_MCHPRS_TERRAIN_RUNNER"
```

The transient wide decode fails the STEP ownership requirement. Whole-machine timing, generated console edges and naturally reached full-period divider counts remain outside these measurements.
