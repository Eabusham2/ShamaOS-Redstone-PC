# ShamaOS performance and clock selection

**The CPU and GPU work per interaction has fallen. A playable Minecraft
clock rate is still unverified.** The cycle counts on this page come from
source RTL with passive storage models, the real memory controllers, and
an accelerated simulation divider. They exclude physical signal propagation,
server load, chunk residency and client rendering.

[Open the offline clock calculator](evidence/performance.html) to compare
Normal and Turbo at a selected tap, processor schedule and tick rate. A local
`wired-timing.json` can also supply the declared tap, limiting path and
slack. The viewer selects the matching processor measurements. Timing files
without the architecture field use the reference schedule. Manual changes
return the calculator to example mode.

## Work per operation

| Operation | Reference cycles | Balanced cycles |
|---|---:|---:|
| Boot to Desktop event loop | 191,204 | 167,088 |
| Boot through editing, reboot, assembly, run and Home | 1,712,198 | 1,430,490 |
| Boot through six other apps to Paint | 2,154,344 | 1,653,431 |
| Create the named document and enter editing | 20,526 | 14,922 |
| Type A in the open Editor document | 2,994 | 1,921 |
| Explorer selects X.TXT | 110,870 | 103,444 |
| Terminal types A after C | 3,225 | 2,239 |
| Native comparison section | 361 | 361 |
| Software comparison section | 78,385 | 78,073 |

The [reference](evidence/processor-reference.json) and
[balanced](COMPACT_RTL.md) workloads use the same 106 banks, flash
bytes, panel and operator actions. Editing and programming used 16.5%
fewer cycles. The six-app session used 23.3% fewer. Corresponding
screens used the same 2,003 and 2,384 row commits. VRAM writes fell
from 50,922 to 37,974 and from 93,371 to 69,026.

Opening Calculator from Terminal took 78,059 cycles. The first digit
took 23,420 cycles including the initial copy. See [GPU measurements](GPU.md)
for the cost of complete, partial and sparse copies. An additional
[fetch control matrix and dirty-word experiment](evidence/journal-trial.json)
took 1,430,202 and 1,653,431 cycles. It saves 288 cycles in the first session and none in the second. The extra journal and fetch logic stay outside the default search.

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
| Native | 1,155 | 226 | 15,605 | 277,760 | 1,229.03 |
| CPU software | 78,857 | 4 | 15,656 | 331,099 | 82,774.75 |

The reference loop averaged 1,248.64 native cycles and 83,376.25 software
cycles per attempt. The selection score normalizes native samples to the
same number of attempts before comparing the two intervals. The counters
include the work through submitting the redraw and returning to the loop.

Both runs presented 42 rows. In native mode, 21 further attempts started
and 20 completed during 23,289 cycles of background drawing. The SHA
unit was busy for 3,960 cycles. In software mode one attempt overlapped
the redraw for 4,524 cycles. The checker captures the nonce and digest
before submitting the draw commands and compares the displayed result
with that snapshot.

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
PYTHONPATH=src python tools/measure_app_cycles.py --balanced --periodic --live-dashboard build/miner-live > build/app-cycles.json
PYTHONPATH=src python tools/performance_report.py --output build/performance.html
python -m pytest -q tests/test_cpu_pipeline.py tests/test_gpu_sparse.py \
  tests/test_miner_checkpoint.py tests/test_app_cycle_report.py \
  tests/test_clock_profile.py tests/test_activity_rtl.py
```

## How the generator chooses a clock

The reference oscillator takes 70 redstone ticks. The selected ring
uses 42, with a 21-tick high phase and a 21-tick low phase. It drives
the binary timer and the physical input sampler. The mailbox producer gets the first counter tap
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
replacing a working route must fit within its width, depth and occupied
chunk count. If every tap fails, no world can be emitted.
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
tap k, Turbo uses `raw_period_ticks × 2^(k+1)` redstone ticks per core cycle, and Normal
uses twice that period. The report includes the limiting path, margins,
trials, rejection reasons and separate raw and capture periods. The guard
uses the Turbo interval even when the lever is off.

## Binary controller timing

The [42-tick timer](evidence/raw-clock/binary/counter-42.json) overlaps
successive pulses in two mirrored columns of 32 stages. The next stage
receives a delayed copy of the original pulse. Its propagation time is
independent of the interval between new pulses. The output leads equalize
arrival at 3,729 ticks on all 64 bits, down from 14,313. The latest binary
test observed eight ticks of setup and seven of hold at the shortest paths.
Eight is the DFF setup requirement.

The reset release circuit issues one ticket per press. The
[phase sweep](evidence/raw-clock/binary/plate-sweep-987.json) isolated
the control rows and the physical reply paths for both reset widths and
every starting phase. It checked 84 resets and 191,262 captures. The
full 234,395-block controller was replayed with
[94-tick](evidence/raw-clock/binary/plate42-987-94.json) and
[119-tick](evidence/raw-clock/binary/plate42-987-119.json) inputs. Each
replay checks 1,072 published words, Pause, Step, startup and pulse switching.
These fixtures supply clock and console inputs, divider opportunities and
the remote ticket. Complete-machine boot is still unverified.

For the stacked controller, the admitted edge crosses a one-tick input,
two six-tick guards, the 657-tick transfer to startup, a 25-tick lead,
a two-tick join and a 180-tick output. These total 877 ticks.
[Electrical checks](../src/shamaos/hardware/clock_binding.py) bind the
individual paths to the generated conductors. The planner separately
retains the STEP allowance and checks all timer receivers on the motherboard.

### Earlier clock studies

The [64-tick hardware study](evidence/raw-clock/qualification.json) drove
the complete raw counter, including all 337 register cells and all 64
publications. The oscillator tests cover starting and stopping at every
phase. The controller test includes both physical reset replies. At the
1,190-tick power lead, the [startup replay](evidence/raw-clock/board-start.json)
checked 4,974 captures across eleven registers. Minimum setup was eight ticks,
exactly the cell requirement. Minimum hold was seven ticks, five above
the requirement. The fixture supplies divider opportunities and a return
ticket. It cannot establish a complete boot.

| Example tap on the 70-tick oscillator | Turbo ticks per cycle | Turbo time at 10 redstone ticks/s |
|---|---:|---:|
| 9 | 71,680 | 1 h 59 min 28 s |
| 12 | 573,440 | 15 h 55 min 44 s |
| 17 | 18,350,080 | 21.24 days |

These examples illustrate the scale. No tap in this table has been
qualified on the complete computer. Static analysis cannot establish
actual pulse integrity, stable startup, world loading or usable speed.
The clock constants on their own do not promise a practical frame rate.
See [runtime requirements](RUNNING_AND_ACCELERATION.md).
