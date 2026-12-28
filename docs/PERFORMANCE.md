# ShamaOS performance and clock selection

**The CPU and GPU work per interaction has fallen. A playable Minecraft
clock rate is still unverified.** The cycle counts on this page come from
source RTL with passive storage models, the real memory controllers, and
an accelerated simulation divider. They exclude physical signal propagation,
server load, chunk residency and client rendering.

[Open the offline clock calculator](evidence/performance.html) to compare
Normal and Turbo at a selected tap and tick rate. A local
`wired-timing.json` can also supply the declared tap, limiting path and
slack. Selecting a tap in the viewer only changes the calculation.

## Work per operation

| Operation | 8daaf8b | Current |
|---|---:|---:|
| Boot to Desktop event loop | 204,977 cycles | 204,807 cycles |
| Boot through editing, reboot, assembly, run and Home | 2,222,164 cycles | 1,863,251 cycles |
| Boot through the six other apps to Paint | 2,446,198 cycles | 2,313,981 cycles |
| Create the named document and enter editing | 46,070 cycles | 20,526 cycles |
| Type A in the open Editor document | 3,640 cycles | 2,994 cycles |
| Explorer jumps to X.TXT | 141,790 cycles, 135 rows | 110,870 cycles, 14 rows |
| Terminal types A after C | 6,603 cycles, 14 rows | 3,225 cycles, 7 rows |
| Native comparison section | 361 cycles | 361 cycles |
| Software comparison section | 79,243 cycles | 78,385 cycles |

The [earlier sessions](https://github.com/Eabusham2/ShamaOS-Redstone-PC/tree/8daaf8b1fe5af0b0e5928259e2c6ee92c461933b/docs/evidence)
and [current sessions](COMPACT_RTL.md) cover the same apps, data and memory
capacities. The two runs now commit 2,003 and 2,384 rows respectively,
down from 3,238 and 2,749. The full editing session uses 16.2% fewer
cycles. The six-app run saves 5.4%.

Some work moves between actions. For example, opening Calculator from
Terminal takes 115,659 cycles instead of 139,836. Its first digit takes
25,450 cycles instead of 9,291 because the front buffer must be copied.
Together the two actions cost 141,109 cycles, down from 149,127.
Editor synchronizes both planes when opening a document and after each
text update. Cursor-only movement presents the overlay directly.

The [GPU copy test](GPU.md) still measures 19,800 cycles for the full
1,800-word copy, 291 for one interior row and 181 for identical planes.
The memory controller still completes full-word writes in six clocks.

The [CPU pipeline tests](../tests/test_cpu_pipeline.py) exercise independent
and dependent instructions, holds, IRQs, branches, fences and a self-modifying
program. In the 322-instruction loop, the eight-word automatic instruction
cache needs seven external reads. At four bus wait states the loop executes in
354 clocks, down from 1,932 for the original sequencer. Different instruction
mixes and memory waits produce different gains.

## A complete Miner refresh interval

The [measurement](evidence/app-cycles.json) starts with a prepared live run
and warms the screen before the first measured input poll. An all-zero target
keeps the test on the ordinary non-winning path. The first digest in each
mode must match all eight expected words. The firmware checks for input
between attempts. Completed results, manual controls and Stop take their own
presentation and save paths.

| Mode | First attempt | Attempts before refresh | Refresh submission with poll | Total clocks | Clocks per attempt |
|---|---:|---:|---:|---:|---:|
| Native | 1,170 | 224 | 16,724 | 279,696 | 1,248.64 |
| CPU software | 79,194 | 4 | 16,717 | 333,505 | 83,376.25 |

The earlier native loop averaged 1,675.30 cycles per attempt, including
the wait for the dashboard. The new loop saves 25.5% of that work per
attempt. Software averaged 96,017 cycles previously. These averages
cover the interval through submission and return to the input loop.
They measure the pace at which the app can keep working.

In both runs the GPU presented 42 rows. With native hashing, 43 more
attempts began and 42 completed during the 49,535 cycles of background
drawing. The SHA unit was busy for 8,316 of those cycles. In software
mode one attempt started while the GPU was busy, with 9,270 execution
cycles inside the software routine before drawing completed. That attempt
continued after the last row. The checker samples the nonce and digest
before dispatch so the screen must match one coherent snapshot.

The rate field on the screen is a reciprocal count of raw periods for the
hashing section. The whole-loop cost above includes input polls, coherent
snapshot updates and the scheduled graphics work. Neither count is a direct
measurement of hashes per second in a running save.

The [running dashboard](evidence/miner-live/live.png) shows the final
nonce of the native interval. The row capture and [record](evidence/miner-live/live.json)
cover both halves of the digest and target, the full rate, elapsed time,
state and attempt count. The example of 832 raw periods is specific to
the short test divider. It does not set the production clock.

To repeat the measurement and rebuild the viewer after both connected
sessions, run these from a checkout with Icarus Verilog and the project
dependencies. The viewer reads the committed session and interval JSON
under `docs/evidence`. The fresh captures in `build` can be compared
against those records without overwriting them.

```sh
mkdir -p build
PYTHONPATH=src python tools/measure_app_cycles.py --periodic --live-dashboard build/miner-live > build/app-cycles.json
PYTHONPATH=src python tools/performance_report.py --output build/performance.html
python -m pytest -q tests/test_cpu_pipeline.py tests/test_gpu_sparse.py \
  tests/test_miner_checkpoint.py tests/test_app_cycle_report.py \
  tests/test_clock_profile.py tests/test_activity_rtl.py
```

## How the generator chooses a clock

The oscillator emits a complete pulse every 70 redstone ticks. The input
sampler uses this clock. The mailbox producer gets the first counter tap
that satisfies its local register, feedback and hold requirements. The
consumer runs on the core clock, so each fast core period must include
at least four producer periods.

The CPU, GPU, memory controllers, queue and display use separately routed
local branches of one synchronous clock. Multi-bit handoffs and private
stack writes depend on matched edges. Giving these components unrelated
asynchronous clocks would require new crossing protocols. The generator
keeps the current transaction protocol and verifies each local clock
arrival, including paths through the outer gates.

The [clock planner](../src/shamaos/clock_profile.py) reads each placed
component’s timing, the mailbox schedule, the selector reserve and
measured delivery and feedback delays. It starts at the first eligible
tap. Tap 17 is the slowest fallback if the initial connection cannot
be routed. A failed exterior check leads to trials of successively
longer periods. A complete connection can also admit an earlier tap.

Each change reconnects both selector inputs and the CPU time counter.
The generator restores short data and clock routes when they still fit
and checks setup, hold, memory transactions, private storage, timer
capture, display latches, input acknowledgment and STEP. A candidate
replacing a working route may increase a footprint dimension or occupied
count by at most 1%. If every tap fails, no world can be emitted.
[Selection tests](../tests/test_clock_choices.py) cover a failed first tap,
slower recovery and mismatches between the limiting path and the report.

The pink lever controls the latch at the divider input. **Turbo** admits
every complete fast pulse. **Normal** admits alternate pulses. Switching
during a high phase holds the selection through that pulse. Pausing and
stepping still use the original owner acknowledgment. The [controller test](../tests/rtl/clock_profiles.sv)
checks both rates, a mid-pulse switch, pause, Step and shutdown. The
[selector checks](../tests/test_clock_profile.py) include all 512 top-level
pulse cases and check the physical leads in both stored clock templates.
A routed test circuit follows both selector inputs and all 54 high timer
bits at tap 9. It rejects swapped taps, mixed clock domains and mismatched
STEP paths. The memory test also checks the exact last safe tick and the
first unsafe tick at a selected storage boundary.

Look under `clock_profile` in the generated `wired-timing.json`. For a selected
tap k, Turbo uses 70 × 2^(k+1) redstone ticks per core cycle, and Normal
uses twice that period. The report includes the limiting path, margins,
trials, rejection reasons and separate raw and capture periods. The guard
uses the Turbo interval even when the lever is off.

| Example tap | Turbo ticks per cycle | Turbo time at 10 redstone ticks/s |
|---|---:|---:|
| 9 | 71,680 | 1 h 59 min 28 s |
| 12 | 573,440 | 15 h 55 min 44 s |
| 17 | 18,350,080 | 21.24 days |

These examples illustrate the scale. No tap in this table has been
qualified on the complete computer. Static analysis cannot establish
actual pulse integrity, stable startup, world loading or usable speed.
The clock constants on their own do not promise a practical frame rate.
See [runtime requirements](RUNNING_AND_ACCELERATION.md).
