"""Rebuild paired registered datapaths with identical ABC maps in one checkout.

Only small test circuits are generated. No computer partition, OS, or world
is placed. A short list of names can be passed for a quick local comparison.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

if __package__:
    from .measure_logic_area import DATAPATHS, measure_datapath, density
else:
    from measure_logic_area import DATAPATHS, measure_datapath, density

from shamaos.hardware.local_router import ClockCapacityError
from shamaos.hardware.partition_placement import PlacementError
from shamaos.optimization import Cost
from shamaos.placement_restart import locality_changes_map


def _cost(row):
    return Cost(row["occupied_chunks"],row["x"],row["z"],(("step",row["minimum_period_ticks"]),),
                row["unique_blocks"],row["wire_and_port_blocks"])


def compare_one(name, directory, tool, *, probe=None):
    text = f"module {name} {DATAPATHS[name]}\nendmodule\n"
    source = directory/(name+".sv")
    mapped = directory/(name+".json")
    source.write_text(text)
    density.synthesize_json([source], top=name, output_json=mapped, mapping_mode="abc-data", yosys=tool)
    original = mapped.read_bytes()
    cells = json.loads(original)["modules"][name]["cells"]
    expected = sum(density.normalize_cell_type(cell["type"]) == "DFF" for cell in cells.values())
    if not expected:
        raise ValueError("an unregistered example cannot qualify clock timing")
    options = dict(density._variants("u_cpu"))["dense"]
    profiles = {"dense":options, "local":dict(options, native_layout=True, port_budget=80)}
    if locality_changes_map(mapped,name,port_budget=80):
        profiles["localized"] = dict(profiles["local"],localize=True)
    samples = {}
    for mode, settings in profiles.items():
        try:
            row = measure_datapath(mapped, name, directory/name/mode, settings=settings, probe=probe,
                align_with=None if mode=="dense" else (ref.width,ref.depth))
        except (PlacementError, ClockCapacityError) as error:
            if mode == "dense":
                raise
            samples[mode] = {"rejected":str(error)}
            continue
        if row["registers"] != expected or mapped.read_bytes() != original:
            raise ValueError("register inventory or mapped circuit changed during comparison")
        cost = _cost(row)
        if not samples:
            ref = cost
        losses = cost.regressions(ref)
        if cost.wires > ref.wires:
            losses.append("wire_and_port_blocks")
        if cost.blocks > ref.blocks:
            losses.append("unique_blocks")
        if losses:
            row["rejected"] = ", ".join(losses)
        samples[mode] = row
    best = min((k for k,row in samples.items() if "rejected" not in row),
               key=lambda k:_cost(samples[k]).rank(ref))
    # Use only the structural cells for the map ID. Verilog source paths
    # in ABC attributes contain the random, disposable workspace name.
    structure = {n:{k:c[k] for k in ("type","connections")} for n,c in cells.items()}
    ident = sha256(json.dumps(structure,sort_keys=True).encode()).hexdigest()
    return dict(selected=best, samples=samples, rtl_sha256=sha256(text.encode()).hexdigest(),
                map_sha256=ident, registers=expected, mapped_cells=len(cells))


def compare(names, yosys="yosys", *, engine=False):
    tool = density._tool(yosys)
    results = {}
    probe = None
    if engine:
        if __package__:
            from .check_registered_datapath import check as probe
        else:
            from check_registered_datapath import check as probe
    with TemporaryDirectory(prefix="shama-tiers-") as tmp:
        for name in names:
            item = compare_one(name, Path(tmp), tool["path"], probe=probe)
            results[name] = item
            before = item["samples"]["dense"]
            after = item["samples"][item["selected"]]
            print(name, item["selected"], before["occupied_chunks"], after["occupied_chunks"],
                  before["minimum_period_ticks"], after["minimum_period_ticks"], file=sys.stderr, flush=True)
    return summarize(results, tool["version"], engine=engine)


def summarize(results, version, *, engine):
    """Check the evidence from each paired circuit before combining totals."""
    probes = []
    if not results:
        raise ValueError("no registered circuits to compare")
    for name,item in results.items():
        text = f"module {name} {DATAPATHS[name]}\nendmodule\n"
        if item["rtl_sha256"] != sha256(text.encode()).hexdigest():
            raise ValueError("the measured circuit definition changed")
        if engine:
            pair = [row["electrical_probe"] for row in item["samples"].values()]
            if (set(item["samples"]) not in ({"dense","local"},{"dense","local","localized"})
                    or len({p["vectors_sha256"] for p in pair})!=1
                    or any(p["settled"] is not True or p["backend"]!="interpreted" for p in pair)):
                raise ValueError("the paired electrical traces do not use one complete stimulus")
            probes.extend(pair)
    if probes and len({p["revision"] for p in probes}) != 1:
        raise ValueError("inconsistent simulator versions")
    fields = ("occupied_chunks","unused_chunks","unique_blocks","wire_and_port_blocks",
              "gate_and_register_blocks","registers","minimum_period_ticks")
    totals = {label:{f:sum(item["samples"][item["selected"] if label=="selected" else "dense"][f]
                           for item in results.values()) for f in fields} for label in ("dense","selected")}
    return dict(scope="Isolated registered logic. Period sums compare examples only. No extrapolation to the PC.",
                yosys=version, examples=results, totals=totals, full_machine_placed=False,
                circuit_checks=len(probes),vector_checks=sum(row["vectors"] for row in probes),
                engine_scope="Stable outputs and clocked data with extended phases. Minimum periods are static.",
                local_engine_checked=engine,runtime_verified=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--yosys", default="yosys")
    parser.add_argument("--engine", action="store_true", help="also exercise every placed datapath in MCHPRS")
    parser.add_argument("examples", nargs="*", help="defaults to all registered datapaths")
    args = parser.parse_args()
    if set(args.examples)-set(DATAPATHS):
        parser.error("unknown example")
    result = compare(args.examples or DATAPATHS, args.yosys,engine=args.engine)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(result, sort_keys=True, indent=2)+"\n")
