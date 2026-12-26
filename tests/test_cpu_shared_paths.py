"""Check the shared operand paths against independent, untimed ISA equations."""
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]
PORTS = """(input [7:0] opcode, input [31:0] ra_value,rb_value,rd_value,immediate_value,
    input [11:0] imm12,input flag_c,output reg [33:0] result);"""

REFERENCE = r"""
    wire [32:0] subtrahend={1'b0,rb_value}+((opcode==OP_SBC && !flag_c)?1:0);
    wire [32:0] sum={1'b0,ra_value}+{1'b0,rb_value}+((opcode==OP_ADC && flag_c)?1:0);
    wire [32:0] imm_sum={1'b0,rd_value}+{1'b0,immediate_value};
    wire [31:0] sub=ra_value-subtrahend[31:0];
    wire [31:0] imm_sub=rd_value-immediate_value;
    wire [31:0] cmp=rd_value-ra_value;
    wire [4:0] n=rb_value[4:0];
    wire signed [31:0] signed_input=ra_value;
    always @* begin
        case(opcode)
            OP_ADD,OP_ADC: result={!(ra_value[31]^rb_value[31]) && (ra_value[31]^sum[31]),sum};
            OP_SUB,OP_SBC: result={(ra_value[31]^rb_value[31]) && (ra_value[31]^sub[31]),
                                   {1'b0,ra_value}>=subtrahend,sub};
            OP_ADDI,OP_ADDIS:result={!(rd_value[31]^immediate_value[31]) && (rd_value[31]^imm_sum[31]),imm_sum};
            OP_SUBI,OP_SUBIS:result={(rd_value[31]^immediate_value[31]) && (rd_value[31]^imm_sub[31]),
                                    rd_value>=immediate_value,imm_sub};
            OP_CMP:result={(rd_value[31]^ra_value[31]) && (rd_value[31]^cmp[31]),rd_value>=ra_value,cmp};
            OP_INC:result={rd_value==32'h7fffffff,rd_value==32'hffffffff,rd_value+32'd1};
            OP_DEC:result={rd_value==32'h80000000,rd_value!=0,rd_value-32'd1};
            OP_NEG:result={ra_value==32'h80000000,ra_value==0,-ra_value};
            OP_SHL:result={2'd0,ra_value<<n};
            OP_SHR:result={2'd0,ra_value>>n};
            OP_SAR:result={2'd0,signed_input>>>n};
            OP_ROL:result={2'd0,(ra_value<<n)|(ra_value>>(32-n))};
            OP_ROR:result={2'd0,(ra_value>>n)|(ra_value<<(32-n))};
            OP_LDB,OP_LDH,OP_LDW,OP_STB,OP_STH,OP_STW,OP_LEA:
                result={2'b0,ra_value+{{20{imm12[11]}},imm12}};
            default:result=0;
        endcase
    end
endmodule
"""

SELECT = """
    always @* case(opcode)
        OP_ADD,OP_ADC,OP_SUB,OP_SBC,OP_ADDI,OP_ADDIS,OP_SUBI,OP_SUBIS,
        OP_CMP,OP_INC,OP_DEC,OP_NEG:result={alu_overflow,alu_wide};
        OP_SHL,OP_SHR,OP_SAR,OP_ROL,OP_ROR:result={2'd0,shift_value};
        OP_LDB,OP_LDH,OP_LDW,OP_STB,OP_STH,OP_STW,OP_LEA:result={2'd0,alu_value};
        default:result=0;
    endcase
endmodule
"""

MITER = """
module check(input [7:0] opcode, input [31:0] ra_value,rb_value,rd_value,immediate_value,
             input [11:0] imm12,input flag_c,output mismatch);
    wire [33:0] actual,expected;
    original before_alu(opcode,ra_value,rb_value,rd_value,immediate_value,imm12,flag_c,expected);
    shared_alu after_alu(opcode,ra_value,rb_value,rd_value,immediate_value,imm12,flag_c,actual);
    assign mismatch=(actual!=expected);
endmodule
"""


def units():
    src = (ROOT/"rtl/shama_cpu.sv").read_text()
    ops = src[src.index("    localparam [7:0]"):src.index("    typedef enum")]
    body = src[src.index("    logic [31:0] alu_left"):src.index("    logic [31:0] result;")]
    return ("module original"+PORTS+ops+REFERENCE, "module shared_alu"+PORTS+ops+body+SELECT)


def test_all_integer_adder_shift_and_address_inputs(tmp_path):
    exe = shutil.which("yosys",path=str(Path(sys.executable).parent)) or shutil.which("yosys")
    if not exe:
        pytest.skip("requires Yosys SAT")
    (tmp_path/"check.sv").write_text("".join(units())+MITER)
    # The opcodes outside this module's scope drive zero in both instances.
    command = ("read_verilog -sv check.sv; prep -top check -flatten; opt; "
               "sat -verify -prove mismatch 0 -show-inputs -show-outputs")
    p = subprocess.run([str(Path(exe).resolve()),"-p",command],cwd=tmp_path,
                       capture_output=True,text=True,timeout=45)
    assert p.returncode==0 and "SUCCESS" in p.stdout, p.stdout[-1700:]+p.stderr[-800:]
