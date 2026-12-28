# ShamaOS Redstone PC

A programmable Minecraft Java redstone computer, its ShamaOS software, and the
tools that generate its physical circuitry. Python and Yosys construct the
machine; the design performs CPU, SHA, graphics, memory and filesystem work in
redstone after generation.

**Status: implementation and validation in progress.** Firmware/RTL execution,
actual redstone fixtures, saved-world readback, full synthesis, and complete-world
boot are separate checks. A verified complete ShamaOS Minecraft world has not yet
been released. See [implementation status](docs/IMPLEMENTATION_STATUS.md) and the
[requirements and release gates](docs/REQUIREMENTS.md).

## Generate the computer

From a source checkout with the [project dependencies and Yosys 0.33](docs/TUTORIAL.md)
installed, check the configuration and view the fixed-device footprint.

```sh
shamaos generate --world build/ShamaOS --check-only
shamaos plan --chunks
```

The first command checks the configuration, firmware, Yosys libraries and
destination. If the checkpoint drive falls below its 8 GiB reserve, the
report includes the shortfall in bytes. Passing this check does not
establish full disk capacity for the final machine. The second command
reports fixed-device dimensions. When the layout, hardware
and planner match the saved estimate, it also shows the whole PC and
per-module chunk counts. Neither command creates a world. The compact default
storage, screen, controls, diagnostic wall and oscillator share **20,627
occupied chunks in a 388 × 122 chunk rectangle**. Including the separate
clock circuits raises the lower bound to **37,412 occupied chunks** and
**1,295 × 267 chunks of space**. The current [whole-machine planning estimate](docs/CHUNK_ESTIMATE.md)
is **2,982 × 2,405 chunks** with **3,929,853 occupied**. Relative to
8daaf8b, that saves 214,026 occupied chunks. The rectangle has 46 fewer
columns and 61 fewer rows. Across 13 isolated routed circuits, wiring and
port blocks fell by 15.7% and empty chunk positions by 30.3%. The
[interactive map](docs/evidence/chunk-map.html) compares both layouts
at the same scale and shows 13 routed examples and 19 comparisons of
internal CPU, SHA and GPU paths.
Actual dimensions depend on final placement, timing and routing. See the [device table and method](docs/BOUNDED_BACKEND.md#size-and-timing-reports).

To generate the Java 1.20.4 machine in a new save, run

```sh
shamaos generate --world build/ShamaOS
```

This command uses the [compact bounded generator](docs/BOUNDED_BACKEND.md).
It groups gates by shared signals, connects aligned pins directly and
fits whole stacks into rows around their busiest connections. The clock
can reuse freed lanes if every receiver retains its original arrival
time. The screen and diagnostic panel have 1,504 direct connections. The
[logic and wiring measurements](docs/COMPACT_WIRING.md) cover the CPU,
shared SHA, input, display, memory buses and STEP circuit.
It measures the routed alternatives and checks clock and data timing
before accepting a tighter layout. See the [small-circuit comparisons](docs/IMPLEMENTATION_STATUS.md#generator-wiring-and-compaction).
Keep `build/physical/checkpoints` to resume completed work with the same
command. Use `--build-dir` for a larger working drive and `--world` for a
separate, empty save directory. The full build can be very large and slow.

Before emitting the world, the generator writes `wired-footprint.json`
and `wired-timing.json` in the build directory. The first counts occupied
chunks once across overlapping layers. The second reports register constraints,
clock paths, bus alignment and unresolved timing. Detected static violations
stop generation before world emission. Electrical operation still needs live
verification.

ShamaOS runs from `os.sys` in physical flash. The CPU handles boot, app
switching, GUI decisions, filesystem transactions and assembly. The GPU
draws the screen. Six private 1 KiB banks serve the CPU stacks and the
256-command GPU queue. The assembler temporarily borrows the RAM underneath
the active cache. [Flash execution](docs/FLASH_OS.md) describes the trap,
memory protection and how to reproduce the checks. The compact memory
controller completes a full-word write in six clocks. Masked stores take eight. See [ISA timing](docs/ISA.md)
and [the input and display controls](docs/CONTROLS.md).

## Performance and clock controls

The CPU overlaps four instruction stages, predicts branch direction and
keeps small tagged instruction and data caches in addition to the 4 KiB
executable bank. The GPU copies changed rows, supports two fonts and can
accept batches from RAM. Terminal updates one glyph with a single list.
Editor finishes copying changed rows before accepting another edit.
The Miner can continue working while its dashboard draws.
System Monitor shows live utilization and past
app sessions. Press Left from the activity page for a live memory breakdown.
The four hex views let you inspect memory contents.

The generator uses local timing bounds to select the first clock tap to
route. It checks both settings against the connected paths. The pink Turbo lever admits every eligible pulse. Normal admits
alternate pulses. A usable in-game frequency remains unverified. See
[cycle measurements and timing limits](docs/PERFORMANCE.md).

## Captured screens

The compact hardware model ran all nine apps from the same flash image.
In the first session,
Editor saved a text document, File Explorer reopened it after a power
cycle, and a program typed in Editor assembled and ran. These are actual
display-port samples from the RTL simulation. It uses passive storage
models and a faster clock divider. [See the workflow and its limits](docs/COMPACT_RTL.md).

| Desktop | File Explorer | Editor |
| --- | --- | --- |
| ![Desktop](docs/evidence/compact-rtl/desktop.png) | ![File Explorer with X.TXT](docs/evidence/compact-rtl/files.png) | ![Editor with assembly source](docs/evidence/compact-rtl/source.png) |

| Bitcoin Miner | Calculator | Settings |
| --- | --- | --- |
| ![Miner with separate resource meters](docs/evidence/flash-apps/miner.png) | ![Calculator showing 42](docs/evidence/flash-apps/calculator.png) | ![Settings with point cursor](docs/evidence/flash-apps/settings.png) |

## Earlier validation results

The `99ee940` checkpoint passed
[all 20 CI jobs](https://github.com/Eabusham2/ShamaOS-Redstone-PC/actions/runs/45340047612),
including the behavioral/redstone job, all twelve physical synthesis partitions
and final reconnection. Its separate complete-cache runtime workflow stopped at
a physical clock-route shortage. The reviewed fix is in `6785ca9`; a
[fresh complete-cache run](https://github.com/Eabusham2/ShamaOS-Redstone-PC/actions/runs/45351382058)
and new CI validate the subsequent source separately. Compilation and fixture
success do not establish complete-world boot.

The latest saved-world input fixture has all 32 physical launch registers and
all 512 storage bits connected. It passes 2,048 writes, 38,912 retention checks
and save/reopen; a deliberately delayed control exposes corruption. Its
[recording and scope](experiments/input_registered_bank/README.md) keep event
admission and the eventual input queue separate from that completed bank test.
The clock-control partition now contains the 64-bit counter, reset-receipt
bridge, [named startup controller](experiments/named_startup_domain/README.md)
and STEP controller. Both generator backends and synthesis CI use that same
physical implementation. Its 78 contacts include the speed lever, both divider taps, a source issue ticket
and a returned ticket sampled by a native register at the actual bus-owner
clock receiver. Local issued storage prevents retries while that receipt is in flight.
The CPU observes the midpoint of the selected fast pulse. Mapped port,
parameter, geometry and source checks remain mandatory; whole-machine clock
distribution and runtime remain open. The extended CI run maps thirteen base partitions and
retains all four nested clock-control maps and logs.

The [default-height input receiver review](experiments/input_receiver_review/README.md)
independently checks all 141 saved console cases and every retained signal tick,
including the physical clock-skew failure. A fresh engine run and a fresh export
of the Minecraft regions reproduce the retained results.
The current generator uses a separate raw sampler, transition buffer and
core-clock event queue. Its connected native timing still needs validation.

The owner reopened app/cache optimization on November 13, 2026 (America/Chicago). Shared app routines
and explicit one-word instruction forms now reduce all nine executables. The
physical cache is **4 KiB**, retaining the original **8 KiB execution window**
through its existing RAM backing. See the [cache reduction record](docs/CACHE_REDUCTION.md)
for exact byte savings, cache residency, tests and physical-routing scope.
Two block collectors measured **22,805,546 blocks across 118,781 occupied
chunks** for the earlier one-bank fixture with an unguarded write output. The
current controller adds a registered write guard to protect preloaded data
during startup. Its complete connected geometry, clock delivery, transactions
and reopened storage require a fresh run of the
[physical cache validation workflow](docs/CACHE_VALIDATION.md).

Native world creation/readback also has a reviewed fingerprint optimization.
A separate 64-chunk fixture writes about twice as fast and validates about
twice as fast with identical saved digests and decoded states. These local
fixture timings do not predict the complete world's generation time; the
[cache reduction record](docs/CACHE_REDUCTION.md#faster-native-creation-and-readback)
retains the exact scope and measurements.

Complete physical routing, timing, saved-world execution and the final release
remain unfinished. The [bounded generation backend](docs/BOUNDED_BACKEND.md)
connects mapped partitions, exterior contacts and global routing to the world
writer. Its earlier small test system passed saved-world execution. The
command uses the compact configuration by default. The earlier full 8 KiB cache geometry and controller
clock proofs remain historical fixtures; the new one-bank cache needs its own
connected saved-world execution proof.

## Agreed machine

| Subsystem | Contract |
|---|---|
| CPU | 32-bit datapath, sixteen registers, full integer/logic/control-flow ISA, separate 256-entry call and data stacks |
| SHA | Native SHA-256/double-SHA execution plus programmable primitives and an independent software implementation |
| Main RAM | **96 KiB physical**, 24 × 4 KiB banks |
| Fast/executable memory | **4 KiB physical**, 1 × 4 KiB bank; original 8 KiB program window retained in RAM |
| Flash | **200 KiB** physical persistent storage, 50 × 4 KiB banks |
| VRAM | **16 KiB physical**, 4 × 4 KiB banks |
| Display | **320×180** monochrome, double buffered, 57,600 lamps |
| Input | 8×8 keyboard with Shift, controller, Home/Exit/Editor/Files, power/reset/pause/manual step and Turbo |
| OS | Flash-resident CPU supervisor, one foreground app, persistent files, in-world assembler/editor |
| Diagnostics | PC, instruction, registers, flags, CPU/stall state, native SHA state/round, faults and usage counters |

Editor starts at **6,216 bytes of RAM**. A new document takes one more
4 KiB page, bringing total use to **10,312 bytes**. The operating system
allocates and clears pages as the document grows or shrinks. At the
65,535-byte editing limit, assembling can still reach **71,764 bytes
(73.00%)**. A 92 KiB configuration would raise that to 76.18%, so the
generator retains 96 KiB. Files reads directly from flash and uses 5,332 bytes.

### Per-app software occupancy

Each row covers one foreground app at launch, including supervisor state,
code backing and its current fixed workspace. The GPU shares **15,680 bytes
of VRAM (95.70%)** across applications. See [memory and flash](docs/MEMORY.md)
for transient reservations, remaining heap and source-file breakdowns.

| App | Code bytes | RAM bytes | RAM | Cache bytes | Of 4 KiB cache | Attributed flash |
|---|---:|---:|---:|---:|---:|---:|
| Desktop | 356 | 2,276 | 2.32% | 356 | 8.69% | 1.30% |
| Editor | 4,084 | 6,216 | 6.32% | 4,084 | 99.71% | 13.12% |
| File Explorer | 3,200 | 5,332 | 5.42% | 3,200 | 78.12% | 10.69% |
| Bitcoin Miner | 5,532 | 8,460 | 8.61% | 4,096 | 100.00% | 29.75% |
| System Monitor | 1,800 | 3,784 | 3.85% | 1,800 | 43.95% | 4.00% |
| Terminal | 756 | 2,828 | 2.88% | 756 | 18.46% | 1.75% |
| Calculator | 1,464 | 3,384 | 3.44% | 1,464 | 35.74% | 4.12% |
| Paint | 704 | 2,896 | 2.95% | 704 | 17.19% | 1.75% |
| Settings | 616 | 2,808 | 2.86% | 616 | 15.04% | 1.62% |

The initial flash image uses **164.8 KiB (82.38%)**, or
168,704 bytes exactly. It leaves **25.25 KiB** below the 95% write guard.
A replacement needs temporary space for the new file. Each installed
app source fits an individual replacement on the initial image.
A fresh installation cannot save a new 65,535-byte file without first
reclaiming space. The guard protects the older version if a save fails.

Run `shamaos software-usage --report build/usage.json` to reproduce
[the complete resource ledger](docs/evidence/software-usage-current.json).

### Component footprints

The default superflat layout starts one block above grass. A shared column
stacks cache's 1 bank, VRAM's 4 and RAM's 24; flash uses two more columns.
The top regular-component geometry reaches Y=304 in the grass-at-Y=-61 world.
All local bank selectors, binary row decoders and read-return wiring are counted.
The compact regular layout spans **6,205 × 1,938 blocks** before adding
the logic and connecting wires. The storage banks run across the back
of the console. The figures below include the input busy lamp and both
staggered flash groups.

| Component | Physical capacity | Bank modules | Occupied X/Z chunks |
|---|---:|---:|---:|
| Main RAM | 96 KiB | 24 | 6,558 |
| VRAM | 16 KiB | 4 | 6,943 |
| Cache | 4 KiB | 1 | 7,328 |
| Shared cache + RAM + VRAM column, counting overlap once | 116 KiB | 29 | 7,330 |
| Flash and local wiring | 200 KiB | 50 | 13,116 |
| Screen | 320×180 pixels | — | 108 |
| Keyboard / controller circuitry | — | — | 47 |
| Debug panel | — | — | 9 |
| Clock | — | — | 17 |
| **Measured regular-component subtotal** | **316 KiB memory** | **79** | **20,627** |
| CPU, GPU, controllers, physical stores and routes | — | — | Requires final placement |

The generator connects **18 hardware modules** around the shell. The former
OS services, GUI controller, filesystem and assembler circuits and both
dedicated symbol banks are absent. The software runs on the same processor
as the apps. The [historical measurements](docs/IMPLEMENTATION_STATUS.md#latest-component-checkpoint)
for the older circuits do not describe this machine.

The earlier regular components occupied an envelope of **3,331×6,388×365 blocks**
(width × depth × height),
or **209×400 = 83,600 chunks** including gaps. Four-block bit columns and
isolated write-data towers remove 10,031,104 placement operations and 1,931
occupied chunks from the five-block-pitch layout. The resulting subtotal is
**190,035,905 placement operations**. Physical capacity, the upright screen and
the 79 original controls are included in the [earlier geometry report](docs/evidence/four-block-memory-preflight.json).
The current [regular components](docs/MEMORY.md) include the Turbo lever and
SHA indicator and account for 190,035,977 placement operations.

Flash is the largest regular component. Its **117,872,596 placement operations**
now occupy **13,116 chunks**. It accounts for about 62% of the subtotal's
placement operations. The synthesized
logic and global wires still prevent this subtotal from being a complete-PC
size. General bounded routing now tries compact child rows and nearby exterior
contacts, and can use two separate horizontal prefix banks after ordinary
one-bank cuts fail. Each bank keeps the 4,096-terminal limit; extra banks do
not remove routes or increase the allowed build height. A full bounded-machine
footprint has not yet been established.

All 79 input actuators fit a connected, walkable **16×16 activation area**;
47 chunks is the separate backend circuitry. A nearby walking lip provides the
standing view. Conservative ray tests see every lamp past the console and its
30 export paths, and a documented 16:9 perspective contains the whole screen.
The full GPU/bridge/panel replay checks every lamp through 73 actual-engine
steps. In-client legibility with complete-machine routes, global timing and
complete-world boot remain release gates. See [MEMORY.md](docs/MEMORY.md) for per-fabric counts
and [VALIDATION.md](docs/VALIDATION.md) for evidence boundaries.

### Component colors and glass cases

The generator surrounds the completed components with tinted glass, colored
trim and concrete frames. It leaves a gap around the circuitry and keeps the
console, display and diagnostic lamp faces open. The cases add blocks within
already occupied chunks. They leave the original blocks and wiring in place.

The red CPU, blue GPU, green RAM, orange flash, yellow cache and cyan VRAM
retain their striped supports. The console keeps its dark deck, alternating
keyboard rows and colored action controls.

![Console operating layer and component colors](docs/images/component-colors.svg)

This is an operating-layer diagram generated from actual console coordinates;
overhead circuits are omitted for clarity. See [component colors and design
references](docs/APPEARANCE.md) for the complete palette and GitHub inspiration.

### Capacity protections required for release

- RAM, executable-cache and VRAM faults stop invalid transfers, show the cause
  and perform graceful OS recovery/reboot, preserving committed files and
  completing or recovering active storage transactions.
- Flash becomes write protected at **190 KiB / 95%**. A temporary copy-on-write
  reservation beyond that limit is refused before mutation and produces an OS
  warning. Explicit deletion or zero-length truncation can reclaim space;
  filesystem journal recovery remains available.
- Failed normal saves preserve the live app. Keep App is selected initially;
  Discard and Leave requires an explicit confirmed choice. This keeps a full
  flash from trapping the user away from Explorer's reclamation controls.
- Compaction preserves full-file viewing, folders, Editor handoff, assembly,
  program execution and complete Miner records. Reports are regenerated after
  changes; the status document distinguishes tested behavior from open gates.

## Software

Desktop launches Editor, File Explorer, Bitcoin Miner, System Monitor, Terminal,
Calculator, Paint and Settings. Continue past Settings to launch your saved
programs. Reassembling a built-in source updates its live shortcut. Editor handles complete source/documents up to
65,535 bytes, cursor editing, Save As/Rename, confirmed Delete, assembly diagnostics
and separate `.BIN` output. Explorer traverses real folders and transfers an
opened source/document into Editor. Paint has a visible nondestructive cursor;
Settings persists its choices.

ShamaFS has owned handles, bounds/path checks, copy-on-write data replacement,
a metadata journal, recovery, and explicit full-disk errors. App switching and
power-off request a save/cleanup sequence. A failed save keeps the foreground
state available and defaults to **Keep App**. An explicit **Discard and Leave**
choice allows reaching Files or shutting down when a save is blocked; cancel
preserves the live buffers. Reboot works even after executable cache was cleared.

The [miner](docs/MINER.md) edits the full header and target, displays all digest
bytes, measures native/software hashing, stops at nonce exhaustion and persists
256 complete history records. Its performance fields report hardware counter
units, not an invented wall-clock hash rate.

## Physical generation

The generator emits compact locked-repeater memory, latched display pixels,
buttons/keyboard/clock/debug lamps, synthesized technology cells, and their
interconnect. Primitive mapping includes enabled and synchronous-reset flip-flop
forms; ABC options are detected for the installed Yosys version.

Before the compact instructions were added, the assembler was changed to
accumulate numbers during its existing byte reads, sharing
one arithmetic path and retaining only the short character prefix needed for
registers and quoted bytes. Its matched AIG mapping dropped from **738,790 to
559,593 physical logic cells (24.26%)** while preserving complete symbols,
numeric limits and the exact assembly cycle counts of all nine shipped apps.
That focused assembler regression passed 84 cases without skips. This is a logic
size reduction; complete routing, chunk savings and world timing still need
measurement in the full build.

A second historical [shared operand lookup](experiments/assembler_operand_sharing/README.md)
measurement reduced the assembler mapping from **559,453 to 481,945 native cells
(13.85%)** and removed **2,767,590 cell-template blocks (12.02%)**. All 17,486
registers and the cycle counts in 232 differential runs were preserved. Maximum
data fanout fell 26.93%, while maximum unit-gate depth rose 3.97%; this is a
size improvement with an unverified physical timing tradeoff. Those counts bind
the isolated optimization before the declaration correction below and the new
compact-instruction decoder. Fresh full
synthesis is required for the combined source, and wiring/chunks are excluded.

The [assembly declaration rules](docs/ISA.md#assembly-language-and-compatibility)
now reject ambiguous label/constant names and invalid definition values while
supporting syscall aliases and same-line labels consistently. The focused
[declaration regression](docs/evidence/assembler-definitions-2026-11-13.json)
passes 136 host/RTL/resource cases without skips. The installed 200 KiB image
remains byte-for-byte identical.

The native Java 1.20.4 Anvil backend creates a grass superflat world without Amulet,
preserves the ground, writes exact block properties, and reads the saved chunks
back independently. Every part of the full build stays above the grass. Stacking
uses the available height and leaves room for the upper routing planes; higher
grass presets automatically fit fewer memory layers with the same capacity.
The full upright screen has a separate height requirement: its top is 365 blocks
above grass, so the complete default build requires grass at Y=-46 or lower.
A grass-at-Y=63 world cannot hold this screen; generation rejects it before
placing blocks. An optional
Amulet path remains available for existing unrelated saves. Conflicting block
assignments are errors. Full generation also runs a resource/capacity preflight.
Large-scale routing/timing and a workable full-world loading configuration remain
release gates; local cell tests cannot establish them by themselves.

The [native runtime](docs/NATIVE_RUNTIME.md) now also saves actual settled circuit
state, restores a fresh native world and checks it in a new engine process.
Complete small-bank writes and nonzero registers survive reopening, including
register clocks stopped high or low. This path rejects pending circuit events;
these fixtures do not establish complete-world persistence or boot.

## Start here

Linux/macOS Python setup:

```bash
git clone https://github.com/Eabusham2/ShamaOS-Redstone-PC.git
cd ShamaOS-Redstone-PC
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]"
python tools/verify_kahip.py
pytest -ra
shamaos flash-image -o build/shamaos-flash.img
shamaos software-usage --report build/software-usage.json
shamaos plan --config configs/default.toml --manifest build/plan.json
shamaos generation-preflight --config configs/default.toml --report build/resource-preflight.json
```

The KaHIP check runs a small native graph partition. On Linux, if the wheel
raises an illegal-instruction signal, the helper uses pip and a C++ compiler
to rebuild KaHIP 3.30 from source with CPU-specific optimizations disabled.
It then verifies the installed build in a fresh Python process.

Windows PowerShell, without requiring script activation:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m pytest -ra
.\.venv\Scripts\python.exe -m shamaos.cli flash-image -o build/shamaos-flash.img
```

For source builds, use Yosys 0.33 to reproduce the measured clock layouts
and Icarus Verilog 12.0 for the RTL tests. Yosys 0.71 produces different
STEP-controller geometry. Playing a released world or using its installer
requires neither HDL tool. The native redstone tests use the pinned MCHPRS
harness. Routine CI runs quick firmware, routing and HDL checks. Use
**Actions → CI → Run workflow** or include `[full-synth]` in a main commit
message to request the [full release checks](docs/VALIDATION.md#ci-jobs-and-artifacts).

For a small, independently saved/read-back redstone world:

```bash
shamaos fixture-world --world build/native-runtime-fixture
shamaos validate-world --world build/native-runtime-fixture
```

This fixture is a mechanism test, not the complete computer. The
[step-by-step tutorial](docs/TUTORIAL.md) covers tool installation, the real
runtime harness, new-world creation, preflight and full generation.

## Release downloads

The release workflow packages a complete superflat save, a `.litematic`
schematic, an installer for a new copy of a selected superflat save, the exact
source/tools, validation files and a short [README.txt](release/README.txt).
It retains the existing release assets and all original CI evidence. The guide
covers setup, controls, tick speed, simulation/render distance and the
acceleration/viewing tools below. Large downloads are split and checked.

The packaging and installer are implemented and tested with clearly identified
small fixtures. **Complete-world publication remains blocked** while full routing,
timing, screen viewing and the whole-computer acceptance runner are unfinished.
There is no verified complete-world download yet. See the
[release workflow and remaining gates](docs/RELEASES.md).

## Running speed

**Increasing the game tick rate or using a compatible acceleration mod/server is
recommended.** The default physical clock and conservative core divider make
vanilla operation extremely slow. `/tick rate` changes game tick scheduling;
`randomTickSpeed` does not accelerate this computer's ordinary redstone logic.
The recommended tools depend on the job:

| Tool | Recommended use | ShamaOS verification status |
|---|---|---|
| [MCHPRS](https://github.com/MCHPR/MCHPRS) | Redstone simulation acceleration, including its `/rtps` and Redpiler facilities | The pinned engine verifies physical and saved-world fixtures. Stock 512×512 plots isolate outside connections and stop ticking without a player. The experimental [all-loaded native runner](docs/NATIVE_RUNTIME.md) addresses fixture loading; full-computer boot and timing remain unverified. |
| [Distant Horizons](https://modrinth.com/mod/distanthorizons) | Optional distant views and an overview of the large build; select a release for Java 1.20.4 and the matching mod loader | Its distant geometry is a viewing aid. It does not establish that distant circuits are ticking or that the live lamp screen is readable. |
| [Horizon Launcher / Horizon](https://playhorizon.dev/docs/faq) | Experimental alternative runtime to evaluate for performance | Horizon currently targets Java 26.3 behavior; ShamaOS targets 1.20.4. It needs a separate compatibility run, and ordinary Fabric/Forge/NeoForge Java mods do not run in it. |

See [running and acceleration](docs/RUNNING_AND_ACCELERATION.md) for commands and
scope. Acceleration does not repair wiring errors or unloadable parts of a build.

## Documentation

- [Requirements](docs/REQUIREMENTS.md), [original planning/source notes](docs/INITIAL_SPEC_AND_TRANSCRIPTS.md)
- [ISA](docs/ISA.md), [GPU](docs/GPU.md), [memory](docs/MEMORY.md), [controls](docs/CONTROLS.md)
- [ShamaOS](docs/OS.md), [syscalls](docs/SYSCALLS.md), [filesystem](docs/FILESYSTEM.md), [miner](docs/MINER.md)
- [Tutorial](docs/TUTORIAL.md), [validation](docs/VALIDATION.md), [implementation status](docs/IMPLEMENTATION_STATUS.md)
- [Component colors](docs/APPEARANCE.md), [release downloads](docs/RELEASES.md), [simple release guide](release/README.txt)

## License

MIT for this repository's code. Reference projects/designs are attributed in
[REFERENCE_VIDEOS.md](docs/REFERENCE_VIDEOS.md); their separate files and licenses
are not implicitly relicensed by this repository.

## Search keywords (ignore)

`shamaos`, `minecraft`, `minecraft-java`, `minecraft-1-20-4`, `redstone`, `redstone-computer`,
`programmable-computer`, `32-bit-cpu`, `computer-architecture`, `operating-system`, `assembly-language`, `assembler`,
`instruction-set`, `sha256`, `double-sha256`, `filesystem`, `copy-on-write`, `persistent-storage`,
`ram`, `vram`, `monochrome-display`, `redstone-memory`, `superflat`, `world-generation`,
`anvil`, `schematic`, `python`, `systemverilog`, `yosys`, `iverilog`,
`mchprs`, `logic-synthesis`, `circuit-simulation`, `saved-world-validation`, `experimental`, `work-in-progress`
