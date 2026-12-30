"""Compare CPU control equations with a shared instruction decoder."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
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


FETCH = ("extended", "stream", "memory", "branch", "jump")
CONTROLS = FETCH + (
    "is_store", "select_third", "read_unary", "test_pair", "bump", "offset_alu",
    "register_pair", "subtract", "with_carry", "shift_left", "rotation", "shift_one",
    "shift_signed", "use_or", "use_and", "use_xor", "invert_result", "use_sum",
    "use_shift", "use_pop", "choose_op", "majority_op", "big0_op", "big1_op",
    "small0_op", "small1_op", "read_pmc_word", "write_flags", "scalar",
)
EXECUTE = ("extended", "memory", *CONTROLS[len(FETCH):])


def distributed():
    """Collect the reference terms directly from the unmodified CPU branches."""
    code = (RTL/"shama_cpu.sv").read_text()

    def span(first, stop):
        start = code.index(first)
        return code[start:code.index(stop, start)]

    def term(first):
        return span(first, ";")+";\n"

    terms = span("    localparam [7:0]", "    typedef enum")
    for name in ("needs_ext", "stream_op", "memory_op"):
        terms += span(f"    function automatic logic {name}(", "    endfunction")+"    endfunction\n"
    for name in ("is_store", "select_third", "read_unary", "test_pair", "bump",
                 "offset_alu", "register_pair", "shift_left", "rotation", "move_op",
                 "use_or", "use_and", "use_xor", "invert_result", "use_sum", "use_shift",
                 "use_pop", "choose_op", "big0_op", "small0_op", "read_pmc_word"):
        match = re.search(rf"^    wire {name}\s*=\s*[^;]+;", code, re.M)
        if not match:
            raise ValueError(f"missing CPU control {name}")
        terms += match.group()+"\n"
    terms += """
    wire extended=needs_ext(opcode),stream=stream_op(opcode),memory=memory_op(opcode);
    wire [7:0] predict_op=opcode;
    wire compare_op=0, pop_ready=0;
    wire shift_one=opcode==OP_RSH1,shift_signed=opcode==OP_SAR;
"""
    terms += term("    wire predict_branch =").replace("predict_branch", "branch")
    terms += term("    wire predict_jump =").replace("predict_jump", "jump")
    terms += term("    wire alu_subtract = compare_op || opcode").replace("alu_subtract", "subtract")
    terms += "    wire with_carry = "+span("    wire alu_carry_in=(opcode", "?").split("=", 1)[1]+";\n"
    terms += "    wire "+term("write_zn = (use_or").replace("write_zn", "write_flags")
    terms += "    wire "+term("scalar_op = use_or").replace("scalar_op", "scalar")
    return terms


def matrix():
    return ("    wire "+",".join(CONTROLS)+";\n    shama_control_pla controls(.opcode,"+
            ",".join("."+name for name in CONTROLS)+");\n")


def probe(name, *, pla, registered=False, execute=False):
    if execute and not registered:
        raise ValueError("execution probes require registered endpoints")
    signals = EXECUTE if execute else FETCH if registered else CONTROLS
    outputs = "    wire ["+str(len(signals)-1)+":0] active={"+",".join(signals)+"};\n"
    if registered:
        head = (f"module {name}(input clk,input [7:0] op,output reg [{len(signals)-1}:0] selected);\n"
                "    reg [7:0] opcode;\n")
        tail = "    always @(posedge clk) begin opcode<=op; selected<=active; end\n"
    else:
        head = f"module {name}(input [7:0] opcode,output [{len(signals)-1}:0] selected);\n"
        tail = "    assign selected=active;\n"
    return head + (matrix() if pla else distributed()) + outputs + tail + "endmodule\n"


def measure(work, *, yosys="yosys", route=False):
    result = {}
    for label, pla in (("distributed", False), ("grouped", True)):
        data = result[label] = {}
        paths = ("all_controls", "registered_fetch", "registered_execute") if route else ("all_controls",)
        for key in paths:
            registered = key != "all_controls"
            execute = key == "registered_execute"
            source = work/"controls.sv"
            source.write_text('`include "shama_control_pla.svh"\n'+
                              probe("decoder", pla=pla, registered=registered, execute=execute))
            path = synthesize_json([source], top="decoder", output_json=work/"map.json",
                                   mapping_mode="abc-data", yosys=yosys)
            net = json.loads(path.read_bytes())
            if not registered:
                data["all_controls"] = mapped_metrics(net["modules"]["decoder"])
                continue
            net["modules"]["decoder"], _ = compact_data(net["modules"]["decoder"], wide=True)
            path.write_text(json.dumps(net))
            part, chunks = _routed(Graph.read(path, "decoder"), low=True, budget=96, dense=True,
                                   domain_budget=128, port_budget=120, native=True)
            timing = analyze_register_timing(part.plan, part.placed, period_ticks=8192)
            expected = 8 + len(EXECUTE if execute else FETCH)
            if timing["registers"] != expected or not all(timing[check] for check in
                    ("complete", "setup_ok", "hold_ok", "clock_period_ok")):
                raise ValueError(f"{key} controls lost a register or failed timing")
            size = part.bounds.size
            data[key] = dict(registers=timing["registers"], occupied_chunks=chunks,
                bounds_xyz=[size.x, size.y, size.z], unique_blocks=part.placed.unique_blocks,
                minimum_period_ticks=timing["minimum_period_ticks"],
                minimum_hold_margin_ticks=timing["minimum_hold_margin_ticks"])
    return dict(architecture=result, outputs=len(CONTROLS),
                scope="34 combinational controls and optional registered fetch and execute circuits. "
                      "No full CPU placement or Minecraft world.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--route", action="store_true")
    parser.add_argument("--yosys", default="yosys")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="shama-pla-") as directory:
        result = measure(Path(directory), yosys=args.yosys, route=args.route)
    payload = json.dumps(result, indent=2)+"\n"
    if args.report:
        args.report.write_text(payload)
    else:
        print(payload, end="")
