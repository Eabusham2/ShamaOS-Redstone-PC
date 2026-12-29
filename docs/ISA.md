# Shama CPU instruction set

This is the implemented contract shared by `src/shamaos/isa.py`, the host
assembler, `src/shamaos/firmware/system/assembler.asm`, `rtl/shama_cpu.sv`, and the CPU reference
model. The instruction set extends the concepts in the original MattBatWings
series to a 32-bit machine with general-purpose programs and native SHA.

## Registers, addresses, and encoding

There are sixteen 32-bit general registers. Reads of `r0` always return zero;
writes to it have no architectural effect. Arithmetic wraps modulo 2^32.
Software memory is byte addressed and little endian. The PC, branch targets,
labels, and return addresses are **instruction-word indices**: a PC of 4 fetches
from byte address 16. An instruction with an extension occupies two words.

| Header bits | Meaning |
|---|---|
| 31..24 | Opcode |
| 23..20 | Destination/first register, or branch condition |
| 19..16 | First source/base register |
| 15..12 | Second source/store-data register |
| 11..0 | Signed memory offset, syscall/counter ID, or auxiliary field |

The fourth source register of `CH` and `MAJ` occupies bits 3..0. The original
`LDI`, `LUI`, `ADDI`, `SUBI`, `ANDI`, `ORI`, `XORI`, `JMP`, `CALL` and `BR`
encodings retain their full 32-bit extension word. The exact opcode table is
in `src/shamaos/isa.py`; the assembler listing shows every emitted word.

### One-word forms

The explicit short forms reduce installed executable bytes and avoid an
extension-word fetch. Existing source and binary encodings retain their original
meaning; the assembler does not silently relax instructions or change labels.

| Instructions | Opcode | Bits below the opcode | Range |
|---|---|---|---|
| `LDIS rd, value` | `05` | rd in 23..20; signed immediate in 19..0 | −524,288 through 524,287 |
| `ADDIS`, `SUBIS` | `1C`, `1D` | Same register/immediate layout | Same signed range |
| `ANDIS`, `ORIS`, `XORIS` | `32`, `33`, `34` | Same register/immediate layout | Same signed range |
| `JMPS target`, `CALLS target` | `46`, `48` | Unsigned word address in 23..0 | 0 through 16,777,215 |
| `BRS.condition target` | `47` | Condition in 23..20; unsigned word address in 19..0 | 0 through 1,048,575 |

Short immediate operands sign-extend to 32 bits before using the existing ALU
and flag behavior. A full 32-bit two's-complement spelling is also accepted:
`ANDIS r1, 0xfffffffe` is equivalent to `ANDIS r1, -2`. Values that cannot be
represented are errors, never truncated. Short branches accept every condition
alias below and the equivalent `BRS condition, target` syntax. `CALLS` pushes
the next one-word PC; it can nest freely with `CALL` and uses the same `RET`.
The advertised target range is the encoding range, not additional installed
memory. Programs still obey the execution and physical-address limits.

## Integer and logic operations

Operands below use destination-first order. Commas are optional separators.

| Instructions | Operands / behavior |
|---|---|
| `NOP`, `HLT` | No operands; HLT stops instruction execution until reset or an explicit service jump. |
| `MOV` | `rd, ra` |
| `LDI` | `rd, imm32`; accepts signed values down to −2^31 or unsigned values through 2^32−1. |
| `LUI` | `rd, imm32`; loads `imm32 << 12`, truncated to 32 bits. |
| `ADD`, `ADC` | `rd, ra, rb`; ADC adds the incoming carry. |
| `SUB`, `SBC` | `rd, ra, rb`; SBC subtracts `ra - rb - (1-C)`. |
| `MUL`, `DIV`, `MOD` | `rd, ra, rb`; unsigned operands, low 32 bits of multiply. Division by zero yields `0xffffffff`; modulo by zero yields the dividend. |
| `NEG`, `NOT` | `rd, ra` |
| `INC`, `DEC` | `rd`; update that register in place. |
| `ADDI`, `SUBI`, `ANDI`, `ORI`, `XORI` | `rd, imm32`; update that register in place. These are real opcodes. |
| `AND`, `OR`, `XOR`, `NOR`, `NAND`, `XNOR` | `rd, ra, rb` |
| `SHL`, `SHR`, `SAR`, `ROL`, `ROR` | `rd, ra, rb`; shift/rotation amount is the low five bits of `rb`. SAR is signed right shift. |
| `RSH1` | `rd, ra`; logical right shift by one. |
| `CMP`, `TEST` | `ra, rb`; update flags without writing a result. CMP subtracts; TEST ANDs. |

### Flags

`Z` means zero, `N` is result bit 31, `C` is carry/no-borrow, `V` is signed
overflow, and `VALID` is the 256-bit comparison result. ADD/ADC/SUB/SBC,
ADDI/SUBI, NEG, INC, DEC, and CMP update Z/N/C/V. The other flagged integer
operations update Z/N and preserve C/V. SHA primitives do not overwrite flags.
`HASHCMP` updates VALID.

For subtraction, C=1 means no unsigned borrow. Signed comparisons use `N xor V`,
so a signed overflow does not reverse LT/GE incorrectly.

| Condition | Test |
|---|---|
| EQ / Z / ZERO | Z |
| NE / NZ / NOTZERO | !Z |
| C / CARRY | C |
| NC / NOTCARRY | !C |
| LT | N xor V |
| LE | Z or (N xor V) |
| GT | !Z and !(N xor V) |
| GE | !(N xor V) |
| NEG | N |
| POS | !N, including zero |
| VALID / NVALID | VALID / !VALID |

## Branches and stacks

Use `JMP label`, `BR.EQ label` (or another condition), and `CALL label`.
`RET` pops the return address. `IRET` uses the same call-stack return mechanism;
it is not a separate automatic interrupt controller.

The CPU has independent **256-entry hardware call and data stacks**. `PUSH ra`
and `POP rd` access the data stack. There is no implicit RAM stack pointer in
r13. The 256th entry is usable; the next push faults instead of silently wrapping.
A return/pop from an empty stack also faults.
Reset and service-directed app replacement empty both stacks by resetting their
pointers; each entry is overwritten by a push/call before it can be read again.

In the compact generator a successful push or call adds a setup clock before
the private bank write. The two full-depth stacks occupy 2 KiB together
outside main RAM. An in-progress operation cannot write after a reset or
replacement jump.

## Pipeline and arithmetic timing

The flash CPU overlaps fetch, decode, execution and writeback where the
instructions permit it. Backward branches predict taken. Incorrect predictions
invalidate speculative instructions before they can commit. Loads and
stores remain ordered. Read-only instruction fetches may overlap execution.

Eight automatically cached instruction words share four address tags.
The data cache holds one aligned word. Writes go through to the physical
adapter and invalidate conflicts. Device reads always reach the device.
These two caches are internal CPU state. The 8 KiB physical execution window
uses two fast banks and has its own load and flush operations.

`MUL`, `DIV` and `MOD` share hardware that advances two bits per active
arithmetic step. Each needs 16 such steps in addition to fetching and issuing
the instruction. A hold freezes the partial result. An app replacement or
reset cancels it. The instruction retires once.

## Loads and stores

The actual assembler syntax is three operands, without brackets:

```asm
LDI r4, 0x3000
LDI r5, 0x12345678
STW r4, r5, 0
LDB r6, r4, 1       // r6 = 0x56
LDW r7, r4, -4
LEA r8, r4, 12
```

Loads and LEA use `destination, base, signed_offset`; stores use
`base, source, signed_offset`. Offsets range from −2048 through 2047.
`LDB`/`LDH` zero extend. Halfword and word accesses require 2- and 4-byte
alignment. Byte/halfword stores preserve the other lanes of the word.

Installed CPU data regions are RAM `0x00000000..0x0001ffff`, flash
`0x01000000..0x0103ffff`, and the device window
`0x02000000..0x0200ffff`. Individual devices define their registers within that
window. A transfer must fit entirely inside its region. The separate cache
serves the full `0x0000..0x1FFF` range. Aligned supervisor word stores here
write cache and RAM concurrently. Foreground stores and partial stores affect
only cache. Supervisor code alone can use `0x20000..0x21FFF` to access the RAM under cache. Foreground reads and
writes exclude protected ranges `0x2000..0x23FF` and `0x2700..0x2FFF`.

## System and counters

Reset fetches word PC `0x10000` from `os.sys`. A foreground `SYS` transfers
control to `0x10001` with the service ID in r15. The CPU preserves the
return PC, r15 and flags. The firmware uses r1..r6 as arguments and restores
r3..r14. `IRET` returns the results in r1/r2. A supervisor-only `SYS 0xFFF`
launches the prepared foreground executable at word zero. A foreground call
with that number gets the unknown-call error. See [FLASH_OS.md](FLASH_OS.md)
and [SYSCALLS.md](SYSCALLS.md).

`FENCE` orders this CPU's synchronous memory transactions: an earlier load/store
has already completed before execution continues. It does not wait for the
asynchronous GPU queue; use `SYS_GPU_FENCE` for that. `CFLUSH` requests the app
cache writeback service and waits for it to finish, preserving r1/r2.

`RDTIME rd` reads the low 32 bits of the raw clock counter and captures its high
half. `RDPMC rd, id` provides:

| ID | Value |
|---:|---|
| 0 | CPU clock counter low; captures its high half |
| 1 | Instruction execution counter low; captures its high half |
| 2 | High half captured by the last ID 0 read |
| 3 | High half captured by the last ID 1 read |
| 4 | Raw clock counter low; captures its high half |
| 5 | High half captured by the last ID 4 or RDTIME read |
| 16..31 | r0..r15 |
| 32 | Current PC |
| 33 | Current instruction word |
| 34 | Flags: bit 0 Z, 1 C, 2 N, 3 V, 4 VALID |
| 35 | Fault code |
| 36 | Architectural SHAROUND counter, modulo 64 |

Read the low half before its snapshot high half for a coherent 64-bit value.
These counters count hardware events, not wall-clock seconds. The Python CPU
reference advances its model counter per instruction; cycle-performance
comparisons use actual CPU RTL, not that reference counter.

## SHA execution unit

| Instruction | Exact contract |
|---|---|
| `CH rd, rx, ry, rz` | `(x & y) ^ (~x & z)` |
| `MAJ rd, rx, ry, rz` | `(x & y) ^ (x & z) ^ (y & z)` |
| `BSIG0 rd, rs`, `BSIG1 rd, rs` | SHA-256 big sigma functions |
| `SSIG0 rd, rs`, `SSIG1 rd, rs` | SHA-256 small sigma functions |
| `SHAROUND` | r1..r8 contain A..H; r9 contains the message-schedule word W; r10 contains K. Updates A..H and increments the six-bit round counter. The caller supplies scheduling and final state addition. |
| `SHA256 rDst, rSrc` | Hashes exactly **64 message bytes** from RAM, including the required extra padding block, and writes the standard 32 digest bytes to RAM. |
| `DSHA256 rDst, rHeader` | Double-SHA-256 of exactly **80 header bytes**, writing 32 digest bytes. |
| `HASHCMP rHash, rTarget` | Compares two 32-byte values as unsigned big-endian integers; VALID means hash ≤ target. |
| `INCNONCE rHeader` | Increments the little-endian 32-bit field at header offset 76. |

All SHA input/output pointers must be word aligned, and their complete ranges
must fit in the 128 KiB RAM region. The digest bytes have conventional SHA output
order. Bitcoin's commonly displayed reversed hash string is a separate display
convention; software must not silently substitute it into HASHCMP.

The two complete hash instructions use one compression unit and input
registers. A comparison consumes the words in order and keeps the first
unequal result. Completion stays pending during a hold and is consumed once.

The debug panel exposes the active native compressor round and A..H while a
native operation is busy. Otherwise it exposes the architectural SHAROUND state.
Paused execution retains accelerator completion so resuming does not miss a
one-cycle completion pulse. See [MINER.md](MINER.md) for the independent software
SHA implementation and the comparison benchmark.

## Faults

Faults set a visible diagnostic code. A foreground fault enters the flash
supervisor for recovery. A supervisor fault stops execution until reset.

| Code | Cause |
|---:|---|
| 0 | No fault |
| 1 | Unknown opcode |
| 2 | Invalid encoded branch condition |
| 3 / 4 | Call-stack overflow / underflow |
| 5 / 6 | Data-stack overflow / underflow |
| 7 | Misaligned transfer/pointer |
| 8 | Transfer outside an installed region |

## Assembly language and compatibility

Labels can be `.name` or `name:`. `define NAME value` supplies constants. Comments
begin with `//` or `;` outside quoted literals. Decimal, hexadecimal (`0x`), and
binary (`0b`) integers are accepted; zero-padded decimal remains decimal.
Definition values may be byte character literals, 32-bit integers, built-in
syscall constants or earlier definitions. Forward definitions and label addresses
are rejected as definition values. Labels and definitions share one namespace;
built-in syscall names are reserved, and definition names cannot be numeric or
quoted literals. A label may precede a definition on the same
line and marks the current instruction address without emitting a word.
Character literals contain exactly one byte. Both assemblers support ordinary
quoted characters, newline/carriage-return/tab/NUL escapes, escaped quotes and
backslash, two-digit hexadecimal byte escapes, and up to three octal digits.

Aliases are `CAL`→CALL, `LOD`→LDW, `STR`→STW, `ADI`→ADDI, and `LI32`→LDI.
`RSH rd, ra` shifts by one; its three-register form means SHR.
`BRH condition, label` and `BR condition, label` mean conditional branch;
`BR label` means JMP. Invalid mnemonics, labels, register numbers, ranges,
characters, and missing operands produce a line/error instead of partial success.
