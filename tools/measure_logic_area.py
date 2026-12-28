"""Route the very same ten small registered circuits with two local source trees.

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


def _route(tree, folder, label):
    # Import measure_density and shamaos from the same checkout, including
    # when this tool runs from an editable installation of the newer tree.
    run = subprocess.run([sys.executable, "-B", "-c", """
from pathlib import Path
import json, sys
sys.path[:0] = [str(Path.cwd() / sub) for sub in ("tools", "src")]
from measure_density import measure, period_for
folder, label, period, *names = sys.argv[1:]
if period_for("u_cpu") != int(period):
    raise ValueError("reference clock period differs")
folder = Path(folder)
rows = {n: measure(folder/(n+".json"), n, folder/label/n, "dense") for n in names}
print(json.dumps(rows))
""", str(folder), label, str(density.period_for("u_cpu")), *EXAMPLES],
        cwd=tree, check=True, text=True, stdout=subprocess.PIPE)
    return json.loads(run.stdout)


def compare(baseline_tree, yosys):
    tool = density._tool(yosys)
    current = Path(__file__).resolve().parents[1]
    rows = {}
    with TemporaryDirectory(prefix="shama-layout-") as tmp:
        folder = Path(tmp).resolve()
        fingerprints = {}
        for name, body in EXAMPLES.items():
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
            results = _route(tree, folder, label)
            for name, row in rows.items():
                measured = results[name]
                if measured["registers"] != row["kinds"]["DFF"]:
                    raise ValueError(f"register count changed for {name} in {label}")
                row[label] = measured
            if any(sha256(p.read_bytes()).digest() != d for p, d in fingerprints.items()):
                raise ValueError(f"mapped bytes changed during {label} routing")
    return dict(scope="Same ABC data maps, dense placement, isolated registers and logic",
                full_machine_measured=False, in_game_verified=False,
                period_ticks=density.period_for("u_cpu"), tool=tool["version"], examples=rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-tree", required=True, type=Path)
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--yosys", default="yosys")
    args = parser.parse_args()
    report = compare(args.baseline_tree.resolve(), args.yosys)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2, sort_keys=True)+"\n")
    for name, row in report["examples"].items():
        old, new = row["before"], row["after"]
        print(f'{name:12s} chunks {old["occupied_chunks"]:3d} -> {new["occupied_chunks"]:3d}'
              f'    minimum ticks {old["minimum_period_ticks"]:3d} -> {new["minimum_period_ticks"]:3d}')


if __name__ == "__main__":
    main()
