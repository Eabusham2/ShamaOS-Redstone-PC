"""Compare small identical RTL functions through both data mappers and the real placer.

No SoC sources, production maps, world writer or game engine are used. Each
routed fixture is a standalone register bank, never a part of a saved PC.
"""
from __future__ import annotations

import argparse
from collections import Counter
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


def measure(path, top, workspace, profile):
    options = dict(_variants("u_cpu"))[profile]
    pins = place_component(path, top, workspace, maximum_y=287, packed_geometry=True, **options)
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


def compare(yosys):
    tool = _tool(yosys)
    records = {}
    with tempfile.TemporaryDirectory(prefix="shama-small-gates-") as directory:
        root = Path(directory)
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
                period_ticks=period_for("u_cpu"), examples=records)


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
