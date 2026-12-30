"""Measure the streaming CPU SHA circuit and two small registered paths.

The grouping fixture starts at the five incoming words of T1 and exposes
the low four sum lanes and their four adjacent carry lanes. The selector
fixture exposes four consecutive big-sigma-1 outputs and their twelve
source bits. Both compare the actual RTL with matching registers.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    sys.path[:0] = [str(root/"src"), str(root/"tests"), str(root)]

from shamaos.compact_data import compact_data
from shamaos.hardware.partition_planner import Graph
from shamaos.hardware.register_timing import analyze_register_timing
from shamaos.sha256 import IV
from shamaos.synthesis import synthesize_json
from test_low_profile_wiring import _routed
from tools.measure_cpu_variants import RTL, mapped_metrics


def _cut(text, first, stop):
    start = text.index(first)
    return text[start:text.index(stop, start)]


def _grouping(text, local):
    function = _cut(text, "    function automatic [63:0] carry_pair", "    // While consuming W[t]")
    tree = _cut(text, "        wire [31:0] s0,c0,s1,c1,s2,c2;", "        wire [31:0] sum_a,")
    return """
module local_sum(input clk,input [3:0] w,k,h,choice,parity,output reg [7:0] result);
    reg [3:0] a,b,c,d,e;
    wire [31:0] w_word=a,k_word=b,rh=c,choose=d,sigma_e=e;
""" + f"    localparam LOCAL_LANES = {local};\n" + function + tree + """
    always @(posedge clk) begin
        a<=w; b<=k; c<=h; d<=choice; e<=parity;
        result<={s2[3:0],c2[4:1]};
    end
endmodule
"""


def _selector(text, local):
    sigma = _cut(text, "    function automatic logic [31:0] bsig1", "    function automatic logic [31:0] ssig0")
    return """
`include "sha256_compress.sv"
module local_sum(input clk,manual,input [11:0] x,y,output reg [15:0] result);
    reg [11:0] a,b;
    reg u;
    wire [31:0] left={3'd0,a[11:8],10'd0,a[7:4],1'b0,a[3:0],6'd0};
    wire [31:0] right={3'd0,b[11:8],10'd0,b[7:4],1'b0,b[3:0],6'd0};
    wire [31:0] selected;
""" + sigma + f"    sha256_source_word #(.LOCAL_PORTS({local})) pick(u,left,right,selected);\n" + """
    wire [31:0] rotated=bsig1(selected);
    always @(posedge clk) begin
        a<=x; b<=y; u<=manual;
        result<={selected[28:25],selected[14:11],selected[9:6],rotated[3:0]};
    end
endmodule
"""


def _map(work, source, yosys):
    unit = work / "local_sum.sv"
    unit.write_text(source)
    path = synthesize_json([unit], top="local_sum", output_json=work/"local_sum.json",
                           mapping_mode="abc-data", yosys=yosys)
    return path, json.loads(path.read_bytes())


def _registered(work, source, yosys, registers):
    path, data = _map(work, source, yosys)
    data["modules"]["local_sum"], _ = compact_data(data["modules"]["local_sum"], wide=True)
    path.write_text(json.dumps(data))
    graph = Graph.read(path, "local_sum")
    part, chunks = _routed(graph, low=True, budget=64, domain_budget=128, port_budget=120,
                           dense=True, native=True)
    timing = analyze_register_timing(part.plan, part.placed, period_ticks=8192)
    if timing["registers"] != registers or not all(timing[key] for key in
            ("complete", "setup_ok", "hold_ok", "clock_period_ok")):
        raise ValueError("registered SHA path did not pass timing and state checks")
    size = part.bounds.size
    return dict(registers=registers, occupied_chunks=chunks, bounds_xyz=[size.x, size.y, size.z],
                unique_blocks=part.placed.unique_blocks, minimum_period_ticks=timing["minimum_period_ticks"],
                minimum_hold_margin_ticks=timing["minimum_hold_margin_ticks"])


def measure(work, yosys="yosys", *, route=False):
    text = (RTL/"sha256_compress.sv").read_text()
    ports = _cut(text.split("module sha256_datapath #(", 1)[1], ") (", ");")[3:]
    init = "".join(f"{n:08x}" for n in IV)
    result = {}
    for name, lanes, ports_local in (("reference", 0, 0), ("grouped", 1, 0), ("both", 1, 1)):
        wrapper = ('`include "sha256_compress.sv"\nmodule local_sum(' + ports + ');\n'
                   f"sha256_datapath #(.CPU_STREAM(1),.INITIAL(256'h{init}),"
                   f".LOCAL_LANES({lanes}),.LOCAL_PORTS({ports_local})) core(.*);\nendmodule\n")
        _, data = _map(work, wrapper, yosys)
        result[name] = mapped_metrics(data["modules"]["local_sum"])
    report = dict(source_sha256=sha256(text.encode()).hexdigest(), streaming_engine=result,
                  scope="Gate-only engine estimates and optional registered subcircuits. "
                        "No CPU placement, whole-machine timing or world generation.")
    if route:
        for name, function, registers in (("carry_group", _grouping, 28), ("selector", _selector, 41)):
            report[name] = {key: _registered(work, function(text, local), yosys, registers)
                            for local, key in enumerate(("reference", "alternative"))}
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--route", action="store_true")
    parser.add_argument("--yosys", default="yosys")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="shama-round-") as directory:
        results = measure(Path(directory), args.yosys, route=args.route)
    output = json.dumps(results, indent=2) + "\n"
    if args.report:
        args.report.write_text(output)
    else:
        print(output, end="")
