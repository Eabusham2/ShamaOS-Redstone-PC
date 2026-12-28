"""Check the CPU words shared by fetch, arithmetic and memory transfers."""
from hashlib import sha256

import pytest

from shamaos.assembler import assemble
from test_compact_arithmetic import cpus, run
from test_cpu_compaction import _prove
from test_cpu_core_area import OPS, _extract


@pytest.mark.parametrize("linked", [False, True])
def test_accepted_fetch_increment_covers_the_entire_window(tmp_path, linked):
    # A rejected fetch retains its original 32-bit PC. For all accepted
    # addresses, including the last word, the short adder must match PC+1.
    params = '`include "shama_flash_params.svh"\n' if linked else ""
    fetch = _extract("`ifdef SHAMA_OS_CODE_BYTES", "    // A one-word automatic data cache")
    _prove(tmp_path, params + """
`include "shama_boot_params.svh"
module verify(input [31:0] pc, decode_word, input supervisor, output mismatch);
    wire [16:0] front_pc = pc[16:0];
""" + fetch + """
    assign mismatch = valid_fetch && next_pc != (pc + 32'd1);
endmodule
""")


def test_short_long_and_register_operand_selection(tmp_path):
    extension = _extract("    function automatic logic needs_ext", "    function automatic logic ram_range_ok")
    decode = _extract("    always_comb begin\n        rd =", "        mem_valid = 1'b0;")
    alu = _extract("    logic [31:0] alu_left", "    logic [31:0] result;")
    bits = _extract("    wire [31:0] bit_and", "    logic scalar_op")
    _prove(tmp_path, """
module verify(input [31:0] ir, ext_word, ra_value, rb_value, rd_value, input flag_c,
              output reg mismatch);
    wire [7:0] opcode = ir[31:24];
    logic [3:0] rd, ra, rb;
    logic signed [11:0] imm12;
    logic [31:0] immediate_value, branch_target;
""" + OPS + extension + decode + "    end\n" + alu + bits + """
    wire [31:0] short_value = {{12{ir[19]}},ir[19:0]};
    always @* case (opcode)
        OP_JMP,OP_CALL,OP_BR: mismatch = branch_target != ext_word;
        OP_JMPS,OP_CALLS: mismatch = branch_target != {8'd0,ir[23:0]};
        OP_BRS: mismatch = branch_target != {12'd0,ir[19:0]};
        OP_LDI: mismatch = bit_or != ext_word;
        OP_LUI: mismatch = bit_or != (ext_word << 12);
        OP_LDIS: mismatch = bit_or != short_value;
        OP_MOV,OP_NOT: mismatch = bit_or != ra_value;
        OP_ADDI,OP_SUBI,OP_ANDI,OP_ORI,OP_XORI: mismatch = alu_right != ext_word;
        OP_ADDIS,OP_SUBIS,OP_ANDIS,OP_ORIS,OP_XORIS: mismatch = alu_right != short_value;
        OP_RSH1: mismatch = shift_value != (ra_value >> 1);
        default: mismatch = 0;
    endcase
endmodule
""")


def test_shared_words_and_index_across_stalled_instructions(tmp_path, cpus):
    # Both bulk commands start immediately after arithmetic. Reusing a
    # stale pair index or swapping the latched pointers changes the digest.
    source = """
        LDI r1 0x10000
        LDI r2 0x10100
        LDI r3 0x10200
        LDI r4 0x81234567
        LDI r5 3
        MUL r6 r4 r5
        SHA256 r2 r1
        INCNONCE r1
        DIV r7 r4 r5
        DSHA256 r3 r1
        MOD r8 r4 r5
        HASHCMP r2 r3
        RDPMC r9 34
        LUI r10 0xabcde
        RDPMC r11 33
        RDTIME r12
        HLT
    """
    words = assemble(source).words
    data = bytes(range(80))
    path = tmp_path / "shared.hex"
    path.write_text("@00000000\n" + "".join(f"{word:08x}\n" for word in words)
                    + "@00004000\n" + "".join(data[i:i+4][::-1].hex()+"\n" for i in range(0, 80, 4)))
    trace = run(cpus["compact"], f"+program={path}", "+stall=3", "+hold_sha=1",
                "+dump_base=65792", "+dump_words=72")
    assert "FAULT 00" in trace
    regs = [int(line.split()[2], 16) for line in trace if line.startswith("REG ")]
    raw = b"".join(int(line.split()[2], 16).to_bytes(4, "little") for line in trace if line.startswith("MEM "))
    first = sha256(data[:64]).digest()
    incremented = data[:76] + (int.from_bytes(data[76:], "little") + 1).to_bytes(4, "little")
    second = sha256(sha256(incremented).digest()).digest()
    assert raw[:32] == first and raw[-32:] == second
    assert regs[6:9] == [0x81234567 * 3 & 0xffffffff, 0x81234567 // 3, 0x81234567 % 3]
    assert bool(regs[9] & 16) == (first <= second)
    assert regs[10:13] == [0xabcde000, 0x65b00021, 12345678]
