"""Independent unsigned arithmetic values, flags, retirement and interruptions."""
from itertools import product
from pathlib import Path
from random import Random
import shutil
import subprocess

import pytest

from shamaos.assembler import assemble


RTL = Path(__file__).resolve().parents[1] / "rtl"
MASK = 0xFFFFFFFF
OUTPUT = 0x14000
OPS = {"MUL": 0x14, "DIV": 0x15, "MOD": 0x16}


def result(op, a, b):
    if op == "MUL":
        return (a * b) & MASK
    if op == "DIV":
        return a // b if b else MASK
    return a % b if b else a


def flags(a, b, value):
    # ADD before every arithmetic instruction supplies C and V. Only Z and
    # N may change even when the result is discarded through register zero.
    carry = a + b > MASK
    overflow = ((a ^ b) & 0x80000000) == 0 and ((a ^ (a + b)) & 0x80000000) != 0
    return int(value == 0) | (carry << 1) | ((value >> 31) << 2) | (overflow << 3)


@pytest.fixture(scope="module")
def cpus(tmp_path_factory):
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("the compact arithmetic tests require Icarus")
    directory = tmp_path_factory.mktemp("arithmetic")
    outputs = {}
    for name in ("default", "compact", "control"):
        binary = directory / f"{name}.vvp"
        defines = [] if name == "default" else ["-DSHAMA_COMPACT_ARITHMETIC"]
        bench = "tb_compact_arithmetic" if name == "control" else "tb_cpu"
        # Exercise the combined compact configuration too. Only the CPU
        # is elaborated, and these programs never issue a stack operation.
        if name == "control":
            defines += ["-DSHAMA_PRIVATE_STACKS", RTL / "shama_native_cells.svh"]
        compiled = subprocess.run([
            "iverilog", "-g2012", "-I", RTL, "-s", bench, "-o", binary, *defines,
            RTL / "sha256_compress.sv", RTL / "sha256_fixed64.sv", RTL / "bitcoin_dsha256.sv",
            RTL / "shama_cpu.sv", RTL / f"{bench}.sv",
        ], text=True, capture_output=True, timeout=15)
        assert compiled.returncode == 0, compiled.stderr
        outputs[name] = binary
    return outputs


def run(cpu, *args):
    proc = subprocess.run(["vvp", cpu, *args], text=True, capture_output=True, timeout=15)
    assert proc.returncode == 0, proc.stdout[-1000:] + proc.stderr
    return proc.stdout.splitlines()


@pytest.mark.parametrize("stall", [0, 2])
def test_unsigned_boundaries_random_and_register_aliases(cpus, tmp_path, stall):
    values = (0, 1, 2, 3, 31, 0xFFFF, 0x10000, 0x7FFFFFFF, 0x80000000, 0xFFFFFFFE, MASK)
    rng = Random(0x5A4A)
    pairs = list(product(values, repeat=2))
    pairs += [(rng.getrandbits(32), rng.getrandbits(32)) for _ in range(96)]
    pairs += [(rng.getrandbits(32), rng.randrange(1, 256)) for _ in range(24)]
    cases = [(op, a, b, 3, 1, 2) for a, b in pairs for op in OPS]
    for op, rd, ra, rb in product(OPS, (0, 1, 2, 3), (0, 1, 2), (0, 1, 2)):
        cases.append((op, 0x89ABCDEF, 0x00000123, rd, ra, rb))
    lines = [f"LDI r15 {OUTPUT}"]
    expected = []
    for op, a, b, rd, ra, rb in cases:
        operands = (0, a, b)
        value = result(op, operands[ra], operands[rb])
        lines.extend([
            f"LDI r1 {a}", f"LDI r2 {b}", "ADD r0 r1 r2", f"{op} r{rd} r{ra} r{rb}",
            f"STW r15 r{rd} 0", "LDW r10 r15 0", "RDPMC r14 34", "STW r15 r14 4",
            "STW r15 r10 8", "ADDI r15 12",
        ])
        expected.extend((value if rd else 0, flags(a, b, value), value if rd else 0))
    program = assemble("\n".join([*lines, "HLT"]))
    assert len(program.words) * 4 <= OUTPUT
    path = tmp_path / "arithmetic.hex"
    path.write_text("@00000000\n" + "".join(f"{word:08x}\n" for word in program.words))
    cycles = []
    for mode in ("default", "compact"):
        trace = run(cpus[mode], f"+program={path}", f"+stall={stall}",
                    f"+dump_base={OUTPUT}", f"+dump_words={len(expected)}")
        assert "FAULT 00" in trace
        assert [int(row.split()[2], 16) for row in trace if row.startswith("MEM ")] == expected
        counters = next(row.split() for row in trace if row.startswith("COUNTERS "))
        assert int(counters[2]) == 2 + 10 * len(cases)
        cycles.append(int(counters[1]))
    if stall == 0:
        assert cycles[1] - cycles[0] == 16 * len(cases)


@pytest.mark.parametrize("op", OPS)
@pytest.mark.parametrize("interrupt,at_pair", [(0, 0), (1, 7), (1, 15), (2, 7), (2, 15)])
def test_hold_every_step_and_cancel_without_late_write(cpus, op, interrupt, at_pair):
    trace = run(cpus["control"], f"+op={OPS[op]}", f"+interrupt={interrupt}", f"+pair={at_pair}")
    _, cycles, retired, *words = next(row.split() for row in trace if row.startswith("END "))
    assert int(retired) == 8
    if interrupt == 1:
        # Four already issued instructions plus the recovery stream.
        assert int(cycles) == 10 + at_pair + 26
        assert [int(w, 16) for w in words] == [0, 3, 0, 0, 0, 0]
    else:
        # A reset restarts both counters. Unheld execution costs two cycles
        # plus sixteen steps for the arithmetic instruction.
        a, b = 0x81234567, 0x87654321
        value = result(op, a, b)
        status = flags(a, b, value)
        assert int(cycles) == 34
        assert [int(w, 16) for w in words] == [value, 0, status, status, 5, 31]
