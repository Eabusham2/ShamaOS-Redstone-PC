# Implementation and release status

**Development and verification in progress; a complete running Minecraft world
has not been certified or released.** The package version `1.0.0` is not evidence
that all acceptance gates have passed. [REQUIREMENTS.md](REQUIREMENTS.md) is the
feature contract; [VALIDATION.md](VALIDATION.md) defines the evidence required.

## Current completion work

The [connected generator measurement](evidence/connected-current.md) is
**896 × 414 chunks with 237,912 occupied**. The generator checks
1,436 external signals, 1,665 device contacts and 6,557 clocked
receivers. The register bank drives another 512 indicators locally. The
42-tick oscillator at tap 8 gives a 21,504-tick Turbo period against
a 20,155-tick static minimum, leaving 1,349 ticks. The
[timing report](PERFORMANCE.md) separates core cycles from elapsed time.

The [control sweep](evidence/raw-clock/binary/plate-sweep-987.json)
tested both reset widths at all 42 phases. The [capture ring](evidence/capture-matrix.json)
also passed isolated tests for ordinary delivery, overflow and a stopped
reader. Whole-world emission, readback, chunk loading, interactive boot
and fresh-process persistence remain unverified.

The production CPU resets into [flash firmware](FLASH_OS.md). Boot,
lifecycle services, GUI drawing requests, ShamaFS and assembly share
`os.sys`. The previous four accelerators and the two assembler banks
are absent from the production hierarchy. Their original source and
measurements remain for differential testing and historical comparisons.
The CPU now uses a single compression engine for both hash instructions.
The GPU shares write decoding between painting and cursor changes. A separate
read path handles scanout.
The default capacities are now 128 KiB RAM, 256 KiB flash, 8 KiB executable
cache and 32 KiB VRAM. The 320 × 180 display and queue depths are unchanged.

The [connected RTL sessions](COMPACT_RTL.md) cover all nine applications,
including a saved and reopened document, an assembled user program and
a return to Desktop. The hardware counters track active CPU, SHA and GPU
cycles over the same interval. The firmware supports an eight-session
history, four memory views, on-demand Editor pages and installation of
new or updated executables. The periodic Miner run completed another 20
native attempts while the GPU rendered a queued snapshot. A register-only
input path returns ordinary events without spilling a full supervisor frame.
In the typing session, File Explorer needed 14 rows to select the document.

### Generator wiring and compaction

The [balanced search](OPTIMIZATION.md) compares both CPU/GPU schedules,
runs secondary routing on measured height profiles, and compares memory
layouts after matching the shell clocks, capture feedback and device buses.
The original controller and counter remain available alongside the
shorter circuits. The [13 routed examples](CHUNK_ESTIMATE.md#measured-circuits)
use 563,799 blocks in the selected layouts, down from 664,344. All 766
registers remain present. No selected minimum register period increased.
The PC forecast keeps the prior density assumptions.

The generator now tries fitting whole stacks behind the external contacts
and lowering the shared wiring over shorter components. These measurements
come from [small mapped circuits](../tests/test_shell_placement.py) in memory.
Both columns use the same components, connections and height limit within
each comparison. The reference is the previous generator's best stacked
or folded layout.

| Test circuit | Enclosing X × Z in chunks | Occupied chunks | Shell wire placements | Minimum register interval |
|---|---:|---:|---:|---:|
| Four components, Y301 branch limit | 89 × 18 → 42 × 19 | 720 → 348 | 38,252 → 13,412 | 580 → 514 ticks |
| Eight components, Y202 branch limit | 85 × 18 → 62 × 20 | 882 → 753 | 50,890 → 25,788 | 515 → 514 ticks |

All eight or sixteen register clocks arrived together in the routed timing
model. Both test circuits connect directly to an external clock. Both
correctly fail the 70-tick setup check, even with shorter wires. The
production PC has a separate clock divider. Its final size, complete
timing and in-game boot remain unverified. These test reductions cannot
be applied as a percentage to the full machine.

The compact generator binds 18 modules to the outer shell. The
[source check](COMPACT_RTL.md) elaborates 11 RTL implementations
and checks the interfaces of six physical storage banks and the input latch
bank. A separate test maps the
outer logic with only their port declarations, partitions the connecting
gates and checks the complete wiring again after setting the input clock.
The [device fixture](evidence/controller-routes.json) covers 1,948
top-level bits and 2,177 physical device contacts. This includes input
busy, SHA busy and Turbo. Earlier checkpoints predate one or more of
these controls and lamps.

The generator checks individual bit assignments against physical contacts
after moving the logic. It rejects a swapped display column, reversed memory
return, crossed control pins or a stale route plan. It also checks register
counts and delays against the routed clock inputs. A small in-memory circuit
exercises both pre-emission rejection and the final placement streams. The
real PC still needs these checks on its own placement.

At the standard grass height, the fixed devices in the balanced plan occupy
23,323 horizontal chunks inside a 389 × 107 rectangle. This includes all 106 memory banks
across RAM, cache, VRAM and flash. The six private stores and all other
logic and system routes are additional. Use `shamaos plan --chunks` for the
table or the connected `wired-footprint.json` for the full-machine result.

The [compact RTL session](COMPACT_RTL.md) exercises the current controller
interfaces with passive storage and a fast test divider. It reaches Desktop,
saves typed text, reboots, reopens that file, assembles a second document
and executes it. The captured output is checked against the font and
firmware memory counters. It is independent of saved-world qualification.

The earlier accelerator reference startup test uses a faster divider and passive storage.
It checks the firmware mount request, first 25 allocation bitmap writes,
first directory read, a key queued while paused and a deliberately blank
flash image. This test ends before loading Desktop. In the native world,
clock delivery, actual transactions, save and reopen still need end-to-end
qualification.

The isolated adder and shifter comparison used 2,998 mapped cells after
sharing, down from 7,393. A combinational proof checks the results and
relevant flags for every operand and shift count. Whole-word rendering
reduced a 320 × 40 status-band erase from 25,600 VRAM transactions to 400.
On the same initial image, skipping redundant namespace reads reduced
mount traffic from 35,383 to 3,607 accepted flash reads. No such local
measurement determines the whole PC's final chunk count.

The compact event queue uses 344 flip-flops, down from 488.
Each record keeps all ten controller bits and a lossless symbol.
The isolated 10,882-cell FIFO measurement describes the prior queue
and serves as the fixed scale for the estimate. The CPU and the FIFO
share the slower core clock. The three-stage input path
passed a source test covering 70 raw-clock phases with 101 ticks of row and
column overlap, 16 complete taps with the reader stopped, and clearing an
unread key on reset. The physical holding bank has 2,322 blocks before
shell routing. The directed feedback test models local dust, repeater and
comparator behavior. A game-engine test is still required.

### Saved-world and release tooling

The December 5 continuation adds bounded-memory native tick traces, the complete
515-register input/FIFO trace checker and a source-bound input snapshot bridge.
The bridge checks every final saved contact and independently re-exports the
restored save; actual production input replay remains a separate gate.
Generated and installed saves now retain independently checked ownership masks
when custom chunk tags disappear. Runtime snapshots carry ownership without
creating replacement initial-state fingerprints. Snapshot restoration keeps its
chunk inventories/digests in a temporary SQLite index with a 2 MiB page cache
and retains at most 32 output-region objects, while preserving complete readback.

Two fresh native engine processes exercised the new restore path on one chunk
containing eight circuit blocks. Each executed 18 redstone ticks with no pending
events, and both restores retained all eight owned blocks. The on-state was read
directly from the saved blocks before the second process switched it off.
Measured peak RSS was about 3.4 MB per process. This is a small persistence check,
not production-size resource fit, full input qualification or a complete PC boot.

Release tooling preserves exact comparator strengths/entities, binds archived
world bytes to the accepted inventory, and exports oversized machines as
complete count-safe Litematica collections with one shared placement anchor.
These packaging and saved-state changes do not open complete-world publication.
See [NATIVE_RUNTIME.md](NATIVE_RUNTIME.md),
[NATIVE_INPUT_LIFECYCLE.md](NATIVE_INPUT_LIFECYCLE.md) and [RELEASES.md](RELEASES.md).

### Earlier component checkpoint before the flash redesign

Nine of the thirteen direct logic partitions have individual placements.
The table shows the occupied X/Z chunks at each component’s own origin and
the width and depth of its enclosing rectangle, including gaps. The last
column counts chunks touched by the physical logic cells themselves. The
remaining occupied chunks carry wiring, supports, contacts or constant ties.

| Partition | Mapped cells | Port bits | Circuit blocks | Occupied chunks | Width × depth in chunks | Chunks with cells |
|---|---:|---:|---:|---:|---:|---:|
| Display bridge | 9,042 | 383 | 77,716,888 | 552,454 | 1,829 × 529 | 14,302 |
| GUI kernel | 19,728 | 1,031 | 272,454,096 | 1,218,046 | 5,601 × 478 | 6,588 |
| OS services | 55,549 | 1,043 | 431,363,084 | 2,952,380 | 3,910 × 1,150 | 93,070 |
| RAM controller | 1,220 | 205 | 10,987,362 | 67,432 | 327 × 336 | 320 |
| Flash controller | 1,258 | 231 | 13,230,778 | 85,721 | 278 × 402 | 594 |
| VRAM controller | 1,158 | 185 | 5,861,670 | 30,896 | 401 × 153 | 303 |
| Cache controller | 1,147 | 182 | 8,463,034 | 44,423 | 270 × 316 | 1,510 |
| Input and FIFO | 15,386 | 92 | 105,661,997 | 803,753 | 1,655 × 764 | 25,447 |
| Clock control | 650 | 75 | 2,401,356 | 30,146 | 1,495 × 429 | — |

On December 19, the horizontal projection of the first seven retained
`904c929` placements reproduced every previous occupied-chunk count.
The rebuilt input at `5d0eab8` reproduced its prior block count and the
exact 515-register probe file. Its block count is the recursive placement
count. The clock-control measurement counted the complete literal stream
from the four-child factory, with 734 physical cells after expansion.
The clock generator at the console is separate from clock control.

Controllers exclude the storage banks. These figures exclude global wiring,
and the plots can overlap or move when assembled. The whole-machine footprint
requires the final combined union. CPU, GPU, filesystem and assembler still
need complete placement. Planned clock matching does not establish electrical
timing at the receiving registers.

The input FIFO now samples all 53 raw input bits together before history and
admission consume them on the following raw edge. It preserves the 16-event
queue and eleven simultaneous arrivals, with one additional raw epoch of queue
latency. Reset clears both stages. The balanced native acknowledgement-prefix
logic has exhaustive Boolean equivalence coverage and a local timing witness;
complete input routing and request/payload coherence remain open. See
[CONTROLS.md](CONTROLS.md) for the exact observable behavior and timing scope.

Native fixture tooling also supports an optional pinned Direct graph backend.
Interpreted execution remains the default. Native lever/button interactions,
scheduled releases and selected saved-state fixtures pass backend parity
checks. Compiled execution rejects unsupported topology changes; it has not
qualified the whole computer. The
[`087b34d` CI run](https://github.com/Eabusham2/ShamaOS-Redstone-PC/actions/runs/47230140923)
passes with this optional backend enabled in required native coverage.

### Earlier component and software checkpoints

The December 2 continuation fixes the bounded packer's usable height before it
chooses vertical child placement. Each child now reserves the existing
14-block shell-branch clearance. The focused backend and CI-partition tests
pass all 48 cases, including native saved-world timing controls. Required CI
coverage remains complete, with one measured long lifecycle case moved between
jobs to fit their existing deadlines.

Editor and Files recheck selected file identity and size before handoff,
rename or deletion. Editor also checks the transferred document length while
reading it. This protects a file changed after selection. Shared kernel drawing
calls and shorter menu branches reduce Editor to 3,412 executable bytes and
Files to 3,212 bytes. Their fixed RAM peaks are 69,172 and 3,436 bytes. All nine apps, the complete source
and assembly limits, and the installed memory capacities remain in place.

The top-level clock return now comes from the actual clock contact of the
bus-arbitration register. Its stored Q retains the arbitration state, and a
separate isolated repeater returns the delivered clock. The native cell adds
eight blocks inside the existing 17×12 footprint. Saved-world positive and
cut-delivery controls check register captures and returned edges. The generic
planner, clock matcher, cut extractor and resource audits account for both
outputs. The complete system's distribution skew and reset timing still need
the assembled-machine run.

The complete fresh CPU graph exposed a two-bank routing limit. Adaptive
whole-domain allocation now fits its busiest parent into five separately
emitted banks, preserving the 4,096-terminal limit. Independent reconstruction
accounts for every one of its 379,189 signals and 23,739 clock leaves. Native
five-bank fixtures and a three-bank standalone export pass, including saved
readback and broken-delivery controls. Complete CPU placement is running;
the allocation result does not establish its size or operating clock.

The clock, startup and STEP path is now one source-bound physical island in
both generator backends and CI. It contains four separately mapped children
and four native wrapper cells: **650 mapped cells, 734 physical native cells
and 346 registers**. The current STEP child has **25 cells and two local
registers**, and the island has **75 public contacts**. The source issue
register samples its pre-edge D locally; a separate native tag samples that
same ticket at the actual bus-owner clock receiver and returns its Q. Local
issuance suppresses retries, and a new press remains blocked until the matching
receipt returns. The owner's original C/D/Q/Y remain intact. Shell binding
requires the mapped
`CORE_DIV_BIT=17` parameter and each child's real access/keepout contract.
The generated blackbox interface prevents Yosys from deriving a second clock
implementation while reconnecting the parent. All nested maps/logs, physical
layout assets and relevant generation sources are packaged or fingerprinted.
The island contains **2,401,356 literal circuit blocks** in a
**23,901×6,837×213-block** envelope (width × depth × height), before the external
owner/tag/return test routes. This is a component footprint, not the PC's size.

The [current STEP study](../experiments/step_control_timing/README.md) qualifies
the exact source-bound controller plus real owner/tag fixture for **200,000 RT**.
It retains the full 64-bit counter and replaces only the final bit-17 output
dust at a declared finite test boundary. All **97 issued ticket samples** match
the local and remote register D/Q values. Complete C/D waveforms preserve both
polarities with the same **1,856-RT** transport; tag Q returns in **1,674 RT**.
The **13 monitored FFs** meet minimum setup **8 RT**, hold **11 RT** and complete
clock phase **35 RT**, with no unexpected Q changes. Both resets publish zero
on all 64 counter contacts, including the genuine reset that cancels a request.
An older RUN receipt arriving after the next STEP issue retains the correct
ticket identity.

A genuine pending request is saved with an empty native event queue,
independently restored to Anvil, reopened in a fresh process and continued for
**13,000 RT**. All **17 selected waveforms** match the original trajectory.
Separate copies remove a real forward, tag-clock, data or return block; the
appropriate downstream stage stalls while **12/14/14/16 upstream waveforms**
respectively remain exact. The powered data path decays before sampling.
Each cut preserves its source save, unrelated chunk records and all comparator
entities. Runner/source end checks and empty event queues pass. The unchanged
original-path qualifier was also rerun successfully after its source files
became readable; the earlier interrupted wrapper remains recorded separately.

This evidence qualifies the fixed finite-divider reference fixture. It does
**not** qualify every raw-counter storage FF, a natural default bit-17 cycle,
complete cold PC boot, actual console delivery or global assembled-shell
transport. Those gates remain open, and complete-machine runtime/release flags
remain false.

The following reset/startup and joined measurements belong to the preceding
layout. They remain useful historical component evidence, but their full
346-register timing claim is not reapplied to the current STEP/ticket wiring.

The counter's delayed reset receipt was reconstructed after an interrupted
workspace session. Its new 40,096-block route has a fresh geometry fingerprint;
the earlier receipt's timing evidence is not reused for changed wiring.
Independent saved-world readback and a 38,240-RT native run checked 32 physical
captures, complete returned ticket/valid waveforms, setup/hold, the seven-tick
Q delay and an empty event scheduler. This is receipt-component evidence;
the separate joined result is recorded below.

The first complete joined capture exposed an 11-RT core-clock low phase and
a coincident startup feedback/data capture. An exact replay of all 21 startup
contact/register/output waveforms reproduced both faults. The joined island
now adds 3 RT on one exclusive, existing raw-to-core repeater; block count,
coordinates, contacts and the standalone startup geometry remain unchanged.
Independent native replay checks all four registers and 1,726 captures over
81,000 RT: minimum setup is 14 RT, hold 3 RT and clock phase 14 RT. Local reset
covers every raw-core high tick and remains asserted for 119 RT after the final
fall. A fresh native RUN snapshot matches this corrected geometry. The original
failed capture and the focused repair evidence are retained separately.

The corrected joined fixture now passes both complete timing reviews across
**three actual native executions of 81,000 RT each**. The runs use the same
saved world and inputs, with different trace selections: all **153 shared
waveforms** agree for every tick. The combined coverage checks all **346
registers and 114,726 physical captures**, every Q waveform at its actual
clock edge plus 7 RT, and all 64 published counter-bit waveforms. Minimum
setup is **14 RT**, hold **3 RT**, high phase **35 RT** and low phase **14 RT**;
the required 8/2/12-RT setup/hold/phase gates remain unchanged. Both Reset
requests coalesce into one reset epoch, and reset covers every source and
receiving-clock high tick. Global reset releases **838 RT** after the final
received high phase; the local startup margin remains **119 RT**. STEP receives
one actual delivered-edge acknowledgment and retains the late unacknowledged
request. Every run exits successfully with an empty event scheduler.

Including the external receiving-clock return, this saved fixture contains
**2,366,978 unique circuit blocks in 29,515 occupied chunks**. These results
qualify a warm fixture initialized from a native RUN snapshot. They do not
establish a cold PC boot, the complete machine's footprint or its global
clock/data timing.

Both real CPU/Services timer-ABI runs pass for divider bits 2 and 17, including
32-bit and 64-bit rollover. Each retires nine actual instructions; the larger
divider run compresses only idle low-phase intervals. The CPU and Services see
the same admitted divider-midpoint timestamp while native publication routes
settle. Existing startup/STEP, packaging/release and bounded resource/provenance
checks pass. The source-bound cache proofs pass again after restoring the
original synthesis error text; this changes no synthesis or acceptance logic.

The preceding integrated RTL checkpoint passes the complete Desktop → Editor save/cleanup → shutdown
→ erased-cache reboot → Files-to-Editor handoff at **7,465,933 raw cycles**.
Its first run hit the host's 600-second wall limit; an exact compiled-image
replay, with progress output enabled, completed in 665.002 seconds. Only that
existing case now uses the same 1,200-second host budget as the real-adapter
lifecycle cases; all functional assertions and the 30-million-cycle watchdog
remain unchanged. The typed-source → assemble → save executable → run → Home
flow also passes with the real production memory controllers at **9,476,888
raw cycles**. These are integrated RTL results, not saved-world execution.

General bounded placement now keeps original I/O near the root, places exterior
contacts near their connected children, and uses compact south-aligned rows
with explicit delivery clearance. Complete graph cuts are tried before a
two-bank fallback; each horizontal bank retains its 4,096-terminal ceiling.
The actual graph and I/O terminal loads are independently recounted. Exact
sparse occupancy masks and per-cluster indexes reduce temporary allocations
while preserving every literal state and isolation check. A bounded audit
cache replaces a second whole-graph segment index without dropping any
driver, sink, domain or topology comparison.

The complete retained `1a2d43e` filesystem, assembler and GPU graphs all pass
the current planner and independent reconstruction audit:

| Graph | Mapped cells | Original signals | Parents needing two banks | Largest bank / 4,096 |
|---|---:|---:|---:|---:|
| Filesystem | 226,476 | 226,629 | 6 | 3,946 |
| Assembler | 456,391 | 456,555 | 4 | 3,845 |
| GPU | 531,883 | 531,970 | 5 | 3,992 |

These runs preserve the complete source graph and all endpoints. They do not
emit or qualify the complete physical modules. The first assembler audit was
killed before completion; the bounded audit cache allowed the final retry to
complete, with approximately 2.00 GiB peak RSS. GPU audit peak was approximately
2.31 GiB. No routing capacity or conservation gate was relaxed.

The GPU remains the largest retained logic graph: **485,841 combinational
cells and 46,042 DFFs**. Its required 256-command FIFO holds an opcode and
five consumed 32-bit arguments per entry, or 43,008 nominal storage bits,
with dynamic read/write selection around them. This explains a major source
of state and routing cost, rather than assigning an exact physical footprint
to that substructure. The 16 KiB frame/text/sprite VRAM is external to this
mapping. Queue depth and all command features remain unchanged.

On the same complete 224-cell Services parent from the `1a2d43e` map,
placement changes reduce **571,248 to 405,092 unique blocks (29.09%)** and
**3,159 to 1,935 occupied chunks (38.75%)**. Its 54 inputs and 21 outputs remain
present. The envelope changes from **1,891×811×110 to 1,927×335×110**
(width × depth × height), a 57.91% reduction in ground rectangle.
These are literal component measurements, not a full Services or PC footprint.
All 405,092 compact blocks were independently reopened, and 32 coverage-selected
input vectors, using SAT for otherwise uncovered output levels, exercise both
levels of every output: 672 native output
assertions pass over 412,500 RT. The comparison uses cluster 776 of the complete
55,571-cell Services map with SHA-256
`7886f42491953fd420c3cb5d9843f8b0ed5b501a56abdab15a746afb0de5b341`.
The small two-bank saved-world pipeline passes both sparse and dense native
engines: 16 matching clock edges, zero skew and 798,720 compared trace samples.

The earlier compact-cache cold run completed 547 frames and saved-state
readback, but its later fresh-process reopen was interrupted. Its complete
transactions-and-reopen gate remains unconfirmed. No full-world validator or
release override has been added. A complete bounded-machine footprint,
clock/data closure, saved-world boot and user flows remain open.

### Earlier software and component work

The December 1 compaction retains 96 KiB RAM, 4 KiB cache, 16 KiB VRAM,
200 KiB flash and all nine apps. At that checkpoint the Editor peak was 69,244 bytes and
Files' peak was 3,588 bytes. Three 48-byte name buffers replace the 512-byte staging
area without moving the public name/context addresses or reducing source,
assembly or pathname limits. Files' corrected wrapped-line/CRLF scrolling
also saves 60 executable bytes. `python -m shamaos software-usage` reports
the current image; the [November 25 ledger](evidence/software-usage-2026-11-25.json)
and [regular memory geometry](evidence/four-block-memory-preflight.json) remain
dated comparison evidence.

Before the clock-control grouping, the raw timer and divider were combined
into one counter. Yosys 0.33 mapped that shell to
6,761 cells instead of 6,912, including 18 fewer registers and 6,514 fewer
cell-template blocks before routing. Formal checks preserve the visible counts
and reset behavior. The complete builder no longer adds the coarse plan's
400,000-block north offset to its already separated logic district.

CPU reset now empties the two 256-word stacks through their pointers, as app
replacement already did, instead of clearing all 512 backing words. Guarded
push/pop and call/return preserve capacity and overflow/underflow faults. The
existing CPU cases and an induction proof of every live stack entry pass.
The complete current CPU and Services modules also synthesize with CI's Yosys
0.33, mapping to 379,112 and 55,568 cells respectively.

General bounded partitions try a shorter exterior wiring apron with the same
collision, complete-pin and clock checks. A placement or private clock-capacity
failure retries the conservative geometry; the measured startup, STEP and cache
layouts retain their existing policies. A 225-cell Services parent shrinks from
494,446 to 460,142 unique blocks and from 735 to 479 blocks in depth. Its saved
world was independently reopened and replayed through 720 native output checks.
These are component results, not a complete-machine footprint or boot result.
A larger placement-only diagnostic on the preceding 55,039-cell Services map
reached a complete 13,974-cell subtree with 145,003,842 literal blocks. That
checkpoint does not establish whole-Services clock matching or operation.

The integrated RTL flow with the shared counter and compact filename buffers
passes Desktop boot, Editor creation/save/cleanup, erased-cache reboot and
persistent Files-to-Editor handoff. It uses behavioral memory adapters; the
subsequent stack-reset change is checked separately above. Complete saved-world
operation remains an open gate.

The [exact chunk-loading functions](WORLD_LOADING.md) now use the saved
occupied set and regenerate all coordinates on installation. They preserve
pre-existing forced tickets; actual server coverage and client rendering are
still separate gates. Oversized bounded partitions now use a conservative
graph-cut fallback while retaining the physical router's 4,096-terminal limit.
Its [services graph audit](evidence/services-graph-cut.json) conserves all
55,107 cells and 1,259 clock sinks for that recorded source. Complete physical
services placement and timing remain unfinished.

The older complete-cache workflow has now been collected and confirmed passed;
[CACHE_VALIDATION.md](CACHE_VALIDATION.md) separates that source-bound result
from the new compact cache run. The latest STEP integration retains its
accepted local startup/STEP timing; complete counter, console and core-clock
distribution remain separate physical integration work.

The [held counter source](../experiments/completion_candidates/README.md)
remains a historical recovery archive. The current production island adds
the reset-receipt and actual delivered-edge ownership mechanisms; it is not
an unchanged promotion of that candidate. Earlier joined
physical tests found an old counter midpoint arriving after reset release,
and STEP storage losing a request without a real admitted clock pulse.
The [retained STEP negatives](../experiments/step_control_timing/README.md)
include a finite counter stop before the predecessor value; root reran all
three saved worlds and matched the recorded per-tick results. A separate
[reset-receipt component](../experiments/raw_counter_timing/reset_receipt/README.md)
passes all 70 tested relative clock phases. Root repeated its positive and
old failing world and independently checked all 4,022 receiving register
edges. The later STEP implementation acknowledges the actual delivered core
edge; the local joined startup/STEP proof is recorded in the same STEP study.
Complete console/counter connections remain open. These component results do
not certify the full machine.

Required CI now assigns the four expensive lifecycle cases and the remaining
SoC cases to separate jobs. The retained baseline took 2,078.401 and 2,108.013
seconds respectively; the original combined job took 4,188.577 seconds out of
its 75-minute limit. All three jobs collect the same complete suite, and the
aggregate still requires each collected case and every setup/call/teardown
exactly once with zero skips. The [timing receipt](evidence/ci-system-balance-2026-11-24.json)
and [80 focused CI/release checks](evidence/root-ci-scheduling-2026-11-24.xml.gz)
record the scheduling change. The exact revised CI run is still required.

The production startup integration at `d85013b` passed all **thirteen** physical
synthesis partitions and final reconnection in
[run 45375342889](https://github.com/Eabusham2/ShamaOS-Redstone-PC/actions/runs/45375342889).
Both Ubuntu platform jobs, RTL and the world backend passed. The component
partition passed all 2,092 selected tests without skips; root independently
matched every recorded setup/call/teardown and JUnit case to its collected node.
The processor/OS partition is still running. The Windows jobs failed during collection because
an archived input-fixture helper imported the Unix-only `resource` module.
The correction at `ea03c06` keeps the native resource limit mandatory and makes
only the frozen offline replay portable. Its
[fresh CI run](https://github.com/Eabusham2/ShamaOS-Redstone-PC/actions/runs/45378669366)
has not passed yet. Subsequent commits require their own platform results.

The [independent default-height input review](../experiments/input_receiver_review/README.md)
rechecks all 141 saved cases, 6,793 physical gestures, 1,001,128 qualified
register samples and 428,970 controller-edge-word apertures. A fresh engine run
reproduces the positive sequence; the retained physical one-tick clock-skew
failure is reproduced and rejected. Fresh decoding/export also matches the
saved 156-chunk world's complete section stream. These results stop at the
physical samplers. The producer's source bundle and mapped classifier replay
are retained research, not an activation of the unfinished whole input path.

Checkpoint `99ee940` completed [all 20 standard CI jobs](https://github.com/Eabusham2/ShamaOS-Redstone-PC/actions/runs/45340047612).
That run includes all twelve mapped partitions and reconnection; it does not
cover the subsequent input repairs or certify complete-cache execution.
The reviewed production follow-up is `6785ca9`, with archive-only startup
research in `f7f2755`. A [new complete-cache run](https://github.com/Eabusham2/ShamaOS-Redstone-PC/actions/runs/45351382058)
is bound to `6785ca9`; the [new CI run](https://github.com/Eabusham2/ShamaOS-Redstone-PC/actions/runs/45352217215)
is bound to `f7f2755`. That CI run passed 19 jobs, then its behavioral job
reached the 75-minute limit; the run is cancelled, not green. Required CI now
executes the component and complete-SoC tests in separate jobs, with an
aggregate that rejects omitted tests, skips and interrupted reports. The
complete-cache run subsequently completed successfully; its retrieved result is
recorded in [CACHE_VALIDATION.md](CACHE_VALIDATION.md).

The `99ee940` full-cache workflow stopped during physical geometry: one clock
branch needed 36 ticks more delay than its private route could provide. The
[targeted reservation retry](../experiments/memory_controller_runtime/guarded_clock_reservation/README.md)
retains the exact mapped graph and extends only the affected routing group.
It passes full controller placement and matching for all 116 register clocks,
with 17,597,778 unique controller blocks. This is not a connected-cache chunk
total or an electrical result by itself. The subsequent complete saved-world
run passed; the newer compact geometry requires its own fresh validation.

The physical clock now includes a start/stop interlock. Once Power and the
shutdown hold are low, it settles without pending engine events. Actual-engine
tests cover every stop phase, save/reopen, held shutdown and rapid reactivation;
an active clock remains rejected by the snapshot writer. Its 1,485 blocks fit
the existing 17-chunk footprint. The full machine must still demonstrate that
its shutdown logic releases the hold and all other circuits settle.

The [native Editor lifecycle runner](NATIVE_EDITOR_LIFECYCLE.md) now connects the
physical console scenarios to shutdown, native snapshot restoration, a fresh
engine process, and independent flash readback. Its mandatory flow types and
saves `X.TXT`, types and assembles `Z.ASM`, runs it, powers off, reopens the save,
and opens `X.TXT` through Files. Source, topology, engine, storage and execution
records are bound together. Root review passed 81 focused lifecycle, console,
screen-title, flash and packaging tests with no skips. Bounded native fixtures
exercise persistence and rejection paths; the complete ShamaOS world has not
yet passed this flow. The full-world acceptance registry remains empty.

Two production timing domains remain under repair. The original joined
power/reset circuit could release reset with raw pulses still in flight. Its
replacement is a named local startup partition, retaining a held reset receipt
and a physical acknowledgment from the inhibited clock path. Both generator
backends and synthesis CI use its measured placement and private clock delay.
Independent saved-world tests pass cold power, manual reset, shutdown, reopen,
standing acknowledgment and immediate power at load. All four register apertures
pass, with a deliberately insufficient delay retained as a failing case.
The external oscillator/hold loop, raw counters and downstream clock/reset
distribution still need complete physical timing. A new diagnostic placement of
all 573 mapped cells in the shared raw counter has a shortest structural
bit-0-Q to bit-1-D path of 1,137 redstone ticks before output/setup allowances,
against the required 70-tick period. Clock matching also lacks 517 ticks of
private branch capacity in that layout. These are routing/timing diagnostics,
not a native execution result; the diagnostic padding was not promoted.

The full input path also needs physical closure at that raw period. The complete
registered storage bank below passes independently; sparse event admission,
queue handoff and cross-clock acknowledgment are still integration work.
Neither a unit clock test nor a console-to-RTL trace closes those gates.

The retained [level-request startup study](../experiments/soc_startup_timing/level_power/README.md)
now passes its four-word physical timing and repeated saved-world restart
cases, including a genuine saved acknowledgment lever. Its tested three-delay
network is a historical private layout. The newer
[named startup implementation and independent reload audit](../experiments/named_startup_domain/INDEPENDENT_REVIEW.md)
are retained separately, without replacing the original evidence.

The [16-by-32 input store](../experiments/input_storage_bus/README.md) passes
all 512 cells and save/reopen at a 41-tick interior launch phase. An independently
written review reads the raw D/lock/Q arrays and directly decodes Minecraft's
packed block states. It reproduces 8,000 selected writes, 38,592 inhibited
observations, all 512 reopened bits and the 34–49-tick common terminal window.
The earlier 33-tick launch still produces 13 one-tick hold violations despite
correct final values. A later [registered-bank fixture](../experiments/input_registered_bank/README.md)
connects every data lane and all sixteen row selectors. It passes 2,048 writes,
38,912 retention observations and all 512 stored bits after native reopen.
Root independently rederived those counts from the actual saved-lever uses,
raw launch/storage traces and packed Anvil values. Adding six physical ticks
to its row controls fails data and retention checks. The complete input queue
and its clock crossing remain separate, unfinished gates.

The input regression now also replays the production-mapped JSON, rather than
only the source RTL. It found that Yosys 0.33 widened an event-code expression
inside a concatenation and discarded the controller snapshot bits. Explicitly
sized fields retain those bits. The corrected image has 21,627 cells; the older
18,030-cell and 19,049-cell figures describe incomplete payload hardware and
must not be counted as accepted size reductions. The retained
[mapped-input regression](../experiments/input_fifo_equivalence/README.md)
compares all public outputs and every stored FIFO record with an independent
queue model. These transaction checks do not establish the raw clock's
electrical operating rate.

## Earlier owner request tracking

The numerical checkpoints below describe their original revisions. The
[December 28 amendment](INITIAL_SPEC_AND_TRANSCRIPTS.md) sets the current
capacities. See [current completion work](#current-completion-work) above.

The recovered 4 KiB cache revision
[`5544920`](https://github.com/Eabusham2/ShamaOS-Redstone-PC/commit/55449200dc2513b114ec988938ab58c50c8a4dd5)
passes all twelve physical synthesis partitions, their final reconnection, RTL
and exact world-block-state CI jobs in
[run 43540334000](https://github.com/Eabusham2/ShamaOS-Redstone-PC/actions/runs/43540334000).
Its four platform jobs exposed a stale specification-heading assertion and,
on Python 3.11, a different representation of an empty AST field. The followup
corrects both while preserving the exact pinned source hashes and strict
rejection of unreviewed changes. The
[failure and correction record](../experiments/firmware_cache/evidence/ci43540334000-platform-fix.md)
retains the original failures. Renewed platform and full behavioral CI remain
required for the followup; partition synthesis is not saved-world execution.

The retained checkpoint with all 20 CI jobs green, including full synthesis, is
[`1c1b3a1`](https://github.com/Eabusham2/ShamaOS-Redstone-PC/commit/1c1b3a150ec0a5abbc7cd697da35e0298298e197).
Its [exact-commit CI run](https://github.com/Eabusham2/ShamaOS-Redstone-PC/actions/runs/43364358101)
has completed with all 20 jobs passing, including all twelve physical synthesis
partitions and final reconnection. The newer `4637405` checkpoint completed its
seven executed platform/RTL/backend/behavior jobs; full synthesis was skipped
for that non-RTL revision. Neither result is evidence for the new cache changes.

On November 13, 2026 (America/Chicago), the owner reopened app/cache optimization
and requested much smaller cache construction. The implementation now uses **4 KiB cache** with the
original **8 KiB executable RAM window**, and reduces all nine shipped binaries.
Editor is 3,412 bytes, Files 3,212 and Miner 5,004. Miner uses a 908-byte RAM tail.
The current installed image uses 142.5 KiB / 71.25% of the unchanged 200 KiB
flash. [CACHE_REDUCTION.md](CACHE_REDUCTION.md) records the measured savings,
source identities, instruction semantics, tests and remaining physical proof.
The current CI scopes are recorded above. Completing physical routing,
saved-world operation and the release is still the overall objective.
The table distinguishes completed code/component work from the remaining
complete-world deliverable; it is not a percentage-complete estimate.

| Requested work | Verified progress | Remaining acceptance |
|---|---|---|
| Reduced RCC and 200 KiB flash | 96 KiB RAM, 4 KiB cache, 16 KiB VRAM and 200 KiB flash; all nine shipped apps and full editable sources retained | Exercise the same capacities in the completed physical computer |
| History save copy at most 8 KiB | 128-byte record journal plus 24-byte descriptor in reserved metadata; all 256 records and interrupted-save recovery retained | Full-world persistence across actual shutdown/reopen |
| Compact above-grass build | Memory stacks stay above preserved grass; screen uses 108 occupied chunks; all 79 actuators fit a walkable 16×16 area | Finish the logic and connecting wires, then report their actual complete union |
| Editor/Files/Miner and capacity protections | Full-source editing, folders/handoff, assembly, both hashing paths, resource cleanup, graceful fault recovery and 95% flash warning/protection exercised in software/RTL | Repeat the complete user flows on the saved full world |
| Faster and smaller circuits | Shared assembler arithmetic, compact software/workspaces, binary row addressing and upward memory returns implemented; timing tradeoffs documented | Scale bounded routing and close complete clock/data timing |
| Component colors | Colors replace existing supports without adding blocks or enlarging the build; actual-engine fixtures pass | Inspect the final complete build and screen in the client |
| World ZIP, schematic, installer and simple guide | Packaging/workflow and copied-world installer implemented and tested; README includes acceleration and viewing guidance | Generate and validate the full world before publishing these complete-machine assets |
| Agents implement, audit, then redistribute | App reductions and ISA/backing reviews complete; physical cache routing, independent conservation audit and native runner restoration active; root independently reviews results | Continue through full routing, loading, runtime and release acceptance |

The four-block bit pitch reduced the device union to 21,397 occupied chunks.
Aligning the decoders and staggering flash brings it to **20,627 occupied
X/Z chunks** and preserves all 2,588,672 stored bits. This subtotal
excludes synthesized CPU/GPU/assembler/OS logic and their connecting routes.
**No verified complete-computer chunk total or complete-world download exists
at this checkpoint.**

### Implementation gaps recorded for the single-bank revision

These are remaining engineering tasks, not merely pending test executions:

1. The explicit `generator.logic_backend="bounded"` path now connects complete
   mapped partitions, their exterior contacts, the original mapped shell,
   resource finalization and global routing to the production world writer.
   Its small complete test top passes native save/reopen and actual global-input
   execution. All thirteen direct production partitions still need accepted
   complete placement, interconnection and runtime. The clock-control partition
   contains four nested children. The current command uses the compact bounded
   path and the library preserves its flat fallback.
2. The rebuilt 4 KiB cache controller has a registered write commit and a
   physical gate that starts unpowered. A saved two-row fixture retained its
   preloaded bits during delayed reset, accepted a deliberate write, and
   retained the result after reopening. The guarded cache mapping has 182
   original port bits and 116 register clocks.
3. The compact guarded controller has connected geometry and a completed cold
   native run; its interrupted fresh-process reopen still needs confirmation.
   The full
   cache includes its decoder, 32,768 storage bits and
   77 external nets. The [physical cache workflow](CACHE_VALIDATION.md)
   checks placement, native world readback, delivered clocks, transactions and
   saved-state reopening. The [earlier one-bank union receipt](../experiments/memory_controller_runtime/current_four_kib/evidence/connected-union-checkpoint.json)
   covers the unguarded controller.
4. Complete clock/data timing and a loaded/ticking-chunk arrangement remain
   unproved. The existing conservative core divider is not a measured usable
   clock rate; the raw input domain also needs its own physical timing proof.
5. The native Editor lifecycle runner is implemented, but its positive run on
   the complete production world is pending. It does not certify the remaining
   apps, mining, capacity faults, relocated installation or the client/loading
   setup. The empty `release_acceptance._FULL_WORLD_VALIDATORS` registry
   deliberately prevents its bounded fixtures or supplied pass labels from
   publishing a complete world. Full release acceptance requires those
   additional measurements on the same finished machine.

A new development build path, `tools/build_bounded_partition.py`, now connects
the complete bounded planner/placer to native world output. It requires the
exact mapped-input digest, checks every original cell/net/port against that
graph, forms an exact disk-backed block union, writes native Anvil regions and
independently reopens them. Its 26 focused cases include an actual saved/reopened
register pipeline and rejection of corrupted region data. Root independently
reran 42 combined exporter and geometry-recovery cases and all 34 cache
preparation/clock cases without skips; the
[root review](evidence/completion-checkpoint-root-review-2026-11-13.json)
records their exact sources. This exporter
does not replace the flat complete-machine default; electrical route
isolation, external accessibility and full runtime acceptance remain explicit
unverified fields in its reports.

The separate [opt-in production backend](BOUNDED_BACKEND.md) now supplies the
whole-system builder connection. Its 17 focused cases and 29 existing flat,
synthesis, world and interface cases pass without skips. Root independently
reran 27 backend/resource cases, including both native runtime schedules. The
four-cell complete mapped test top retains reversed bus wiring and constants;
its actual production global clock/data routes reach the bounded hierarchy
after saving and reopening 796 chunks. All twelve tested transfers pass at a
512-tick half-period; a 20-tick half-period produces six detected misses.
Conservative resource rejection happens before the expensive full logic union,
and the measured complete logic keepout reaches the global router. Reused
placement objects must also retain exact planned clock matching. These are
builder integration and small-system proofs, not full ShamaOS execution; the
[independent review](evidence/bounded-backend-root-review-2026-11-13.json)
records the exact scope and sources.

### Retained two-bank physical-cache evidence

The following measurements use the historical 8 KiB mapping and its frozen
sources. They are comparison and method-validation evidence; they do not certify
the current 4 KiB cache or its newly mapped controller.

The complete 1,144-cell cache controller has a retained placement with all
183 original port bits and 115 register clocks. Its exact block union contains
**10,607,088 unique blocks across 44,370 occupied chunks**, before either 4 KiB
memory bank or their connecting routes. This standalone controller measurement
is separate from the regular-component subtotal and cannot be added as a final
computer footprint. All 56 native region files have now been independently
reopened with the exact block/chunk counts and preserved terrain; this is a
complete controller development world, not a connected cache. The planned
common clock delivery latency is 2,642 redstone
ticks; that is not a measured operating period or a complete timing result.
The [cache integration experiment](../experiments/memory_controller_runtime/README.md)
retains failed clock-space attempts, the accepted layout and its frozen sources.
Its first full native clock attempt was killed externally after 123 seconds at
2,918,304 KiB peak resident memory, before producing any result. The specific
kill cause is unconfirmed; the 351,361,973-byte validated input stream and native
world remain reusable. The
[interruption record](../experiments/memory_controller_runtime/evidence/cache-controller-native-clock-interruption.json)
keeps this execution incomplete and leaves clock/runtime acceptance false.

A subsequent exact lazy section representation retains all 1,064,880 section
records while avoiding full arrays for their 895,464 uniform air sections. The
saved controller then completes both native clock probes. All 115 register
clock pins receive three identical 8,192-tick pulses; three deliberately
too-fast one-tick pulses merge into one five-tick pulse and are correctly
rejected by the clock gate. Both runs initialize all **56,041,968 saved non-air
blocks**, including terrain. Independent review checks all **10,985,490 trace
samples** and the exact saved input/scenario hashes. This establishes controller
clock delivery at the tested spacing, not data capture, connected cache
transactions or a whole-machine clock rate.

An audit of the earlier controller placement found 87 of 183 straight external
port approaches obstructed. Additional real wires now carry original ports
through their ancestors to exterior contacts in a small complete pipeline;
the original graph pins remain intact. Passing and deliberately too-fast
engine tests exercise that circuit, and a separate manifest retains every
added wire. A saved/reopened small pipeline also matches every positive and
deliberately too-fast reference signal, and actual external-router wires reach
all six exterior pins without entering the component volume. The earlier
1,228 MiB and 2,048 MiB capped full-controller trials both ended incomplete; the
latter finished delivery of all 183 pins through an ancestor but exhausted its
memory budget at the final root. Their incomplete evidence remains retained.

An exact packed parent-union collector then completed the exterior geometry
within the same 2 GiB cap. Its first layout was rejected because two clock
branches lacked delay capacity. A targeted real track reservation, applied to
the entire affected sibling group, now passes the unchanged clock matcher and
full independent literal union. The accepted controller plus exterior wiring
contains **27,156,924 unique blocks and 136,764 occupied chunks**, retaining
all 1,144 cells, 183 exterior pins, 1,484 graph contacts and 494 exterior-wire
handoffs. All 115 planned original-pin-to-register paths match at 3,843 redstone
ticks; the exterior common prefix and actual operating period remain separate
runtime measurements. The full checked run used 928,456 KiB peak resident memory.
This measurement is separate from the regular-component subtotal and excludes
both cache memory banks and their external connections. For the combined
controller, exterior wiring, both full banks, decoder and all external routes,
two independent union methods now agree on **37,102,012 unique blocks and
192,026 occupied chunks**. The
[retained geometry checkpoint](../experiments/memory_controller_runtime/evidence/connected-cache-union-checkpoint.json)
binds both collectors and their frozen sources. Native writing and readback were
underway when that checkout was interrupted; their completion was not recovered.
Connected cache transactions and persistence have not yet passed. This is a cache-fixture measurement, not the
complete computer's footprint.

The [pinned server/client loading audit](../experiments/world_loading_audit/README.md)
confirms that successive legal vanilla Java 1.20.4 `/forceload` commands can
request the occupied chunk set; actual resident chunks, host memory and achieved
tick rate remain unmeasured. The stock MCHPRS server's plot boundaries and
idle-plot ticking need implementation changes for this geometry. The current
viewing lip also needs a lamp tracking radius of 39, beyond vanilla's server
limit of 32. A closer viewing position is under review; no actual client viewing
or playable-server acceptance is claimed.

## Historical 200 KiB / 8 KiB-cache integration checkpoint

The restored checkpoint implemented the earlier capacity
amendment: **96 KiB RAM, 8 KiB cache, 16 KiB VRAM and 200 KiB
flash**. Its full installed image is 162,304 bytes / 158.5 KiB / 79.25%, with
all 32 entries and their contents preserved. The flash guard is 190 KiB.

Miner history now uses a 128-byte record journal in reserved metadata, below
the requested 8 KiB temporary-copy budget. All 256 records remain. Its final
focused regression passes **76 tests without skips**, including every actual
transaction-write prefix, repeated recovery, corrupt journals, extent ownership
and reused entry slots. A matched controller benchmark changes one save from
99,919 to 805 cycles; [MINER.md](MINER.md) records its precise scope and hashes.

The complete upright screen passes real GPU → display bridge → physical lamp
replay, checking all 57,600 outputs after 73 actual-engine steps. Its 500 native
terminal escapes now fit a bounded expanded south corridor with collision and
envelope checks intact. This proves those escapes, not all final system routes.
An upward memory-return redesign passes **62 production/partial/saved-world
regressions without skips**, retaining every memory bit. The default regular
geometry is **23,328 occupied chunks / 86,000 envelope chunks**; logic and global
routes remain additional. The fresh integrated 200 KiB SoC regression passes
**19 tests with zero failures, errors or skips**; its exact source hashes and
observed outputs are retained in
[the SoC report](evidence/soc-200-journal-2026-11-13.json). The exact-commit CI
remains a separate required gate. Its first run exposed a stale host OS model
that still copied the entire history; that path now uses the fixed 128-byte
record journal and preserves the firmware's complete record/state format.
The subsequent exact-commit run passed 842 behavior/redstone tests and exposed
one stale keyboard test that sampled before the relocated column signal arrived.
The corrected test preserves full pulse/isolation checks and now verifies all
4,480 key/clock-phase combinations. The corrected `c3315eb` revision now passes
all 20 exact-commit CI jobs, including 986 required behavioral/redstone cases
with no skips and both saved-world fixtures. Newer local work requires its own
exact-commit CI result before receiving the same status.

## Connected routing and saved-world execution checkpoint

The experimental complete-graph planner now has independent conservation checks
for every original cell, port, signal sink, constant and clock leaf. Its 29-case
regression rejects missing hardware, disconnected extra links, invented nets,
changed inventories and false summary hashes. A separate recursive placement
path binds planned parent/child interfaces to actual shared redstone contacts.
The current placement, local-router and external-router regressions pass 49
distinct cases in an independent review. Production generation has not switched
to this experimental path.

The connected pipeline has also been saved into native Anvil chunks and reopened.
Its seven bounded routing domains preserve all 18 physical handoffs. A correctly
timed run matches 745,472 dense-engine output values; a deliberately too-fast run
matches 304,640 values, including eight incorrect register transfers. The latter
is a required negative control: a loader must preserve a real timing failure.
The first four 256-cell groups from the complete mapped display bridge generate
without dropping circuits. The first materialized group's union is 1,287,608
blocks and 9,332 occupied chunks. These are subtree measurements, not an estimate
of the complete bridge or computer. Larger connected placement and global clock
timing remain substantial open work.

A subsequent complete 1,024-cell subtree passes the same literal geometry and
isolation checks: 28 modules, 1,500 shared contacts, **11,324,130 unique blocks
and 55,494 occupied chunks**. Its two vertical tiers and two horizontal stacks
fit Y=-60..181. All eight recorded generator source hashes match the published
checkpoint. This substantial wiring cost is preserved in the
[subtree report](../experiments/partition_placement/evidence/parent-221-north-workload.json);
it is neither full-bridge runtime proof nor part of the regular-component
23,328-chunk subtotal. Raising parent export contacts and shortening their
clearance corridors is being measured separately before any default changes.

The isolated [raised-export experiment](../experiments/partition_placement/raised_exports/README.md)
now has a composable 256-cell result: **916,260 unique blocks and 4,275 occupied
chunks**, down 28.8% and 54.2% respectively from the same original subtree.
It measures the complete routing extent and rebuilds until every export is at
the actual outer face. The first smaller fixed-apron result buried exports and
was rejected. The small connected pipeline falls from 90 to 74 chunks and
preserves its passing and deliberately too-fast native-world traces. The
1,024-cell trial completed route generation but was interrupted during its final
exact block-union check; it has no accepted chunk count. Production geometry
defaults remain unchanged.

The separate [branch-column experiment](../experiments/partition_placement/branch_columns/README.md)
removes another 116 blocks on that small pipeline, with its 74-chunk footprint
unchanged. Its 67 original-router and 45 combined placement/clock cases pass.
A conservative escape-prefix precheck also preserves the independently audited
64-case geometry corpus. Its completed 896-endpoint comparison matches all
8,472,352 directional block-state operations, but allocation is 3.26% slower in
that run, so the candidate remains experimental. The retained comparison and
its subsequent binding/worker-cleanup guards are described in the
[experiment report](../experiments/partition_placement/prefix_precheck/README.md).
Neither experiment weakens the existing collision, headroom or timing checks.

The [native-world runner](NATIVE_RUNTIME.md) now imports every saved section into
one connected sparse world using the pinned engine's real scheduled redstone
behavior. An explicit terrain-registry extension preserves grass, dirt and
bedrock without changing redstone rules. A full saved/reopened 4 KiB bank passes
623,008 output assertions over 81,920 redstone ticks, retaining all 32,768 bits,
32,768 comparator entities and 6,732,672 saved native blocks including terrain.
The independent importer/runtime review passes 39 cases without skips. This
proves a complete memory bank, not a booted full-capacity computer.
The [root review report](evidence/bounded-native-root-review-2026-11-13.json)
retains all 153 distinct passing planner/router/importer, benchmark-guard and
console cases, exact reviewed source and runtime binary hashes, and the scope of
these checks.

The next persistence checkpoint executes writes in the actual engine, saves the
resulting quiescent block states and comparator strengths, restores a fresh
native world, and reads it in a second engine process. All 128 stored bits are
independently checked before that process starts; its 1,449 read assertions pass
after 1,932 write-phase assertions. All 37 original chunks and the one additional
runtime chunk remain. The final independent root regression passes **133 cases
without skips**, including malformed snapshots, exact source/digest binding,
analog comparator strengths, missing-chunk rejection, partial-directory cleanup
and concurrent-destination protection. The
[persistence report](evidence/native-persistence-2026-11-13.json) records the
exact sources and runner. This experimental Linux restore path requires zero
pending scheduled ticks; it does not claim to serialize active circuits or the
complete computer.

Two further [native register-persistence cases](evidence/register-persistence-2026-11-13.json)
retain four nonzero physical registers with the clock stopped high or low and
all data inputs cleared. Native latch/output states are inspected before a fresh
engine process holds them unchanged and then captures new data on the next edge.
The unchanged initial world fails the specific retained-bit negative control.
Both cases pass; production persistence and register sources are unchanged.

Selective native-runner traces now retain chosen signal samples while leaving
every declared boundary/continuous assertion intact. The native memory fixture
keeps all 320 boundary checks and identical saved circuit states while reducing
retained samples from 71,680 to 3,584. Wrong untraced bits still fail at the same
tick. The independent root regression passes **60 cases without skips**, covering
legacy traces, loading, native memory persistence and both stopped-clock register
cases with the rebuilt ordinary and terrain runners. The
[report](evidence/selective-trace-runtime-2026-11-13.json) retains their exact
source and binary bindings. This reduces validation capture costs; it is not a
Minecraft execution-speed claim or a complete-cache runtime result.

A further independent review passes all four
[physical-console-to-input-RTL cases](evidence/console-input-integration-2026-11-13.json)
without skips. Actual native and exported waveforms exercise both keyboard banks
at all 70 raw-clock phases, all ten controller buttons, Shift, held acknowledgements,
FIFO order, urgent-action priority and overflow. Unmodified traces deliberately
fail capture at a 140-tick raw period. This connects the measured source interface
to real RTL behavior; it does not close propagation timing inside the complete
mapped input circuit or the whole machine.

The new [generated-clock regression](evidence/generated-clock-hierarchy-2026-11-13.json)
also passes five focused cases in both the implementing agent's run and an
independent root rerun, with no skips. A real native divider drives two downstream
registers across four hierarchy levels. At the passing test rate, both clock
leaves receive all 16 generated pulses with 133-redstone-tick source-to-leaf
delay and no observed skew. Removing a real delay modification produces detected
skew even though the settled data remains correct; a too-fast clock produces
missing pulses and incorrect divider transfers. An unbalanceable layout is
rejected with complete rollback. These negative controls verify the timing
checks on this fixture, not the final computer's clock rate.

The complete graph's remaining routing, clock/data timing, loaded-chunk behavior,
in-client view and end-to-end application flows must pass on the actual finished
world before its release ZIP or schematic is ready. Existing software/RTL tests,
native fixtures and successful synthesis do not substitute for those gates.

## Implemented in code and exercised behaviorally

- 32-bit CPU, sixteen registers, complete integer/logic/branch/memory instruction
  families, bounded 256-entry stacks, defined faults, counters and flush behavior.
- Native SHA with inspectable state, and independent assembly double-SHA with
  complete-byte comparison, configurable header/target, counters, stop/resume,
  nonce exhaustion and 256 × 128-byte persistent history.
- Native-resolution GPU primitives, complete printable ASCII including lowercase,
  dirty-row updates, nondestructive cursors, queue/backpressure and fence semantics.
- Full-source Editor, filesystem-backed Explorer folders and handoff, separate
  source/binary output, cancelled destructive confirmations, settings persistence,
  Paint cursor and the shipped Terminal/Calculator/Monitor/Desktop programs.
- Owned resources, dirty save on app close, memory/cache clearing, orderly paused
  shutdown, immutable boot-ROM recovery after cache clearing, and boot failure
  diagnostics under explicit test.
- ShamaFS canonical paths/directories, handle ownership/transfer/cleanup,
  copy-on-write data replacement, a replayable metadata journal, bounds checking,
  full-disk/table errors and interrupted-write recovery.
- Queued keyboard/controller events with Shift and held-acknowledgement handling.
- Native Java 1.20.4 world creation, exact block-state saving, independent readback,
  corruption/collision/resource checks and a small saved-world runtime fixture.
- Portable ABC option detection and semantic enabled/reset flip-flop lowering.

The integrated SoC test has completed boot → create/type/save → app cleanup →
paused shutdown → cache-cleared reboot → Explorer → Editor reopen with the saved
bytes intact. A separate flow types a new assembly source through the real input
path, saves it, invokes the hardware assembler, runs the generated binary, checks
its result and returns from the halted program using universal Home. Its external
memory devices use bounded test models for broad failure coverage. The earlier
8 KiB cache / 96 KiB RAM / 200 KiB flash lifecycle run retains the four production memory adapters and exercises
their physical bank/row/read/write pins against delayed persistent bank models.
It passes boot, edit/save, paused shutdown, cache-cleared reboot and reopened
bytes in 8,602,153 simulator cycles. The production-controller typed-assembly
flow passes in 9,639,349 cycles; heap-backed self-replacement passes in 5,137,201.
That last case checks all 84 KiB of the released heap, copied code in both cache
and DMA-only backing, and a later return to Desktop. Neither backend is evidence
that a complete physical world has performed that flow.

## Physical fixtures already exercised in the actual engine

Generated gates and edge storage, clock startup/shutdown phases, stretched real
buttons, keyboard/controller isolation, compact preloaded memory, small latched
display regions, and representative routed/fanout/sequential nets have actual
MCHPRS behavioral tests. These tests revealed and corrected diode orientation,
read risers, preload retention, display backfeeding, clipped clock pulses and
stair/trunk collisions that source inspection alone missed.

The compact storage cell preserves all capacities while reducing the corrected
bank emission from 2,511,744 to 1,991,552 blocks per 4 KiB bank (about 20.7%).
See [MEMORY.md](MEMORY.md) for exact counts and source-design comparisons.
Three-dimensional bank packing and generation locality/template reuse are being
validated separately from the cell design. The default above-grass layout uses
30 layers at 12-block pitch on a grass Y=-61 world. Tests exercise all selected
banks in representative stacks, including 30/32-layer fixtures, a shared return
across three tiles and full-height routed input/output access. A full 4 KiB bank
separately passes 19 actual-engine steps / 81,920 redstone ticks with all 32,768
stored bits checked after each step. The small saved stacked-world fixture is
reopened and run from its serialized block states, with ground preservation
checked independently.

### Earlier 96 KiB RAM and 8 KiB cache checkpoint

The owner authorized halving main RAM to **96 KiB**, conditional on all shipped
features still fitting. The map now uses real RAM beneath the CPU cache alias
for executable backing, protects a 1 KiB kernel slot and shares workspaces
between mutually exclusive foreground apps. Full-size editing/assembly, app
ownership, heap cleanup, code copying and fault recovery are exercised at the
new capacity. Every shipped app fits, including Editor's **87,208-byte / 88.71%**
large-source assembly peak before heap allocations. Normal Editor use is 72.05%,
Explorer 72.68%, and Miner 8.44%. The latest Miner executable shrinks from
7,308 to 6,904 bytes; all shipped features remain.

The **80-bank** storage contains exactly **320 KiB**. It occupies
**12,738 X/Z chunks** across three horizontal columns: two flash columns and
one shared cache2/VRAM4/RAM24 column. Including local selectors, binary row
decoders and upward returns gives **23,147 memory chunks**. The compact
screen/controls/debug/clock bring the regular union to **23,328 chunks** and
**202,522,304 emitted placement operations**. The regular envelope is
**3,425×6,388 blocks / 86,000 chunks**. Native geometry
starts at Y=-60 above preserved grass at -61 and reaches Y=307. These are
geometric subtotals, excluding synthesized logic and external routes.
[MEMORY.md](MEMORY.md) reports exact shared unions and before/after comparisons.

This checkpoint used **200 KiB flash**, with **158.5 KiB / 79.25%** initially allocated. Packed
boot records retain complete sources, binaries and persistent records. All 50
flash banks contain 1,024 physical rows, with no inaccessible padded cells.
Explicit 250 KiB fixtures continue to test the generic half-bank boundary.
The resource report reconciles every allocated byte by category and program,
including file-block rounding, shared metadata and optional heap capacity.

The physical screen now stands upright with three-block column spacing and
two-block row spacing. All **57,600 lamps and 57,600 storage repeaters** remain.
Real GPU dirty-row writes pass through the production bridge and then the full
actual-engine panel: **73 steps / 75,776 redstone ticks**, with every lamp checked
after every step. The bridge compensates alternating physical row polarity.
The native panel uses **108 chunks / 2,371,162 placements**, saving 4,976 chunks
against the previous horizontal 5×4 layout. Its top is surface+365, requiring
grass at Y=-46 or below; the default remains -61. The 3×2 pitch stretches the
visible image horizontally. Standing-view geometry passes with console exports
present, while in-client legibility with complete-machine routes remains open.

## Earlier 8 KiB cache compaction and capacity protections

The owner subsequently halved cache to 8 KiB and VRAM to 16 KiB. GPU frames and
staging now occupy 15,680 bytes; overlap-safe word scrolling replaces its full
7,200-byte scratch frame. Pixel-differential GPU cases pass with
stalled buses, resource-fault queue discard and native-resolution traffic
bounds. A one-pixel horizontal scroll needs 5,399 acknowledged VRAM transactions;
a one-row scroll needs 3,590. This is bus traffic, not elapsed Minecraft speed.

All shipped binaries fit 8 KiB. Miner is now 6,904 bytes (84.28%), down from
8,508 bytes before compaction. Its complete hashing and persistence behavior is
retained; its 1,376-byte workspace replaces a 5,376-byte reservation while
preserving every separately live buffer. This frees a 4 KiB heap page and reduces
normal Miner RAM from 12,696 to 8,292 bytes. The latest focused CPU/services/Miner/
resource regression passes 70 cases with zero skips, including both hash modes,
workspace neighbor guards, allocator ownership and real-controller filesystem
transactions at the smaller flash capacity. Editor and Explorer reuse their source buffer for
assembly/launch when possible; the peak accounting retains dedicated staging
for larger Editor documents. The focused 96 KiB firmware/CPU/allocator/image/hardware-assembler regression
passes 166 distinct cases with no skips. The focused modal/kernel/services
regression passes 17 cases, and six capacity/accounting cases also pass. These
groups overlap at services coverage. The complete GPU suite and memory-adapter
variants additionally remain required CI checks. The current 19-case integrated
SoC batch includes boot/lifecycle, typed assembly, owned-heap self-replacement
and RAM/heap/cache/VRAM/protected-flash recovery. Eight malformed boot cases
stop with the original diagnostics. These use real CPU/OS RTL
with modeled external memory; complete-world acceptance remains separate.

The filesystem 95% guard rejects unsafe copy-on-write reservations before any
mutation, preserves the last good file, and permits explicit reclamation and
journal recovery. Service/kernel tests cover the visible storage warning,
RAM/cache/VRAM recovery, failed autosave and interrupted odd-version snapshots.
Committed files survive recovery; incomplete edits are never advertised as saved.
Warnings now use a scanout-only GPU overlay: show/dismiss performs no VRAM
writes and preserves unfinished app frames and drawing state. The private
`boot.bundle` cannot be changed through normal file APIs; mount validates its
image-derived location and size before boot. Separate editable app sources and
binaries remain writable.

The complete compact console has passed physical-engine isolation/release checks
for all 64 keys and 15 perimeter controls. Its 16×16 activation area has connected
walkable access; the final backend occupies **47 chunks / 13,006 unique blocks**.
Moving four pulse circuits aside and extending the walking lip clears every
pixel from the designated standing eye, even when the 30 console export paths
are included as opaque obstacles. The lip is only a few blocks beyond the keys.
The deterministic 1920×1080 projection uses a 70° vertical field of view and
contains the full screen. It is not a Minecraft-client screenshot. A nearby
clock relocation clears the console envelope without increasing the overall
perimeter. Saved-console input replay remains a distinct test from final
global timing, screen legibility and complete-world boot.

The production interface now carries ten binary row-address bits per memory
fabric to real tile-local decoders, eliminating 4,056 long row-select signals
across the four fabrics. The full decoder checks all 1,024 addresses in the
actual engine. Mixed-bank read/write/retention and external-pin routing are
validated. The previous descending-return 30-bank mixed-stack fixture independently
reopened **522,568 unique circuit blocks** and passed **84 steps / 43,520 redstone
ticks**; the upward-return candidate has fresh saved/reopened mixed-stack tests.
The new full-depth return fixture checks two complete 1,024×32-bit banks through
44 steps / 114,960 redstone ticks, including opposite words with read asserted,
clear/hold boundaries and writes. A separate 30-layer fixture checks tall returns.
Full-size storage rows and reduced-row multi-bank fixtures remain complementary
evidence; they do not claim a running full-capacity SoC.

Failed normal saves now show **Keep App** initially, with an explicit
**Discard and Leave** choice. Cancel keeps the source, heap and ownership.
Confirmed discard completes the requested app switch or shutdown after the
popup restore fence, allowing a full flash to be reclaimed through Explorer.
Tests include physical-key event encoding, selection redraw, irrelevant queued
keys, Enter/Escape, cancellation and protected-flash Miner exit. Committed files
remain intact.

A final queue-interleaving regression caught a real dropped-warning defect:
an older invalid GPU command could discard a queued NOTICE while its later
fence still completed. The kernel now drains old work, rechecks the desired
notice, submits it and fences its presentation. The reproduced failure,
changed-selection and cancellation cases now pass with the real kernel/GPU.

An experimental bounded local router emits reused tracks and matched private
clock delays without adding blocks. Actual 14-cell and stacked 8+6-cell pipeline
fixtures pass at 140 and 180 redstone ticks per cycle, with zero observed
register-clock skew. The stacked fixture fails three transfers at 170 ticks
and violates hold time, providing a timing-sensitive negative control. This API
is separate from production routing. Scaling it to the mapped full SoC and
proving boundary/clock timing remains work in progress. A retained 64-cell cut
from the green assembler mapping also passes 24 actual-engine vectors with all
22 inputs and 16 boundary outputs retained. It uses 10 shared tracks, 50,626
placement operations and 589 chunks; those numbers belong to that cut only.
The new [routing audit](ROUTING_PROGRESS.md) adds bounded parent-interface
clearance and complete driver/sink/port/clock conservation, plus a real sequential
assembler cut with deliberate passing and failing cycle rates. A complete graph
partition tree and horizontal fallback are now implemented experimentally;
emitting and verifying the entire graph, plus global timing/loading closure,
remain required before selecting that path in the production generator.

## Shared assembler arithmetic

The assembler's numeric accumulator now runs alongside the existing source-byte
reads. It replaces the unrolled 48-character arithmetic chain with one shared
36-bit intermediate path. Numeric bases, signs and overflow diagnostics are
preserved. Character storage falls from 64 bytes to an eight-byte prefix plus
the last character, while every symbol-name character still contributes to the
full hash (a trailing label colon is excluded). Register and quoted-byte parsing
need at most six prefix bytes.
No parser states or assembly cycles are added.

The candidate completes AIG mapping and driver-completeness checks. Its matched
physical-cell count is **559,593**, compared with **738,790** in the successful
[96 KiB baseline ASM job](https://github.com/Eabusham2/ShamaOS-Redstone-PC/actions/runs/43322462484/job/131546381733):
**179,197 fewer cells / 24.26%**. That baseline has identical assembler source
and effective preprocessed RTL to the preceding 250 KiB checkpoint. Candidate
local cell placements total 23,030,258, with 17,486 register clock terminals and
a maximum nonclock data-pin fanout of 672. These are mapping measurements, not
a complete routed-world footprint or measured Minecraft execution speed.

The focused host/RTL regression passes **84 tests with no skips**, including
52 permanent numeric, token, symbol-table and source-endpoint cases. Coverage
retains signed/unsigned decimal, hex and binary limits; malformed/overflowing
literals; quoted bytes; 48-character symbols sharing the same short prefix;
128 labels plus 128 definitions; source/output and physical RAM boundaries.
All nine shipped app sources retain their exact assembly cycle counts, including
Editor 67,555, Files 82,267 and Miner 102,541. Firmware image sizes and RCC
occupancy do not change. The published `c3315eb` checkpoint subsequently passes
all 20 CI jobs. The earlier matched cell counts above belong to their recorded
source/tool snapshot; the complete current baseline below is separately bound
to its source-equivalent retained mapping.

### Shared immediate operand lookup

Each instruction uses at most one immediate operand. Selecting that token before
the symbol tables shares one lookup without adding parser states or cycles.
The [complete isolated measurement](../experiments/assembler_operand_sharing/README.md)
uses the same Yosys 0.33 AIG flow and production native-cell lowering for both
versions. It reproduces the complete baseline before comparing the candidate:

| Measured assembler property | Baseline | Shared lookup |
|---|---:|---:|
| Native logic cells | 559,453 | 481,945 |
| Literal cell-template blocks, excluding wiring | 23,025,358 | 20,257,768 |
| DFFs | 17,486 | 17,486 |
| Maximum data fanout, excluding DFF clocks | 672 | 491 |
| Maximum unit native-gate depth | 1,208 | 1,256 |

The reduction is **77,508 cells / 13.85%** and **2,767,590 template blocks /
12.02%**. The larger unit-gate depth is a **3.97% increase**, so the result is
not a physical speed measurement. The retained differential miter passes 232
runs over 116 sources with ready and stalled DMA, matching 761,468 clocks,
316,068 reads and 11,776 writes, including all nine shipped applications.
All 15 measurement guards pass independently. These results describe the frozen
resolver-only source before the declaration fix below; the combined source
requires its own complete mapping and exact-commit CI. No whole-machine chunk
count is inferred from these cell-template totals.

After integration with the declaration corrections, the root rerun passes
**177 focused cases with zero skips** and the same **232 ready/stalled-DMA
comparison runs**. Its source hashes and exact evidence are retained in the
experiment's integrated root report; the isolated physical counts above are not
silently transferred to this newer RTL.

## Assembler declaration consistency

An independent source review reproduced hardware acceptance of a label address
as a definition value even though the declaration's assignment path had no label
lookup. It also found reserved-name and same-line redeclaration gaps, host-side
label/definition namespace mismatches, and numeric/quoted definition names that
could shadow literal values only in the host assembler. These cases now report
the original source line instead of producing a conflicting value. Valid
definitions may use literals, earlier definitions and builtin syscall constants;
same-line labels retain the current instruction address without emitting data.

The [retained report](evidence/assembler-definitions-2026-11-13.json) includes the
initial 11 failing cases, the independent literal-name reproductions, and the
final **136 passing host/RTL/resource cases with zero skips**. Both positive
alias cases cover all 54 builtin syscalls; all nine shipped app binaries and the
complete installed 200 KiB image remain unchanged. This is focused declaration
coverage, not a proof over the entire assembly language. The separately measured
operand-sharing optimization predates this correction; combined-source synthesis
and exact-commit CI remain required.

## Component appearance and release automation

The generator applies deterministic component colors to existing stone supports
after circuit/routing positions have been determined. The console receives a
dark deck, alternating keyboard rows and colored action controls. The support
color pass adds and moves no blocks. The final casing stage adds framed
tinted glass around components inside existing chunks. Its geometry and
palette have in-memory tests. A full cased save still needs native validation.
Earlier actual-engine
checks cover all 16 concrete colors, then saved/reopened memory, display and all
79 console actuators. The combined appearance/native/world-writing regression
passes 64 cases without skips. [APPEARANCE.md](APPEARANCE.md) contains the palette,
a diagram of the actual operating layer and upstream GitHub design references.

A new release workflow preserves existing assets and collects exact-commit CI
evidence. It can generate the actual full-world candidate and package a checked
world ZIP, multi-region Litematica schematic, source/tools, installer and simple
README. Archive and installation tests cover split downloads, exact state
readback, safe copied saves and failures. The new Editor lifecycle runner covers
one mandatory sequence, but has not passed on a complete physical computer.
**Full-world release acceptance is still absent, and publication stays blocked
until every required flow passes.** Hash-valid bounded evidence or a manually
supplied pass label cannot certify complete-machine runtime.
[RELEASES.md](RELEASES.md) records this boundary and the concrete workflow.

The installer revision corrects the Windows shared world lock and preserves
the owning session-lock descriptor throughout inventory and copying on POSIX.
It also rejects unsafe ZIP member names before platform normalization. The
focused installer/release regression passes 63 cases locally, including a
separate writer process attempting an exclusive lock after inventory and copy.
Both Windows variants also pass on the `e3d6273` 200 KiB revision.
That revision's behavioral job exposed the keyboard sampling assumption described
above; it does not have a fully green CI result.

## Canonical capacities remain intact

| Item | Contract |
|---|---|
| Main RAM | 96 KiB, 24 banks |
| Fast memory | 4 KiB, 1 bank; original 8 KiB executable RAM window retained |
| Persistent flash | 200 KiB, 50 full 4 KiB banks |
| VRAM | 16 KiB, 4 banks |
| Screen | 320×180 monochrome lamps, upright 3×2 physical pixel pitch |

All default banks contain 1,024 32-bit words.
The capacity validator rejects reduced or
mislabelled configurations for the full release target. No small fixture is
advertised as that full machine.

## Exact-commit CI checkpoint

[Commit `0f028a9`](https://github.com/Eabusham2/ShamaOS-Redstone-PC/commit/0f028a9edd6f1a27a039783181eaf53779ae0a0c)
passed [CI run 43312032746](https://github.com/Eabusham2/ShamaOS-Redstone-PC/actions/runs/43312032746):
Linux/Windows on Python 3.11/3.12, RTL, all required behavioral/redstone checks,
the saved-world backend, all twelve full physical synthesis partitions and
reconnection. This is the preceding 192 KiB checkpoint.
The later [96 KiB checkpoint, `6391e3f`](https://github.com/Eabusham2/ShamaOS-Redstone-PC/commit/6391e3f9af36979da5ce509cd3e80300335d34e6)
passed 19 of 20 jobs, including all 638 required behavioral/redstone tests with no skips and all
twelve partition mappings. Its reconnection job failed because a CI assertion
still expected 48 RAM bank-select pins instead of 24. The workflow
now derives bank counts from the canonical capacity constants.

The [250 KiB checkpoint, `5b1e1b0`](https://github.com/Eabusham2/ShamaOS-Redstone-PC/commit/5b1e1b05c700775f4bb89f7af7f763285613cc48)
passed all twelve partition mappings and their full-SoC reconnection, Linux
tests, RTL and the saved-world backend. Its Windows variants exposed shared-lock and ZIP-fixture portability
errors; the recovered fixes above are included with the shared-assembler change.
The next [`4e933a5` run](https://github.com/Eabusham2/ShamaOS-Redstone-PC/actions/runs/43333367519)
completed successfully, including all four Python/platform variants, RTL,
world-backend, all twelve mappings and reconnection. Its required behavioral
job passed **758 cases with zero skips**, followed by both saved-world fixtures.
The 200 KiB revision includes the host history-model fix. Its separate
[`e3d6273` CI run](https://github.com/Eabusham2/ShamaOS-Redstone-PC/actions/runs/43345353982)
finished with 19 of 20 jobs successful, including all twelve mappings and their
reconnection. The behavioral job passed 842 tests and failed the single stale
32-tick keyboard snapshot. The corrected test measures the actual input-clock
window and independently verifies every key at every clock phase. The corrected
[`c3315eb` run](https://github.com/Eabusham2/ShamaOS-Redstone-PC/actions/runs/43354526384)
completed with **all 20 jobs successful**, including **986 behavioral/redstone
tests with zero skips**, both saved-world fixtures, all four Python/platform
variants, RTL, world-backend, all twelve partition mappings and reconnection.
The [retained CI record](evidence/ci-c3315eb-2026-11-13.json) binds these results
to that exact source revision; newer changes need a separate full run. The
published revision has 157 distinct focused root-reviewed passing checks
(153 in the routing/native review and four physical-input integration cases).
[Current CI results](https://github.com/Eabusham2/ShamaOS-Redstone-PC/actions/workflows/ci.yml)
are the authority for the exact candidate. Passing synthesis does not establish
complete-world routing or in-game boot.
The behavioral CI budget is now 75 minutes to include production-controller
SoC persistence and full-size assembly boundaries without dropping coverage.

## Open release gates

- Full partition mapping/reconnection must pass for the exact candidate commit.
- Complete physical routing must pass collision, continuity, electrical isolation
  and timing checks, including dense endpoint escape and global clock skew.
- Resource estimates must include logic, backbones, external routing, validation
  work and runtime loading, not just storage cells.
- The existing global-track routing topology has a prohibitive measured analytical
  lower bound. In the historical mapped assembler partition alone, 738,056 nets implied at
  least 31,252,056,139 X/Z chunks / 128,258,438,402,048 Anvil bytes, excluding
  trunks and stairs. These are the measured lower bounds from the green `a600a9c`
  assembler mapping with the existing global-track router; a redesigned local
  router must be measured separately. Generation now rejects a proven insufficient disk
  budget before creating world blocks; local/tiled routing is being developed.
- The complete capacity world must actually be generated, loaded, booted and
  exercised, including in-world editing/assembly, app cleanup and persistent
  miner/files across power cycles.
- The verified world and exact source/validation artifacts must be published
  together with checksums and runtime/loading settings.

The recommended increased tick rate or compatible acceleration is documented in
[RUNNING_AND_ACCELERATION.md](RUNNING_AND_ACCELERATION.md). It improves elapsed
execution time; it cannot replace any of these correctness gates.
