"""Compact logic must preserve real subtree geometry, contacts and clock matching."""
from copy import deepcopy
from functools import partial
from itertools import combinations
import json

import pytest

from shamaos import placement_restart as restart
from shamaos.hardware import bounded_facade as facade, logic_compaction as logic
from shamaos.hardware import partition_placement as base
from shamaos.hardware.deferred_translation import finish_parent, trial_children
from shamaos.hardware.local_router import shorten_data_branches
from shamaos.hardware.partition_planner import Graph, build_plan
from shamaos.model import Vec3


def _fixture(tmp_path, count=12, ceiling=54, budget=3):
    module = {"ports": {"clk": {"direction": "input", "bits": [2]},
                        "d": {"direction": "input", "bits": [3]},
                        "q": {"direction": "output", "bits": list(range(4, 4 + count))}},
              "cells": {f"ff{i:03}": {"type": "$_DFF_P_", "connections": {
                  "C": [2], "D": [3 + i], "Q": [4 + i]}} for i in range(count)}}
    path = tmp_path / "registers.json"
    path.write_text(json.dumps({"modules": {"registers": module}}))
    graph = Graph.read(path, "registers")
    plan = build_plan(graph, cell_budget=budget, boundary_budget=128, domain_budget=128,
                      arity=4, ports_at_root=True, port_budget=96)
    context = facade._Context(plan, -61, ceiling)
    context.compact_routes = True
    context.finalize_tracks = partial(shorten_data_branches, clock_bits={2},
                                      clock_port_entities=context.clock_port_entities)

    def place(key, limit):
        ids = context.clusters[key]["children"]
        if not ids:
            return restart._leaf(context, key, limit)
        children = tuple(place(i, limit - context.route_height(key)) for i in ids)
        return facade._parent(context, key, children, limit)

    root = plan["root_cluster"]
    cid, port_id = context.clusters[root]["children"]
    limit = ceiling - context.route_height(root)
    children = tuple(place(i, limit - context.route_height(cid)) for i in context.clusters[cid]["children"])
    return graph, context, cid, children, limit, port_id


def _literal_size(node):
    states = base._literal_states(node.iter_placements())
    return len({(p.x // 16, p.z // 16) for p in states}), len(states)


@pytest.mark.parametrize("ceiling", [0, 54, 285])
def test_real_parent_reduces_chunks_and_blocks_with_reserved_height(tmp_path, ceiling):
    graph, context, cid, children, limit, port_id = _fixture(tmp_path, ceiling=ceiling)
    children = tuple(child.translated(Vec3(-123, 0, 73)) for child in children)
    untouched = deepcopy(children)
    baseline = facade._parent(context, cid, children, limit)
    direct = logic.try_compact_logic(context, cid, children, limit, fallback=facade._parent)
    assert direct.packing["horizontal_layout"] == "compact-logic"
    assert direct.packing["vertical_tiers"] == (1 if ceiling == 0 else 2)
    assert all(not a.bounds.intersects(b.bounds) for a, b in combinations(direct.children, 2))
    assert all(c.bounds.max.y <= limit - context.route_height(cid) for c in direct.children)
    assert context.minimum_y <= direct.bounds.min.y <= direct.bounds.max.y <= limit
    before, after = _literal_size(baseline), _literal_size(direct)
    assert before == (direct.packing["baseline_occupied_chunks"], direct.packing["baseline_unique_blocks"])
    assert after == (direct.packing["occupied_chunks"], direct.unique_blocks)
    assert after[0] < before[0] and after[1] < before[1]

    ready = trial_children(context, cid, children)
    preview = logic.try_compact_logic(context, cid, ready, limit, fallback=facade._parent)
    assert children == untouched and all(not c.matched for c in ready)
    assert logic._measure(preview)[:2] == after
    selected = finish_parent(preview)
    assert selected == direct
    restart._verify_subtree(context, selected, cid, limit)

    # The parent exports still have to route through the enclosing root.
    ports = restart._leaf(context, port_id, limit)
    root = facade._parent(context, context.plan["root_cluster"], (selected, ports), ceiling)
    assert base.audit_placement(graph, context.plan, root)["shared_contacts"] == len(root.shared_contacts)
    assert facade.audit_egress(graph, root)["original_port_bits"] == graph.cell_count + 2
    assert base.balance_partition_clocks(context.plan, root)[2]["clock_leaves"] == graph.cell_count


def test_nested_trial_preserves_descendant_clock_and_contact_inventories(tmp_path):
    _, context, cid, children, limit, _ = _fixture(tmp_path, count=16, budget=2, ceiling=285)
    assert all(c.children and c.shared_contacts for c in children)
    direct = logic.try_compact_logic(context, cid, children, limit, fallback=facade._parent)
    ready = trial_children(context, cid, children)
    trial = logic.try_compact_logic(context, cid, ready, limit, fallback=facade._parent)
    result = finish_parent(trial)
    assert result == direct
    restart._verify_subtree(context, result, cid, limit)


@pytest.mark.parametrize("stage", ["route", "match", "chunks", "blocks"])
def test_rejected_trials_preserve_the_selected_fallback_and_donors(tmp_path, monkeypatch, stage):
    _, context, cid, children, limit, _ = _fixture(tmp_path, count=4, budget=1)
    ready = trial_children(context, cid, children)
    untouched = deepcopy(children)
    original = facade._parent(context, cid, ready, limit)
    before = logic._measure(original)
    connect, match, measure = facade._connect_parent, facade._match_subtree, logic._measure
    calls = []

    def route(*args, **kwargs):
        calls.append(args[4]["stacked_child_ids"])
        if stage == "route":
            raise base.PlacementError("blocked")
        node = connect(*args, **kwargs)
        if stage == "blocks":
            node.unique_blocks = original.unique_blocks + 1
        return node

    def matching(context, node):
        report = match(context, node)
        if stage == "match":
            for tile in node.children[0].matched.values():
                tile.clock_delays.clear()
                tile.overrides.clear()
            raise base.PlacementError("rejected after matching")
        return report

    def footprint(node):
        if stage == "chunks" and node is not original:
            return before[0] + 1, node.unique_blocks, 1
        return measure(node)

    with monkeypatch.context() as patch:
        patch.setattr(facade, "_connect_parent", route)
        patch.setattr(facade, "_match_subtree", matching)
        patch.setattr(logic, "_measure", footprint)
        selected = logic.try_compact_logic(context, cid, ready, limit, fallback=lambda *_: original)
    assert selected is original
    assert 0 < len(calls) <= 3
    assert children == untouched
    assert finish_parent(selected) == facade._parent(context, cid, untouched, limit)


def test_invalid_inventory_or_programming_errors_are_not_a_routing_retry(tmp_path, monkeypatch):
    _, context, cid, children, limit, _ = _fixture(tmp_path, count=4, budget=1)
    original = facade._parent(context, cid, children, limit)
    fallback = lambda *_: original
    with pytest.raises(base.PlacementError, match="exactly once"):
        logic.try_compact_logic(context, cid, children + children[:1], limit, fallback=fallback)
    monkeypatch.setattr(facade, "_match_subtree", lambda *_: {})
    with pytest.raises(base.PlacementError, match="clock sink"):
        logic.try_compact_logic(context, cid, children, limit, fallback=fallback)

    def unexpected(*args, **kwargs):
        raise RuntimeError("programming error")

    monkeypatch.setattr(facade, "_connect_parent", unexpected)
    with pytest.raises(RuntimeError, match="programming error"):
        logic.try_compact_logic(context, cid, children, limit, fallback=fallback)


def test_large_parent_search_is_bounded_and_io_uses_the_original_path(tmp_path):
    _, context, cid, children, limit, port_id = _fixture(tmp_path)
    baseline = facade._parent(context, cid, children, limit)
    baseline.unique_blocks = 1_000_000
    by_id = {c.cluster_id: c for c in children}
    nets = logic._contacts(context, cid, by_id)
    assert len(list(logic._shortlist(context, cid, by_id, baseline, limit, nets))) == 1
    ports = restart._leaf(context, port_id, limit)
    marker = object()
    assert logic.try_compact_logic(context, context.plan["root_cluster"], (baseline, ports),
                                   54, fallback=lambda *_: marker) is marker


def test_two_rows_reserve_actual_rear_stair_clearance(tmp_path):
    _, context, cid, children, limit, _ = _fixture(tmp_path, count=4, ceiling=0, budget=1)
    packed, packing = base._pack_children(children, minimum_y=context.minimum_y,
        maximum_y=limit - context.route_height(cid), horizontal_layout="two-rows",
        align_south=True, vertical_gap=384, row_gap=192)
    baseline = facade._connect_parent(context, cid, packed, limit, packing)
    facade._match_subtree(context, baseline)
    by_id = {child.cluster_id: child for child in children}
    nets = logic._contacts(context, cid, by_id)
    choices = logic._shortlist(context, cid, by_id, baseline, limit, nets)
    origins, packing = next((points, data) for points, data in choices if data["row_gap"])
    assert 0 < packing["row_gap"] < 192
    result = logic._route(context, cid, by_id, limit, origins, packing, 0)
    restart._verify_subtree(context, result, cid, limit)
    before, after = _literal_size(baseline), _literal_size(result)
    assert after[0] < before[0] and after[1] < before[1]


def test_bad_contact_position_is_detected_even_with_matching_names(tmp_path, monkeypatch):
    _, context, cid, children, limit, _ = _fixture(tmp_path, count=4, budget=1)
    baseline = facade._parent(context, cid, children, limit)
    connect = facade._connect_parent

    def moved(*args, **kwargs):
        node = connect(*args, **kwargs)
        contact = next(iter(node.shared_contacts.values()))
        contact["position"] = contact["position"].offset(dx=1)
        return node

    monkeypatch.setattr(facade, "_connect_parent", moved)
    with pytest.raises(base.PlacementError, match="shared contact"):
        logic.try_compact_logic(context, cid, children, limit, fallback=lambda *_: baseline)
