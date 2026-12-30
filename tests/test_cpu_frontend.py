"""CPU scheduling alternatives with architectural and physical-port checks."""
from functools import cache
import random
import shutil

import pytest

from shamaos.assembler import assemble
from test_cpu_core_area import OPS, _extract
from test_cpu_locality import _prove_native
from test_cpu_pipeline import RESET
from test_cpu_rtl import reference
from tools.measure_cpu_variants import PROGRAMS, VARIANTS, build, compare, trace


@pytest.fixture(scope="module")
def core(tmp_path_factory):
    if not (shutil.which("iverilog") and shutil.which("vvp")):
        pytest.skip("CPU traces require Icarus Verilog")

    @cache
    def compile_one(variant):
        return build(tmp_path_factory.mktemp(variant), VARIANTS[variant])

    return compile_one


def _paired(core, program, *, variant="both", **options):
    old, before = trace(core("reference"), program, **options)
    new, after = trace(core(variant), program, **options)
    compare(old, new, variant)
    assert before["issued"] == after["issued"]
    assert before["writes"] == after["writes"]
    assert before["io_reads"] == after["io_reads"]
    return new[0], before, after


def _bus(core, variant="both"):
    rows = (core(variant) / "bus.log").read_text().splitlines()
    return [(*map(int, line.split()[:5]), int(line.split()[5], 16)) for line in rows]


@pytest.mark.parametrize("variant,case,measure", [
    ("forward", "dependent", "cycles"),
    ("flags", "stable_flags", "mispredictions"),
    ("loop", "independent", "mispredictions"),
    ("return", "calls", "cycles"),
    ("balanced", "dependent", "cycles"),
    ("instruction", "code_conflict", "fetches"),
    ("data", "repeated", "reads"),
    ("both", "adjacent", "cycles"),
])
def test_every_switch_improves_its_target_with_the_same_retirements(core, variant, case, measure):
    program = PROGRAMS[case]
    state, before, after = _paired(core, program, variant=variant, stall=4)
    expected = reference(program)
    assert state[0] == expected.regs and not state[2] and state[3] == expected.pc
    assert after[measure] < before[measure]
    if variant == "loop":
        assert before["mispredictions"] == 1 and after["mispredictions"] == 0
    if variant == "data":
        assert before["reads"] == 128 and after["reads"] == 2


def test_local_forwarding_reads_all_indices_and_never_overrides_r0(tmp_path):
    reads = _extract("    wire [3:0] third_read", "    function automatic logic [31:0] bswap32")
    _prove_native(tmp_path, """
`define SHAMA_CPU_BYPASS
module verify(input [31:0] ir,effective_addr, input [3:0] writeback_rd,
              input [479:0] words, output mismatch);
""" + OPS + """
    wire [7:0] opcode = ir[31:24];
    wire [3:0] ra = ir[19:16], rb = ir[15:12], rd = ir[23:20];
    wire [31:0] regs [0:15];
    wire writeback_valid = |writeback_rd;
    for (genvar r=1; r<16; r++) assign regs[r] = words[32*(r-1)+:32];
    wire [31:0] ra_value,rb_value,rd_value;
""" + reads + """
    wire [3:0] third = (opcode==8'h70 || opcode==8'h71 || opcode==8'h65) ? ir[3:0] : rd;
    reg [511:0] bank;
    always @* begin
        bank={words,32'b0};
        if (writeback_rd!=0) bank[32*writeback_rd+:32]=effective_addr;
    end
    assign mismatch = ra_value!=bank[32*ra+:32] || rb_value!=bank[32*rb+:32] ||
                      rd_value!=bank[32*third+:32];
endmodule
""")


def test_shared_nonce_increment_for_every_word_and_both_carry_inputs(tmp_path):
    needs_ext = _extract("    function automatic logic needs_ext", "    function automatic logic ram_range_ok")
    decode = _extract("    always_comb begin\n        rd =", "        mem_valid = 1'b0;")
    alu = _extract("    logic [31:0] alu_left", "    function automatic [31:0] reverse_bits")
    _prove_native(tmp_path, """
module verify(input [31:0] ext_word,ra_value,rb_value,rd_value, input [23:0] low,
              input flag_c, output mismatch);
""" + OPS + """
    wire [7:0] opcode=OP_INCNONCE;
    wire [31:0] ir={opcode,low};
    logic [3:0] rd,ra,rb;
    logic signed [11:0] imm12;
    logic [31:0] immediate_value,branch_target;
""" + needs_ext + decode + "    end\n" + alu + """
    assign mismatch = needs_ext(opcode) || alu_value != ext_word+32'd1;
endmodule
""")


@pytest.mark.parametrize("stall,hold", [(0, False), (2, True), (19, True)])
def test_per_instruction_state_for_all_forwarded_ports_and_bulk_writers(core, stall, hold):
    rng = random.Random(7361)
    lines = ["LDIS R15 0x3000"]
    for n in range(1, 16):
        a, b, d = (n+3) % 15, (n+6) % 15, (n+9) % 15
        lines += [
            f"LDI R{n} {rng.getrandbits(32)}",
            f"ADC R{a} R{n} R{n}",
            f"CH R{b} R{n} R{a} R{a}",
            f"MAJ R{d} R{n} R{a} R{b}",
            f"RDPMC R{n} {16+d}",
            f"SBC R{n} R{n} R{a}",
            f"XORIS R{n} -1",
            f"ROR R{b} R{b} R{n}",
            f"PUSH R{b}", f"POP R{a}", f"MUL R{d} R{a} R{b}",
            f"DIV R{n} R{d} R{b}", f"MOD R{b} R{n} R{a}",
        ]
    lines += [
        "LDIS R10 4", "SHAROUND", "LDIS R15 0x3400", "LDIS R1 0x3000",
        "LDIS R2 -1", "STW R1 R2 76", "LDW R3 R1 76", "INCNONCE R1",
        "LDW R4 R1 76", "LDW R5 R15 0", "SHA256 R15 R1", "LDW R6 R15 0",
        "DSHA256 R15 R1", "LDW R7 R15 0", "HASHCMP R15 R15",
        "RDPMC R8 34", "INC R0", "DEC R0", "ADC R9 R0 R0", "HLT",
    ]
    source = "\n".join(lines)
    (regs, _, fault, _), _, _ = _paired(core, source, stall=stall, hold=hold)
    assert not fault and regs == reference(source).regs
    assert regs[3:5] == [0xffffffff, 0]
    assert regs[5] == 0 and regs[6] != regs[7] and regs[8] & 16


@pytest.mark.parametrize("variant", ["balanced", "both"])
@pytest.mark.parametrize("inject", [2, 3, 4])
def test_irq_during_counted_loop_pair_or_return_resumes_precisely(core, inject, variant):
    kernel = RESET + """
        LDI R11 0x02001000
        LDW R12 R11 32
        INC R10
        IRET
    """
    source = """
        LDIS R15 77
        LDIS R1 0x3000
        LDIS R4 3
        LDIS R6 11
        STW R1 R6 4
      .loop
        LDW R2 R1 0
        LDW R3 R1 4
        CALLS .sub
        DEC R4
        BRS.NE .loop
        HLT
      .sub
        PUSH R3
        CALL .inner
        POP R3
        RET
      .inner
        INC R5
        IRET
    """
    (regs, _, fault, _), _, _ = _paired(
        core, source, variant=variant, kernel=kernel, stall=5, hold=True, inject=inject)
    assert not fault and regs[10] == 1 and regs[15] == 77
    assert regs[3:6] == [11, 0, 3]


@pytest.mark.parametrize("variant", ["balanced", "both"])
@pytest.mark.parametrize("stall", [0, 1, 4, 20])
def test_instruction_and_data_refills_use_real_ordered_beats(core, stall, variant):
    _, _, after = _paired(core, PROGRAMS["adjacent"], variant=variant, stall=stall, hold=stall > 1)
    # Each new pair must reach the port. A hit on IF frees ID/EX for
    # beat two, with an unacknowledged request handed to LOAD unchanged.
    rows = [(t, s, a) for t, s, priv, fetch, we, a in _bus(core, variant) if not (priv or fetch or we)]
    assert [a for _, _, a in rows] == list(range(0x3000, 0x3100, 4))
    assert after["reads"] == 64
    if stall <= 1:
        assert all(s == (0 if stall == 0 else 2) for _, s, _ in rows[3::2])
    else:
        assert all(s == 3 for _, s, _ in rows)
    # The MUL at PC 2 blocks EX for 16 clocks. The second word must be
    # fetched contiguously, including when the bus outlasts those clocks.
    _paired(core, PROGRAMS["multiply"], variant=variant, stall=stall)
    fetches = [(t, a) for t, _, priv, fetch, _, a in _bus(core, variant) if fetch and not priv]
    at = next(i for i, (_, address) in enumerate(fetches) if address == 8)
    assert fetches[at+1] == (fetches[at][0]+1+stall, 12)


def test_lru_prefers_the_unused_pair_and_keeps_both_live_halves(core):
    offsets = [0, 8, 0, 16, 0, 8, 0, 4, 0, 8]
    source = "\n".join(["LDIS R1 0x3000", *(f"LDW R2 R1 {n}" for n in offsets), "HLT"])
    _paired(core, source, stall=2)
    assert [a-0x3000 for _, _, _, fetch, we, a in _bus(core) if not (fetch or we)] == [0, 8, 16, 8, 4]


@pytest.mark.parametrize("variant", ["balanced", "both"])
def test_signed_offset_wrap_and_changed_base_do_not_issue_a_neighbor(core, variant):
    source = """
        LDIS R15 0x3000
        LDI R3 0x02000000
        STW R15 R3 0
        LDIS R4 3
      .loop
        LDW R1 R15 0
        LDW R1 R1 4
        LDIS R2 0x3804
        LDW R5 R2 2044
        LDW R6 R2 -2048
        DEC R4
        BRS.NE .loop
        HLT
    """
    (regs, _, fault, _), _, after = _paired(core, source, variant=variant, stall=1, hold=True)
    assert not fault and regs[1] == 67 and after["io_reads"] == 3
    allowed = {0x3000, 0x02000004, 0x4000, 0x3004}
    assert all(a in allowed for _, _, _, fetch, _, a in _bus(core, variant) if not fetch)


@pytest.mark.parametrize("variant", ["balanced", "both"])
def test_subword_invalidations_fences_and_no_wrong_path_io(core, variant):
    source = """
        LDIS R1 0x3000
        LDI R2 0xaabbccdd
        STW R1 R2 4
        LDW R3 R1 0
        LDW R4 R1 4
        STB R1 R2 5
        LDW R5 R1 0
        LDW R6 R1 4
        STH R1 R2 6
        LDW R7 R1 4
        FENCE
        LDW R8 R1 4
        CFLUSH
        LDW R9 R1 4
        LDI R10 0x02000000
        CMP R7 R9
        BRS.EQ .ok
        LDW R11 R10 0
      .ok
        LDW R12 R10 0
        LDW R13 R10 4
        HLT
    """
    (regs, _, fault, _), _, after = _paired(
        core, source, variant=variant, kernel=RESET+"IRET", stall=3, hold=True)
    assert not fault and after["io_reads"] == 2 and regs[11:14] == [0, 65, 66]
    assert regs[3:10] == [0, 0xaabbccdd, 0, 0xaabbdddd, *([0xccdddddd]*3)]
    assert after["reads"] == 6


@pytest.mark.parametrize("variant", ["balanced", "both"])
def test_replacement_invalidates_instruction_and_mirrored_backing_views(core, variant):
    word = assemble("LDIS R2 92").words[0]
    kernel = RESET + f"""
        LDI R5 0x20000
        LDW R6 R5 0
        LDI R7 {word}
        STW R0 R7 0
        LDW R8 R5 0
        CMP R7 R8
        BRS.NE .bad
        SYS 4095
      .bad
        HLT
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
    (regs, _, fault, _), _, after = _paired(core, source, variant=variant, kernel=kernel, stall=4, hold=True)
    assert not fault and regs[2] == 92 and after["writes"] == 1


@pytest.mark.parametrize("source,code", [
    ("RET", 4), ("IRET", 4), (".again CALLS .again", 3),
    ("JMP 0xffffffff", 8), ("CALLS 2048", 8), ("LDW R1 R0 1", 7),
    ("LDIS R1 0x2000\nLDW R2 R1 0", 8), ("LDIS R1 0x2700\nLDW R2 R1 0", 8),
])
def test_exact_fault_and_return_boundaries_under_waits(core, source, code):
    (_, _, fault, _), _, _ = _paired(core, source, stall=3, hold=True)
    assert fault == code


@pytest.mark.parametrize("associative", [False, True])
def test_every_admitted_companion_is_legal_and_exactly_the_next_load(tmp_path, associative):
    from test_cpu_compaction import _prove
    guard = _extract("    function automatic logic data_address_ok", "    task automatic fault")
    pair = _extract("    wire same_base =", "    logic pair_ready, pair_pending;")
    mode = "`define SHAMA_CPU_DATA_PAIRS\n" if associative else ""
    _prove(tmp_path, mode + """
`define SHAMA_FLASH_OS
`include "shama_boot_params.svh"
`include "shama_flash_params.svh"
module verify(input [31:0] ir,decode_word,base, input supervisor, output mismatch);
""" + OPS + guard + """
    wire [7:0] opcode=ir[31:24], decode_op=decode_word[31:24];
    wire [3:0] rd=ir[23:20], ra=ir[19:16];
    wire [31:0] effective_addr=base+{{20{ir[11]}},ir[11:0]};
    wire [31:0] next_addr=base+{{20{decode_word[11]}},decode_word[11:0]};
    wire data_fill=data_address_ok(effective_addr,2'd2) && !effective_addr[25];
    wire word_matches=1;
    wire [1:0] companion=0;
""" + pair + """
    assign mismatch=adjacent_load && (opcode!=8'h52 || decode_op!=8'h52 ||
        (rd!=0 && rd==decode_word[19:16]) || ra!=decode_word[19:16] ||
        next_addr!={effective_addr[31:3],3'b100} || next_addr!=effective_addr+32'd4 ||
        next_addr[25] || !data_address_ok(next_addr,2'd2));
endmodule
""")


@pytest.mark.parametrize("variant", ["reference", "balanced", "both"])
def test_counter_samples_follow_the_local_clock_and_exact_retirement_index(core, variant):
    program = """
        LDIS R4 4
      .loop
        INC R1
        ADD R2 R1 R1
        DEC R4
        BRS.NE .loop
        RDPMC R5 1
        RDPMC R6 2
        RDPMC R7 3
        RDTIME R8
        RDPMC R9 5
        RDPMC R10 0
        HLT
    """
    # The SV monitor checks the actual cycle returned by RDPMC on its
    # read edge, including the clocks suppressed by external hold.
    ((regs, _, fault, _), _), metrics = trace(core(variant), program, stall=3, hold=True)
    assert not fault and metrics["issued"] == 24
    assert regs[5:10] == [17, 0, 0, 12345678, 0]
    assert regs[10] > metrics["issued"]


def test_invalid_condition_still_faults_before_the_replacement_path(core):
    kernel = "LDI R4 0x47c00000\nSTW R0 R4 0\nSYS 4095\n"
    (regs, _, fault, pc), _, _ = _paired(core, "NOP\nINC R1\nHLT", kernel=kernel, stall=5)
    assert fault == 2 and pc == 1 and regs[1] == 0


@pytest.mark.parametrize("seed,step", [
    (-32, "INC R4"), (32, "DEC R4"), (64, "SUB R4 R4 R5"),
    (64, "SUBI R4 2"), (64, "SUBIS R4 2"), (32, "CMP R1 R4"),
])
@pytest.mark.parametrize("branch", ["BRS.NE .again", "BRS.EQ .done\nJMPS .again"])
def test_counted_branch_predicts_both_polarities_without_fusing_retirements(core, seed, step, branch):
    # All loop words fit the instruction cache. The first pass sees
    # actual wait states. Later counter values can arrive through WB.
    program = f"""
        LDIS R4 {seed}
        LDIS R5 2
      .again
        INC R1
        {step}
        {branch}
      .done
        RDPMC R6 1
        HLT
    """
    (regs, _, fault, _), before, after = _paired(core, program, variant="balanced", stall=2)
    assert not fault and regs[1]==32 and regs[4]==(32 if step.startswith("CMP") else 0)
    assert regs[6]==2+32*3+(31 if branch.startswith("BRS.EQ") else 0)
    assert before["mispredictions"] >= 1 and after["mispredictions"] == 0
    assert after["cycles"] < before["cycles"]


@pytest.mark.parametrize("stall", [0, 3, 20])
def test_balanced_load_hit_can_launch_if_with_no_second_data_read(core, stall):
    program = """
        LDIS R1 0x3000
        LDI R2 0x10203040
        STW R1 R2 0
        LDW R3 R1 0
        LDB R4 R1 3
        LDI R5 0x12345678
        LDH R6 R1 0
        ADD R7 R6 R4
        HLT
    """
    (regs, _, fault, _), before, after = _paired(
        core, program, variant="balanced", stall=stall, hold=stall>0)
    assert not fault and regs[3:8]==[0x10203040, 0x10, 0x12345678, 0x3040, 0x3050]
    assert after["data_hits"]==2 and after["reads"]==1
    assert after["cycles"] <= before["cycles"]
    # A zero wait IF transfer can complete on the same edge as a
    # byte load hit. A stalled transfer may span the next execution.
    if not stall:
        assert any(s==3 and fetch and not priv for _,s,priv,fetch,_,_ in _bus(core,"balanced"))


@pytest.mark.parametrize("op", ["MUL","DIV","MOD"])
def test_odd_pc_arithmetic_prefetch_respects_an_unfinished_bus(core, op):
    source = f"""
        LDIS R1 97
        LDIS R2 5
        NOP
        {op} R3 R1 R2
        ADD R4 R3 R2
        HLT
    """
    (regs, _, fault, _), before, after = _paired(core, source, variant="balanced", stall=22)
    assert not fault and regs==reference(source).regs and after["cycles"]<before["cycles"]
    # Fetching from the next pair outlasts the 16 arithmetic clocks.
    bus = [(t,a) for t,_,priv,fetch,_,a in _bus(core,"balanced") if fetch and not priv]
    start = next(index for index,(_,address) in enumerate(bus) if address==12)
    assert bus[start+1]==(bus[start][0]+23,16)


def test_balanced_line_fills_high_half_first_and_forgets_evicted_sibling(core):
    source = """
        LDIS R1 0x3000
        LDIS R2 99
        STW R1 R2 4
        LDW R3 R1 4
        LDW R4 R1 0
        LDW R5 R1 4
        LDW R6 R1 8
        LDW R7 R1 12
        LDW R8 R1 4
        HLT
    """
    (regs, _, fault, _), _, _ = _paired(core, source, variant="balanced", stall=3, hold=True)
    assert not fault and regs[3:9]==[99,0,99,0,0,99]
    assert [a-0x3000 for _,_,_,fetch,we,a in _bus(core,"balanced") if not (fetch or we)] == [
        4,0,8,12,4]


def test_interrupt_on_cache_hit_writes_back_then_replays_the_waiting_header(core):
    kernel = RESET + """
        LDI R11 0x02001000
        LDW R12 R11 32
        ADD R10 R3 R4
        IRET
    """
    source = """
        LDIS R1 0x3000
        LDIS R2 42
        STW R1 R2 0
        LDW R3 R1 0
        LDW R4 R1 0
        INC R4
        HLT
    """
    (regs, _, fault, _), _, counts = _paired(
        core, source, variant="balanced", kernel=kernel, inject=5, hold=True, stall=4)
    assert not fault and counts["data_hits"] == 1
    assert regs[3:5]==[42,43] and regs[10]==84


def test_counted_hint_matches_real_subtract_or_increment_for_all_operands(tmp_path):
    from test_cpu_compaction import _prove
    alu = _extract("    logic [31:0] alu_left", "    function automatic [31:0] reverse_bits")
    outputs = _extract("    wire [31:0] bit_and", "    logic scalar_op")
    hint = _extract("    wire subtract_count =", "`else\n    wire hint_taken = direction_hint;")
    _prove(tmp_path, """
module verify(input [31:0] ra_value,rb_value,rd_value,immediate_value, input [7:0] opcode,predict_op,
              input [3:0] predict_condition,input flag_z,flag_c,direction_hint,extension,
              input [5:0] state,output mismatch);
    localparam [5:0] S_EXEC=2;
    wire [11:0] imm12=0;
""" + OPS + alu + outputs + hint + """
    wire admitted = !extension && predict_op==8'h47 && predict_condition<=1 &&
                    (opcode==8'h18 || opcode==8'h19 || opcode==8'h12 ||
                     opcode==8'h1b || opcode==8'h1d || opcode==8'h30);
    wire zero = state==2 ? alu_value==0 : flag_z;
    wire expected = admitted ? (predict_condition==0 ? zero : !zero) : direction_hint;
    assign mismatch = count_branch!=admitted || hint_taken!=expected;
endmodule
""")
