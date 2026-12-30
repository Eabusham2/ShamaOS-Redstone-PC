"""Compare a 32-bit ALU and optional small registered byte layouts.

No whole CPU placement or world writer is involved. Reuse each mapped
byte circuit at every specified gate budget, including the register pins.
"""
from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    sys.path[:0] = [str(root/"src"), str(root/"tests"), str(root)]

from shamaos.compact_data import compact_data
from shamaos.hardware.partition_planner import Graph
from shamaos.hardware.register_timing import analyze_register_timing
from shamaos.synthesis import synthesize_json
from test_low_profile_wiring import _routed
from tools.measure_cpu_variants import RTL, mapped_metrics


WORD = """
`include "shama_alu_slices.svh"
module trial(input [31:0] a,b, input c, output [32:0] z, output [31:0] lo,hi,bits);
"""
WORD_PATHS = {
    "reference": """
    wire [33:0] total={1'b0,a,1'b1}+{1'b0,b,c};
    assign z=total[33:1];
    assign lo=a&b;
    assign hi=a|b;
    assign bits=a^b;
    """,
    "sliced": "shama_alu_slices alu(a,b,c,z,lo,hi,bits);",
}

BYTE = """
`include "shama_alu_slices.svh"
module test(input clk, input [7:0] a,b, input c, output reg [32:0] q);
reg [7:0] x,y;
reg cin;
wire [8:0] sum;
wire [7:0] u,v,w;
always @(posedge clk) begin
    x<=a; y<=b; cin<=c;
    q<={sum,u,v,w};
end
"""
BYTE_PATHS = {
    "reference": """
wire [9:0] merged = {1'b0,x,1'b1}+{1'b0,y,cin};
assign sum=merged[9:1];
assign u=x&y;
assign v=x|y;
assign w=x^y;
""",
    "sliced": """
wire g,k;
shama_alu_byte section(x,y,cin,sum[7:0],u,v,w,g,k);
shama_carry_join finish(g,k,cin,sum[8]);
""",
}


def _map(folder, top, name, body, yosys):
    source = folder / f"{top}_{name}.sv"
    source.write_text(body+"\nendmodule\n")
    output = synthesize_json([source], top=top, output_json=source.with_suffix(".json"),
                             mapping_mode="abc-data", yosys=yosys)
    return output, json.loads(output.read_bytes())


def _route(graph, budget, native):
    part, chunks = _routed(graph, low=True, budget=budget, domain_budget=2*budget,
                           port_budget=120, dense=True, native=native)
    timing = analyze_register_timing(part.plan, part.placed, period_ticks=8192)
    if timing["registers"] != 50 or not all(timing[key] for key in
            ("complete", "setup_ok", "hold_ok", "clock_period_ok")):
        raise ValueError("incomplete registered byte, incorrect register count or failed timing")
    size = part.bounds.size
    return dict(registers=timing["registers"], occupied_chunks=chunks,
                bounds_xyz=[size.x, size.y, size.z], unique_blocks=part.placed.unique_blocks,
                minimum_period_ticks=timing["minimum_period_ticks"],
                minimum_hold_margin_ticks=timing["minimum_hold_margin_ticks"])


def compare_pins(folder):
    """Run the balanced CPU beside its sliced counterpart on identical clocks."""
    unit, binary = folder/"pair.sv", folder/"pair.vvp"
    cpu = (RTL/"shama_cpu.sv").read_text()
    unit.write_text(cpu.replace("module shama_cpu (", "module previous_cpu (", 1) +
                    '\n`define SHAMA_CPU_SLICED\n`include "shama_cpu.sv"\n')
    command = ["iverilog", "-g2012", "-I", RTL, "-DSHAMA_FLASH_OS", "-DSHAMA_CPU_BALANCED",
               "-DSHAMA_PRIVATE_STACKS", "-DSHAMA_COMPACT_ARITHMETIC", "-s", "compare_machines",
               "-o", binary, RTL/"shama_flash_params.svh", RTL/"sha256_compress.sv", unit,
               RTL.parent/"tests/rtl/compare_cpu.sv"]
    built = subprocess.run(command, capture_output=True, text=True, timeout=30)
    if built.returncode:
        raise RuntimeError(built.stderr[-1500:])
    pair = subprocess.run(["vvp", binary], capture_output=True, text=True, timeout=240)
    if pair.returncode or "CPU matched 100000 clocks" not in pair.stdout:
        raise RuntimeError(pair.stdout + pair.stderr)
    return pair.stdout.splitlines()[0]


def measure(folder, *, yosys="yosys", budgets=(), native=False):
    results = {}
    for name in WORD_PATHS:
        _, full = _map(folder, "trial", name, WORD+WORD_PATHS[name], yosys)
        data = results[name] = dict(word=mapped_metrics(full["modules"]["trial"]))
        if budgets:
            path, byte = _map(folder, "test", name, BYTE+BYTE_PATHS[name], yosys)
            byte["modules"]["test"], _ = compact_data(byte["modules"]["test"], wide=True)
            path.write_text(json.dumps(byte))
            graph = Graph.read(path, "test")
            data["registered_byte"] = {budget: _route(graph, budget, native) for budget in budgets}
    return dict(results=results, native_layout=native,
                scope="Combinational 32-bit gate costs and optional isolated routed byte. "
                      "No whole-machine timing, clock qualification or Minecraft world.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--yosys", default="yosys")
    parser.add_argument("--native", action="store_true", help="enable gate mirroring and chain order")
    parser.add_argument("--budget", type=int, action="append", help="route both byte circuits at this leaf size")
    parser.add_argument("--report", type=Path)
    parser.add_argument("--pins", action="store_true", help="also compare 100,000 balanced CPU clocks")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="shama-alu-") as directory:
        report = measure(Path(directory), yosys=args.yosys, budgets=args.budget or (), native=args.native)
        if args.pins:
            report["pin_comparison"] = compare_pins(Path(directory))
    result = json.dumps(report, indent=2)+"\n"
    if args.report:
        args.report.write_text(result)
    else:
        print(result, end="")
