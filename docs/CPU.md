# CPU Hardware Contract

## Blocks inside the CPU

The CPU district contains:

- instruction fetch/program counter.
- instruction register/decode.
- control ROM/microcontrol where needed.
- sixteen 32-bit architectural registers.
- integer ALU.
- multiply/divide/modulo execution path.
- 32-bit barrel shift/rotate path.
- condition/flags register.
- branch target/select logic.
- call/data stack interface.
- load/store address generator.
- cache/bus interface.
- syscall/trap interface.
- native SHA execution unit.
- performance counters/debug outputs.

## Pipeline/timing

The flash CPU has four overlapping stages. Fetch reads the next legal word,
decode predicts the next PC, execute resolves the operation, and writeback
commits a scalar result. A register dependency holds decode until the last
write is visible. The control path also interlocks implicit SHA operands,
system calls and interrupt state. Long arithmetic, loads and SHA compression
use extra cycles.

The predictor takes backward branches and lets forward branches fall through.
An incorrect prediction cancels the younger instruction. Potential side effects
such as a controller acknowledgment or store wait for execution of a valid
instruction. A held memory request must finish before another request uses
the shared bus.

The instruction cache holds eight words in four tagged pairs with individual
valid bits. A separate automatically filled data word reuses repeated reads,
including byte accesses in the same aligned word. Writes reach the underlying
device and invalidate conflicting words. MMIO bypasses this cache. Reset,
app replacement, `FENCE` and `CFLUSH` invalidate both caches. The existing
4 KiB executable bank remains separate and its contents are still included
in the FAST meter. [Pipeline and coherence tests](../tests/test_cpu_pipeline.py)
exercise hazards, privilege, branches, code changes and waits.

Architectural requirements:

- deterministic instruction retirement.
- hazards resolved by stall/forwarding or by explicit multicycle control.
- no instruction observes half-written architectural state.
- GPU/cache/flash waits use request/acknowledge or a defined stall protocol.
- SHA high-level instructions may take many internal cycles.

## Register file

- sixteen 32-bit registers.
- `r0` reads zero and ignores writes if the physical layout supports it without disproportionate cost.
- enough read ports/microcycles to satisfy ALU/SHA operand needs.
- writeback arbitration for integer/load/SHA results.

## Flags

- Z: zero.
- C: carry/no-borrow convention documented by instruction.
- N: sign bit.
- V: signed overflow.
- VALID: 256-bit hash <= target.

Flags are updated only by instructions specified to do so.

## SHA execution unit internals

Required sub-blocks:

- rotate-right network.
- logical shifts.
- XOR network.
- Ch.
- Maj.
- Σ0 / Σ1.
- σ0 / σ1.
- 32-bit modular adder stages.
- SHA K constant ROM.
- W message-schedule state.
- eight-word working state A..H.
- round counter/control.
- feed-forward add.
- second-pass controller for DSHA256.
- 256-bit target comparator.
- nonce increment path.

The unit may pipeline/reuse arithmetic to reduce physical size. Higher latency is acceptable; incorrect math is not.

## Debug visibility

Physical debug taps should expose at least:

- PC.
- current opcode.
- selected register values.
- flags.
- CPU state/stall.
- SHA round number.
- SHA busy.
- cache hit/miss or active-state indicators.

These taps support the System Monitor and physical debugging.
