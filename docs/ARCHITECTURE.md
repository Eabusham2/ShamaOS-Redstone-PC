# ShamaOS Architecture

ShamaOS is a 32-bit redstone computer generated as one synthesized SoC plus large regular memory/display/input fabrics.

```mermaid
flowchart TD
    I["Keyboard and controller"] --> E["Queued input"]
    E --> C["32-bit CPU and native SHA"]
    C <--> R["128 KiB RAM and 8 KiB fast memory"]
    C <--> F["256 KiB flash · os.sys, apps and user files"]
    C --> G["Independent GPU"]
    G <--> V["32 KiB VRAM"]
    G --> D["320×180 lamp panel"]
```

## CPU

32-bit datapath, 16 GPRs, integer ALU, multiply/divide/modulo, shifts/rotates, flags, branches, calls/returns, load/store, syscalls, stacks and counters. SHA primitives plus SHA256/DSHA256/HASHCMP/INCNONCE are native CPU operations.

## Timing

The physical oscillator drives the input sampler and the binary counter.
The reference ring takes 70 redstone ticks. The connected design uses
a 42-tick ring, two mirrored stacks of 32 timer stages and matched
startup, reset and Step rows. The generator checks that the controller,
sampler and timing report agree before emitting the oscillator.
[Inspect the circuitry](evidence/circuit-views.html) or see the
[reference designs](REFERENCE_LAYOUTS.md).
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

The default machine has 106 full 4 KiB banks (1,024 × 32-bit words each).
Two hold the executable cache, 32 hold RAM, 64 hold flash and eight hold VRAM.
The embedded layout puts two cache banks below eight VRAM banks between
the processors. Separate address decoders and buses retain independent
access. Behind the console, 27 + 27 + 10 banks store flash. Sixteen RAM
banks sit over the ten-bank flash tail and the other sixteen use the next
column. The generator also retains the four-column arrangement for comparison.
[The connected layout](evidence/connected-current.md) gives the actual bank
origins and heights.

The history journal stages one 128-byte record in reserved metadata.
This preserves the 8 KiB limit on temporary copies without needing an extra
history extent.

The controller checks each requested byte address against the exact installed
capacity. An in-range request latches its bank and word-row address directly;
there is no rotating bank/row seek or wraparound of an invalid address.
Out-of-range requests are rejected before changing those address latches or
starting a read/write transaction. Bank selects cover exactly the installed
modules, including non-power-of-two counts in older configurations. A ten-bit binary row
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

The loader fills both the 8 KiB executable cache and its RAM backing in
parallel. The CPU fetches the whole foreground program from cache. Foreground
writes remain private to the cache until an explicit writeback.

## Physical synthesis

Regular memories/display/input are custom generators. Stateful control logic is synthesized from SystemVerilog with Yosys into redstone cells, stacked in the available height and routed on isolated planes.

Python/Yosys are build tools only; generated runtime behavior is performed by the redstone machine.
