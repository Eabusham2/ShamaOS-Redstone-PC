# Build, test, and generate

The complete acceptance checklist is [REQUIREMENTS.md](REQUIREMENTS.md). This
workflow distinguishes a small saved-world fixture from a full physical computer.
Consult [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md) before treating any
world as a release candidate. See [the CPU supervisor](FLASH_OS.md) for
boot and system calls and [the connected measurements](evidence/connected-current.md) for
per-component chunk dimensions without generating a world.

## 1. Python setup

Clone the repository with Git, then enter its directory:

```bash
git clone https://github.com/Eabusham2/ShamaOS-Redstone-PC.git
cd ShamaOS-Redstone-PC
```

### Linux/macOS shell

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
```

### Windows PowerShell

The Unix `source .venv/bin/activate` command is not a Windows command. Invoke the
virtual environment's Python directly; this also avoids a PowerShell activation
policy requirement:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m pytest -ra
.\.venv\Scripts\python.exe -m shamaos.cli plan --config configs/default.toml --manifest build/plan.json
```

In the remaining examples, an activated environment can use `shamaos`. Without
activation on Windows, replace `shamaos` with
`.\.venv\Scripts\python.exe -m shamaos.cli`. All CLI commands accept normal
Windows paths. Use one command per line rather than copying Bash backslash
continuations into PowerShell.

### Windows Command Prompt (cmd.exe)

Run these from the checkout. Calling the environment's Python directly
avoids both the Unix activation command and any globally installed
`shamaos.exe` left over from an older release.

```bat
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install -e ".[dev]"
.venv\Scripts\python.exe -c "import shamaos; print(shamaos.__file__)"
```

The printed path should point into this checkout's `src\shamaos`.

## 2. Actual hardware tools

Source builders need Yosys 0.33 for the measured clock layouts and Icarus
Verilog 12.0 (`iverilog` and `vvp`) for the qualified RTL tests. Yosys 0.71
changes the mapped STEP-controller geometry. Check the versions selected by
your shell. CI uses the Ubuntu 24.04 packages.

```bash
sudo apt-get install iverilog yosys
iverilog -V
yosys -V
```

On Windows, an OSS CAD Suite installation can provide both. Add its `bin`
directory to PATH for the current shell, using its actual installed location:

```powershell
$env:Path = 'C:\oss-cad-suite\bin;' + $env:Path
iverilog -V
yosys -V
```

The generator probes ABC's supported options. Do not work around an unsupported
`abc -fast` by deleting flags manually: the compatibility path chooses supported
arguments. Enabled and synchronous-reset flip-flops (`DFFE`, `SDFF`, `SDFFE`,
`SDFFCE`, including polarities/priority) are lowered semantically rather than
being dropped. [Issue #1](https://github.com/Eabusham2/ShamaOS-Redstone-PC/issues/1)
provided the Windows/ABC/flip-flop reproduction that motivated these checks.

### Check the failures in issue #1 without creating a world

In Command Prompt, set the first path to the directory containing your
Yosys 0.33 and Icarus 12 executables. Leave `build\ShamaOS` absent or empty.
The generator creates the superflat world itself. The default command
rejects a save created in Minecraft, even a fresh one with no player builds.

```bat
set "PATH=C:\oss-cad-suite\bin;%PATH%"
yosys -V
iverilog -V
.venv\Scripts\python.exe -m shamaos generate --world "build\ShamaOS" --check-only
.venv\Scripts\python.exe -m pytest -q -ra tests/test_yosys_portability.py tests/test_sequential_lowering.py tests/test_synthesis_integration.py tests/test_compact_memory_rtl.py
```

Check for `source_inputs` equal to `passed` and review any skipped tests.
The tests cover ABC option selection and the exact `$_SDFFE_PP0P_` cell
from the follow-up report. The compact generator runs ShamaFS on the CPU
from flash, so the old `u_fs` hardware partition is absent. The preflight
and small test circuits do not establish that a complete PC can boot in
Minecraft. See [the remaining checks](IMPLEMENTATION_STATUS.md#current-completion-work).

### Redstone test runner

Build the actual redstone test runner with Rust/Cargo:

```bash
cargo build --locked --release --manifest-path tests/mchprs_runtime/Cargo.toml
```

On Linux/macOS:

```bash
export SHAMA_MCHPRS_RUNNER="$PWD/tests/mchprs_runtime/target/release/shama-redstone-check"
pytest -ra
```

On Windows PowerShell, use the built `.exe`:

```powershell
$env:SHAMA_MCHPRS_RUNNER = "$PWD\tests\mchprs_runtime\target\release\shama-redstone-check.exe"
.\.venv\Scripts\python.exe -m pytest -ra
```

The harness links a pinned MCHPRS redstone engine. It places the emitted blocks,
applies actual neighbour updates, drives buttons/signals, and advances scheduled
redstone ticks. It does not replace the cells with Python truth functions.
`pytest -ra` exposes unavailable-tool skips. A test run with hardware skips is
not a successful hardware release gate.

## 3. Flash and resource plan

```bash
shamaos flash-image -o build/shamaos-flash.img
shamaos software-usage --report build/software-usage.json
shamaos asm examples/bitcoin_miner.asm -o build/miner.bin --listing build/miner.lst
shamaos plan --config configs/default.toml --manifest build/plan.json
shamaos generation-preflight --config configs/default.toml --world build/ShamaOS --report build/resource-preflight.json
```

The 256 KiB flash image contains a protected recovery bundle, `os.sys`,
live application binaries, editable sources, documents, directories, Miner data and
filesystem metadata. The preflight reports physical storage bits, banks,
placements, touched chunks, disk lower bounds, source identity and unverified
full-machine costs. Its lower bound excludes logic and interconnect; it is not
a promise that the complete world fits that amount.

### Check the extra VRAM

The [sprite example](../examples/vram_pages.asm) fills the 17 sprite pages
with different images before drawing any of them. The last pixel reaches
the last word of physical VRAM. To exercise it from Desktop with Icarus,
run `PYTHONPATH=src python tools/check_sprite_pages.py --output build/pages`.
The checker uses a temporary flash image and compares all 57,600 display
pixels with the expected staircase. The installed image remains unchanged.

### Inspect the compact hardware model

To see the startup and application screens without creating a Minecraft
world, run the firmware with Icarus Verilog. This is an optional source
test. It uses passive memory cells, the real compact controllers and a
short clock divider. For the quickest version omit both `--session` and
`--program` to stop at Desktop.

```sh
python tools/compact_screen.py --output build/rtl-session --session --program
python tools/check_rtl_pixels.py build/rtl-session
python tools/rtl_gallery.py build/rtl-session --output build/rtl-session/screens.html
```

Open `screens.html` locally. The controls select frames captured at
specific simulation steps. The raw rows, native 320 × 180 PNGs, larger
previews, transition log and counts remain in that folder.

The session test types and saves a document, turns power off and on,
and opens the document again from File Explorer. The program test
enters assembly source through keyboard signals, runs the saved file
and uses Home to leave the halted application. Any failed check stops
the test. The [screen record](COMPACT_RTL.md) explains the test limits.

## 4. A small playable mechanism fixture

```bash
shamaos fixture-world --world build/native-runtime-fixture --runtime-runner "$SHAMA_MCHPRS_RUNNER"
shamaos validate-world --world build/native-runtime-fixture
shamaos stacked-fixture-world --world build/stacked-native-runtime-fixture --runtime-runner "$SHAMA_MCHPRS_RUNNER"
shamaos validate-world --world build/stacked-native-runtime-fixture
```

The stacked fixture preserves its grass terrain and exercises three representative
32-bit banks through their shared read-return wiring. It uses two words per bank
to keep the independent save/reopen/runtime check small; its report explicitly
does not claim the complete machine's capacity or timing.

Use `$env:SHAMA_MCHPRS_RUNNER` instead of `$SHAMA_MCHPRS_RUNNER` in PowerShell.
The command creates native Java 1.20.4 world files, reads them back, and, when a
runner is supplied, tests the reconstructed saved blocks in the actual engine.
Its report names its limited scope. Copy that world folder into Minecraft's
`saves` directory to inspect the fixture. It is not the ShamaOS desktop computer.

## 5. Full generation

Use a complete checkout. Keep Minecraft closed. Start by checking the
source, firmware, toolchain and destination. This check creates no world.

```bash
shamaos generate --world build/ShamaOS --check-only
shamaos plan --chunks
```

The planning table gives X and Z spans in chunks. On the matching
checkout, look for **Connected circuit measurements**. This section counts
the complete machine and every component, with shared positions counted once
in the total. A changed design can instead show a lower bound or a planning
estimate. After the generator reconnects the board, `wired-footprint.json`
reports the current measurement.

For a complete routing and static timing pass with no save, use
`shamaos generate --world build/ShamaOS --route-only --manifest build/routed.json`.
This requires the bounded backend. It can be expensive because it maps and
places every component. Use `--check-only` for the lightweight check.
Keep the manifest, build directory and checkpoints outside the destination.
The route-only command writes the footprint, timing and placement reports but
stops before the full block union, casing, Anvil writer or runtime tests. Its
manifest explicitly records zero world writes. A successful routing report
alone cannot qualify a release.

### Comparing physical layouts

The compact command defaults to `--profile balanced`. Use
`shamaos plan --chunks --profile reference` for the original device arrangement.
The [optimization guide](OPTIMIZATION.md) explains these three choices.

* `reference` uses the original first viable processor layout and compares
  all four controller shapes.
* `compare` keeps up to four distinct timed placements per component. It
  ranks up to eight combinations including the reference, reconnects each
  to its actual shell, clock and devices, and writes `layout-comparison.json`
  in the build directory. This option always stops before world writing.
* `balanced` first checks the [published comparison](evidence/connected-current.md)
  against the current generation sources, firmware and requested geometry.
  On a match it reads the prewired circuits, rechecks them against fresh
  maps, reconstructs the chosen layout and routes it again. It checks the
  measured footprint and clock periods before reusing the result. With no
  applicable record it falls back to placement and search. Add
  `--route-only` to stop before saving.

The score assigns 25% each to occupied chunks and enclosing area and
50% to elapsed redstone ticks. Within one architecture, a fixed program
has the same edge count. Its time ratios follow the routed clock periods.
Across CPU/GPU schedules the search multiplies seven matched workload
counts by each qualified period. A missing or stale comparison keeps
the reference when it is safe. Width, depth, occupancy, capture, core
period and any slower workload can veto a candidate. The planning table
shows the staggered memory option. A full build must still qualify its
actual contact geometry.

Run the following command only when ready to generate the entire PC. Choose
an empty destination or a closed disposable save created by this generator.
The command creates a new superflat save itself when needed.

```bash
shamaos generate --world build/ShamaOS --config configs/default.toml --manifest build/generated-manifest.json
```

Use `--yosys` to select a specific 0.33 executable. A virtual environment's
own Yosys takes precedence over the system installation when present.
Use `--build-dir` to put the expensive working data on another drive.
The configuration reserves 8 GiB of free space for checkpoint operations.
Additional space is needed for the circuit, placement checks and save.
The initial input check cannot predict the final disk requirement.

Rerunning the same command with the same inputs resumes completed component
work. It checks every recovered root again. Keep the trusted local checkpoint
directory private. A partial world is unverified and may need a new empty
destination. You can reuse the component checkpoints with that destination.

Once the command finishes, inspect the two wiring reports described in the
[bounded backend guide](BOUNDED_BACKEND.md) and verify the saved files.

```bash
shamaos validate-world --world build/ShamaOS
shamaos validate-manifest --manifest build/generated-manifest.json
```

The generated terrain has bedrock at Y=-64, dirt at -63/-62, and grass at -61.
The first permitted build block is -60. Every support, memory cell, selector and
route stays above the grass; the writer rejects a placement on or below it.
Ground is present in every written chunk and is included in independent saved
world verification. The spawn platform is also above the grass.

Memory stacking is automatic. The default surface allows 30 layers at a
12-block pitch while reserving the upper routing canopy. A grass surface at
Y=63 allows 20 memory layers in memory-only profiles. All 106 physical banks remain present. The generator
uses more horizontal groups when fewer layers fit. The final group contains
only its actual banks and retains their original address order. The full upright
screen is a separate constraint: its top is 365 blocks above grass, so the
complete build requires grass at Y=-46 or lower. Use the default grass-at-Y=-61
superflat profile for the complete computer. A grass-at-Y=63 save cannot hold
this screen and is rejected before any placement.

`generate` and `generation-preflight --world ...` read an existing world's flat
layer settings from `level.dat` instead of assuming the grass height. For a new
custom-height grass world within those limits, set `world.surface_y` to the grass-block coordinate
and `world.origin_y` to five blocks above it; keep `memory.stack_layers` and
`memory.storage_base_y` automatic. Unsafe explicit heights/layer counts fail
validation. The standalone mechanism fixture remains a small isolated test save.

The generator checks available resources before writing. It preserves the
requested memory and display sizes. The optional `world` extra installs
Amulet for separate tools. It does not change the destination checks of
`shamaos generate`. The [existing-world installer](RELEASES.md#existing-world-installer)
requires a verified complete-world package and works on a copy. That package
is still pending.

The full build includes memory/backbones, clock/controls/debug lamps, latched
screen, CPU with native SHA, GPU, memory and I/O controllers and external
routing. Native saved-file validation proves saved blocks agree with the emitted
manifest. It does not prove that every route functions or that the OS has booted.

Full-capacity world generation, loading strategy and physical timing remain
separate expensive gates. A failure is reported as a failure, not converted into
a smaller demonstration world labelled as complete.

## 6. Run and accelerate

Increasing game tick rate or using a compatible acceleration mod/server is
recommended. See [RUNNING_AND_ACCELERATION.md](RUNNING_AND_ACCELERATION.md) for
`/tick rate`, reset/freeze/step commands and MCHPRS guidance. Changing
`randomTickSpeed` does not speed up the ordinary redstone components here.

Use power/reset/pause/manual-step and the diagnostic lamps to observe execution.
Home/Exit/Editor/Files request the common save/cleanup lifecycle even when an app
has halted or does not poll events. Check the lifecycle error display if a save
cannot complete. The [controls](CONTROLS.md), [OS](OS.md), and [miner](MINER.md)
guides describe the implemented interactions.

## Release evidence

Routine pushes run a short firmware, placement and routing suite. A commit
containing `[windows-check]` also runs the generator preflight from Windows
Command Prompt with Python 3.12 and YoWASP Yosys 0.33. It tests both ABC
command variants and both physical netlist readers on a small circuit.
The check leaves the destination absent. The
extended workflow is available by manual dispatch or a commit containing
`[full-synth]`. It includes the Windows and Linux host matrix, HDL and
redstone checks, and partitioned synthesis. See
[VALIDATION.md](VALIDATION.md) for what each result proves and the remaining full
world acceptance sequence.
