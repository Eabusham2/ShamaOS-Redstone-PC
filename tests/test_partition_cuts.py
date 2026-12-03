"""Repartition real native cells and I/O together when a parent cannot route them."""
from collections import Counter
from copy import deepcopy
from pathlib import Path
import sys

import pytest

from shamaos.hardware.bounded_facade import place_with_egress
from shamaos.hardware.partition_cuts import maximum_prefixes
from shamaos.hardware.partition_planner import Graph, PlanningError, audit_plan, build_plan
from test_port_egress_saved_world import check_saved_facade


@pytest.fixture(scope="module")
def graph():
    path = Path(__file__).resolve().parents[1] / "experiments/partition_placement/raised_exports/evidence/pipeline-mapped.json"
    return Graph.read(path, "pipeline")


def make_plan(graph, limit=None):
    return build_plan(graph, cell_budget=3, boundary_budget=8, domain_budget=5, arity=4,
                      shared_prefix_budget=limit, facade=True)


def demand(plan):
    # Count real graph domains and both ends of each ancestor's facade net.
    loads = Counter()
    for domain in plan["routing_domains"]:
        loads[domain["cluster_id"]] += domain["terminal_count"]
    for entity in plan["entities"]:
        if entity["kind"] == "port":
            cluster = plan["entity_leaf"][entity["id"]]
            while (cluster := plan["clusters"][cluster]["parent"]) is not None:
                loads[cluster] += 2
    return max(loads.values())


@pytest.mark.parametrize("limit", [20, 18, 16])
def test_cut_fits_exact_graph_and_facade_prefix_demand(graph, limit):
    plan = make_plan(graph, limit)
    old = make_plan(graph)
    assert old["summary"]["original_signal_endpoints_sha256"] == plan["summary"]["original_signal_endpoints_sha256"]
    assert plan["entities"] == old["entities"] and plan["constants"] == old["constants"]
    assert audit_plan(graph, plan)
    assert demand(old) == 20
    tree = plan["clusters"], plan["entity_leaf"], plan["root_cluster"]
    measured = demand(plan)
    assert measured == maximum_prefixes(graph, tree, facade=True)
    assert measured <= limit
    assert make_plan(graph, limit) == plan
    assert (old == plan) == (limit == 20)
    if limit < 20:
        assert any(c["port_ids"] and c["cell_ids"] for c in plan["clusters"])


def test_cut_still_rejects_impossible_budget_and_missing_native_dependency(graph, monkeypatch):
    with pytest.raises(PlanningError, match="no candidate hierarchy"):
        make_plan(graph, 15)
    monkeypatch.setitem(sys.modules, "kahip", None)
    assert make_plan(graph, 20) == make_plan(graph)
    with pytest.raises(PlanningError, match="install kahip"):
        make_plan(graph, 18)


@pytest.mark.parametrize("fault", ["constant", "clock", "port"])
def test_original_graph_audit_rejects_corruption_in_a_cut_plan(graph, fault):
    plan = deepcopy(make_plan(graph, 18))
    if fault == "constant":
        plan["constants"].pop()
    elif fault == "clock":
        clock = next(s for s in plan["signals"] if any(sink["pin"] == "C" for sink in s["sinks"]))
        clock["sinks"].pop()
    else:
        next(c for c in plan["clusters"] if c["port_ids"])["port_ids"].pop()
    with pytest.raises(PlanningError):
        audit_plan(graph, plan)


@pytest.mark.parametrize("half_period,success", [(512, True), (8, False)])
def test_cut_mixed_io_and_cell_leaves_drive_saved_pipeline(graph, tmp_path, half_period, success):
    plan = make_plan(graph, 18)
    placed = place_with_egress(graph, plan, local_data_tracks=True)
    check_saved_facade((graph, plan, placed), tmp_path, half_period, success)


def test_selected_subtree_matches_complete_placement_before_parent_translation(graph):
    from shamaos.hardware.bounded_facade import place_egress_subtree
    from shamaos.hardware.partition_placement import PlacementError
    from shamaos.model import Vec3

    plan = make_plan(graph, 18)
    placed = place_with_egress(graph, plan, maximum_y=112, balance_clocks=False, local_data_tracks=True)
    for child in placed.children:
        local = place_egress_subtree(graph, plan, child.cluster_id, maximum_y=112, local_data_tracks=True)
        delta = Vec3(child.bounds.min.x - local.bounds.min.x, child.bounds.min.y - local.bounds.min.y,
                     child.bounds.min.z - local.bounds.min.z)
        assert local.translated(delta) == child
    with pytest.raises(PlacementError, match="absent"):
        place_egress_subtree(graph, plan, -1)

def test_automatic_banks_preserve_existing_cut_selection_and_report_whole_domains(graph):
    kwargs = dict(cell_budget=3, boundary_budget=8, domain_budget=5, arity=4, facade=True)
    for limit in (8, 16, 20):
        assert build_plan(graph, **kwargs, shared_prefix_budget=limit, prefix_banks=None) == (
            build_plan(graph, **kwargs, shared_prefix_budget=limit, prefix_banks=2))
    plan = build_plan(graph, **kwargs, shared_prefix_budget=5, prefix_banks=None)
    assert audit_plan(graph, plan)["status"] == "passed"
    allocation = plan["prefix_allocation"]
    assert max(len(row["terminal_counts"]) for row in allocation["parents"]) > 2
    expected_domains = {domain["id"]: domain for domain in plan["routing_domains"]}
    visited = set()
    port_uses = Counter()
    for entity in graph.entities[graph.cell_count:]:
        parent = plan["clusters"][plan["entity_leaf"][entity["id"]]]["parent"]
        while parent is not None:
            port_uses[parent] += 1
            parent = plan["clusters"][parent]["parent"]
    for row in allocation["parents"]:
        cid = row["cluster_id"]
        loads = [0] * len(row["terminal_counts"])
        for bank, domains in enumerate(row["domain_banks"]):
            for domain_id in domains:
                assert domain_id not in visited
                domain = expected_domains[domain_id]
                assert domain["cluster_id"] == cid
                visited.add(domain_id)
                loads[bank] += sum(1 + len(segment["outgoing_clusters"]) for segment in domain["segments"])
        width = kwargs["domain_budget"] // 2
        ports = port_uses[cid]
        assert len(row["facade_banks"]) == (ports + width - 1) // width
        for i, bank in enumerate(row["facade_banks"]):
            loads[bank] += 2 * min(width, ports - width * i)
        assert loads == row["terminal_counts"] and max(loads) <= 5
    assert visited == expected_domains.keys()
    damaged = deepcopy(plan)
    next(row for row in damaged["prefix_allocation"]["parents"] if len(row["terminal_counts"]) > 2)["terminal_counts"][0] += 1
    with pytest.raises(PlanningError, match="prefix-bank allocation"):
        audit_plan(graph, damaged)


@pytest.mark.parametrize("counts,limit,expected", [
    ((2, 3, 3, 4, 5, 6, 6), 10, 3),  # balanced greedy would overfill the first bank
    ((6, 6, 6, 6, 6), 10, 5),  # whole domains cannot share even though the sum fits three
    ((4, 4, 4, 4, 4, 4, 4, 4, 4), 8, 5),
    ((252,) * 18 + (255,) * 30 + (102,), 4096, 4),
])
def test_whole_domain_packing_uses_the_minimum_feasible_banks(counts, limit, expected):
    from shamaos.hardware.partition_cuts import pack_prefix_domains

    assigned, loads = pack_prefix_domains(counts, limit, None)
    assert len(loads) == expected and max(loads) <= limit
    assert loads == [sum(n for n, b in zip(counts, assigned) if b == bank) for bank in range(expected)]
    assert pack_prefix_domains(counts, limit, expected) == (assigned, loads)
    with pytest.raises(PlanningError, match="physical prefix banks"):
        pack_prefix_domains(counts, limit, expected - 1)


@pytest.mark.parametrize("half_period, success", [(512, True), (8, False)])
def test_compact_banked_facade_reduces_circuit_and_preserves_native_timing(graph, tmp_path, half_period, success):
    plan = build_plan(graph, cell_budget=3, boundary_budget=8, domain_budget=5, arity=4,
                      shared_prefix_budget=12, prefix_banks=None, facade=True)
    assert max(len(row["terminal_counts"]) for row in plan["prefix_allocation"]["parents"]) == 2
    conservative = place_with_egress(graph, plan, maximum_y=285, local_data_tracks=True)
    compact = place_with_egress(graph, plan, maximum_y=285, local_data_tracks=True, compact_routes=True)
    assert compact.unique_blocks < conservative.unique_blocks
    check_saved_facade((graph, plan, compact), tmp_path, half_period, success)
