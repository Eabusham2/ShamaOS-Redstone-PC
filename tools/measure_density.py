"""Compare small identical RTL functions through both data mappers and the real placer.

No SoC sources, production maps, world writer or game engine are used. Each
routed fixture is a standalone register bank, never a part of a saved PC.
"""
from __future__ import annotations

import argparse
from collections import Counter
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from shamaos.bounded_checkpoint import seal_placement
from shamaos.component_build import place_component
from shamaos.hardware.logic import normalize_cell_type
from shamaos.hardware.register_timing import _GATE
from shamaos.machine_build import _tool, _variants
from shamaos.machine_timing import period_for
from shamaos.placement_footprint import ChunkFootprint
from shamaos.synthesis import synthesize_json


MAPPING_ONLY = {
    "add32": "(input [31:0] a,b, output [32:0] q); assign q = a+b;",
    "xor32": "(input [31:0] a,b, output [31:0] q); assign q = a^b;",
    "select32": "(input s, input [31:0] a,b, output [31:0] q); assign q = s ? b : a;",
    "four_to_one8": """(input [7:0] a,b,c,d, input [1:0] op,output [7:0] q);
        assign q = op[1] ? (op[0]?a:b) : (op[0]?~c:~d);""",
}
REGISTERED = {
    "add4": """(input clk, input [3:0] a,b, output reg [4:0] q);
        reg [3:0] x,y;
        always @(posedge clk) begin x<=a; y<=b; q<=x+y; end""",
    "xor8": """(input clk, input [7:0] a,b, output reg [7:0] q);
        reg [7:0] x,y;
        always @(posedge clk) begin x<=a; y<=b; q<=x^y; end""",
    "select8": """(input clk, input s, input [7:0] a,b, output reg [7:0] q);
        reg [7:0] x,y;
        reg choose;
        always @(posedge clk) begin x<=a; y<=b; choose<=s; q<=choose?x:y; end""",
    "enable8": """(input clk,e, input [7:0] a, output reg [7:0] q);
        always @(posedge clk) if (e) q<=a;""",
    "combined4": """(input clk, input [3:0] a,b, output reg [3:0] q);
        reg [3:0] x,y;
        always @(posedge clk) begin x<=a; y<=b; q<=(x^y)&((x|y)>>1); end""",
}


def measure(path, top, workspace, profile, *, reserve_bytes=8 << 30):
    options = dict(_variants("u_cpu"))[profile]
    pins = place_component(path, top, workspace, maximum_y=287, packed_geometry=True,
                           reserve_bytes=reserve_bytes, **options)
    part = seal_placement(**pins, cache=workspace/"index", reuse_geometry=True,
                          period_ticks=period_for("u_cpu"))
    try:
        timing = part.register_timing()
        if not all(timing.get(k) for k in ("complete", "setup_ok", "hold_ok", "clock_period_ok")):
            raise ValueError(f"incomplete timing for {top} in {profile}")
        mask = ChunkFootprint()
        part.add_footprint(mask)
        area = mask.report()
        return dict(x=area["chunk_width"], z=area["chunk_depth"], height_blocks=part.bounds.size.y,
                    occupied_chunks=area["occupied_horizontal_chunks"], unique_blocks=part.circuit_blocks,
                    registers=timing["registers"], minimum_period_ticks=timing["minimum_period_ticks"],
                    minimum_hold_margin_ticks=timing["minimum_hold_margin_ticks"])
    finally:
        part.close()


def _tag_metrics(module):
    cells = tuple(module["cells"].values())
    drivers, loads = {}, Counter()
    for cell in cells:
        kind = normalize_cell_type(cell["type"])
        for pin, bits in cell["connections"].items():
            for bit in bits:
                if type(bit) is not int:
                    continue
                if pin in ("Q","Y"):
                    drivers[bit] = cell
                elif kind != "DFF" or pin != "C":
                    loads[bit] += 1

    @lru_cache(None)
    def delay(bit):
        if bit not in drivers:
            return 0
        cell = drivers[bit]
        kind = normalize_cell_type(cell["type"])
        if kind == "DFF":
            return 0
        return _GATE[kind] + max(delay(b) for p,bits in cell["connections"].items()
                                 if p!="Y" for b in bits)
    registers = [c for c in cells if normalize_cell_type(c["type"]) == "DFF"]
    return dict(cells=len(cells), registers=len(registers), data_input_loads=sum(loads.values()),
                largest_data_fanout=max(loads.values()),
                longest_logic_ticks=max(delay(c["connections"]["D"][0]) for c in registers))


def _queue_tags(root, tool):
    """Isolate the 129th command bit, including its final pop register."""
    gpu = (ROOT/"rtl/shama_gpu.sv").read_text()
    first = gpu.index("    localparam integer TAG_GROUPS")
    current = gpu[first:gpu.index("`else", first)]
    old = """
        always_ff @(posedge clk) begin
            if(!rst && push_event && mmio_ready) queue_tags[q_tail]<=submitted[128];
            if(rst) current<=0;
            else if(pop_event) current<=queue_tags[q_head];
        end"""
    new = current + """
        always_ff @(posedge clk)
            if(rst) current<=0;
            else if(pop_event) current<=read_tag;"""
    results = {}
    for name, logic, mode in (("indexed", old, "abc"), ("grouped", new, "abc-data")):
        source = root/(name+".sv")
        source.write_text("""`include "shama_native_cells.svh"
        module tag_bit(input clk,rst,push_event,mmio_ready,queue_start_read,pop_event,
            input [7:0] q_head,q_tail, input [128:0] submitted, output reg current);
            localparam QUEUE_DEPTH=256;
            logic [QUEUE_DEPTH-1:0] queue_tags;
        """+logic+"\nendmodule\n")
        output = synthesize_json([source], top="tag_bit", output_json=source.with_suffix(".json"),
            yosys=tool["path"], mapping_mode=mode)
        results[name] = _tag_metrics(json.loads(output.read_bytes())["modules"]["tag_bit"])
    return results


def compare(yosys):
    tool = _tool(yosys)
    records = {}
    with tempfile.TemporaryDirectory(prefix="shama-small-gates-") as directory:
        root = Path(directory)
        tags = _queue_tags(root, tool)
        for top, body in {**MAPPING_ONLY, **REGISTERED}.items():
            source = root/(top+".sv")
            source.write_text(f"module {top} {body}\nendmodule\n")
            record = records[top] = dict(rtl_sha256=sha256(source.read_bytes()).hexdigest())
            for mode in ("abc", "abc-data"):
                output = root/(top+"-"+mode+".json")
                synthesize_json([source], top=top, output_json=output, yosys=tool["path"], mapping_mode=mode)
                module = json.loads(output.read_bytes())["modules"][top]
                cells = list(module["cells"].values())
                row = record[mode] = dict(cells=len(cells), pins=sum(len(c["connections"]) for c in cells),
                    kinds=dict(Counter(normalize_cell_type(c["type"]) for c in cells)))
                if top in REGISTERED:
                    profiles = ("compact","dense") if mode == "abc" else ("dense",)
                    for profile in profiles:
                        row[profile] = measure(output, top, root/f"{top}-{mode}-{profile}", profile)
            if top in REGISTERED and len({record[m][p]["registers"] for m,p in
                    (("abc","compact"),("abc","dense"),("abc-data","dense"))}) != 1:
                raise ValueError("registered comparison changed the storage count")
    return dict(scope="Small isolated gate maps and routed register fixtures only",
                full_machine_measured=False, in_game_verified=False, tool=tool["version"],
                period_ticks=period_for("u_cpu"), examples=records, gpu_command_tag=tags)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--yosys", default="yosys")
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    report = compare(args.yosys)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report,indent=2,sort_keys=True)+"\n")
    for name, row in report["examples"].items():
        a,b = row["abc"], row["abc-data"]
        dimensions = (f'  chunks {a["compact"]["occupied_chunks"]} -> {b["dense"]["occupied_chunks"]}'
                      if "dense" in b else "")
        print(f'{name:14s} cells {a["cells"]} -> {b["cells"]}{dimensions}')


if __name__ == "__main__":
    main()
