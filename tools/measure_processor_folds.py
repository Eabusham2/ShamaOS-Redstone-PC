"""Compare two folding passes on identical isolated CPU and GPU ABC data maps.

Only the optional tiny registered examples are placed and routed. The
processor figures exclude interconnect and clock-distribution geometry.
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

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path[:0] = [str(ROOT/"src"), str(ROOT/"tests"), str(ROOT)]

from shamaos.compact_aig import _graph
from shamaos.compact_data import compact_data
from shamaos.hardware.logic import template_for
from shamaos.hardware.partition_planner import Graph
from shamaos.hardware.register_timing import analyze_register_timing
from shamaos.system_build import synthesize_partition
from test_low_profile_wiring import _routed
from tools.measure_cpu_variants import mapped_metrics


def check_boundary(before, after):
    """Independently count all surviving loads, including clocks and constants."""
    def loads(module):
        uses = Counter(bit for p in module["ports"].values() if p["direction"] == "output"
                       for bit in p["bits"])
        for cell in module["cells"].values():
            for pin, bits in cell["connections"].items():
                direction = cell.get("port_directions", {}).get(pin)
                if direction == "input" or (direction is None and pin not in ("Q", "Y")):
                    uses.update(bits)
        return uses

    _, _, private, frozen = _graph(before, data=True)
    old, new = loads(before), loads(after)
    if before["ports"] != after["ports"] or new.keys() - old.keys():
        raise ValueError("changed processor port or extra net")
    for bit, count in old.items():
        if new[bit] != count and not (count == 1 and new[bit] == 0 and private.get(bit)):
            raise ValueError(f"changed load count on {bit}")
    for name, cell in before["cells"].items():
        if name in frozen or "Q" in cell["connections"]:
            if cell != after["cells"].get(name):
                raise ValueError(f"changed protected cell {name}")
    for name, net in before.get("netnames", {}).items():
        if not net.get("hide_name", name.startswith("$")) and net != after["netnames"].get(name):
            raise ValueError(f"lost public name {name}")


def compare_map(original):
    baseline, _ = compact_data(original, wide=True)
    folded, counts = compact_data(original, wide=True, compounds=True)
    check_boundary(baseline, folded)
    before = mapped_metrics(original)
    after = mapped_metrics(original, compounds=True)
    if (before["registers"] != after["registers"] or
            before["folded_cells"]-after["folded_cells"] != counts["compound_removed_cells"] or
            before["max_gate_ticks"] < after["max_gate_ticks"]):
        raise ValueError("gate inventory or delay mismatch")
    return dict(wide=before, compounds=after, receipt=counts)


def registered_example(kind):
    """A small private ABC gate tree between launch and capture registers."""
    cells = {}
    def gate(op, result, *inputs):
        pins = sorted(template_for(op).pins.keys()-{"Y"})
        cell(op, result, dict(zip(pins, inputs, strict=True)))

    def cell(op, result, inputs):
        out = "Q" if op == "DFF" else "Y"
        pins = {key: [bit] for key, bit in inputs.items()}
        pins[out] = [result]
        cells[f"$node{result}"] = dict(type=op, hide_name=1, connections=pins,
            port_directions={p: "output" if p == out else "input" for p in pins})

    width = 4 if kind == "AO22" else 3
    for n in range(width):
        cell("DFF", 10+n, dict(D=3+n, C=2))
    if kind == "CARRY_JOIN":
        gate("ORNOT", 20, 11, 10)
        gate("ORNOT", 22, 12, 20)
    elif kind == "AO22":
        gate("AND", 20, 10, 11)
        gate("AND", 21, 12, 13)
        gate("OR", 22, 20, 21)
    elif kind == "NMUX":
        gate("MUX", 20, 10, 11, 12)
        gate("NOT", 22, 20)
    else:
        raise ValueError("unsupported example")
    cell("DFF", 23, dict(D=22, C=2))
    return dict(ports=dict(clk=dict(direction="input", bits=[2]),
                           data=dict(direction="input", bits=list(range(3, 3+width))),
                           q=dict(direction="output", bits=[23])), cells=cells)


def route_example(work, kind):
    source = registered_example(kind)
    measurements = {}
    for label, compounds in (("wide", False), ("compounds", True)):
        module, _ = compact_data(source, wide=True, compounds=compounds)
        if compounds and module["cells"]["$node22"]["type"] != kind:
            raise ValueError(f"expected a {kind} fold")
        path = work/f"{kind}_{label}.json"
        path.write_text(json.dumps({"modules": {"probe": module}}))
        part, chunks = _routed(Graph.read(path, "probe"), low=True, budget=32,
                               domain_budget=128, port_budget=120, dense=True, native=True)
        timing = analyze_register_timing(part.plan, part.placed, period_ticks=2048)
        if not all(timing[k] for k in ("complete", "setup_ok", "hold_ok", "clock_period_ok")):
            raise ValueError("invalid timing in registered gate probe")
        measurements[label] = dict(cells=len(module["cells"]), registers=timing["registers"],
            occupied_chunks=chunks, unique_blocks=part.placed.unique_blocks,
            minimum_period_ticks=timing["minimum_period_ticks"],
            minimum_hold_margin_ticks=timing["minimum_hold_margin_ticks"])
    return measurements


def run(work, yosys="yosys", *, balanced=False, route=False):
    results = {}
    for top in ("shama_cpu", "shama_gpu"):
        path = work/(top+".json")
        synthesize_partition(ROOT, top, path, yosys=yosys, private_stores=True, balanced=balanced)
        raw = path.read_bytes()
        results[top] = dict(map_sha256=sha256(raw).hexdigest(),
                            **compare_map(json.loads(raw)["modules"][top]))
    report = dict(yosys=subprocess.check_output([yosys, "-V"], text=True).strip(),
                  balanced=balanced, processors=results, mapping="abc-data",
                  scope="Isolated processor maps. Routed measurements cover only registered gate probes.")
    if route:
        report["probes"] = {k: route_example(work, k) for k in ("CARRY_JOIN", "AO22", "NMUX")}
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--balanced", action="store_true")
    parser.add_argument("--route", action="store_true")
    parser.add_argument("--report", type=Path)
    parser.add_argument("--yosys", default="yosys")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="shama-folds-") as directory:
        result = run(Path(directory), args.yosys, balanced=args.balanced, route=args.route)
    output = json.dumps(result, indent=2)+"\n"
    if args.report:
        args.report.write_text(output)
    else:
        print(output, end="")
