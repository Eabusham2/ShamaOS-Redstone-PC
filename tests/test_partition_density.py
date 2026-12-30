"""Small mapped graphs only. No production placement, synthesis or world I/O."""
import json
from pathlib import Path
from random import Random

import pytest

from shamaos.hardware.bounded_facade import audit_egress, place_with_egress
from shamaos.hardware.partition_cuts import _tree_bank_count
from shamaos.hardware.partition_density import _incidence, _profile, choose_tree
from shamaos.hardware.partition_placement import (
    _literal_states, audit_placement, balance_partition_clocks,
)
from shamaos.hardware.partition_planner import Graph, PlanningError, audit_plan, build_plan


def _read(tmp_path, cells, ports):
    path = tmp_path / "mapped.json"
    path.write_text(json.dumps({"modules": {"fixture": {"cells": cells, "ports": ports}}}))
    return Graph.read(path, "fixture")


def _pipeline():
    path = Path(__file__).resolve().parents[1] / "experiments/partition_placement"
    return Graph.read(path / "raised_exports/evidence/pipeline-mapped.json", "pipeline")


def _lanes(lanes=32, depth=13):
    # Overlapping two-input cones between registers. Cell names deliberately
    # carry no information about which cones can share a local signal.
    rng = Random(392)
    cells, outputs = {}, []
    for lane in range(lanes):
        previous = 10 + lane
        for level in range(depth):
            out = 10 + lanes + lane * depth + level
            if level in (0, depth - 1):
                gate = {"type": "$_DFF_P_", "connections": {"C": [2], "D": [previous], "Q": [out]}}
            else:
                adjacent = 10 + lanes + ((lane - 1) % lanes) * depth + level - 1
                gate = {"type": "$_AND_", "connections": {"A": [previous], "B": [adjacent], "Y": [out]}}
            cells[str(rng.random())] = gate
            previous = out
        outputs.append(previous)
    return cells, {
        "clk": {"direction": "input", "bits": [2]},
        "d": {"direction": "input", "bits": list(range(10, 10 + lanes))},
        "q": {"direction": "output", "bits": outputs},
    }


def _checked_cost(graph, plan):
    assert audit_plan(graph, plan)["status"] == "passed"
    tree = plan["clusters"], plan["entity_leaf"], plan["root_cluster"]
    cost = _profile(tree, *_incidence(graph), True)
    loads = [sum(parent["terminal_counts"]) for parent in plan["prefix_allocation"]["parents"]]
    assert cost.links == plan["summary"]["signal_tree_links"]
    assert cost.terminals == sum(loads)
    assert cost.peak == max(loads, default=0)
    return cost


def test_connected_groups_reduce_hierarchy_wiring_under_same_budgets(tmp_path):
    cells, ports = _lanes()
    graph = _read(tmp_path, cells, ports)
    options = dict(cell_budget=64, boundary_budget=128, domain_budget=128, arity=4,
                   ports_at_root=True, port_budget=120, facade=True,
                   shared_prefix_budget=4096, prefix_banks=None)
    before = build_plan(graph, **options)
    after = build_plan(graph, **options, dense_groups=True)
    old, new = _checked_cost(graph, before), _checked_cost(graph, after)
    assert new.links * 100 <= old.links * 65
    assert new.terminals * 100 <= old.terminals * 65
    assert new.peak <= old.peak and new.depth < old.depth
    assert before["budgets"] == after["budgets"]
    for name in ("native_cells", "original_port_bits", "original_signal_endpoints_sha256",
                 "original_sink_uses", "clock_leaf_uses"):
        assert before["summary"][name] == after["summary"][name]
    assert after["summary"]["clock_leaf_uses"] == 64
    for node in after["clusters"]:
        if node["port_ids"]:
            assert not node["cell_ids"] and node["parent"] == after["root_cluster"]
    shuffled = _read(tmp_path, dict(reversed(cells.items())), dict(reversed(ports.items())))
    again = build_plan(shuffled, **options, dense_groups=True)
    assert {k: v for k, v in again.items() if k != "source"} == {
        k: v for k, v in after.items() if k != "source"}
    brief = build_plan(graph, **options, dense_groups=True, retain_signals=False)
    assert not brief["signals"] and brief["clusters"] == after["clusters"]
    assert brief["summary"]["signal_tree_links"] == new.links
    after["signals"][0]["sinks"].pop()
    with pytest.raises(PlanningError):
        audit_plan(graph, after)


@pytest.mark.parametrize("root_ports,cell_budget", [(True, 1), (False, 2)])
def test_pipeline_uses_less_actual_wiring_and_keeps_both_clock_leaves(root_ports, cell_budget):
    graph = _pipeline()
    measures = []
    for dense in (False, True):
        plan = build_plan(graph, cell_budget=cell_budget, domain_budget=128, ports_at_root=root_ports,
                          port_budget=120 if root_ports else None, facade=True,
                          shared_prefix_budget=4096, prefix_banks=None, dense_groups=dense)
        _checked_cost(graph, plan)
        if dense and not root_ports:
            assert any(node["port_ids"] and node["cell_ids"] for node in plan["clusters"])
        placed = place_with_egress(graph, plan, surface_y=-61, maximum_y=285,
                                   compact_routes=True, local_data_tracks=True)
        assert audit_placement(graph, plan, placed)["native_sink_uses"] == 7
        assert audit_egress(graph, placed)["original_port_bits"] == 6
        clock, = balance_partition_clocks(plan, placed).values()
        assert clock["clock_leaves"] == 2
        blocks = _literal_states(placed.iter_placements())
        chunks = {(p.x // 16, p.z // 16) for p in blocks}
        measures.append((len(blocks), len(chunks), clock["balanced_repeater_delay"]))
    old, new = measures
    assert new[0] < old[0] and new[1] < old[1] and new[2] <= old[2]


@pytest.mark.parametrize("banks", [1, None])
def test_shorter_tree_does_not_require_an_extra_bank(banks):
    graph = _pipeline()
    options = dict(cell_budget=1, domain_budget=8, ports_at_root=True, port_budget=120,
                   facade=True, prefix_banks=banks)
    original = build_plan(graph, **options, shared_prefix_budget=20)
    for dense in (True, False):
        assert build_plan(graph, **options, dense_groups=dense, shared_prefix_budget=20) == original
    roomy = build_plan(graph, **options, dense_groups=True, shared_prefix_budget=24)
    assert roomy["summary"]["hierarchy_depth"] < original["summary"]["hierarchy_depth"]
    assert audit_plan(graph, roomy)["status"] == "passed"


@pytest.mark.parametrize("limit,before,after", [(8, 3, 4), (9, 3, 3)])
def test_multibank_selection_respects_indivisible_graph_and_facade_domains(limit, before, after):
    graph = _pipeline()
    options = dict(cell_budget=1, boundary_budget=128, domain_budget=8, arity=4,
                   ports_at_root=True, port_budget=120, facade=True)

    def tree(dense):
        plan = build_plan(graph, **options, dense_groups=dense)
        return plan["clusters"], plan["entity_leaf"], plan["root_cluster"]

    original, shorter = tree(False), tree(True)
    for layout, count in ((original, before), (shorter, after)):
        assert _tree_bank_count(graph, layout, domain_budget=8, limit=limit,
                                facade=True, banks=None) == count
    for banks in (None, before):
        chosen = choose_tree(graph, original, **options, shared_prefix_budget=limit, prefix_banks=banks)
        assert chosen == (original if after > before else shorter)


@pytest.mark.parametrize("ports_only,cells_only", [(True, False), (False, True), (False, False)])
def test_boundary_counts_for_aliases_tied_inputs_and_constants(tmp_path, ports_only, cells_only):
    cells, ports = {}, {}
    if not ports_only:
        for i in range(17):
            value = 9 + i if i else "1"
            cells[str(i)] = {"type": "$_AND_", "connections": {
                "A": [value], "B": [value], "Y": [10 + i]}}
    if not cells_only:
        bits = list(range(100, 117))
        ports = {"a": {"direction": "input", "bits": bits},
                 "b": {"direction": "output", "bits": bits + bits + ["0"]}}
    graph = _read(tmp_path, cells, ports)
    for at_root in (True, False):
        plan = build_plan(graph, cell_budget=3, boundary_budget=3, domain_budget=5, arity=2,
                          facade=True, shared_prefix_budget=4096, prefix_banks=None,
                          dense_groups=True, ports_at_root=at_root)
        _checked_cost(graph, plan)
        assert plan["summary"]["maximum_leaf_boundary"] <= 3
        assert plan["summary"]["original_sink_uses"] == (0 if ports_only else 32) + (0 if cells_only else 34)


def test_grouping_requires_explicit_boolean():
    with pytest.raises(PlanningError, match="dense_groups"):
        build_plan(_pipeline(), dense_groups=1)


@pytest.mark.parametrize("width,depth", [(6,3),(8,13),(32,13),(64,9)])
def test_inline_ports_keep_drivers_and_respect_clocks_and_cut_budgets(tmp_path, width, depth):
    graph = _read(tmp_path,*_lanes(width,depth))
    opts = dict(cell_budget=64,boundary_budget=128,domain_budget=128,arity=4,ports_at_root=True,
                port_budget=120,facade=True,shared_prefix_budget=4096,prefix_banks=None,dense_groups=True)
    separate = build_plan(graph,**opts)
    merged = build_plan(graph,**opts,inline_ports=True)
    old,new = _checked_cost(graph,separate),_checked_cost(graph,merged)
    assert new.links<=old.links and new.terminals<=old.terminals and new.depth<=old.depth
    assert separate["budgets"]==merged["budgets"]
    for k in ("native_cells","original_signal_endpoints_sha256","original_sink_uses",
              "clock_leaf_uses","original_port_bits"):
        assert separate["summary"][k]==merged["summary"][k]
    if width*depth<=64:
        assert new.links==new.terminals==new.depth==0
        placed = place_with_egress(graph,merged,compact_routes=True,local_data_tracks=True)
        assert audit_egress(graph,placed)["original_port_bits"]==2*width+1
        clock, = balance_partition_clocks(merged,placed).values()
        assert clock["clock_leaves"]==2*width
        assert audit_placement(graph,merged,placed)["native_sink_uses"]==merged["summary"]["original_sink_uses"]
        assert len(_literal_states(placed.iter_placements()))==placed.unique_blocks
    else:
        for signal in merged["signals"]:
            for term in (signal["source"],*signal["sinks"]):
                if term["entity"]>=graph.cell_count:
                    lid = merged["entity_leaf"][term["entity"]]
                    if merged["clusters"][lid]["cell_ids"]:
                        assert not signal["boundary_links"]
    with pytest.raises(ValueError,match="inline ports"):
        build_plan(graph,**opts,inline_ports=1)

@pytest.mark.parametrize("width,depth,limit", [(4,5,4), (8,9,16), (24,13,64)])
def test_spare_root_positions_keep_logic_next_to_its_outputs(tmp_path,monkeypatch,width,depth,limit):
    from shamaos.hardware import partition_density as density

    graph = _read(tmp_path, *_lanes(width,depth))
    opts = dict(cell_budget=limit, boundary_budget=128, domain_budget=128, arity=4,
                ports_at_root=True, port_budget=120, facade=True, shared_prefix_budget=4096,
                prefix_banks=None, dense_groups=True, inline_ports=True)
    with monkeypatch.context() as ref:
        ref.setattr(density, "_root_subset", lambda *args: None)
        before = build_plan(graph, **opts)
    after = build_plan(graph, **opts)
    old, new = _checked_cost(graph,before), _checked_cost(graph,after)
    assert new.depth == old.depth == 2
    assert new.links <= old.links and new.terminals < old.terminals
    assert after["budgets"] == before["budgets"]
    for key in ("native_cells", "original_port_bits", "original_signal_endpoints_sha256",
                "original_sink_uses", "clock_leaf_uses"):
        assert after["summary"][key] == before["summary"][key]
    nodes = after["clusters"]
    direct = [nodes[i] for i in nodes[after["root_cluster"]]["children"]]
    assert len(direct) == 4
    assert sum(bool(n["cell_ids"]) for n in direct) == 2
    assert sum(len(n["children"]) for n in direct) == 3


def test_root_pair_cost_counts_each_shared_signal_once():
    from collections import Counter
    from shamaos.hardware.partition_density import _root_subset

    # Two neighbouring groups share two nets. Each also drives a port
    # outside the group. The other pair shares only one net.
    coverage = [Counter(bits) for bits in ((0,1,2),(3,4),(0,1,5),(3,6))]
    clusters = [dict(port_ids=[n]) for n in range(4)]
    population = [2]*7
    assert _root_subset([0,1,2,3],clusters,coverage,population,4) == (0,2)
    # A root with enough slots already must not introduce another level.
    assert _root_subset([0,1,2],clusters,coverage,population,4) is None
    assert _root_subset([0,1,2,3],clusters,coverage,population,5) is None
    # When all signals stay inside the full batch it is strictly cheaper.
    private = [Counter(bits) for bits in ((0,1),(1,2),(2,3),(3,0))]
    assert _root_subset([0,1,2,3],clusters,private,population,4) is None

def test_direct_bus_policy_reserves_one_landing_only_for_dense_physical_ports():
    from collections import Counter
    from shamaos.hardware.partition_density import _root_subset

    coverage = [Counter(bits) for bits in ((0,1),(0,1,2,3,4),(1,5),(2,6))]
    clusters = [dict(port_ids=[n]*4) for n in range(4)]
    assert _root_subset([0,1,2,3],clusters,coverage,[2,3,2,2,2,2,2],4,True) == (0,2,3)
    with pytest.raises(PlanningError, match="direct bus"):
        build_plan(_pipeline(),direct_bus=True)
    with pytest.raises(PlanningError, match="direct bus"):
        build_plan(_pipeline(),direct_bus=1)


@pytest.mark.parametrize("lanes,budget", [(4,16),(8,32),(16,64),(32,32)])
def test_local_moves_shorten_paths_and_preserve_full_endpoint_inventory(tmp_path,lanes,budget):
    cells, ports = _lanes(lanes)
    graph = _read(tmp_path,cells,ports)
    options = dict(cell_budget=budget,boundary_budget=128,domain_budget=128,arity=4,
                   ports_at_root=True,port_budget=120,facade=True,inline_ports=True,dense_groups=True,
                   shared_prefix_budget=4096,prefix_banks=None)
    original = build_plan(graph,**options)
    improved = build_plan(graph,**options,localize=True)
    a, b = (_checked_cost(graph,plan) for plan in (original,improved))
    assert b.links < a.links and b.terminals < a.terminals and b.peak <= a.peak
    assert b.depth == a.depth
    for field in ("native_cells","original_port_bits","original_signal_endpoints_sha256",
                  "clock_leaf_uses","original_sink_uses"):
        assert original["summary"][field]==improved["summary"][field]
    assert all(a["port_ids"]==b["port_ids"] for a,b in zip(original["clusters"],improved["clusters"],strict=True))
    reverse = _read(tmp_path,dict(reversed(cells.items())),dict(reversed(ports.items())))
    assert build_plan(reverse,**options,localize=True)["summary"]==improved["summary"]
    with pytest.raises(PlanningError,match="locality"):
        build_plan(graph,localize=True)
