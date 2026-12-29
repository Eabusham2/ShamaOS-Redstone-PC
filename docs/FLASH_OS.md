# ShamaOS on the Shama CPU

The generated machine boots directly from the protected `os.sys` file on
physical flash. The CPU executes the same instruction set for operating
system routines and foreground programs. Python assembles the initial
installation before generation. In a running machine, editing, assembly,
file saves, recovery and application launches use the redstone CPU.

## Hardware removed from the generator

| Previous implementation | Current implementation |
|---|---|
| `u_services` | [Boot, app switching, heap ownership, inputs, cleanup and power control](../src/shamaos/firmware/system/services.asm) |
| `u_kernel` | [View selection, text, resource meters, prompts and GPU submissions](../src/shamaos/firmware/system/gui.asm) |
| `u_fs` | [ShamaFS mount, directory and handle operations, copy-on-write and recovery](../src/shamaos/firmware/system/filesystem.asm) |
| `u_asm` | [Two-pass assembler for source held in RAM or flash](../src/shamaos/firmware/system/assembler.asm) |
| `u_asm_hash` and `u_asm_value` | Temporary use of the backing RAM underneath the cache, restored on return |

The 18 compact hardware modules comprise nine main units, six private
banks and three input helpers. The main units are CPU, GPU, input FIFO,
display bridge, clock control and the cache, RAM, flash and VRAM adapters.
Two private 256-word banks hold CPU stacks. Four hold 256 GPU commands.
The three helpers sample, latch and transfer physical control inputs. The
interconnect also contains address selection, clock receipts and status
registers. The CPU is the single master for main memory and flash. The GPU
uses its own VRAM interface.

The older accelerator RTL remains in the repository for comparison tests.
Production [source selection](../src/shamaos/system_build.py) excludes it.
The compact and flat configurations both use the CPU supervisor. The source
and mapped-shell checks reject the retired hardware interfaces.

## Boot and execution

The [linker](../src/shamaos/flash_link.py) resolves absolute word-PC branches
and byte-addressed read-only data. The current system file contains **16,088
bytes of instructions and 6,212 bytes of tables**. Its 22,300 bytes occupy
88 blocks, or 22,528 bytes, starting at flash offset `0x23C00`.
The compatibility files `kernel.sys` and `boot.sys` remain on the installation
media. Reset and trap dispatch use the first two words of `os.sys`.

| Address | Meaning |
|---|---|
| Word PC `0x10000` | Reset vector, physical mapping through the flash adapter |
| Word PC `0x10001` | Service or interrupt vector |
| Word PC `0..0x7FF` | Foreground execution window, 8 KiB |
| Byte `0x0000..0x1FFF` | Two 4 KiB cache banks holding the executable window |
| Byte `0x2000..0x1FFFF` | Direct RAM, with supervisor and app workspace protections |
| Byte `0x20000..0x21FFF` | Supervisor-only access to both RAM backing pages |
| Byte `0x40000..0x4571B` | Read-only supervisor mapping of the installed system file |
| Byte `0x01000000..0x0103FFFF` | 256 KiB persistent flash |

The CPU checks both vector instructions and the executable boundary.
The data tables cannot be fetched as instructions. Mount checks the fixed
loader and supervisor extents. The host image editor preserves existing
physical directory slots when adding, removing or renaming files. Its
alphabetical listing remains independent of those slots. The launcher reads
the current BIN from its committed directory entry and checks the type,
alignment and size before execution. The protected bundle stores the kernel
and recovery copies of Desktop, Editor and Files. The other six applications
need only one copy of their machine code. Each launch writes the new code
once, clears both unused tails and enters the foreground at PC zero.

The supervisor reserves **1,920 RAM bytes** for its frame, stacks, app
state and filesystem workspace. Its protected address ranges include
unassigned padding. During assembly the user program stays in cache while
the CPU borrows the backing page for symbols. It writes that page back on
both success and failure. The whole foreground program stays in cache.
An aligned supervisor word store to the executable window writes both
cache and RAM in parallel. Foreground and partial stores update only cache.
Assembly uses halfword stores for any output overlapping live symbol scratch.
See [memory ownership](MEMORY.md#compact-main-ram-address-map).

## Calls and interrupts

On `SYS`, the CPU saves the return PC, r15, flags and halt state. It
places the service number in r15 and enters the supervisor. The supervisor
uses its own RAM stacks, so a program can call the OS with both user stacks
full. A normal return restores the application registers other than r1 and
r2, the two result registers. `IRET` restores the saved CPU state. Yield,
ordinary input reads and GPU fences use only the result registers and
hardware-saved r15. A universal action takes the full switch path using
the record already captured on the acknowledgment edge. The next queued
key stays available to the destination app.

Power-off, universal controls, device faults and blocked flash stores
can enter the supervisor at an instruction boundary. A halted foreground
program still responds to Home. The CPU acknowledges a queued event only
when the corresponding read completes. A close waits for an unfinished
Editor or Miner update. A failed save keeps the app open unless the user
confirms discard. Fault recovery preserves the last committed data when a
stopped program cannot complete its pending update.

## Reproduction

From an installed source checkout, use these checks before physical generation.

```sh
shamaos generate --world build/ShamaOS --check-only
shamaos plan --chunks --manifest build/plan.json
shamaos flash-image -o build/shamaos-flash.img
shamaos software-usage --report build/software-usage.json
python tools/check_compact_rtl.py
python -m pytest -q tests/test_flash_supervisor.py tests/test_flash_vectors.py \
  tests/test_flash_filesystem.py tests/test_flash_assembler.py tests/test_flash_gui.py
```

The plan's `boot.supervisor` record gives the exact image hash, addresses,
code and table lengths. [The screen workflows](COMPACT_RTL.md) exercise
the connected CPU and real memory adapters with passive storage models.
The physical clock, routing, loaded chunks and Minecraft save/reopen
behavior need separate verification on the completed placement.
