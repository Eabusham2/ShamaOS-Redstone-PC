# Tiered input FIFO

The circuit is the existing `shama_input` map. Two paired controller groups
occupy the same X interval at different heights. Each group has a full air
layer above its live roof and a passive support floor on the next tier.
The upper stair planner selects a private landing for each branch, then
clock matching runs again with the complete centered connector.

The compiler accepts the exact lowered 16-entry FIFO and its fitted
centered port bank. The map digest includes all directed pins and named
register bits. Replacing a slot bit, moving the capture epoch to an
unrelated input, or changing acknowledgment width invalidates this recipe.
To regenerate a candidate, use `fifo_rows.candidate` on a private copy of
the original compact FIFO. It consumes the placement because the ordinary
tier fitter translates whole child circuits in place. Connect the resulting
92 terminals to a newly routed board and check the assembled timing before
selection. A placement for the prior port coordinates cannot be reused.

## Chip-local comparison

| Measurement | Earlier placement | Candidate |
|---|---:|---:|
| X × Y × Z before rotation | 3,794 × 346 × 836 | 3,697 × 346 × 754 |
| Occupied chunks at the chip's own offset | 9,989 | 8,734 |
| Unoccupied chunks in that bounding rectangle | 2,625 | 2,402 |
| Unique blocks | 8,914,591 | 8,375,927 |
| Mapped cells | 3,336 | 3,336 |
| Clocked registers | 344 | 344 |
| Matched clock path in ticks | 591 | 585 |
| Minimum FIFO period in ticks | 4,893 | 4,706 |
| Minimum FIFO hold margin in ticks | 13 | 13 |
| Worst CPU acknowledgment-to-register path | 3,494 | 3,372 |
| Worst acknowledgment payload path | 4,887 | 4,520 |

The measured maxima decrease on 80 of 85 active register interface paths.
The remaining five increase by 6 ticks for `kb_cols[4]`, 3 for `kb_rows[0]`,
and 34 each for `queued_count[0]`, `[1]` and `[3]`. The 26 CPU acknowledgment
payload bits and the acknowledgment control all retain or improve their
individual bounds. The input capture chip and its synchronizers are separate.

## Verification scope

The exact graph, cut contacts, cell inventory, directed sinks, state labels
and clock arrivals are verified after placement. The four short vertical
interfaces have 159,156 active roof or support blocks and 55,048 passive
floor supports in the seam checks. A fresh portable chip replay checks its
inventory again.

The mapped queue test exercises 4,486 input edges against the independent
queue oracle, including reset, all occupancies, simultaneous arrivals,
priority eviction, held acknowledgments, duplicate events and mismatched
payloads. It compares every public output, occupied queue record, count
state, captured input and history value. The MCHPRS test separately
observes real repeater paths through both repacked tiers. It compares the
entire driven trace at 31 receivers with the literal timing predictions.
No saved-world runtime or complete-machine clock claim follows from the
chip-local checks.
