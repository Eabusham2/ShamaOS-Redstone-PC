# ShamaOS Architecture

ShamaOS is a 32-bit redstone computer generated as one synthesized SoC plus large regular memory/display/input fabrics.

```mermaid
flowchart TD
    I["Keyboard and controller"] --> E["Queued input"]
    E --> C["32-bit CPU and native SHA"]
    C <--> R["96 KiB RAM and 4 KiB fast memory"]
    C <--> F["200 KiB flash · os.sys, apps and user files"]
    C --> G["Independent GPU"]
    G <--> V["16 KiB VRAM"]
    G --> D["320×180 lamp panel"]
```

## CPU

32-bit datapath, 16 GPRs, integer ALU, multiply/divide/modulo, shifts/rotates, flags, branches, calls/returns, load/store, syscalls, stacks and counters. SHA primitives plus SHA256/DSHA256/HASHCMP/INCNONCE are native CPU operations.

## Timing

The 70-redstone-tick oscillator drives the input sampler and the binary counter.
The generator selects a separate input capture tap, then matches local clock
branches across the CPU, GPU, queue, memory and display. These components share
synchronous transactions. Each branch must reach its registers in the same
phase. The input producer uses an asynchronous mailbox.

After placing the circuits, the generator tries faster pairs of counter
outputs. It rewires the pulse and phase inputs together with the CPU timestamp,
then checks the new paths all the way to the memory banks and lamp latches.
The pink **Turbo** lever admits every fast pulse. Normal admits alternate pulses.
A phase-held inhibit prevents changing the selection during a high pulse.
Startup, manual Step and orderly shutdown retain the returned clock ticket.

The source divider at bit 17 sets the slowest allowed Turbo interval.
The period selected for a particular machine is recorded in
`wired-timing.json`. See [clock selection](PERFORMANCE.md). Neither the maximum
budget nor the accelerated RTL test divider establishes real playing speed.

## Memory

The default machine has 79 full memory banks.

- Cache uses one bank for 4 KiB.
- RAM uses 24 banks for 96 KiB.
- Flash uses 50 banks for 200 KiB.
- VRAM uses four banks for 16 KiB.

Each default bank contains 4 KiB (1,024 × 32-bit words). Flash's 50 banks provide
exactly 200 KiB without padded storage. The latest owner amendment also requires
history updates to use at most an 8 KiB temporary copy. The implemented record
journal stages 128 bytes in reserved metadata with no additional extent; screen, input,
assembler, compute and OS functionality remain required.

The controller checks each requested byte address against the exact installed
capacity. An in-range request latches its bank and word-row address directly;
there is no rotating bank/row seek or wraparound of an invalid address.
Out-of-range requests are rejected before changing those address latches or
starting a read/write transaction. Bank selects cover exactly the installed
modules, including the non-power-of-two RAM/flash counts. A ten-bit binary row
address reaches each tile's physical decoder instead of 1,024 system-wide
row-select wires.

## GPU/display

Large GPU state is external VRAM. The production 320×180 panel stands in the
X/Y plane, with three-block column pitch, two-block row pitch and a latch per
pixel. It receives 320 parallel data bits and 180 one-hot row selects. Alternating
physical row polarity is corrected on each 32-pixel transfer into the display
bridge. Ten transfers fill one production row. The
logical framebuffer remains 320×180. Its physical pixel spacing stretches the
image horizontally; console viewing and routed timing have their own acceptance
checks. Horizontal panels remain supported as isolated fixture geometry, but
the full production builder requires the upright panel and matching bridge.

## OS/storage

The CPU fetches [ShamaOS](FLASH_OS.md) from the protected `os.sys` file in
flash. It mounts ShamaFS and loads a foreground app. The assembler runs
two passes on this same CPU. GUI code issues commands to the GPU.

The app has an 8 KiB execution window. The loader mirrors its first 4 KiB into
physical cache, and the CPU executes any remaining bytes directly from RAM.

## Physical synthesis

Regular memories/display/input are custom generators. Stateful control logic is synthesized from SystemVerilog with Yosys into redstone cells, stacked in the available height and routed on isolated planes.

Python/Yosys are build tools only; generated runtime behavior is performed by the redstone machine.
