"""Audit complete production signal trees before any redstone placement.

Reports mapped gate counts and directed boundary crossings. These are
source and partition counts. Neither quantity is an occupied chunk count.
"""
from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
import gc
import json

from shamaos import machine_build, placement_restart, shell_partition
from shamaos.hardware.partition_density import _incidence, _profile
from shamaos.hardware.partition_planner import Graph, audit_plan
from shamaos.register_links import verify_register_links
from shamaos.hardware.logic import normalize_cell_type, template_for
from shamaos.model import Vec3


ROOT = Path(__file__).resolve().parents[1]


def partition_counts(graph, *, port_budget, localize):
    plan = placement_restart._component_plan(graph,port_budget=port_budget,dense_groups=True,
                                              localize=localize)
    proof = audit_plan(graph,plan)
    if proof["status"]!="passed":
        raise ValueError("incomplete directed tree")
    profile = _profile((plan["clusters"],plan["entity_leaf"],plan["root_cluster"]),
                       *_incidence(graph), True)
    loads = [sum(row["terminal_counts"]) for row in plan["prefix_allocation"]["parents"]]
    s = plan["summary"]
    if (s["signal_tree_links"]!=profile.links or profile.peak!=max(loads,default=0)
            or profile.terminals!=sum(loads)):
        raise ValueError("signal cut inventory differs from the physical plan")
    return dict(links=profile.links, junction_terminals=profile.terminals, peak=profile.peak,
                hierarchy_depth=profile.depth, leaf_clusters=s["leaf_clusters"],
                domains=s["bounded_router_domains"], topology=s["topology_sha256"],
                endpoints=s["original_signal_endpoints_sha256"], sinks=s["original_sink_uses"],
                clocks=s["clock_leaf_uses"])


def compare(path, top, port_budget):
    g = Graph.read(path,top)
    ordinary,local = [partition_counts(g,port_budget=port_budget,localize=n) for n in (False,True)]
    for metric in ("endpoints","sinks","clocks"):
        if ordinary[metric]!=local[metric]:
            raise ValueError("changed signal identity")
    for metric in ("links","junction_terminals","peak","hierarchy_depth"):
        if local[metric]>ordinary[metric]:
            raise ValueError("locality raised native routing demand")
    kinds = Counter(normalize_cell_type(c["cell_type"]) for c in g.entities[:g.cell_count])
    # These counts omit all intervening wiring and later placements.
    blocks = 0
    zero = Vec3(0,0,0)
    for kind,count in kinds.items():
        cell = template_for(kind,narrow=True,packed=True)
        blocks += count*len({block.pos for block in cell.emitter(zero,"probe")})
    return dict(top=top,port_budget=port_budget,native_cells=g.cell_count,
                registers=kinds["DFF"], packed_cell_blocks=blocks, ports=len(g.entities)-g.cell_count,
                ordinary=ordinary,localized=local,
                links_saved=ordinary["links"]-local["links"],
                junction_terminals_saved=ordinary["junction_terminals"]-local["junction_terminals"])


def collect(directory, *, yosys="yosys"):
    directory.mkdir(parents=True,exist_ok=True)
    original = machine_build._sources(ROOT)
    cases, cache = {}, {}
    def progress(stage, **fields):
        if stage=="mapping":
            print(stage,fields["name"],flush=True)
    for name in ("reference","balanced","registers"):
        register = name == "registers"
        parts, path = machine_build.map_machine(ROOT,directory,yosys,reserve_bytes=8<<30,
            progress=progress,balanced=name!="reference",register_bank=register)
        cuts = directory/"tree-cuts"
        cuts.mkdir(exist_ok=True)
        child = cuts/(name+"-logic.json")
        shell = cuts/(name+"-shell.json")
        instances = [item[0] for item in parts]+["u_panel_pulse"]
        extra = shell_partition.partition_shell(path,"shama_soc",instances,shell,child)
        if extra:
            parts.append((extra["instance"],extra["top"],child))
        module = json.loads((shell if extra else path).read_bytes())["modules"]["shama_soc"]
        bank = verify_register_links(module) if register else None
        results = {}
        for key,top,mapped in parts:
            if mapped is None or key=="u_clock_control":
                continue
            compound = mapped.with_suffix(".compounds.json")
            target = compound if name!="reference" and top in machine_build._PROCESSOR_MAPS else mapped
            budget = machine_build._CONTROLLER_GROUPS.get(key,120 if target==compound else 80)
            signature = (machine_build.cp.sha(target),top,budget)
            if signature not in cache:
                print(name,key,flush=True)
                cache[signature] = compare(target,top,budget)
                gc.collect()
            results[key] = cache[signature]
        total = {field:sum(x[field] for x in results.values()) for field in
                 ("native_cells","registers","packed_cell_blocks","links_saved","junction_terminals_saved")}
        total["registers"] += bank["storage_bits"] if bank else 0
        cases[name] = dict(parts=results, totals=total, register_interface=bank,
            wired_shell_macros=len(instances)+int(bool(extra)), extra_logic=bool(extra))
        print(name,total,flush=True)
    if machine_build._sources(ROOT)!=original:
        raise ValueError("RTL changed during graph comparison")
    return dict(scope="Directed graph cuts at the production pin widths. Excludes physical wire distance, clock island, private stores and fixed devices. Register totals include the optional physical bank. Its separate harness is excluded from the tree counts.",
        rtl_source_digest=machine_build._digest(original),yosys=machine_build._tool(yosys)["version"],
        configurations=cases, complete_placement=False,runtime_verified=False)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report",type=Path,required=True)
    parser.add_argument("--maps",type=Path)
    parser.add_argument("--yosys",default="yosys")
    args=parser.parse_args()
    with TemporaryDirectory(prefix="shama-trees-") as tmp:
        report=collect(args.maps or Path(tmp),yosys=args.yosys)
    args.report.parent.mkdir(parents=True,exist_ok=True)
    args.report.write_text(json.dumps(report,indent=2,sort_keys=True)+"\n")
