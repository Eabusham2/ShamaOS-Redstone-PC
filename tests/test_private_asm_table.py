"""Compare the standalone assembler with its two-bank physical table option."""
from pathlib import Path
import shutil
import subprocess

import pytest

from shamaos.assembler import assemble
from test_assembler_definitions import INVALID_DECLARATIONS


RTL = Path(__file__).resolve().parents[1] / "rtl"


@pytest.fixture(scope="module")
def assemblers(tmp_path_factory):
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("the private assembler table needs Icarus Verilog")
    directory = tmp_path_factory.mktemp("private-asm-table")
    binaries = []
    for private in (False, True):
        binary = directory / ("private.vvp" if private else "default.vvp")
        options = ["-DSHAMA_PRIVATE_ASM_TABLE", RTL / "shama_private_stacks.svh"] if private else []
        result = subprocess.run([
            "iverilog", "-g2012", "-I", RTL, "-s", "tb_private_asm_table", "-o", binary,
            *options, RTL / "shama_asm_accel.sv", RTL / "tb_private_asm_table.sv",
        ], text=True, capture_output=True, timeout=15)
        assert result.returncode == 0, result.stderr
        binaries.append(binary)
    return binaries


def compare(assemblers, path, source, *, stalls=False, flash=False, seed=None, reset=None,
            error=0, line=1):
    def image(name, text):
        data = text.encode()
        filename = path / name
        filename.write_text("".join(f"{byte:02x}\n" for byte in data))
        return filename, len(data)

    src, length = image("source.hex", source)
    args = [f"+SRC={src}", f"+LEN={length}"]
    if seed:
        prior, size = image("seed.hex", seed)
        args += [f"+SEED_FILE={prior}", f"+SEED_LEN={size}"]
    if stalls:
        args.append("+STALL")
    if flash:
        args.append("+FLASH")
    if reset:
        args.append(f"+RESET_PHASE={reset}")

    runs = []
    for binary in assemblers:
        result = subprocess.run(["vvp", binary, *args], text=True, capture_output=True, timeout=15)
        assert result.returncode == 0, result.stdout[-1500:] + result.stderr
        lines = result.stdout.splitlines()
        _, returned, cycles, writes, probes = next(row.split() for row in lines if row.startswith("END "))
        transactions = [row for row in lines if row.startswith(("W ", "R "))]
        runs.append((int(returned, 16), transactions, int(cycles), int(writes), int(probes)))

    assert runs[0][:2] == runs[1][:2]
    returned, transactions, cycles, writes, probes = runs[1]
    if error:
        assert returned == (line << 40) | (error << 32)
    else:
        program = assemble(source)
        words = tuple(int(row.split()[2], 16) for row in transactions if row.startswith("W "))
        assert words == program.words and returned == len(words) * 4
        assert writes == len(program.labels) + len(program.definitions)
    if not stalls:
        assert cycles == runs[0][2] + 3 * writes + probes
    return probes


@pytest.mark.parametrize("stalls,flash", [(False, False), (True, True)])
def test_aliases_mixed_formats_and_register_shaped_symbols(assemblers, tmp_path, stalls, flash):
    source = """define R1 7
define RX R1
start: define EX SYS_EXIT
LDI r1 RX
LDIS r2 R1
LDW r1 r2 R1
STW r2 r1 RX
SYS EX
RDPMC r1 RX
BR.NZ end
BR GE start
BRS.LT end
BRS NC start
JMP start
JMPS end
end: CALL start
CALLS end
HLT"""
    assert compare(assemblers, tmp_path, source, stalls=stalls, flash=flash) > 0


def test_bypass_register_positions_literals_mnemonics_and_syscalls(assemblers, tmp_path):
    # Even with a nonempty set, no token below needs a symbol probe.
    source = """start: LDI r1 0xffffffff
LDIS r2 -2
STW r1 r2 17
CH r1 r2 r3 r4
ADD r1 r2 r3
BR NE 1
BRS EQ 3
SYS SYS_EXIT
RDPMC r5 0
HLT
"""
    assert compare(assemblers, tmp_path, source) == 0


def colliding_names(count):
    # Force both sets to start at their last row and wrap through zero.
    names = []
    hashes = set()
    for i in range(100000):
        name = f"SYM{i}"
        h = 0x811C9DC5
        for byte in name.encode():
            h = ((h ^ byte) * 0x01000193) & 0xFFFFFFFF
        if h & 127 == 127 and h not in hashes:
            names.append(name)
            hashes.add(h)
        if len(names) == count:
            return names
    pytest.fail("insufficient colliding names")


def test_full_both_halves_wrap_all_slots_then_read_all_values(assemblers, tmp_path):
    names = colliding_names(256)
    labels, definitions = names[:128], names[128:]
    lines = []
    for i in range(128):
        value = 0xFFFFFFFF if i == 127 else (i * 0x81010101) & 0xFFFFFFFF
        lines.extend([f"{labels[i]}: define {definitions[i]} 0x{value:08x}",
                      f"LDI r1 {definitions[i]}", f"JMP {labels[127-i]}"])
    probes = compare(assemblers, tmp_path, "\n".join(lines))
    assert probes <= 256 * (128 * 2 + 128 * 2)


@pytest.mark.parametrize("extra,code", [
    ("LDI r1 MISSING", 6),
    ("next: HLT", 3),
    ("define next 1", 4),
])
def test_full_tables_miss_terminates_and_129th_name_fails(
    assemblers, tmp_path, extra, code
):
    lines = [f"L{i}: define D{i} {i}" for i in range(128)]
    compare(assemblers, tmp_path, "\n".join(lines + [extra]), error=code, line=129)


@pytest.mark.parametrize("source,code,line", INVALID_DECLARATIONS + (
    ("start: LDI r1 bogus\n", 6, 1),
    ("define A 3\nMOV r1 A\n", 6, 2),
    ("start: unknown\n", 5, 1),
    ("label: define MISSING\n", 4, 1),
))
def test_match_exact_diagnostics(assemblers, tmp_path, source, code, line):
    compare(assemblers, tmp_path, source, error=code, line=line, stalls=True)


@pytest.mark.parametrize("phase", (1, 2, 3))
def test_reset_during_setup_commit_or_relock(assemblers, tmp_path, phase):
    compare(assemblers, tmp_path, "start: define V 9\nLDI r1 V\nJMP start\n", reset=phase)


def test_previous_request_rows_are_unreachable_without_reset(assemblers, tmp_path):
    seed = "before: define old 42\nJMP before\n"
    compare(assemblers, tmp_path, "after: define FRESH 3\nLDI r1 old\n",
            seed=seed, error=6, line=2)
    compare(assemblers, tmp_path, "before: define old 0xffffffff\nLDI r1 old\n", seed=seed)


@pytest.mark.parametrize("name", ["monitor", "desktop"])
def test_shipped_programs(assemblers, tmp_path, name):
    source = (RTL.parent / "src/shamaos/firmware" / f"{name}.asm").read_text()
    compare(assemblers, tmp_path, source)
