"""Combinational proofs for compact memory checks and shared CPU paths."""
from pathlib import Path

import pytest

from test_cpu_compaction import _prove


SOURCE = (Path(__file__).resolve().parents[1] / "rtl/shama_cpu.sv").read_text()


def _extract(first, after):
    start = SOURCE.index(first)
    return SOURCE[start:SOURCE.index(after, start)]


OPS = _extract("    localparam [7:0]", "    typedef enum")


@pytest.mark.parametrize("flash", [False, True])
def test_bulk_limits_check_the_whole_transfer_including_wrap(tmp_path, flash):
    """Every source, destination, privilege and bulk opcode, including unaligned inputs."""
    options = "`define SHAMA_FLASH_OS\n" if flash else ""
    check = _extract("    function automatic logic ram_range_ok", "    function automatic logic data_address_ok")
    _prove(tmp_path, options + """
`include "shama_boot_params.svh"
module verify(input [31:0] ra_value,rd_value,input [7:0] opcode,
              input supervisor,output mismatch);
""" + OPS + check + """
    function automatic allowed(input [31:0] address,input [6:0] size);
        logic [32:0] stop;
        begin
            stop = {1'b0,address} + size;
            allowed = stop <= `SHAMA_RAM_BYTES;
`ifdef SHAMA_FLASH_OS
            if (!supervisor && ((address<'h2400 && stop>'h2000) ||
                                (address<'h3000 && stop>'h2700))) allowed=0;
`endif
        end
    endfunction
    wire [6:0] source_bytes = opcode==8'h77 ? 64 : opcode==8'h78 ? 80 : 32;
    wire [6:0] dest_bytes = opcode==8'h7a ? 80 : 32;
    assign mismatch = source_fits != allowed(ra_value,source_bytes) ||
                      destination_fits != allowed(rd_value,dest_bytes);
endmodule
""")


def test_arithmetic_pairs_and_word_comparison(tmp_path):
    """Every partial multiply/divide state and every pair of compared words."""
    bswap = _extract("    function automatic logic [31:0] bswap32", "    function automatic logic [31:0] rotr")
    decision = _extract("    wire unequal_words = |alu_value", "`else")
    step = _extract("    function automatic [63:0] arithmetic_step", "    wire arithmetic_stall")
    alu = _extract("    logic [31:0] alu_left", "    function automatic [31:0] reverse_bits")
    _prove(tmp_path, """
`define SHAMA_COMPACT_ARITHMETIC
module verify(input [31:0] effective_addr,store_value,rb_value,ra_value,rd_value,
              input [31:0] immediate_value,input [11:0] imm12,input flag_c,
              input [31:0] compare_word,mem_rdata,input [7:0] opcode,output mismatch);
""" + OPS + bswap + step + alu + decision + """
    function automatic [63:0] reference(input [63:0] word_in,input [31:0] operand,
                                        input multiply);
        reg [31:0] head;
        reg [31:0] low;
        begin
            head = {word_in[62:32],1'b0};
            low = word_in[31:0] << 1;
            if (multiply) begin
                if (word_in[31]) head = head+operand;
            end else begin
                head[0] = word_in[31];
                if (head >= operand) begin
                    head = head-operand;
                    low[0] = 1'b1;
                end
            end
            reference = {head,low};
        end
    endfunction
    wire active = (opcode==8'h14 || opcode==8'h15 || opcode==8'h16);
    wire [63:0] first = reference({effective_addr,store_value},rb_value,opcode==8'h14);
    wire [63:0] last = reference(first,rb_value,opcode==8'h14);
    wire [31:0] target = {mem_rdata[7:0],mem_rdata[15:8],mem_rdata[23:16],mem_rdata[31:24]};
    assign mismatch = (active && (first_step!=first || next_pair!=last)) ||
        (opcode==8'h79 && (unequal_words!=(compare_word!=target) ||
                            word_is_smaller!=(compare_word<target)));
endmodule
""")


def test_shared_scalar_and_logic_operands(tmp_path):
    alu = _extract("    logic [31:0] alu_left", "    function automatic [31:0] reverse_bits")
    logic = _extract("    wire [31:0] bit_and", "    logic scalar_op")
    _prove(tmp_path, """
module verify(input [31:0] ra_value,rb_value,rd_value,immediate_value,
              input [11:0] imm12,input flag_c,input [7:0] opcode,output mismatch);
""" + OPS + alu + logic + """
    reg bad;
    always @* case(opcode)
        8'h20,8'h24: bad = bit_and != (ra_value & rb_value);
        8'h21,8'h23: bad = bit_or != (ra_value | rb_value);
        8'h22,8'h25: bad = bit_xor != (ra_value ^ rb_value);
        8'h2c,8'h32: bad = bit_and != (rd_value & immediate_value);
        8'h2d,8'h33: bad = bit_or != (rd_value | immediate_value);
        8'h2e,8'h34: bad = bit_xor != (rd_value ^ immediate_value);
        8'h31: bad = bit_and != (rd_value & ra_value);
        8'h70: bad = bit_choice != ((ra_value & rb_value) ^ (~ra_value & rd_value));
        8'h71: bad = bit_majority != ((ra_value & rb_value) ^ (ra_value & rd_value)
                                     ^ (rb_value & rd_value));
        default: bad = 0;
    endcase
    assign mismatch = bad;
endmodule
""")


@pytest.mark.parametrize("flash", [False, True])
def test_reset_trap_and_scalar_register_priorities(tmp_path, flash):
    """Exercise independent enables to prove the common reset bus has precedence."""
    import shutil
    import subprocess
    import sys

    yosys = shutil.which("yosys", path=str(Path(sys.executable).parent)) or shutil.which("yosys")
    if not yosys:
        pytest.skip("Yosys SAT required")
    controls = _extract("    wire clear_regs", "    always_ff @(posedge clk) begin\n        if (rst) begin\n            state")
    options = "`define SHAMA_FLASH_OS\n" if flash else ""
    source = options + """
module verify(input clk,rst,external_jump_valid,external_hold,scalar_write,take_irq,take_sys,
              input return_irq,store_sysret,input [5:0] state,input [7:0] opcode,input [3:0] rd,
              input [12:0] trap_cause,input [31:0] write_data,saved_r15,round_a,round_e,
              input [63:0] sys_ret,output mismatch);
    localparam [5:0] S_EXEC=2;
    wire [31:0] regs [0:15];
    assign regs[0] = 0;
    wire [3:0] write_index = rd;
    wire [31:0] retiring_value = write_data;
""" + OPS + controls + """
    wire [15:1] bad;
    for (genvar lane=1; lane<16; lane++) begin : check_lane
        reg [31:0] expected;
        always @(posedge clk) begin
            if (rst || external_jump_valid) expected <= 0;
            else if (!external_hold) begin
                if (scalar_write && rd==lane) expected <= write_data;
                if (lane<=8 && state==S_EXEC && opcode==8'h76)
                    expected <= lane==1 ? round_a : lane==5 ? round_e : regs[lane-1];
`ifdef SHAMA_FLASH_OS
                if (lane==15 && (take_irq || take_sys)) expected <= {19'd0,trap_cause};
                if (lane==15 && return_irq) expected <= saved_r15;
`else
                if (lane==1 && store_sysret) expected <= sys_ret[31:0];
                if (lane==2 && store_sysret) expected <= sys_ret[63:32];
`endif
            end
        end
        assign bad[lane] = regs[lane] != expected;
    end
    assign mismatch = |bad;
endmodule
"""
    cells = Path(__file__).resolve().parents[1] / "rtl/shama_native_cells.svh"
    (tmp_path/"regs.sv").write_text(cells.read_text() + "\n" + source)
    script = ("read_verilog -sv -nosynthesis regs.sv; prep -top verify -flatten; opt; "
              "sat -seq 3 -set-init-zero -verify -prove mismatch 0")
    result = subprocess.run([yosys,"-p",script],cwd=tmp_path,capture_output=True,text=True,timeout=45)
    assert result.returncode==0 and "SUCCESS" in result.stdout, result.stdout[-1000:]+result.stderr[-500:]


def test_subword_lane_alignment(tmp_path):
    load = _extract("    wire [15:0] load_half", "    wire [31:0] bit_and")
    store = _extract("                if (mem_we) begin", "            end\n            S_SHA64_LOAD,")
    _prove(tmp_path, """
module verify(input [31:0] effective_addr,load_word,store_value,input [1:0] mem_size,output mismatch);
    wire mem_we=1;
    reg [31:0] mem_wdata;
    reg [3:0] mem_wstrb;
""" + load + """
    always @* begin
""" + store + """
    end
    wire [4:0] offset = {effective_addr[1:0],3'b000};
    wire [31:0] shifted = load_word >> offset;
    wire [31:0] expected_load = mem_size==0 ? shifted & 'hff :
                                mem_size==1 ? shifted & 'hffff : load_word;
    wire [31:0] expected_store = mem_size==2 ? store_value : store_value << offset;
    wire [3:0] expected_be = mem_size==2 ? 4'hf : mem_size==1 ?
                             4'h3 << effective_addr[1:0] : 4'h1 << effective_addr[1:0];
    wire aligned = mem_size==0 || (mem_size==1 && !effective_addr[0]) ||
                   (mem_size==2 && effective_addr[1:0]==0);
    assign mismatch = aligned && (loaded!=expected_load || mem_wdata!=expected_store ||
                                  mem_wstrb!=expected_be);
endmodule
""")
