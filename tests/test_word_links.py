"""Prove compact memory address and read-bus selection against byte semantics."""
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]
RTL = ROOT / "rtl"


def test_all_bus_addresses_byte_lanes_and_wait_states(tmp_path):
    yosys = shutil.which("yosys", path=str(Path(sys.executable).parent)) or shutil.which("yosys")
    if not yosys:
        pytest.skip("Yosys SAT required")
    bus = (RTL/"shama_flash_bus.svh").read_text()
    combo = bus[:bus.index("// Preserve the real remote STEP")]
    state = bus[bus.index("wire finished_store"):bus.index("// Share write and hold")]
    soc = (RTL/"shama_soc.sv").read_text()
    constants = soc[soc.index("    localparam [31:0]"):soc.index("    logic rst, core_clk;")]
    proof = PROOF.replace("// constants", constants).replace("// bus", combo).replace("// state", state)
    # Read all addresses in an arbitrary pre-edge register state. Counter
    # transitions and snapshots have a separate induction check.
    (tmp_path/"verify.sv").write_text((RTL/"shama_native_cells.svh").read_text()+"\n"+proof)
    command = ("read_verilog -sv -nosynthesis verify.sv; prep -top verify -flatten; memory_map; opt; "
               "sat -seq 1 -verify -prove mismatch 0 -show-inputs -show-outputs")
    for name in ("shama_boot_params.svh", "shama_flash_params.svh"):
        shutil.copyfile(RTL/name, tmp_path/name)
    p = subprocess.run([yosys, "-p", command], cwd=tmp_path, timeout=45, capture_output=True, text=True)
    assert p.returncode == 0 and "SUCCESS" in p.stdout, p.stdout[-1500:] + p.stderr[-800:]


PROOF = r"""
`include "shama_boot_params.svh"
`include "shama_flash_params.svh"
module verify(
 input core_clk, rst, debug_stall, halted, sha_busy, gpu_busy,
 input supervisor, cpu_mem_valid, shutdown_ready, cpu_mem_we, flash_write_protected,
 input [2:0] bus_owner, input [31:0] cpu_mem_addr, cpu_mem_wdata, debug_lifecycle,
 input [3:0] cpu_mem_wstrb,
 input flash_notice, gpu_capacity_fault, shutdown_pending, power_switch,
 input gpu_mmio_ready, ram_req_ready, cache_req_ready, flash_req_ready,
 input [31:0] gpu_mmio_rdata, ram_req_rdata, cache_req_rdata, flash_req_rdata,
 output mismatch);
 // constants
 wire raw_flash_write_blocked, cpu_mem_ready;
 wire [31:0] cpu_mem_rdata;
 wire cache_req_valid, ram_req_valid, flash_req_valid, gpu_mmio_valid;
 wire cache_req_we, ram_req_we, flash_req_we, gpu_mmio_we;
 wire [31:0] cache_req_addr, ram_req_addr, flash_req_addr;
 wire [11:0] gpu_mmio_addr;
 wire [31:0] cache_req_wdata, ram_req_wdata, flash_req_wdata, gpu_mmio_wdata;
 wire [3:0] cache_req_wstrb, ram_req_wstrb, flash_req_wstrb, gpu_mmio_wstrb;
 // bus
 // state
 wire [31:0] a = cpu_mem_addr, f = a - FLASH_BASE;
 wire active = cpu_mem_valid && !shutdown_ready;
 wire cache = a < `SHAMA_CACHE_BYTES;
 wire backing = supervisor && a >= 'h20000 && a < 'h20000 + `SHAMA_CACHE_BYTES;
 wire ram = (!cache && a < `SHAMA_RAM_BYTES) || backing;
 wire mirror = supervisor && a < `SHAMA_CACHE_BYTES && a[1:0]==0 && cpu_mem_we && cpu_mem_wstrb==4'b1111;
 wire flash = a >= FLASH_BASE && a < FLASH_BASE + `SHAMA_FLASH_BYTES;
 wire kernel = supervisor && a >= 'h40000 && a < 'h50000;
 wire gpu = a >= GPU_BASE && a <= GPU_END;
 wire private_range = (f>=`SHAMA_OS_FLASH && f<`SHAMA_OS_FLASH+`SHAMA_OS_BYTES) ||
                      (f>=`SHAMA_BUNDLE_FLASH_OFFSET && f<`SHAMA_BUNDLE_FLASH_OFFSET+`SHAMA_BUNDLE_BYTES);
 wire blocked = active && flash && cpu_mem_we && !bus_owner[0] &&
        (private_range || (!supervisor && (flash_write_protected || f<`SHAMA_BUNDLE_FLASH_OFFSET)));
 wire [31:0] ram_byte = backing ? a-'h20000 : a;
 wire [31:0] flash_byte = kernel ? a-'h40000+`SHAMA_OS_FLASH : f;
 wire ready = active && (cache ? (cache_req_ready && (!mirror || ram_req_ready)) : ram ? ram_req_ready :
     (kernel || flash) ? (blocked || flash_req_ready) : gpu ? gpu_mmio_ready : 1'b1);
 wire [31:0] data = cache ? cache_req_rdata : ram ? ram_req_rdata :
     (kernel || flash) ? flash_req_rdata : gpu ? gpu_mmio_rdata :
     a==INPUT_BASE+16 ? debug_lifecycle : a==INPUT_BASE+40 ?
     {28'd0, flash_notice, gpu_capacity_fault, shutdown_pending, power_switch} :
     a==INPUT_BASE+52 ? sampled[0] : a==INPUT_BASE+56 ? sampled[1] :
     a==INPUT_BASE+60 ? sampled[2] : a==INPUT_BASE+64 ? live[3] : 0;
 wire committed = ready && supervisor && cpu_mem_we && (&cpu_mem_wstrb);
 assign mismatch =
     (cache_req_valid != (active && cache)) || (ram_req_valid != (active && (ram || mirror))) ||
     (flash_req_valid != (active && (flash || kernel) && !blocked)) ||
     (gpu_mmio_valid != (active && gpu)) || raw_flash_write_blocked != blocked ||
     (cache_req_valid && {19'd0,cache_req_addr[12:2]} != a[31:2]) ||
     (ram_req_valid && {15'd0,ram_req_addr[16:2]} != ram_byte[31:2]) ||
     (flash_req_valid && {14'd0,flash_req_addr[17:2]} != flash_byte[31:2]) ||
     (gpu_mmio_valid && gpu_mmio_addr != a-GPU_BASE) ||
     {gpu_mmio_we,cache_req_we,ram_req_we,flash_req_we} != {{3{cpu_mem_we}},cpu_mem_we && !kernel} ||
     {cache_req_wstrb,ram_req_wstrb,flash_req_wstrb,gpu_mmio_wstrb} != {4{cpu_mem_wstrb}} ||
     {cache_req_wdata,ram_req_wdata,flash_req_wdata,gpu_mmio_wdata} != {4{cpu_mem_wdata}} ||
     cpu_mem_ready != ready || cpu_mem_rdata != data ||
     control != (committed && a==INPUT_BASE+36) ||
     state_store != (committed && a>='h2100 && a<'h2120);
endmodule
"""
