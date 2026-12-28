"""Prove the native register selectors and counter word boundaries."""
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from test_cpu_core_area import OPS, _extract


RTL = Path(__file__).resolve().parents[1] / "rtl"


def _prove_native(tmp_path, source, *, clocked=False):
    yosys = shutil.which("yosys", path=str(Path(sys.executable).parent)) or shutil.which("yosys")
    if not yosys:
        pytest.skip("Yosys required for native CPU selector proofs")
    # Use the actual gate truth tables and require the structural branch
    # before flattening. Synthesis normally preserves those cells as boxes.
    shutil.copyfile(RTL / "shama_native_cells.svh", tmp_path / "shama_native_cells.svh")
    (tmp_path / "verify.sv").write_text('`include "shama_native_cells.svh"\n' + source)
    steps = "-seq 2 -prove-skip 1" if clocked else ""
    script = (
        "read_verilog -sv -nosynthesis verify.sv; "
        "hierarchy -check -top verify; select -assert-any verify/t:AO22; "
        "prep -top verify -flatten; memory_map; opt; "
        f"sat {steps} -verify -prove mismatch 0 -show-inputs -show-outputs"
    )
    p = subprocess.run([str(Path(yosys).resolve()), "-p", script], cwd=tmp_path,
                       text=True, capture_output=True, timeout=45)
    assert p.returncode == 0 and "SUCCESS" in p.stdout, p.stdout[-1400:] + p.stderr[-900:]


def test_native_read_pairs_and_single_last_register(tmp_path):
    reads = _extract("    wire [3:0] third_read", "    function automatic logic [31:0] bswap32")
    _prove_native(tmp_path, """
module verify(input [31:0] ir, input [479:0] data, output mismatch);
""" + OPS + """
    wire [7:0] opcode = ir[31:24];
    wire [3:0] ra = ir[19:16], rb = ir[15:12], rd = ir[23:20];
    wire [31:0] regs [0:15];
    for (genvar n=1; n<16; n++) assign regs[n] = data[32*(n-1)+:32];
    wire [31:0] ra_value, rb_value, rd_value;
""" + reads + """
    wire [511:0] bank = {data, 32'd0};
    wire [3:0] third = opcode==8'h70 || opcode==8'h71 || opcode==8'h65 ? ir[3:0] : rd;
    assign mismatch = ra_value!=bank[32*ra+:32] || rb_value!=bank[32*rb+:32] ||
                      rd_value!=bank[32*third+:32];
endmodule
""")


def test_counter_wrap_and_snapshot_use_preincrement_words(tmp_path):
    # Leave all registers unconstrained at the first step. This checks
    # every possible low and high word, including simultaneous overflow.
    counters = _extract("    wire count_cycle =", "    // These instructions are mutually exclusive.")
    _prove_native(tmp_path, """
module verify(input clk, rst, external_hold, external_jump_valid, input [5:0] state,
              input [31:0] ir, input [63:0] time_counter, output mismatch);
""" + OPS + """
    localparam [5:0] S_EXEC = 2;
    wire [7:0] opcode = ir[31:24];
""" + counters + """
    reg [63:0] cycles, retired;
    reg [31:0] upper_cycles, upper_retired, upper_time;
    wire run = !external_hold && !external_jump_valid;
    wire execute = run && state==S_EXEC;
    always @(posedge clk) begin
        cycles <= rst ? 0 : cycle_counter + run;
        retired <= rst ? 0 : retired_counter + execute;
        upper_cycles <= rst ? 0 : (execute && opcode==8'h65 && ir[11:0]==0) ?
                                   cycle_counter[63:32] : cycle_snapshot_hi;
        upper_retired <= rst ? 0 : (execute && opcode==8'h65 && ir[11:0]==1) ?
                                    retired_counter[63:32] : retired_snapshot_hi;
        upper_time <= rst ? 0 : (execute && (opcode==8'h64 || (opcode==8'h65 && ir[11:0]==4))) ?
                                 time_counter[63:32] : time_snapshot_hi;
    end
    assign mismatch = {cycles,retired,upper_cycles,upper_retired,upper_time} !=
                      {cycle_counter,retired_counter,cycle_snapshot_hi,retired_snapshot_hi,time_snapshot_hi};
endmodule
""", clocked=True)
