"""Production IF/ID/EX/WB, shared bus, predictions and hot-word caches."""
from pathlib import Path
import random
import shutil
import subprocess

import pytest

from shamaos.assembler import assemble
from test_cpu_rtl import reference


ROOT = Path(__file__).resolve().parents[1]
RTL = ROOT / "rtl"
RESET = "SYS 4095\n"
METRICS = ("cycles", "issued", "fetches", "reads", "writes", "io_reads",
           "chains", "parallel", "mispredictions", "data_hits")


def _compile(work, cpu, *, options=()):
    command = ["iverilog", "-g2012", "-I", RTL, "-DSHAMA_PRIVATE_STACKS",
               "-DSHAMA_FLASH_OS", "-DSHAMA_COMPACT_ARITHMETIC", *options, "-s", "cpu_pipeline",
               "-o", work / "pipeline.vvp", RTL / "sha256_compress.sv", cpu,
               ROOT / "tests/rtl/cpu_pipeline.sv"]
    result = subprocess.run(command, text=True, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stderr[-1200:]


@pytest.fixture(scope="module")
def pipeline(tmp_path_factory):
    if not (shutil.which("iverilog") and shutil.which("vvp")):
        pytest.skip("Icarus required for CPU timing")
    work = tmp_path_factory.mktemp("pipeline")
    _compile(work, RTL / "shama_cpu.sv")
    return work


def _run(work, program, *, kernel=RESET, stall=4, hold=False, inject=False):
    def save(name, words):
        (work/name).write_text("".join(f"{v:08x}\n" for v in words))

    save("program.hex", assemble(program).words)
    save("firmware.hex", assemble(kernel, origin_word=0x10000).words)
    run = subprocess.run(["vvp", "pipeline.vvp", f"+stall={stall}", f"+hold={int(hold)}",
                          f"+inject={int(inject)}"], cwd=work, text=True,
                         capture_output=True, timeout=30)
    assert run.returncode == 0, run.stdout[-1500:] + run.stderr[-900:]
    lines = {row.split()[0]:row.split()[1:] for row in run.stdout.splitlines() if row.strip()}
    fault, flags, pc, regs = (int(number,16) for number in lines["STOP"])
    return ([regs >> (32*i) & 0xffffffff for i in range(16)], flags, fault, pc,
            dict(zip(METRICS, map(int,lines["COUNTS"]), strict=True)))


def _match(work, program, **options):
    cpu = reference(program)
    regs, flags, fault, pc, count = _run(work,program,**options)
    f = cpu.flags
    assert fault == 0 and pc == cpu.pc
    assert regs == cpu.regs
    assert flags == (f.z | f.c<<1 | f.n<<2 | f.v<<3 | f.valid<<4)
    return count


HOT = """
    LDIS R4 64
  .again
    INC R1
    ADD R2 R2 R4
    XOR R3 R3 R4
    DEC R4
    BRS.NE .again
    HLT
"""


@pytest.mark.parametrize("stall", [0, 1, 4, 11])
def test_four_way_overlap_and_backwards_branch(pipeline, stall):
    count = _match(pipeline,HOT,stall=stall)
    # All five loop words fit. The final not-taken branch annuls the
    # decoded INC. The previous sequencer fetched every single word.
    assert count["issued"] == 322 and count["fetches"] == 7
    assert count["mispredictions"] == 1 and count["parallel"] >= 180
    assert count["cycles"] <= 340 + 7*stall


@pytest.mark.parametrize("stall", [0, 4])
def test_mixed_dependencies_and_stalls(pipeline, stall):
    # Execute independent work between dependencies, including carry, r15
    # and SHA's implicit eight-word register tuple.
    rng = random.Random(41382)
    code = ["LDIS R15 12288", "LDIS R1 9", "LDIS R2 5", "LDIS R3 4"]
    for i in range(20):
        code.append("LDIS R14 3")
        code.append(f".again{i}")
        for j in range(4):
            reg = lambda: f"R{rng.randrange(1,14)}"
            dst, a, b = reg(),reg(),reg()
            if j == 0:
                code.append(f"LDIS {dst} {rng.randrange(-200000,200000)}")
            op = rng.choice(("ADD","ADC","SBC","XOR","OR","ROR","MUL","DIV","SHL","SUB"))
            code.append(f"{op} {dst} {a} {b}")
        code.extend(["DEC R14", f"BRS.NE .again{i}"])
        code.extend(["LDIS R10 4", "SHAROUND", "CH R8 R3 R4 R1", "MAJ R2 R4 R6 R8",
                     "PUSH R2", "POP R9", "MOV R1 R9", "STW R15 R1 8", "LDH R3 R15 10"])
    # r3 matches the condition encoding for NC. A branch must use this
    # comparison's flags even if its condition field did not change.
    code.extend(["LDIS R3 16", "LDIS R5 4", ".top", "CMP R3 R5", "BRS.NC .end",
                 "SUBIS R3 4", "JMPS .top", ".end", "HLT"])
    _match(pipeline,"\n".join(code),stall=stall,hold=True)


def test_data_cache_mmio_and_fences(pipeline):
    program = """
        LDIS R1 12288
        LDI R2 0xaabbccdd
        STW R1 R2 0
        LDB R3 R1 0
        LDB R4 R1 1
        LDH R5 R1 2
        LDW R6 R1 0
        STB R1 R3 2
        LDW R7 R1 0
        STH R1 R5 0
        LDW R8 R1 0
        FENCE
        LDW R9 R1 0
        LDI R10 0x02000000
        LDW R11 R10 0
        LDW R12 R10 0
        HLT
    """
    regs, _, fault, _, count = _run(pipeline,program,hold=True)
    assert not fault
    assert regs[3:10] == [0xdd,0xcc,0xaabb,0xaabbccdd,0xaaddccdd,0xaaddaabb,0xaaddaabb]
    assert regs[11:13] == [65,66]
    assert count["data_hits"] == 3 and count["reads"] == 4 and count["io_reads"] == 2


@pytest.mark.parametrize("stall", [0, 3, 8])
def test_rewriting_an_instruction_changes_the_cached_loop(pipeline, stall):
    changed = assemble("LDIS R1 67").words[0]
    # JMPS 0 revisits the same hot word. Termination depends on reloading
    # it after the store rather than re-executing the previous instruction.
    source = f"""
        LDIS R1 41
        CMP R1 R0
        LDIS R2 67
        CMP R1 R2
        BRS.EQ .done
        LDI R3 {changed}
        STW R0 R3 0
        JMPS 0
      .done
        HLT
    """
    regs, _, fault, _, count = _run(pipeline,source,stall=stall)
    assert not fault and regs[1]==67 and count["writes"]==1


def test_irq_during_predicted_fetch_preserves_flags_and_resume_pc(pipeline):
    kernel = RESET + """
        LDI R11 0x02001000
        LDW R12 R11 32
        INC R10
        IRET
    """
    source = """
        LDIS R15 77
        LDIS R3 42
        CMP R3 R3
        BRS.EQ .target
        INC R3
      .target
        BRS.NE .failure
        INC R4
        HLT
      .failure
        LDIS R4 -1
        HLT
    """
    regs, _, fault, _, _ = _run(pipeline,source,kernel=kernel,inject=True,stall=6)
    assert not fault
    assert regs[3]==42 and regs[4]==1 and regs[10]==1 and regs[15]==77


@pytest.mark.parametrize("target", [2048, 0x10000, 0x20000, 0xfffe0000, 0xffffffff])
def test_branch_cannot_truncate_or_prefetch_outside_window(pipeline, target):
    regs, _, fault, pc, _ = _run(pipeline,f"LDIS R1 5\nJMP {target}\nINC R1\nHLT")
    assert fault==8 and regs[1]==5 and pc==target


def test_replacement_and_aliasing_return_fresh_instructions(pipeline):
    word = assemble("LDIS R2 92").words[0]
    kernel = RESET + f"""
        LDI R3 {word}
        STW R0 R3 0
        SYS 4095
    """
    source = """
        LDIS R2 1
        LDIS R3 92
        CMP R3 R2
        BRS.EQ .ready
        SYS 1
      .ready
        HLT
    """
    regs, _, fault, _, count = _run(pipeline,source,kernel=kernel)
    assert not fault and regs[2]==92 and count["writes"]==1
