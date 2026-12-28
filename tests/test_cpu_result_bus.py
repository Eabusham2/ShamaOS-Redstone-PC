"""Prove native CPU result selection for every opcode and counter index."""
import pytest

from test_cpu_core_area import OPS, _extract
from test_cpu_locality import _prove_native


@pytest.mark.parametrize("flash", [False, True])
def test_scalar_sources_and_flag_enables(tmp_path, flash):
    rotate = _extract("    function automatic logic [31:0] rotr", "    function automatic logic cond_true")
    selector = _extract("    logic scalar_op, write_zn;", "`ifdef SHAMA_FLASH_OS\n    wire take_irq")
    mode = "`define SHAMA_FLASH_OS\n" if flash else ""
    # Treat all input words as independent so two selected lanes cannot
    # mask each other. The reference decodes full, individual opcode bytes.
    _prove_native(tmp_path, mode + """
`define SHAMA_COMPACT_ARITHMETIC
`define SHAMA_PRIVATE_STACKS
module verify(input [31:0] ir, ra_value, rd_value, alu_value, shift_value, data_selected_word,
              input [31:0] bit_or, bit_and, bit_xor, bit_choice, bit_majority, pc,
              input [31:0] cycle_snapshot_hi, retired_snapshot_hi, time_snapshot_hi,
              input [63:0] time_counter, cycle_counter, retired_counter,
              input [4:0] debug_flags, input [7:0] fault_code, input [5:0] round_counter,
              input [8:0] data_sp, input supervisor, output mismatch);
    wire [7:0] opcode = ir[31:24];
    logic [31:0] result;
""" + OPS + rotate + selector + """
    reg [31:0] pmc;
    always @* case (ir[11:0])
        0: pmc=cycle_counter[31:0];
        1: pmc=retired_counter[31:0];
        2: pmc=cycle_snapshot_hi;
        3: pmc=retired_snapshot_hi;
        4: pmc=time_counter[31:0];
        5: pmc=time_snapshot_hi;
        32: pmc=pc;
        33: pmc=ir;
        34: pmc=debug_flags;
        35: pmc=fault_code;
        36: pmc=round_counter;
        default: pmc=(ir[11:0]>=16 && ir[11:0]<=31) ? rd_value : 0;
    endcase
`ifdef SHAMA_FLASH_OS
    wire user_stack = !supervisor;
`else
    wire user_stack = 1;
`endif
    reg [33:0] expected;
    always @* case (opcode)
        8'h02,8'h03,8'h04,8'h05: expected={2'b10,bit_or};
        8'h10,8'h11,8'h12,8'h13,8'h17,8'h18,8'h19,8'h1a,8'h1b,8'h1c,8'h1d:
            expected={2'b11,alu_value};
        8'h20,8'h2c,8'h32: expected={2'b11,bit_and};
        8'h21,8'h2d,8'h33: expected={2'b11,bit_or};
        8'h22,8'h2e,8'h34: expected={2'b11,bit_xor};
        8'h23,8'h26: expected={2'b11,~bit_or};
        8'h24: expected={2'b11,~bit_and};
        8'h25: expected={2'b11,~bit_xor};
        8'h27,8'h28,8'h29,8'h2a,8'h2b,8'h2f: expected={2'b11,shift_value};
        8'h30: expected={2'b01,alu_value};
        8'h31: expected={2'b01,bit_and};
        8'h45: expected={user_stack && data_sp!=0,1'b0,data_selected_word};
        8'h56: expected={2'b10,alu_value};
        8'h64: expected={2'b10,time_counter[31:0]};
        8'h65: expected={2'b10,pmc};
        8'h70: expected={2'b10,bit_choice};
        8'h71: expected={2'b10,bit_majority};
        8'h72: expected={2'b10,f_bsig0(ra_value)};
        8'h73: expected={2'b10,f_bsig1(ra_value)};
        8'h74: expected={2'b10,f_ssig0(ra_value)};
        8'h75: expected={2'b10,f_ssig1(ra_value)};
        default: expected=0;
    endcase
    assign mismatch = {scalar_op,write_zn,result}!=expected;
endmodule
""")


def test_retiring_pair_has_priority_over_load_and_scalar(tmp_path):
    # Independent request inputs also check collisions that the normal
    # sequencer excludes, including a load on the final arithmetic step.
    retirement = _extract("    wire arithmetic_write = state==S_ARITHMETIC", "`else")
    _prove_native(tmp_path, """
module verify(input [5:0] state, input [3:0] arithmetic_pair, input [7:0] opcode,
              input [31:0] loaded,result, input [63:0] next_pair,
              input load_register, output mismatch);
    localparam [5:0] S_ARITHMETIC=21;
""" + OPS + retirement + """
    wire [31:0] arithmetic = opcode==8'h15 ? next_pair[31:0] : next_pair[63:32];
    wire [31:0] expected = state==21 && arithmetic_pair==15 ? arithmetic :
                           load_register ? loaded : result;
    assign mismatch = write_data!=expected;
endmodule
""")
