# STEP storage and admitted core pulses

## Current production controller

The 25-cell STEP controller separates local issuance from remote delivery.
Its request register stores one pending press. The low divider phase admits
that request into the grant latch; its identity is held through the high phase.
The local issue register samples the pre-edge `step_issue_ticket` at the actual
generated core clock and suppresses retries. A separate zero-initialized native
tag samples the same ticket at the isolated Y tap of the actual bus-owner
C/D/Q/Y receiver. Its Q returns as `step_delivered_ticket`; a new press is
blocked while local issuance and the returned ticket differ. A held busy press
does not become a new request when delivery finally arrives.

Both placement backends preserve the measured STEP geometry
`8473f19ef769772302a1b1e6cd96e35524715104eb4ea4151ada2285a86b7e31`.
There are 46,318 ordered STEP placements and 45,790 unique block positions.
The four-child production clock island has 75 public contacts and 2,401,356
literal circuit blocks; its asset is pinned to
`900b82062f7d9675fd7f42891372c386205007c3289f258a610a7bbef7831149`.
All 64 counter bits and the default `CORE_DIV_BIT=17` remain intact.

The native reference fixture contains 2,537,635 circuit blocks in 33,627
occupied chunks. It removes only the final output dust at `(6005,-27,4616)`
to supply finite divider opportunities. The complete counter storage, reset,
publication circuits, real owner primitive and remote tag remain present.
External data and clock routes use delay-1 repeaters separated by dust.
The 200,000-RT run checks all 97 issued samples: complete C and D waveforms
have the same 1,856-RT transport and polarity, and tag Q returns in 1,674 RT.
The 13 monitored FFs meet minimum setup 8 RT, hold 11 RT and complete clock
phase 35 RT, with every Q change matching the native seven-RT sample delay.
Both real resets publish zero on all 64 counter contacts, and the event queue
is empty. An older RUN receipt arrives after the next STEP issue and retains
the correct old ticket.

A genuine quiescent pending request is saved, independently converted back to
native Anvil, reopened in a fresh process and continued for 13,000 RT. All 17
selected contacts match the original trajectory. Four separate copies remove
one genuine forward, tag-clock, data or return signal block; the appropriate
downstream stage stalls while 12, 14, 14 or 16 upstream waveforms respectively
remain exact. The powered data path decays before the next receiving edge.
Each run preserves the source world, unrelated chunk records and all comparator
entities, checks runner/source hashes at the end, and finishes with no pending
events.

The fixed qualification and continuation receipts have these SHA-256 digests:

| Check | Receipt SHA-256 |
|---|---|
| Complete finite-divider trace | `c91b5b7fced09d64f018dca5c707d15134f269d6b0746ecf4e77c44a3ac8c465` |
| Fresh pending-request continuation | `c5f82c660251ec0639fe2e0467654f77197a44343fb09c4d6bfcef1160f6cfa2` |
| Forward cut | `9fc7410bea87c355e159d3ec0a4a03350ee4e0e12b8c7dcf12664f6982e3d12d` |
| Tag-clock cut | `1e8e22ce4940f84e9029cc0b5d89277803f4dd40ab6a3047f23b35adcabd8f89` |
| Data cut | `7f75a09ce83fab8e85fbcfc60abcdf4e5fd6e4282aa8452904fd363e656de3a0` |
| Return cut | `78a86a7a9eea5698f79a5e3f4e4554da421508e91ec72938c3af0d33cdf018ef` |

Rebuild the current source-bound fixture with Yosys 0.33 and the pinned
interpreted terrain runner. Use a fresh local output directory; the command
writes a complete saved fixture before running its finite control schedule.

```sh
PYTHONPATH=src python experiments/step_control_timing/check_receipt.py \
  /tmp/shama-step-ticket-world --runner "$SHAMA_MCHPRS_TERRAIN_RUNNER"
```

`--prepare-only` saves and independently reads back the world without starting
native execution. The module also exposes the continuation-scenario and
single-wire copied-save helpers used for the saved pending request controls.
The reference engine SHA-256 is
`4d35567f88ba2609ef995619a06d70d87e28af02b343f6335128fb83270f6d8c`.

This qualifies the fixed controller/owner/tag fixture at its declared finite
divider boundary. It does not qualify all raw-counter storage FF timing, a
naturally reached bit-17 cycle, complete cold PC boot, real console routing or
global source/owner/tag transport in the assembled machine. These remain
separate acceptance gates; the component manifest keeps global runtime and
release eligibility false.

## Historical 19-cell controller

The following measurements belong to the earlier geometry. Its retained
receipt is historical evidence and is not reused for the current ticket paths.

The STEP button clocks a one-slot request register. The divider's low phase
allows the physical grant latch to follow that request. Its high phase holds
the grant identity until the actual generated core clock reaches the delivery
register. This removes the wide counter predecessor decode. A button held
through delivery creates a single request. A new press after delivery can
request another pulse during the high phase.

At that checkpoint both placement backends preserved the 19-cell STEP layout
and its two register pin locations under translation. The native check joined
that layout to the production 29-cell startup island with physical power,
divider, grant, reset and clock-return wires. It constructed an above-grass
world, independently read its 91,250 blocks across 728 occupied chunks,
exported all saved sections and executed the pinned terrain engine.

During 98,000 redstone ticks the setup admitted seven full 2,100-tick pulses
across twelve divider opportunities, including one unpaused pulse. The run
also exercised 69 raw reset pulses, a stopped and restarted raw clock, held
and high-phase presses, and reset with a pending request. Every edge of the
actual core output arrived at the STEP register clock 218 ticks later. The
seven request edges and 76 delivery edges met the required eight-tick setup
and two-tick hold. All Q transitions matched the captured D exactly seven
ticks after each clock. The final event queue was empty.

The retained [19-cell measurements](evidence/step-receipt.json) bind that
particular geometry, scenario and engine; the current command above rebuilds
the 25-cell fixture. The earlier test drove raw clock, divider and buttons at
boundary terminals. Whole-machine routes from the real console and counter,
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
