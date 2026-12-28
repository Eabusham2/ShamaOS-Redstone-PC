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

| Operation | Earlier reference | Current |
|---|---:|---:|
| Boot to Desktop event loop | 326,135 cycles | 204,977 cycles |
| Boot through editing, reboot, assembly, run and Home | 6,597,188 cycles | 2,222,164 cycles |
| Boot through the six other apps to Paint | 6,281,967 cycles | 2,446,198 cycles |
| Type A in the open Editor document | 100,353 cycles in an isolated test | 3,640 cycles in the connected workflow |
| Native comparison section | 377 cycles | 361 cycles |
| Software comparison section | 98,535 cycles | 79,243 cycles |
| Full 1,800-word front-to-back copy | 23,400 cycles | 19,800 cycles |
| Copy one changed interior row | 23,400 cycles | 291 cycles |
| Copy already identical buffers | 23,400 cycles | 181 cycles, zero memory transfers |
| Sequential full-word write | 8 clocks | 6 clocks |

The [previous screen sessions](https://github.com/Eabusham2/ShamaOS-Redstone-PC/tree/ef3da39a0673ecfec593f625928c2069f86a8281/docs/evidence)
and [current sessions](COMPACT_RTL.md) use the same resolution, memory
capacities and menu order. The new six-app run also opens the allocation
page in Monitor. The old one-key test began in a prepared
empty document. The connected test opens a named file first. The longer
workflow includes file creation, saves and a restart.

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

| Mode | First attempt | Attempts before refresh | Refresh including poll | Total clocks | Clocks per attempt |
|---|---:|---:|---:|---:|---:|
| Native | 1,348 | 194 | 62,725 | 325,009 | 1,675.30 |
| CPU software | 80,230 | 4 | 63,136 | 384,068 | 96,017.00 |

In both cases 42 rows were sent during the scheduled refresh. The previous
app redrew its dashboard after every attempt. An earlier single unsuccessful
native attempt cost 208,303 clocks including a 204,758-clock redraw. It used
the default target and a cold display. The new interval average includes one
refresh over 194 attempts. The two measurements have different refresh
conditions and should not be presented as a pure SHA speedup.

The rate field on the screen is a reciprocal count of raw periods for the
hashing section. The whole-loop cost above includes input polls, coherent
snapshot updates and the scheduled graphics work. Neither count is a direct
measurement of hashes per second in a running save.

The [running dashboard](evidence/miner-live/live.png) shows the final
nonce of the native interval. The row capture and [record](evidence/miner-live/live.json)
cover both halves of the digest and target, the full rate, elapsed time,
state and attempt count. The example of 1,092 raw periods is specific to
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

The first placement uses tap 17 as a conservative ceiling. The generator
then tries earlier taps, starting with those allowed by the placed local
paths. A trial reconnects both selector inputs and the CPU time-counter
bits, reroutes the shell around the existing component placements, and
rechecks the exterior memory banks and display. It verifies setup, hold,
private storage, data/clock skew, input acknowledgment, the STEP ticket,
the timer capture window and the changed route footprint. The selector
also reserves publication and controller delay based on stored circuit
references. It rejects candidates that increase a footprint dimension or
occupancy by more than 1%. The fastest eligible trial wins. If none passes,
only a valid original layout can proceed.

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
