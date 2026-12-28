"""Prove simultaneous counter wrap, snapshot, publication and readback."""
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


RTL = Path(__file__).resolve().parents[1] / "rtl"


def test_activity_and_usage_banks_preserve_every_word(tmp_path):
    yosys = shutil.which("yosys", path=str(Path(sys.executable).parent)) or shutil.which("yosys")
    if not yosys:
        pytest.skip("Yosys SAT required")
    source = (RTL / "shama_flash_bus.svh").read_text()

    def section(start, after):
        pos = source.index(start)
        return source[pos:source.index(after, pos)]

    counters = section("wire sample_total", "// All selects")
    replies = section("for (genvar b=0;b<32;b++) begin : bus_reply", "// Preserve the real")
    meters = section("wire [3:0] publish", "// One-shot requests")
    # Start from arbitrary state, including 0xffffffff in any subset of
    # banks. Every activity source, acknowledge and selector is independent.
    logic = """
module verify(input core_clk,rst,halted,debug_stall,sha_busy,gpu_busy,
              input is_input,cpu_mem_ready,cpu_mem_we,state_store,
              input [31:0] cpu_mem_addr,cpu_mem_wdata,
              input is_cache,is_ram,flash_selected,is_gpu,lifecycle_read,status_read,
              input [31:0] cache_req_rdata,ram_req_rdata,flash_req_rdata,gpu_mmio_rdata,
              input [3:0] status_word,output mismatch);
    logic [31:0] debug_lifecycle,debug_cache_used,debug_ram_used,debug_flash_used;
    wire [31:0] cpu_mem_rdata;
""" + counters + replies + meters + """
    wire [127:0] current = {live[3],live[2],live[1],live[0]};
    wire [95:0] previous = {sampled[2],sampled[1],sampled[0]};
    reg [127:0] expected_ticks, expected_meters;
    reg [95:0] expected_sample;
    wire snap = is_input && cpu_mem_addr[11:0]==64 && cpu_mem_ready && !cpu_mem_we;
    always @(posedge core_clk) begin
        expected_ticks <= rst ? 0 : {live[3]+32'd1, live[2]+gpu_busy, live[1]+sha_busy,
                                     live[0]+(!halted && !debug_stall)};
        expected_sample <= rst ? 0 : (snap ? current[95:0] : previous);
        expected_meters <= rst ? 0 : {debug_lifecycle,debug_cache_used,debug_ram_used,debug_flash_used};
        if (!rst && state_store) case (cpu_mem_addr[4:0])
            4: expected_meters[31:0] <= cpu_mem_wdata;
            12: expected_meters[63:32] <= cpu_mem_wdata;
            16: expected_meters[95:64] <= cpu_mem_wdata;
            20: expected_meters[127:96] <= cpu_mem_wdata;
        endcase
    end
    reg [31:0] mmio;
    always @* begin
        mmio = 0;
        if (is_input) case (cpu_mem_addr[11:0])
            64: mmio = live[3];
            52: mmio = sampled[0];
            56: mmio = sampled[1];
            60: mmio = sampled[2];
        endcase
    end
    wire [31:0] expected_response = (is_cache ? cache_req_rdata : 0)
        | (is_ram ? ram_req_rdata : 0) | (flash_selected ? flash_req_rdata : 0)
        | (is_gpu ? gpu_mmio_rdata : 0) | (lifecycle_read ? debug_lifecycle : 0)
        | (status_read ? {28'd0,status_word} : 0) | mmio;
    assign mismatch = current!=expected_ticks || previous!=expected_sample ||
        {debug_lifecycle,debug_cache_used,debug_ram_used,debug_flash_used}!=expected_meters ||
        cpu_mem_rdata!=expected_response;
endmodule
"""
    (tmp_path / "proof.sv").write_text((RTL / "shama_native_cells.svh").read_text() + "\n" + logic)
    script = ("read_verilog -sv -nosynthesis proof.sv; prep -top verify -flatten; "
              "memory_map; opt; sat -seq 2 -prove-skip 1 -verify -prove mismatch 0")
    result = subprocess.run([str(Path(yosys).resolve()), "-p", script], cwd=tmp_path,
                            text=True, capture_output=True, timeout=30)
    assert result.returncode == 0 and "SUCCESS" in result.stdout, result.stdout[-1200:] + result.stderr[-500:]
