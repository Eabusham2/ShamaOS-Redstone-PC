"""Check real kernel MMIO writes under stalls and changing request inputs."""
import hashlib
from pathlib import Path
import re
import shutil
import subprocess

import pytest

from shamaos.machine_spec import CACHE_BYTES, FLASH_BYTES, RAM_BYTES


RTL = Path(__file__).resolve().parents[1] / "rtl"
KERNEL = RTL / "shama_kernel_accel.sv"

BENCH = r"""
module tb_compact_kernel;
    logic clk=0,rst=1,req_valid=0;
    logic [11:0] req_id=0;
    logic [191:0] req_args=0;
    wire req_ready,req_jump_valid,req_load_app,notice_busy,notice_ready;
    wire [63:0] req_ret;
    wire [31:0] req_jump_pc;
    wire [3:0] req_app_id;
    logic [31:0] ram_used_bytes=32'h1234abcd,cache_used_bytes=32'hdeadbeef,flash_used_bytes=32'h09876543;
    logic cpu_halted=1,sha_busy=1,gpu_busy=0,gpu_capacity_fault=0;
    logic [7:0] notice_code=0;
    wire gpu_valid,gpu_we,fs_valid,asm_valid;
    wire [11:0] gpu_addr,fs_id;
    wire [31:0] gpu_wdata;
    wire [3:0] gpu_wstrb;
    wire [191:0] fs_args,asm_args;
    integer cycle=0;
    wire gpu_ready=cycle%5!=1 && cycle%7!=2;
    wire fs_ready=cycle%4==1,asm_ready=cycle%4==2;
    wire [63:0] fs_ret=64'hface1234aabbeeff,asm_ret=64'h1020304050607080;
    logic [31:0] gpu_rdata=32'hffffffff;
    logic [7:0] opcode;
    logic trace,live;
    always #5 clk=~clk;
    shama_kernel_accel dut(.*);
    always @(posedge clk) begin
        cycle<=cycle+1;
        if(cycle>200000) $fatal(1,"kernel stalled");
        if(!rst && trace)
            $display("P %h",{dut.state,req_ready,req_ret,req_jump_valid,req_jump_pc,req_load_app,
                req_app_id,notice_busy,notice_ready,gpu_valid,gpu_we,gpu_addr,gpu_wdata,gpu_wstrb,
                fs_valid,fs_id,fs_args,asm_valid,asm_args});
        if(gpu_valid && gpu_we && gpu_ready) begin
            $display("G %h %h %h",gpu_addr,gpu_wdata,gpu_wstrb);
            if(gpu_addr==4) opcode<=gpu_wdata[7:0];
            if(gpu_addr==40 && opcode==8'h16) gpu_rdata<=gpu_rdata+1;
        end
        if(live) begin
            cpu_halted<=cycle[1];sha_busy<=cycle[2];gpu_busy<=cycle[3];
            ram_used_bytes<=ram_used_bytes+32'h01020304;
            cache_used_bytes<=cache_used_bytes-32'h04030201;
            flash_used_bytes<=~flash_used_bytes;
        end
    end
    task automatic call_kernel(input [11:0] id,input [191:0] args);
        begin
            $display("START %h",id);
            req_valid=1;req_id=id;req_args=args;
            @(negedge clk);
            // Live bus values must be irrelevant after acceptance.
            req_args=~args;req_id=~id;
            while(!req_ready) @(negedge clk);
            $display("END %h",req_ret);
            req_valid=0;
            @(negedge clk);
        end
    endtask
    initial begin
        trace=$test$plusargs("TRACE");
        live=$test$plusargs("LIVE");
        repeat(3) @(negedge clk);
        rst=0;
        /*REQUESTS*/
        notice_code=6;
        @(negedge clk);notice_code=7;
        while(!notice_ready) @(negedge clk);
        notice_code=0;
        while(notice_busy) @(negedge clk);
        req_valid=1;req_id=12'h048;
        repeat(10) @(negedge clk);
        gpu_capacity_fault=1;
        @(negedge clk);
        if(!req_ready || req_ret!==64'hfffffffffffffff6) $fatal(1,"missing capacity fault");
        $display("PASS %0d",cycle);
        $finish;
    end
endmodule
"""


def requests():
    for command in (0x40, 0x41, 0x42, 0x43, 0x44):
        for fill in (0, 1):
            yield command, [0x10203008, 0xFA5511AA, 0x12345678, 0xF00D0000, 0xC0010000 + fill, 0xAABBCCDD]
    for i in range(10):
        yield 0x45, [i]
    yield 0x46, []
    for mode in range(7):
        for selection in (0, 1):
            yield 0x47, [0, mode, selection, selection * 9]
    for mode in range(10):
        for selection in range(10 if mode in (0, 4) else 2):
            yield 0x48, [mode, selection]
    for error in range(13):
        yield 0x48, [8, 0, error]
    yield 0x49, []
    yield 0x4A, [0x01234567, 0x89ABCDEF]
    for mode in (0, 1):
        yield 0x4B, [mode]
    yield 0x4C, []
    for mode in range(6):
        for selection in range(5):
            yield 0x4D, [mode, selection, int(selection == 4)]
    for mode in range(4):
        for code in (0, 1, 2, 0x80000000):
            yield 0x4E, [mode, 0, code]
    for command in (0x008, *range(0x020, 0x02D), *range(0x050, 0x054), 0x060, 0xFFF):
        yield command, [0x80000000 + i for i in range(6)]
    for event in range(0x15, 0x1B):
        yield 0x00A, [event << 10]


def simulate(tmp_path, kernel, *options):
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("kernel behavior requires Icarus Verilog")
    bench, binary = tmp_path / "kernel.sv", tmp_path / "kernel.vvp"
    calls = []
    for command, args in requests():
        packed = sum(n << (32 * i) for i, n in enumerate(args))
        calls.append(f"call_kernel(12'h{command:03x},192'h{packed:048x});")
    bench.write_text(BENCH.replace("/*REQUESTS*/", "\n".join(calls)))
    compiled = subprocess.run(["iverilog", "-g2012", "-I", RTL, "-s", "tb_compact_kernel",
                               "-o", binary, kernel, bench], capture_output=True, text=True, timeout=15)
    assert compiled.returncode == 0, compiled.stderr
    result = subprocess.run(["vvp", binary, *options], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0 and "PASS " in result.stdout, result.stdout[-500:] + result.stderr
    return result.stdout


def test_argument_capture_strobes_all_status_digits_and_overlay(tmp_path):
    trace = simulate(tmp_path, KERNEL)
    groups = re.findall(r"START ([0-9a-f]+)\n(.*?)END ([0-9a-f]+)\n", trace, re.S)
    for (command, args), (code, body, returned) in zip(requests(), groups, strict=True):
        assert int(code, 16) == command
        writes = [tuple(int(n, 16) for n in line.split()[1:]) for line in body.splitlines()]
        if 0x40 <= command <= 0x43:
            data = args[1:] if command == 0x40 else args[:4] + [0]
            opcode = {0x40: args[0] & 255, 0x41: 12, 0x42: 7 + (args[4] & 1), 0x43: 12}[command]
            assert writes == list(zip(range(8, 28, 4), data, [15] * 5)) + [(4, opcode, 15), (40, 1, 15)]
        elif 0x45 <= command <= 0x4E:
            data = bytearray()
            for address, word, strobe in writes:
                if address < 0x400:
                    continue
                index = len(data) + (32 if command == 0x46 else 0)
                shift = 8 * (index % 4)
                assert address == 0x400 + index // 4 * 4 and strobe == 1 << (index % 4)
                assert word == (word & (0xff << shift))
                data.append(word >> shift)
            assert len(data) == (96 if command == 0x46 else 160)
            status = data if command == 0x46 else data[32:128]
            assert status == (f"RAM     1234ABCD/{RAM_BYTES:08X} B HEX "
                              f"FAST    DEADBEEF/{CACHE_BYTES:08X} B HEX "
                              f"FLASH   09876543/{FLASH_BYTES:08X} B HEX ").encode("ascii")
            if command == 0x4A:
                assert data[-32:] == b"CYC 01234567 INST 89ABCDEF CHBGI"
            if command == 0x47 and args[1] == 0:
                assert data[-32:] == b"\0A OPEN LEFT EDIT RIGHT DELETE  "
        elif command == 0x060:
            assert int(returned, 16) == 0x1020304050607080
        elif command in (0x008, *range(0x020, 0x02D), *range(0x050, 0x054)):
            assert int(returned, 16) == 0xFACE1234AABBEEFF


    # Showing the latest notice and then dismissing it must each clear
    # arguments 1..4 even if the previous request left nonzero values.
    tail = trace.rsplit("END ", 1)[-1]
    overlay = [tuple(int(n, 16) for n in row.split()[1:]) for row in tail.splitlines()
               if row.startswith("G ")]
    for i, code in enumerate((7, 0)):
        assert overlay[i * 9:(i + 1) * 9] == [
            (8, code, 15), (12, 0, 15), (16, 0, 15), (20, 0, 15), (24, 0, 15),
            (4, 0x18, 15), (40, 1, 15), (4, 0x16, 15), (40, 1, 15),
        ]


def test_live_counters_busy_flags_and_all_pins_match_reference_cycles(tmp_path):
    # Frozen from the same bench against the pre-compaction 6391e3f kernel.
    # Icarus 13 requires rewriting the four original state enum ternaries
    # as equivalent if/else assignments. Compare the state and every output
    # pin on every active clock, even when a bus transaction is stalled.
    def pins(source):
        trace = simulate(tmp_path, source, "+TRACE", "+LIVE")
        snapshots = [row for row in trace.splitlines() if row.startswith("P ")]
        assert len(snapshots) == 38159
        return hashlib.sha256("\n".join(snapshots).encode()).hexdigest()

    # The totals are rendered as actual text strobes. Reproduce the old
    # trace by changing only its three constants, alongside the 424 KiB PC.
    legacy = tmp_path / "legacy.sv"
    text = KERNEL.read_text()
    for name, kb in (("RAM",96), ("CACHE",4), ("FLASH",200)):
        text = text.replace(f"`SHAMA_{name}_BYTES", f"32'h{kb*1024:08X}")
    legacy.write_text(text)
    assert pins(legacy) == "6659cf27a29e90e010ec48cf13a631bfe7ef6494e5f56df83944d71655082aab"
    assert pins(KERNEL) == "ad4251f94a33266216ae7f2f0aa900336367492d06fb87dd44027fc2d37fed2c"


def test_fixed_text_uses_supported_character_codes():
    # The six-bit column selector distinguishes the blank padding byte
    # from space, punctuation and uppercase letters.
    literals = re.findall(r'"([^"\n]{30,})"', KERNEL.read_text())
    assert literals
    assert all(32 <= ord(ch) <= 63 or 65 <= ord(ch) <= 90 for line in literals for ch in line)
