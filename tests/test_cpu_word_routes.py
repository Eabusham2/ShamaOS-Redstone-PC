"""Check actual compact CPU lane equations, including the native cell branch."""

from pathlib import Path

import pytest

from test_cpu_compaction import _prove
from test_cpu_core_area import OPS, _extract
from test_cpu_locality import _prove_native


RTL = Path(__file__).resolve().parents[1] / "rtl"


@pytest.mark.parametrize("simulation", [False, True])
def test_carry_pair_preserves_all_three_operands_in_each_bit_lane(tmp_path, simulation):
    # Keep the carry as a separate, shifted addend until the last stage.
    # The top carry is the only one discarded by modulo-2^32 addition.
    source = (RTL / "sha256_compress.sv").read_text()
    start = source.index("    function automatic [63:0] carry_pair")
    end = source.index("    endfunction", start) + len("    endfunction")
    mode = "`undef SYNTHESIS\n" if simulation else ""
    _prove(tmp_path, mode + """
module verify(input [31:0] x,y,z, output mismatch);
""" + source[start:end] + """
    wire [31:0] carry, sum, bad;
    assign {carry,sum} = carry_pair(x,y,z);
    for (genvar i=0; i<32; i++) begin
        wire [1:0] digit = {1'b0,x[i]} + {1'b0,y[i]} + {1'b0,z[i]};
        if (i<31) assign bad[i] = {carry[i+1],sum[i]} != digit;
        else assign bad[i] = sum[i] != digit[0];
    end
    assign mismatch = |bad || carry[0];
endmodule
""")


def test_sparse_input_overrides_preserve_other_memory_reads_and_ack(tmp_path):
    # Treat even data_hit and MMIO select as independent, so an accidental
    # collision with the fast path cannot mask an input lane defect.
    inputs = _extract("    wire [25:0] payload =", "`ifdef SHAMA_OS_CODE_BYTES")
    response = _extract("    wire input_lane =", "    task automatic enter_firmware")
    _prove_native(tmp_path, """
module verify(input clk, rst, external_hold, load_done, data_hit, supervisor, saved_halt,
        input event_valid,keyboard_shift,input_overflow, input [5:0] state,
        input [7:0] event_code,key_code,input_queued_count,fault_code,
        input [9:0] controller_latched, input [31:0] effective_addr,mem_rdata,data_word,
        output mismatch);
    localparam [5:0] S_LOAD = 3;
    wire universal = event_valid && event_code>=8'h16 && event_code<=8'h19;
    logic event_ack;
    logic [25:0] event_ack_data;
""" + inputs + response + """
    wire valid_select = effective_addr[31:12]==20'h02001;
    wire acknowledge = supervisor && event_valid && valid_select &&
        (effective_addr[11:0]==24 || (effective_addr[11:0]==28 && event_code==1) ||
         (effective_addr[11:0]==32 && universal));
    reg [31:0] expected;
    always @* begin
        expected=data_hit ? data_word : mem_rdata;
        if(valid_select) case(effective_addr[11:0])
            0: expected=controller_latched;
            4: expected=key_code;
            8: expected={event_valid,event_code};
            12: expected={keyboard_shift,input_overflow,input_queued_count};
            20: expected=event_valid ? {controller_latched,key_code,event_code} : 0;
            24,28,32: expected=acknowledge ? {controller_latched,key_code,event_code} : 0;
            44: expected=saved_halt;
            48: expected=fault_code;
            default: expected=mem_rdata;
        endcase
    end
    wire consume = !rst && !external_hold && state==3 && load_done && acknowledge;
    reg prior_ack;
    reg [25:0] prior_data;
    always @(posedge clk) begin
        prior_ack <= consume;
        prior_data <= rst ? 0 : consume ? {controller_latched,key_code,event_code} : event_ack_data;
    end
    assign mismatch = load_word!=expected || prior_ack!=event_ack || prior_data!=event_ack_data;
endmodule
""", clocked=True)


def test_native_alu_selector_pairs_cover_every_defined_consumer(tmp_path):
    swap = _extract("    function automatic logic [31:0] bswap32", "    function automatic logic [31:0] rotr")
    partial = _extract("    function automatic [63:0] arithmetic_step", "    wire arithmetic_stall")
    lanes = _extract("    logic [31:0] alu_left", "    function automatic [31:0] reverse_bits")
    _prove_native(tmp_path, """
`define SHAMA_COMPACT_ARITHMETIC
module verify(input [7:0] opcode, input [11:0] imm12, input flag_c,
    input [31:0] ra_value,rb_value,rd_value,immediate_value,effective_addr,store_value,
    input [31:0] compare_word,mem_rdata,output mismatch);
""" + OPS + swap + partial + lanes + """
    reg used;
    reg [31:0] a,b;
    always @* begin
        used=1;
        a=ra_value;
        b=rb_value;
        case(opcode)
            OP_ADDI,OP_ADDIS,OP_SUBI,OP_SUBIS,OP_ANDI,OP_ORI,OP_XORI,OP_ANDIS,OP_ORIS,OP_XORIS:
                begin a=rd_value; b=immediate_value; end
            OP_LDI,OP_LDIS,OP_LUI: begin a=0; b=immediate_value; end
            OP_NEG,OP_MOV,OP_NOT: begin a=0; b=ra_value; end
            OP_CMP,OP_TEST: begin a=rd_value; b=ra_value; end
            OP_INC,OP_DEC: begin a=rd_value; b=1; end
            OP_LDB,OP_LDH,OP_LDW,OP_STB,OP_STH,OP_STW,OP_LEA: b={{20{imm12[11]}},imm12};
            OP_HASHCMP: begin a=compare_word; b={mem_rdata[7:0],mem_rdata[15:8],mem_rdata[23:16],mem_rdata[31:24]}; end
            OP_MUL,OP_DIV,OP_MOD: begin
                a={effective_addr[30:0],opcode!=OP_MUL && store_value[31]};
                b=opcode==OP_MUL && !store_value[31] ? 0 : rb_value;
            end
            OP_ADD,OP_ADC,OP_SUB,OP_SBC,OP_AND,OP_OR,OP_XOR,OP_NOR,OP_NAND,OP_XNOR,OP_MAJ: ;
            default: used=0;
        endcase
    end
    wire sub = opcode==OP_SUB || opcode==OP_SBC || opcode==OP_NEG || opcode==OP_DEC ||
               opcode==OP_SUBI || opcode==OP_SUBIS || opcode==OP_CMP ||
               opcode==OP_DIV || opcode==OP_MOD || opcode==OP_HASHCMP;
    wire cin = opcode==OP_ADC || opcode==OP_SBC ? flag_c : sub;
    assign mismatch = used && ({alu_left,alu_right,alu_subtract,alu_carry_in}!={a,b,sub,cin});
endmodule
""")


def test_selected_addresses_cover_pending_reads_and_all_bulk_states(tmp_path):
    # Retain inactive pins as well as accepted addresses. The clock and
    # protection logic may inspect them even without a completed transfer.
    selectors = _extract("    wire transfer = state", "\n`endif\n    always_comb begin\n        rd =")
    states = _extract("    typedef enum logic [5:0]", "    state_t state;")
    _prove_native(tmp_path, """
`define SHAMA_PRIVATE_STACKS
`define SHAMA_COMPACT_ARITHMETIC
module verify(input [5:0] state, input fetch_pending, input [16:0] fetch_pc,
              input [31:0] effective_addr, input [14:0] ram_word, output mismatch);
    localparam integer RAM_W = 17;
    wire [31:0] hash_addr = {15'b0,ram_word,2'b00};
""" + states + selectors + """
    reg [31:0] expected;
    always @* begin
        case(state)
            S_FETCH,S_FETCH_EXT,S_EXEC,S_HALTED: expected = fetch_pc * 4;
            S_LOAD,S_STORE: expected = fetch_pending ? fetch_pc * 4 : effective_addr & ~3;
            S_SHA64_LOAD,S_DSHA_LOAD,S_HASH_LOAD_HASH,S_HASH_LOAD_TARGET,S_NONCE_READ,
            S_SHA64_WRITE,S_DSHA_WRITE,S_NONCE_WRITE: expected = hash_addr;
            default: expected = 0;
        endcase
    end
    assign mismatch = address_bus != expected;
endmodule
""")


def test_trap_capture_has_separate_word_drivers_and_identical_hold_behavior(tmp_path):
    capture = _extract("    wire [69:0] frame_source =", "    wire from_memory = advancing")
    _prove_native(tmp_path, """
module verify(input clk, rst, external_hold, external_jump_valid, take_irq, take_sys,
              input halted, input [4:0] debug_flags, input [31:0] pc,r15, output mismatch);
    logic [31:0] saved_pc, saved_r15;
    logic [4:0] saved_flags;
    logic saved_halt;
    wire [31:0] regs [0:15];
    assign regs[15]=r15;
    wire advancing = !rst && !external_jump_valid && !external_hold;
    wire trap_pc = advancing && (take_irq || take_sys);
""" + capture + """
    reg [69:0] expected;
    always @(posedge clk) begin
        if (rst) expected <= 0;
        else if (external_hold || external_jump_valid || !(take_irq || take_sys))
            expected <= {saved_halt,saved_flags,saved_r15,saved_pc};
        else expected <= {halted,debug_flags,r15,pc};
    end
    assign mismatch = {saved_halt,saved_flags,saved_r15,saved_pc} != expected;
endmodule
""", clocked=True)


@pytest.mark.parametrize("ram_kib,flash_kib", [(64,128), (96,200), (128,256)])
def test_short_page_selectors_keep_upper_address_bits(tmp_path, ram_kib, flash_kib):
    """Prove the last RAM/flash byte on both exact and partial address widths."""
    body = _extract("    function automatic logic ram_range_ok", "    task automatic fault")
    definitions = (f"`define SHAMA_RAM_BYTES 32'd{1024*ram_kib}\n"
                   f"`define SHAMA_FLASH_BYTES 32'd{1024*flash_kib}\n")
    _prove(tmp_path, definitions + """
module verify(input [31:0] addr, input [1:0] size, input [7:0] opcode, output mismatch);
    wire [31:0] ra_value=addr, rd_value=addr;
""" + OPS + body + """
    wire [32:0] stop = {1'b0,addr} + (33'd1 << size);
    wire [32:0] start = {1'b0,addr};
    wire ordinary = stop<=`SHAMA_RAM_BYTES ||
        (start>=33'h01000000 && stop<=33'h01000000+`SHAMA_FLASH_BYTES) ||
        (start>=33'h02000000 && stop<=33'h02010000);
    wire [32:0] bytes_a = opcode==OP_DSHA256 ? 80 : opcode==OP_SHA256 ? 64 : 32;
    wire [32:0] bytes_d = opcode==OP_INCNONCE ? 80 : 32;
    assign mismatch = (size<3 && ordinary!=data_address_ok(addr,size)) ||
                      source_fits!=(start+bytes_a<=`SHAMA_RAM_BYTES) ||
                      destination_fits!=(start+bytes_d<=`SHAMA_RAM_BYTES);
endmodule
""")
