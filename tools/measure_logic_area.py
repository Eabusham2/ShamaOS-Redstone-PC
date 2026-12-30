"""Route matching registered circuits with two local source trees.

Supply an unpacked, trusted reference checkout with --baseline-tree. Each
circuit passes through ABC once. Both placers read the same mapped bytes.
The two processes keep the placement code and its source receipts separate.
No component of the computer or world file is generated.
"""
from __future__ import annotations

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

if __package__:
    from . import measure_density as density
else:
    import measure_density as density


EXAMPLES = {
    **density.REGISTERED,
    "add8": """(input clk,input [7:0] a,b, output reg [8:0]q);
 reg [7:0] x,y;
 always @(posedge clk) begin x<=a;y<=b;q<=x+y;end""",
    "combined8": """(input clk,input [7:0] a,b,output reg [7:0]q);
 reg [7:0] x,y;
 always @(posedge clk) begin x<=a;y<=b;q<=(x^y)&((x|y)>>1);end""",
    "xor16": """(input clk,input [15:0] a,b,output reg [15:0]q);
 reg [15:0]x,y;
 always @(posedge clk) begin x<=a;y<=b;q<=x^y;end""",
    "select16": """(input clk,input s,input [15:0] a,b,output reg [15:0]q);
 reg [15:0] x,y;
 reg choose;
 always @(posedge clk) begin x<=a;y<=b;choose<=s;q<=choose?x:y;end""",
    "enable32": """(input clk,e,input [31:0] a,output reg [31:0]q);
 always @(posedge clk) if (e) q<=a;""",
}



# These examples use the same 32-bit widths as the CPU, digest words and
# VRAM. Keep each registered boundary so ABC cannot delete its input pins.
def _datapaths():
    examples = {n:EXAMPLES[n] for n in ("add8","combined8","xor16","select16","enable32")}
    examples.update({
        "sel16": """(input clk,input [1:0] sel,input [15:0] a,b,c,d,output reg [15:0] q);
 reg [15:0] x,y,z,t;reg [1:0] s;
 always @(posedge clk)begin x<=a;y<=b;z<=c;t<=d;s<=sel;q<=s[1]?(s[0]?x:y):(s[0]?z:t);end""",
        "maj16": """(input clk, input [15:0] a,b,c, output reg [15:0] q);
 reg [15:0] x,y,z;
 always @(posedge clk)begin x<=a;y<=b;z<=c;q<=(x&y)|((x|y)&z);end""",
    })
    for width in (16,32):
        bus = f"[{width-1}:0]"
        amount = f"[{width.bit_length()-2}:0]"
        examples[f"add{width}"] = f"""(input clk,input {bus} a,b, output reg [{width}:0] q);
 reg {bus} x,y;
 always @(posedge clk) begin x<=a;y<=b;q<=x+y;end"""
        examples[f"shift{width}"] = f"""(input clk,input {bus} a,input {amount} n,output reg {bus} q);
 reg {bus} x;reg {amount} y;
 always @(posedge clk)begin x<=a;y<=n;q<=x>>y;end"""
        examples[f"pixel{width}"] = f"""(input clk, input {bus} old_word, data_in, mask, output reg {bus} q);
 reg {bus} x,y,s;
 always @(posedge clk) begin x<=old_word;y<=data_in;s<=mask;q<=(x&~s)|(y&s);end"""
    return examples


DATAPATHS = _datapaths()


class _CellFootprint(density.ChunkFootprint):
    """Track the XZ union of literal gates separately from ports and wires."""

    def __init__(self):
        super().__init__()
        self.cells = set()
        self.positions = set()

    def add_tile(self, tile, offset=None):
        from shamaos.model import Vec3
        if offset is None:
            offset = Vec3(0,0,0)
        super().add_tile(tile,offset)
        physical = tile.physical
        for name, base in physical.cell_origins.items():
            template = physical.cell_template(name)
            start = base.offset(offset.x,offset.y,offset.z)
            for placed in template.emitter(start, name):
                p = placed.pos
                self.positions.add(p)
                self.cells.add((p.x//16,p.z//16))

    def key_rows(self, area):
        """One character per chunk, from north to south and west to east."""
        def symbol(x,z):
            mask = self.regions.get((x//32,z//32),0)
            used = mask & (1 << (32*(z%32)+x%32))
            if (x,z) in self.cells:
                if not used:
                    raise ValueError("native cell lies outside its routed footprint")
                return "G"
            return "W" if used else "."
        return ["".join(symbol(x,z) for x in range(area["chunk_x_min"],area["chunk_x_max"]+1))
                for z in range(area["chunk_z_min"],area["chunk_z_max"]+1)]


def measure_datapath(path, name, workspace, *, settings=None, probe=None, align_with=None):
    """Report leftover columns without counting overlapping wiring twice."""
    period = density.period_for("u_cpu")
    options = dict(density._variants("u_cpu"))["dense"] if settings is None else dict(settings)
    pins = density.place_component(path,name,workspace,maximum_y=287,packed_geometry=True,**options)
    part = density.seal_placement(**pins,cache=workspace/"index",reuse_geometry=True,period_ticks=period)
    try:
        timing = part.register_timing()
        if not all(timing.get(k) for k in ("complete","setup_ok","hold_ok","clock_period_ok")):
            raise ValueError(f"incomplete routed timing for {name}")
        phase = {}
        if align_with is not None:
            from shamaos.chunk_phases import Phases, best_offset
            shifts = Phases()
            part.add_footprint(shifts)
            summary = shifts.summary(part.bounds)
            offset = best_offset(summary,max_size=align_with)
            phase = dict(initial=list(summary[0]),translation=[offset.x,offset.z],tried=len(summary),
                         literal_dimensions=[part.bounds.size.x,part.bounds.size.z])
            part = part.translated(offset)
        mask = _CellFootprint()
        part.add_footprint(mask)
        area = mask.report()
        x,z = area["chunk_width"],area["chunk_depth"]
        occupied = area["occupied_horizontal_chunks"]
        native = len(mask.positions)
        if native != part.native_cell_counts()["literal_unique_cell_blocks"]:
            raise ValueError("a gate or register was lost or overlapped")
        if not 0 < len(mask.cells) <= occupied <= x*z or native > part.circuit_blocks:
            raise ValueError("invalid gate or wire inventory")
        # Historical reports stored just the longest synchronous data
        # interval. A new selectable implementation must also respect the
        # minimum high/low time of the underlying master/slave registers.
        minimum = timing["minimum_period_ticks"]
        details = {}
        if phase:
            if (occupied,x,z)!=summary[(offset.x%16)+16*(offset.z%16)]:
                raise ValueError("translated register circuit did not reproduce its phase measurement")
            details["alignment"] = phase
        if settings is not None:
            details["data_path_ticks"] = minimum
            minimum = max(minimum,timing["minimum_clock_period_ticks"])
        if probe is not None:
            details["electrical_probe"] = probe(name,part,timing)
        return dict(x=x,z=z,height_blocks=part.bounds.size.y,occupied_chunks=occupied,
                    gate_and_register_chunks=len(mask.cells), chunk_rows=mask.key_rows(area),
                    wire_and_port_only_chunks=occupied-len(mask.cells),unused_chunks=x*z-occupied,
                    unique_blocks=part.circuit_blocks,gate_and_register_blocks=native,
                    wire_and_port_blocks=part.circuit_blocks-native,registers=timing["registers"],
                    minimum_period_ticks=minimum,**details,
                    minimum_hold_margin_ticks=timing["minimum_hold_margin_ticks"])
    finally:
        part.close()


def _route(tree, folder, label, examples):
    # Use one reader on both datapaths but load the actual placer from
    # each checkout, even with the newer tree installed as editable.
    scripts = Path(__file__).resolve().parent if examples is DATAPATHS else tree/"tools"
    run = subprocess.run([sys.executable, "-B", "-c", """
from pathlib import Path
import json, sys
scripts, detailed, folder, label, period, *names = sys.argv[1:]
sys.path[:0] = [str(Path.cwd()/"src"), scripts]
import shamaos
from measure_density import measure, period_for
if not Path(shamaos.__file__).resolve().is_relative_to((Path.cwd()/"src").resolve()):
    raise ValueError("the requested placement checkout is not on the import path")
if period_for("u_cpu") != int(period):
    raise ValueError("reference clock period differs")
folder = Path(folder)
if detailed == "yes":
    from measure_logic_area import measure_datapath
    rows = {n: measure_datapath(folder/(n+".json"), n, folder/label/n) for n in names}
else:
    rows = {n: measure(folder/(n+".json"), n, folder/label/n, "dense") for n in names}
print(json.dumps(rows))
""", str(scripts), "yes" if examples is DATAPATHS else "no", str(folder), label,
                             str(density.period_for("u_cpu")), *examples],
        cwd=tree, check=True, text=True, stdout=subprocess.PIPE)
    return json.loads(run.stdout)


def compare(baseline_tree, yosys, examples=EXAMPLES):
    tool = density._tool(yosys)
    current = Path(__file__).resolve().parents[1]
    rows = {}
    with TemporaryDirectory(prefix="shama-layout-") as tmp:
        folder = Path(tmp).resolve()
        fingerprints = {}
        for name, body in examples.items():
            src, out = folder/(name+".sv"), folder/(name+".json")
            src.write_text(f"module {name} {body}\nendmodule\n")
            density.synthesize_json([src], top=name, output_json=out, mapping_mode="abc-data",
                                    yosys=tool["path"])
            data = out.read_bytes()
            fingerprints[out] = sha256(data).digest()
            cells = json.loads(data)["modules"][name]["cells"]
            kinds = Counter(density.normalize_cell_type(c["type"]) for c in cells.values())
            rows[name] = dict(rtl_sha256=sha256(src.read_bytes()).hexdigest(), kinds=dict(kinds))
        for label, tree in (("before", baseline_tree), ("after", current)):
            results = _route(tree, folder, label, examples)
            for name, row in rows.items():
                measured = results[name]
                if measured["registers"] != row["kinds"]["DFF"]:
                    raise ValueError(f"register count changed for {name} in {label}")
                row[label] = measured
            if any(sha256(p.read_bytes()).digest() != d for p, d in fingerprints.items()):
                raise ValueError(f"mapped bytes changed during {label} routing")
    return dict(scope="Same ABC data maps, dense placement, isolated registers and logic",
                full_machine_measured=False, in_game_verified=False,
                **({"chunk_key":{"G":"gate or register, possibly with wiring",
                                 "W":"only connecting wires, ports and their supports",
                                 ".":"no blocks in this circuit"}} if examples is DATAPATHS else {}),
                period_ticks=density.period_for("u_cpu"), tool=tool["version"], examples=rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-tree", required=True, type=Path)
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--yosys", default="yosys")
    parser.add_argument("--datapaths", action="store_true", help="Include wide shifts, register selection, and masked raster writes")
    args = parser.parse_args()
    report = compare(args.baseline_tree.resolve(), args.yosys, DATAPATHS if args.datapaths else EXAMPLES)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2, sort_keys=True)+"\n")
    for name, row in report["examples"].items():
        old, new = row["before"], row["after"]
        print(f'{name:12s} chunks {old["occupied_chunks"]:3d} -> {new["occupied_chunks"]:3d}'
              f'    minimum ticks {old["minimum_period_ticks"]:3d} -> {new["minimum_period_ticks"]:3d}')


if __name__ == "__main__":
    main()
