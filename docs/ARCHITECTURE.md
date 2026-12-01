# ShamaOS Architecture

ShamaOS is a 32-bit redstone computer generated as one synthesized SoC plus large regular memory/display/input fabrics.

```mermaid
flowchart TD
    I["Keyboard and controller"] --> E["Queued input"]
    E --> C["32-bit CPU and native SHA"]
    C <--> R["96 KiB RAM and 4 KiB fast memory"]
    C <--> O["OS services, filesystem and assembler"]
    O <--> F["200 KiB persistent flash"]
    C --> G["Independent GPU"]
    O --> G
    G <--> V["16 KiB VRAM"]
    G --> D["320×180 lamp panel"]
```

## CPU

32-bit datapath, 16 GPRs, integer ALU, multiply/divide/modulo, shifts/rotates, flags, branches, calls/returns, load/store, syscalls, stacks and counters. SHA primitives plus SHA256/DSHA256/HASHCMP/INCNONCE are native CPU operations.

## Timing

A fast raw clock feeds input/event capture. Core divider bit 17 is the default
for CPU/GPU/services/filesystem/assembler/memory controllers. The named startup
controller retains complete raw reset pulses until a generated-clock receipt
and a physical held-inhibit acknowledgment permit the divided clock. Its four
registers stay in one measured local routing domain in both build backends.
The separate STEP controller holds one request ticket until the actual generated
core edge reaches its delivery register. Its grant remains stable through the
divider's high phase. Both builders preserve the measured local STEP layout;
the complete console, counter and downstream clock routes still need validation.

The physical raw clock has a 70-redstone-tick period. Bit 17 divides by
262,144, so the current default core period is 18,350,080 redstone ticks
(about 21.24 days at normal 10 redstone ticks per second). This is an extremely
slow provisional setting, not a measured usable machine speed or proof of
safe timing. Reducing it requires actual route-delay, clock-skew and hold-time
validation. Local routing and memory-controller work target those costs; a
faster file exporter does not make a running CPU instruction faster.

The local startup domain has passed native timing and save/reopen tests. The
default shell's raw counter feedback paths still exceed the 70-tick period;
counter placement, the oscillator/hold loop and downstream reset/clock skew
remain open production checks. The input sampler, event storage and clock
crossing similarly require a connected proof. Synthesis now includes fourteen
named partitions. Their connectivity check is separate from complete-machine
electrical timing.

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
physical row polarity is corrected once in the serial display-bridge load path,
before the row buffer, rather than adding 320 parallel output inversions. The
logical framebuffer remains 320×180. Its physical pixel spacing stretches the
image horizontally; console viewing and routed timing have their own acceptance
checks. Horizontal panels remain supported as isolated fixture geometry, but
the full production builder requires the upright panel and matching bridge.

## OS/storage

ShamaFS is hardware. The in-world assembler is a hardware two-pass assembler. Boot loads the resident kernel and one foreground app into RAM.
The app has an 8 KiB execution window. The loader mirrors its first 4 KiB into
physical cache, and the CPU executes any remaining bytes directly from RAM.

## Physical synthesis

Regular memories/display/input are custom generators. Stateful control logic is synthesized from SystemVerilog with Yosys into redstone cells, placed in 2-D and routed on isolated planes.

Python/Yosys are build tools only; generated runtime behavior is performed by the redstone machine.
