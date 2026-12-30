"""Exhaustively qualify the shared opcode plane before any physical trial."""
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from test_cpu_pipeline import RESET
from tools.measure_control_pla import CONTROLS, EXECUTE, FETCH, probe
from tools.measure_cpu_variants import VARIANTS, build, trace


RTL = Path(__file__).resolve().parents[1]/"rtl"


def test_execute_matrix_and_independent_fetch_have_same_registered_boundaries():
    report = json.loads((RTL.parent/"docs/evidence/pla.json").read_bytes())["architecture"]
    assert set(EXECUTE) & set(FETCH) == {"extended", "memory"}
    assert set(EXECUTE) | set(FETCH) == set(CONTROLS)
    for stage, outputs, winner in (("registered_execute", EXECUTE, "grouped"),
                                   ("registered_fetch", FETCH, "distributed")):
        current = report[winner][stage]
        alternative = report["distributed" if winner=="grouped" else "grouped"][stage]
        assert current["registers"] == alternative["registers"] == 8 + len(outputs)
        assert min(current["minimum_hold_margin_ticks"], alternative["minimum_hold_margin_ticks"]) >= 0
        for key in ("occupied_chunks", "unique_blocks", "minimum_period_ticks"):
            assert current[key] < alternative[key]


def test_all_control_lines_match_for_every_opcode_including_reserved_bytes(tmp_path):
    yosys = shutil.which("yosys", path=str(Path(sys.executable).parent)) or shutil.which("yosys")
    if not yosys:
        pytest.skip("Yosys SAT required")
    for name in ("shama_control_pla.svh", "shama_native_cells.svh"):
        shutil.copyfile(RTL/name, tmp_path/name)
    unit = tmp_path/"verify.sv"
    unit.write_text('`include "shama_control_pla.svh"\n' + probe("original", pla=False) +
                    probe("shared", pla=True) + f"""
module verify(input [7:0] opcode,output mismatch);
    wire [{len(CONTROLS)-1}:0] expected, actual;
    original reference(opcode,expected);
    shared trial(opcode,actual);
    assign mismatch=expected!=actual;
endmodule
""")
    script = ("read_verilog -sv -nosynthesis verify.sv; hierarchy -check -top verify; "
              "select -assert-any shama_control_pla/t:AO22; select -assert-any shama_control_pla/t:AO21; "
              "prep -top verify -flatten; memory_map; opt; "
              "sat -verify -prove mismatch 0 -show-inputs -show-outputs")
    result = subprocess.run([str(Path(yosys).resolve()), "-p", script], cwd=tmp_path,
                            text=True, capture_output=True, timeout=30)
    assert result.returncode == 0 and "SUCCESS" in result.stdout, result.stdout[-1400:]+result.stderr[-900:]


@pytest.mark.parametrize("variant", ["reference", "balanced", "both"])
def test_same_cycle_stores_arithmetic_branches_and_traps(tmp_path, variant):
    if not (shutil.which("iverilog") and shutil.which("vvp")):
        pytest.skip("Icarus Verilog required")
    program = """
        LDIS R15 0x3000
        LDI R1 0x7fffffff
        LDI R2 0xffffffff
        LDIS R3 1
        LDIS R4 3
      .loop
        INC R1
        ADC R5 R1 R1
        SBC R6 R2 R5
        XORI R6 0xfedcba98
        SHL R7 R6 R3
        ROR R7 R7 R4
        NOR R8 R3 R7
        TEST R7 R7
        BR.EQ .skip
        CALL .sub
      .skip
        STW R15 R7 0
        LDW R8 R15 0
        LDW R9 R15 4
        DEC R4
        BRS.NE .loop
        SYS 2
        RDPMC R11 0
        RDPMC R12 1
        RDPMC R13 34
        HLT
      .sub
        PUSH R6
        BSIG0 R5 R5
        CH R9 R6 R5 R4
        MAJ R5 R3 R4 R9
        MUL R7 R5 R9
        POP R6
        RET
    """
    paths = [build(tmp_path/name, VARIANTS[variant]+extra)
             for name, extra in (("base", ()), ("pla", ("PLA",)))]
    before, after = (trace(path, program, kernel=RESET+"INC R10\nIRET", stall=3, hold=True)
                     for path in paths)
    (registers, _, fault, _), _ = before[0]
    assert not fault and registers[10] == 1 and registers[15] == 0x3000
    assert before == after
    assert (paths[0]/"bus.log").read_bytes() == (paths[1]/"bus.log").read_bytes()
