"""Carry-cancel lookahead, registered port behavior and physical carry gates."""
from hashlib import sha256
from itertools import product
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from shamaos.hardware.logic import oriented_template
from shamaos.hardware.memory import SUPPORT
from shamaos.hardware.partition_placement import _literal_states
from shamaos.hardware.register_timing import _GATE
from shamaos.model import Vec3
from test_mchprs_runtime import ORIGIN, run_case
from tools.measure_cpu_variants import RTL, VARIANTS, build, trace


def test_registered_word_reports_preserve_stimulus_and_every_result_bit():
    from tools.check_registered_datapath import examples
    report = json.loads((RTL.parent/"docs/evidence/byte-slices.json").read_bytes())
    words = report["registered_words"]
    vectors = list(examples("add32"))
    digest = sha256(json.dumps(vectors, sort_keys=True).encode()).hexdigest()
    assert set(words) == {"sum", "alu", "baseline"}
    assert len({row["probe"]["revision"] for row in words.values()}) == 1
    for sample in words.values():
        probe = sample["probe"]
        assert probe["backend"] == "interpreted" and probe["settled"]
        assert probe["vectors_sha256"] == digest and probe["vectors"] == len(vectors)
        assert probe["steps"] == 5*len(vectors) and probe["output_bits"] == 33
        assert probe["phase_ticks"] >= sample["minimum_period_ticks"]
        assert probe["ticks"] == (probe["steps"]+2)*probe["phase_ticks"]
        assert sample["minimum_hold_margin_ticks"] >= 0


@pytest.mark.parametrize("sum_only", [0, 1])
def test_every_operand_carry_and_boolean_output(tmp_path, sum_only):
    yosys = shutil.which("yosys", path=str(Path(sys.executable).parent)) or shutil.which("yosys")
    if not yosys:
        pytest.skip("Yosys SAT required")
    for name in ("shama_native_cells.svh", "shama_alu_slices.svh"):
        shutil.copyfile(RTL/name, tmp_path/name)
    (tmp_path/"proof.sv").write_text("""
`include "shama_alu_slices.svh"
module proof(input [31:0] a,b,input cin,output mismatch);
    wire [32:0] sum;
    wire [31:0] conjunction,disjunction,parity;
    shama_alu_slices #(.SUM_ONLY(MODE)) check(a,b,cin,sum,conjunction,disjunction,parity);
    wire [32:0] expected={1'b0,a}+{1'b0,b}+cin;
    assign mismatch = sum!=expected || conjunction!=(a&b) ||
                      disjunction!=(a|b) || parity!=(a^b);
endmodule
""".replace("MODE", str(sum_only)))
    script = ("read_verilog -sv -nosynthesis proof.sv; hierarchy -check -top proof; "
              "select -assert-count 4 t:*shama_alu_byte*; "
              "select -assert-any shama_carry_join/t:CARRY_JOIN; "
              "prep -top proof -flatten; opt; sat -verify -prove mismatch 0 -show-inputs")
    result = subprocess.run([str(Path(yosys).resolve()), "-p", script], cwd=tmp_path,
                            capture_output=True, text=True, timeout=45)
    assert result.returncode == 0 and "SUCCESS" in result.stdout, result.stdout[-1200:]+result.stderr[-800:]


@pytest.mark.parametrize("variant", ["reference", "balanced", "both"])
def test_cpu_pins_and_state_match_at_each_instruction_and_transfer(tmp_path, variant):
    if not (shutil.which("iverilog") and shutil.which("vvp")):
        pytest.skip("Icarus Verilog required")
    program = """
        LDIS R15 0x3000
        LDI R1 0x7fffffff
        LDI R2 0xffffffff
        LDIS R3 1
        LDIS R4 3
      .again
        ADD R5 R1 R3
        ADC R1 R2 R5
        SBC R6 R3 R2
        SUB R7 R6 R3
        NAND R8 R5 R6
        XOR R9 R7 R8
        NOR R10 R8 R9
        AND R11 R9 R10
        MAJ R12 R9 R10 R11
        CMP R9 R1
        TEST R12 R10
        NEG R13 R2
        MUL R14 R3 R5
        DIV R14 R14 R4
        MOD R14 R14 R3
        STW R15 R14 76
        INCNONCE R15
        LDW R14 R15 76
        DEC R4
        BRS.NE .again
        HASHCMP R15 R15
        RDPMC R8 34
        RDPMC R9 0
        HLT
    """
    paths = [build(tmp_path/name, VARIANTS[variant]+extra)
             for name, extra in (("base", ()), ("sliced", ("SLICED",)))]
    before, after = (trace(path, program, stall=3, hold=True) for path in paths)
    assert not before[0][0][2]
    assert before == after
    assert (paths[0]/"bus.log").read_bytes() == (paths[1]/"bus.log").read_bytes()


@pytest.mark.parametrize("packed", [False, True])
@pytest.mark.parametrize("pose", ["FABC", "MABC"])
def test_carry_gate_has_isolated_supported_inputs_and_no_pin_swaps(packed, pose):
    gate = oriented_template("CARRY_JOIN", True, packed, False, pose)
    states = _literal_states(gate.emitter(Vec3(0, 0, 0), "carry"))
    assert all(states[p.offset(dy=-1)] == SUPPORT for p, state in states.items() if state != SUPPORT)
    assert all(states[p].name.endswith(":redstone_wire") for p in gate.pins.values())
    assert len({p.x for p in gate.pins.values()}) == 4
    comparator, = [p for p, v in states.items() if v.name.endswith(":comparator")]
    assert dict(states[comparator].properties)["mode"] == "subtract"
    for bad in ("FACB", "FBAC", "MCBA"):
        with pytest.raises(ValueError):
            oriented_template("CARRY_JOIN", True, packed, False, bad)


@pytest.mark.parametrize("packed", [False, True])
@pytest.mark.parametrize("pose", ["FABC", "MABC"])
def test_actual_carry_gate_all_transitions_and_timing(packed, pose):
    gate = oriented_template("CARRY_JOIN", True, packed, False, pose)
    pins = {name: ORIGIN.offset(p.x, p.y, p.z) for name, p in gate.pins.items()}

    def truth(values):
        incoming, cancel, generate = values
        return (incoming and not cancel) or generate

    delay = _GATE["CARRY_JOIN"]
    steps, expected = [], []
    for before, after in product(product((False, True), repeat=3), repeat=2):
        for values in (before, after):
            steps.append(dict(drive=dict(zip("ABC", values, strict=True)), ticks=8))
        expected.append([truth(before)]*(delay-1)+[truth(after)]*(9-delay))
    result = run_case(gate.emitter(ORIGIN, "carry"), {key: pins[key] for key in "ABC"},
                      pins, steps, initial_ticks=0, capture_trace=True)
    for i, waveform in enumerate(expected):
        span = slice(16*i+8, 16*i+16)
        assert result["traces"]["Y"][span] == waveform
        for name in "ABC":
            assert result["traces"][name][span] == [steps[2*i+1]["drive"][name]]*8
