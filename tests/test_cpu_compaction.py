"""Check CPU operand sharing and physical memory guards without placing logic."""
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from test_cpu_rtl import reference, rtl


RTL = Path(__file__).resolve().parents[1] / "rtl"


def _prove(tmp_path, logic):
    yosys = shutil.which("yosys", path=str(Path(sys.executable).parent)) or shutil.which("yosys")
    if not yosys:
        pytest.skip("Yosys required for combinational equivalence")
    for header in ("shama_boot_params.svh", "shama_flash_params.svh"):
        shutil.copyfile(RTL/header, tmp_path/header)
    (tmp_path/"verify.sv").write_text(logic)
    script = ('read_verilog -sv verify.sv; '
              'prep -top verify; memory_map; opt; '
              'sat -verify -prove mismatch 0 -show-inputs -show-outputs')
    process = subprocess.run([yosys, "-p", script], cwd=tmp_path,
                             text=True, capture_output=True, timeout=45)
    assert process.returncode == 0 and "SUCCESS" in process.stdout, (
        process.stdout[-1400:] + process.stderr[-900:])


@pytest.mark.parametrize("flash", [False, True])
def test_address_gate_matches_full_width_byte_end_for_every_pointer(tmp_path, flash):
    source = (RTL/"shama_cpu.sv").read_text()
    start = source.index("    function automatic logic data_address_ok")
    guard = source[start:source.index("    endfunction", start)+len("    endfunction")]
    options = '`define SHAMA_FLASH_OS\n`include "shama_flash_params.svh"\n' if flash else ""
    # The ISA tests range before alignment. In particular, at the final
    # word a misaligned transfer can be either fault 7 or fault 8.
    _prove(tmp_path, options + """
`include "shama_boot_params.svh"
module verify(input [31:0] addr,input [1:0] size,input supervisor,output mismatch);
""" + guard + """
    wire [32:0] stop = {1'b0,addr} + (33'd1 << size);
    wire normal = stop <= `SHAMA_RAM_BYTES ||
        (addr >= 32'h01000000 && stop <= 33'h01000000 + `SHAMA_FLASH_BYTES) ||
        (addr >= 32'h02000000 && stop <= 33'h02010000);
`ifdef SHAMA_FLASH_OS
    wire restricted = (addr >= 'h2000 && addr < 'h2400) || (addr >= 'h2700 && addr < 'h3000);
    wire alias_address = (addr >= 'h20000 && addr < 'h20000 + `SHAMA_CACHE_BYTES) ||
                         (addr >= 'h40000 && addr < 'h40000 + `SHAMA_OS_BYTES);
    wire reference = supervisor ? normal || alias_address : normal && !restricted;
`else
    wire reference = normal;
`endif
    assign mismatch = size != 3 && (reference != data_address_ok(addr,size));
endmodule
""")


def test_three_one_hot_read_ports_cover_all_registers_and_all_opcodes(tmp_path):
    source = (RTL/"shama_cpu.sv").read_text()
    ops = source[source.index("    localparam [7:0]"):source.index("    typedef enum")]
    reads = source[source.index("    wire [3:0] third_read"):source.index("    function automatic logic [31:0] bswap32")]
    _prove(tmp_path, """
module verify(input [31:0] ir,input [479:0] words,output mismatch);
""" + ops + """
    wire [7:0] opcode = ir[31:24];
    wire [3:0] ra = ir[19:16], rb = ir[15:12], rd = ir[23:20];
    wire [31:0] ra_value, rb_value, rd_value;
    wire [31:0] regs [0:15];
    for (genvar n=1;n<16;n=n+1) assign regs[n] = words[32*(n-1)+:32];
""" + reads + """
    wire [3:0] third = opcode==8'h70 || opcode==8'h71 || opcode==8'h65 ? ir[3:0] : rd;
    wire [511:0] all_regs = {words, 32'd0};
    assign mismatch = (ra_value != all_regs[32*ra+:32]) ||
                      (rb_value != all_regs[32*rb+:32]) ||
                      (rd_value != all_regs[32*third+:32]);
endmodule
""")


@pytest.mark.parametrize("stall", [0, 3])
def test_aliased_reads_and_every_writeback_destination_under_stalls(rtl, stall):
    # Check the live source operands even when rd is itself a source.
    # Save each result before another operation can hide an overwrite.
    base = 0x13000
    lines = [f"LDI r{i} {i*0x1010a19}" for i in range(1, 16)]
    samples = 0
    for rd in range(16):
        ptr = 15 if rd != 15 else 14
        lines.append(f"LDI r{ptr} {base+4*samples}")
        for src in range(16):
            other = (src + rd) % 16
            for op in (f"CH r{rd} r{rd} r{other} r{src}",
                       f"MAJ r{rd} r{src} r{rd} r{other}",
                       f"RDPMC r{rd} {16+src}", f"XORIS r{rd} -37",
                       f"AND r{rd} r{rd} r{other}"):
                lines += [op, f"STW r{ptr} r{rd} 0", f"ADDIS r{ptr} 4"]
                samples += 1
        lines += [f"PUSH r{rd}", f"POP r{rd}", "SHAROUND"]
    source = "\n".join([*lines,"HLT"])
    expected = reference(source)
    registers, memory, _, fault = rtl(source, dump_base=base, dump_words=samples, stall=stall)
    assert fault == 0
    assert [registers[n] for n in range(16)] == expected.regs
    stored = b"".join(memory[base+4*i].to_bytes(4, "little") for i in range(samples))
    assert stored == expected.memory[base:base+len(stored)]
