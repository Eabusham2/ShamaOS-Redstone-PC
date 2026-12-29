# Initial Specification and Transcript-Derived Requirements

**Status:** canonical initial project agreement  
**Project:** ShamaOS Redstone PC  
**Repository:** `Eabusham2/ShamaOS-Redstone-PC`

## Capacity and layout amendment — December 28, 2026

The owner requested more useful storage in the available space without
increasing the PC's footprint. The resulting design uses **128 KiB main RAM**,
**8 KiB cache / fast scratch**, **256 KiB flash** and **32 KiB VRAM**.
The four sizes are implementation choices made under that instruction.
The 8 KiB executable window, 320 × 180 monochrome screen, all applications,
editing limits, complete 256-record history and 95% write guard stay in place.
This amendment supersedes the older capacity choices below. The footprint
comparison and its limits are in [CHUNK_ESTIMATE.md](CHUNK_ESTIMATE.md).

## Owner-authorized cache reduction — November 13, 2026 (America/Chicago)

The owner reopened app/cache optimization and requested significantly smaller
cache construction. The implementation now uses **4 KiB cache / fast scratch**
(one complete 4 KiB bank), with **96 KiB main RAM**, **200 KiB flash** and
**16 KiB VRAM** retained. All nine shipped apps and editable sources remain.
Short instruction encodings and shared app routines reduce executable sizes;
the physical cache holds only the prefix of the original 8 KiB executable
window. Any tail executes directly from the existing RAM backing, so the
8 KiB program limit, complete Miner software SHA, full editing/assembly limits,
history and recovery remain intact. This supersedes the earlier acceptance of
program sizes and the 8 KiB physical-cache setting below.

## Owner-approved capacity amendment — 2026-11-13 UTC

The owner finalized **96 KiB main RAM**, **200 KiB flash**, **8 KiB cache /
fast scratch** and **16 KiB VRAM** to reduce the physical build. These explicit
choices supersede the original capacities and intermediate sizing proposals.
The RAM amendment halves the former 192 KiB to 24 banks, conditional on every
shipped app still fitting. The latest flash instruction selects 200 KiB after
the intermediate 250 KiB and 224 KiB targets, with a history-save temporary copy
of at most 8 KiB instead of copying the entire 32 KiB history. All 256 complete
records and interrupted-save recovery remain required; a smaller record journal
is permitted. Flash now requires 50 full 4 KiB banks. The complete 65,535-byte Editor
source limit and 16,380-byte assembly/save limit remain. Its largest working set
uses 87,208 bytes (88.71% of RAM) before optional heap allocations. Per-app
workspace overlays and service-accessible executable backing remove address-map
waste. Cache and VRAM were also each halved by explicit owner instructions.

The latest executable sizes, per-app normal/peak RAM, flash occupancy and exact
physical footprint are recorded in [MEMORY.md](MEMORY.md) and reproduced by
`shamaos software-usage`. The explicit 200 KiB flash size replaces the earlier
60%-occupancy sizing target; ordinary writes are protected at **95%** usage.
Unused boot-record padding and the GPU's third-frame scroll scratch are removed.
The 32-bit CPU, screen, double buffering, assembler, controls, circuits and all
planned software features remain required. Large programs may still be assembled
and saved; executing code larger than 8 KiB triggers graceful capacity recovery.

## 1. Source material ingested

The supplied material consisted of four standalone YouTube videos plus all eleven videos in MattBatWings' *Let's Make a Redstone Computer!* playlist.

Standalone video IDs:

1. `jTZaUz8bYW8` — computational redstone walkthrough/discussion with MattBatWings.
2. `VaeI9YgE1o8` — Sammyuri, *I built ChatGPT with Minecraft redstone!*
3. `-BP7DhHTU-I` — Sammyuri, *I made Minecraft in Minecraft with redstone!*
4. `FDiapbD0Xfg` — Sammyuri, *CHUNGUS 2 - A very powerful 1Hz Minecraft CPU*.

Playlist `PL5LiOvrbVo8nPTtdXAdSmDWzu85zzdgRT`, eleven episodes:

1. Introduction to Computing
2. The Arithmetic Logic Unit
3. The Register File
4. Machine Code & Assembly Language
5. Instruction Memory
6. The Program Counter
7. Jumping, Branching, and Flags
8. The Call Stack
9. Data Memory
10. Input and Output
11. Assembly Programming

All eleven playlist entries exposed English auto-generated transcript tracks and were ingested. The CraftGPT, Minecraft-in-Minecraft and CHUNGUS 2 uploads are primarily visual/music showcase videos; their auto-caption tracks contain little useful narration, so project facts from those videos come from their published descriptions rather than invented speech.

This repository stores detailed *derived notes*, not verbatim full third-party transcripts.

## 2. Transcript-derived architecture facts

### MattBatWings teaching computer

The series builds a real programmable redstone computer and explains:

- ALU design using redstone adders and bitwise logic.
- 8-bit data paths in the teaching machine.
- a dual-read register file with 16 addressable registers and a zero register.
- machine code and a custom assembly language.
- fixed-size instructions and a control ROM.
- instruction memory generated from assembly through Python tooling/schematics.
- a program counter and clock.
- single-cycle execution in the teaching implementation, with a discussion of pipelines/multicycle processors.
- flags, jumps and conditional branches.
- a call stack for nested subroutine calls.
- data memory.
- memory-mapped I/O.
- a controller, RNG, number display, character display and buffered pixel screen.
- programs such as Hello World, graphics demos, paint and larger games.
- MCHPRS as a practical way to accelerate large redstone computers.

The final teaching computer uses a compact 16-opcode ISA family. The series explicitly includes the concepts/instructions NOP, HLT, ADD, SUB, bitwise operations, right shift, LDI, ADI, JMP, BRH, CAL/CALL, RET, LOD and STR, with pseudo-instructions such as INC, DEC and CMP and assembler support for labels/definitions/comments. ShamaOS preserves these concepts but intentionally uses a larger ISA instead of being constrained to sixteen opcodes.

The teaching computer's data memory is 256 bytes. Its instruction memory stores 1024 fixed-size instructions. The register file contains 16 8-bit registers, with register zero acting as a zero register.

### CHUNGUS 2

Published CPU specifications from the supplied video description:

- 8-bit data.
- 16-bit fixed-size instructions.
- 1 Hz clock.
- four-stage pipeline: fetch, decode, execute, writeback.
- 64-byte automatic 8-way associative data cache.
- 256 bytes RAM.
- up to 256 addressable I/O ports.
- seven general-purpose registers.
- more than forty ALU functions, including barrel shifter, multiplier, divider and square-root hardware.
- 32 × 128-byte program pages = 4 KiB program storage.
- 32×32 buffered pixel screen plus text/number displays and controller hardware.
- MCHPRS used to accelerate programs.

### CraftGPT

Published project facts from the supplied description include:

- 5,087,280 model parameters.
- embedding dimension 240.
- vocabulary of 1,920 tokens.
- six model layers.
- 64-token context.
- mostly 8-bit quantized weights, with some higher precision weight storage.
- model weights split across many ROM sections.
- physical build volume roughly 1020×260×1656 blocks.
- MCHPRS used at extreme acceleration.

The important lesson for ShamaOS is that automated generation of extremely repetitive computational redstone is legitimate: the external generator constructs the machine, while the generated redstone remains the computational artifact.

### Minecraft in Minecraft

The supplied description states a fully redstone implementation with:

- an 8×8×8 3D-rendered world.
- sixteen block types.
- thirty-two item types.
- mining, crafting, smelting, building, chests and random ticks.
- no command blocks or datapacks as the game-computation implementation.
- MCHPRS acceleration because vanilla execution would be extremely slow.

## 3. ShamaOS agreed hardware requirements

### 3.1 CPU

ShamaOS shall contain a real, general-purpose redstone CPU rather than a purpose-specific animation.

Target architecture:

- 32-bit integer datapath, chosen because SHA-256 naturally operates on 32-bit words.
- sixteen general-purpose registers unless layout testing demonstrates a materially better count without reducing software capability.
- program counter.
- status/condition flags.
- ALU.
- multiply/divide/modulo capability.
- shift and rotate unit.
- load/store unit.
- branch/jump/call/return logic.
- stack support.
- instruction decode/control.
- cache interface.
- system-call/trap mechanism.
- debug/performance counters.
- integrated SHA execution unit.

The CPU ISA shall include the useful operations from the video-derived designs **and more**, so the machine has general purpose beyond Bitcoin mining.

### 3.2 SHA unit is part of the CPU

The SHA accelerator is not an external fake miner. It is a native CPU execution unit selected by CPU opcodes.

It must support enough hardware primitives to implement/accelerate SHA-256:

- 32-bit modular addition.
- rotate right.
- logical right shift.
- XOR/AND/NOT.
- Choice `Ch`.
- Majority `Maj`.
- SHA-256 big sigma 0/1.
- SHA-256 small sigma 0/1.
- message schedule support.
- compression-round support.
- complete block SHA-256.
- double-SHA-256.
- hash/target comparison.
- nonce increment/mining helpers.

Software must be able to use lower-level SHA instructions for inspection/education as well as higher-level accelerated operations.

### 3.3 Bitcoin miner

The preinstalled Bitcoin Miner app must execute the Bitcoin-style double-hash structure:

`SHA256(SHA256(80-byte block header))`

The miner must support:

- Start.
- Stop.
- nonce iteration.
- target comparison.
- current/last hash.
- attempt counter.
- run/generation counter.
- viewing previous/saved generation/run results.
- result/history persistence to flash.
- live status display.

The project makes no claim that a Minecraft redstone miner is competitive with real ASIC mining.

### 3.4 RAM/cache/VRAM

Agreed target:

- **96 KiB main RAM** (98,304 bytes; 24 × 4 KiB banks).
- **4 KiB cache / fast scratch** (4,096 physical bytes), retaining the original
  8,192-byte executable RAM window and its complete code backing.
- **16 KiB VRAM** (16,384 bytes), sufficient for the 320×180 1-bit double-buffered display plus GPU working state.
- **200 KiB flash** (204,800 bytes; 50 × 4 KiB banks).


The final implementation may use a hierarchical/banked physical arrangement to keep the world tractable. It must never label sparse/backed/logical memory as literal one-cell-per-bit physical redstone RAM without documentation.

The reason 2 GiB was rejected as a physical requirement is scale: 2 GiB contains 17,179,869,184 bits, while the referenced computers use hundreds of bytes of RAM. Bitcoin SHA-256 itself is compute-heavy rather than RAM-heavy.

### 3.5 Flash

ShamaOS requires persistent flash-like storage for:

- OS image.
- boot image.
- applications.
- source programs.
- text documents.
- miner history/results.
- settings.
- filesystem metadata.

**Agreed flash capacity: 200 KiB (204,800 bytes), with 96 KiB main RAM.** This incorporates the latest owner amendment recorded on 2026-11-13 UTC, including the bounded history-save requirement, and is the canonical default/final target. It must not be reduced or changed without explicit owner approval.

### 3.6 GPU

ShamaOS shall have a real separate graphics processor/command engine, not merely CPU wires directly driving a lamp matrix.

The GPU shall have:

- command decoder.
- graphics registers.
- framebuffer/VRAM interface.
- text/font ROM.
- pixel read/write.
- line drawing.
- rectangle/fill.
- blit/sprite operations.
- text/character rendering.
- scrolling.
- clipping.
- buffer clear/copy/swap.
- dirty-tile or changed-region tracking.
- status/fence/wait behavior so CPU and GPU can coordinate.

The CPU submits GPU commands through memory-mapped registers and/or a command queue.

### 3.7 Display

The original 1280×720 idea was intentionally reduced because legibility matters more than raw pixel count.

Locked target:

- **320×180**.
- one-bit redstone-lamp pixels.
- tiled physical layout.
- local tile decoders/controllers.
- readable 5×7/6×8-style text rendering with scaling where useful.
- double buffering where practical.
- dashboard/UI optimized for status and text.

The implementation may expose alternate experimental display configurations, but the canonical ShamaOS build remains **320×180** unless the project owner explicitly approves a different target. Implementation difficulty alone is not permission to shrink it.

### 3.8 Input

Physical input must include:

- keyboard for text/program entry.
- D-pad/controller navigation.
- Confirm/Open.
- Back/Cancel.
- Home.
- universal Exit.
- universal Editor.
- universal File Explorer.

Universal buttons are OS-level shortcuts.

### 3.9 Power

The machine requires a physical on/off control path.

Power-on sequence:

1. reset/known hardware state.
2. boot ROM entry.
3. initialize memory/cache/GPU/input.
4. mount flash filesystem.
5. load kernel/GUI from flash into RAM.
6. warm/populate cache naturally.
7. show desktop.

Power-off should perform a clean filesystem/app shutdown before gating/stopping the machine clock where possible.

## 4. ShamaOS agreed software requirements

### 4.1 GUI desktop

ShamaOS is a GUI OS, not only a monitor screen.

Desktop/launcher must expose preinstalled applications and live resource indicators.

At minimum the desktop/status area shows real:

- RAM used/total.
- cache used/total.
- flash used/total.

Counters must be derived from actual OS allocation/cache/filesystem accounting, not arbitrary animations.

### 4.2 Editor

Final application name: **Editor**.

Editor must support:

- New Text File.
- New Program.
- open existing source.
- edit text using keyboard.
- save.
- Save As.
- rename.
- delete.
- Run/assemble program.
- confirmation before destructive delete.

Programs are written in Shama Assembly.

Opening a program from File Explorer in Editor closes the File Explorer application/view and transfers to Editor.

### 4.3 File Explorer

File Explorer must:

- list flash files.
- distinguish programs/source/text.
- open/read `.txt` documents.
- run programs.
- open programs in Editor.
- rename.
- delete with confirmation.
- create/open via OS filesystem services.
- display file size/type and useful metadata within display limits.

### 4.4 Filesystem and system calls

The assembly environment shall expose OS system calls rather than making every app know raw flash geometry.

Required syscall families:

- file create.
- file open.
- file close.
- file read.
- file write.
- file truncate.
- file rename.
- file delete.
- directory/listing operations if directories are implemented.
- flash free/usage.
- RAM allocation/free/usage.
- cache status/flush hints.
- app exit.
- input polling.
- GUI draw/text/window helpers.
- timer/performance counters.
- miner result logging.

### 4.5 App lifecycle

When an app launches:

1. executable/source image is resolved from flash.
2. required program/data pages are loaded into RAM.
3. instructions/data naturally populate cache.
4. app receives an isolated allocation region and handles/resources.

When Exit is requested:

1. app receives an exit/close path when safe.
2. requested persistent state is saved.
3. file handles/resources close.
4. app-owned RAM is released/cleared as appropriate.
5. app cache lines are invalidated/released.
6. temporary GPU/window state is cleared.
7. OS remains resident.

“Flush RAM on exit” therefore means flush/free the **app's memory**, not destroy the kernel, filesystem state or shared display buffers.

### 4.6 Preinstalled apps

Required:

- Editor.
- File Explorer.
- Bitcoin Miner.
- System Monitor.

Useful baseline apps also targeted:

- Terminal.
- Calculator.
- Paint.
- Settings.

## 5. Assembly requirements

Shama Assembly must support:

- labels.
- definitions/constants.
- comments.
- registers.
- decimal/binary/hex immediates.
- normal arithmetic/logical instructions.
- memory operations.
- branch conditions.
- stack/subroutine operations.
- GPU/system calls.
- SHA instructions.
- pseudo-instructions/macros where they improve readability without hiding machine behavior.

Programs created inside ShamaOS must be saveable to flash and later reopened/edited/run without regenerating the Minecraft world.

## 6. World generator requirements

The world is disposable, so preservation of existing terrain is not a primary concern. Correctness and openability in Minecraft matter more.

The generator must:

- accept or create a disposable Java superflat world.
- modify the world folder to place the complete machine.
- use modular Python source rather than a single enormous script.
- be deterministic.
- reserve non-overlapping component bounding boxes.
- write a build manifest with component locations/capacities.
- validate chunk/region/NBT output after writing.
- validate machine topology at the reference-model level before mass placement.
- avoid relying on millions of slow in-game `/setblock` commands as the primary generation method.
- make Python the *builder*, not the runtime computational substitute.

## 7. Validation requirements

Before a generated world is considered valid, tests shall cover:

- every architected CPU instruction.
- assembler encode/decode behavior.
- branch/call/stack behavior.
- memory reads/writes and boundaries.
- cache accounting/coherency model.
- standard SHA-256 known-answer vectors.
- double-SHA-256 known-answer vectors.
- miner nonce/target comparison.
- GPU primitive reference rendering.
- text/font rendering.
- filesystem create/read/write/rename/delete.
- deletion confirmation behavior at OS/UI model level.
- boot image creation.
- app load/exit/free behavior.
- resource usage counters.
- region/chunk structural validation.
- deterministic generation manifests.

## 8. Non-goals / honesty rules

- No claim that redstone mining is economically useful.
- No fake “2 GiB physical redstone RAM” label for sparse/logical storage.
- No command block secretly computing hashes while lamps pretend the CPU did it.
- No external Python process acting as the running OS after world generation.
- No silent removal of agreed features because a milestone implementation is smaller.

## 9. Repository policy

- Public repository.
- Project title: **ShamaOS Redstone PC**.
- Repository name: **ShamaOS-Redstone-PC**.
- Primary/default branch: **main**.
- Initial semantic version: **0.1.0**.
- Documentation is part of the implementation contract.
