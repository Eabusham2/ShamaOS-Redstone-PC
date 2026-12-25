"""Routed root I/O placement, including the deferred restart path."""
from copy import deepcopy
from functools import partial
from itertools import permutations
import json

import pytest

from shamaos.hardware import bounded_facade as facade, io_compaction as io, partition_placement as base
from shamaos.hardware.deferred_translation import finish_parent, trial_children
from shamaos.hardware.local_router import shorten_data_branches
from shamaos.hardware.partition_planner import Graph, build_plan


def _registers(tmp_path, count, port_budget):
    # Every intermediate result leaves the circuit, and all flops share a clock.
    outputs = list(range(4, count + 4))
    module = {"ports": {"clk": {"direction": "input", "bits": [2]},
                        "d": {"direction": "input", "bits": [3]},
                        "q": {"direction": "output", "bits": outputs}},
              "cells": {f"ff_{i:03}": {"type": "$_DFF_P_", "connections": {
                  "C": [2], "D": [q - 1], "Q": [q]}} for i, q in enumerate(outputs)}}
    path = tmp_path / "mapped.json"
    path.write_text(json.dumps({"modules": {"registers": module}}))
    graph = Graph.read(path, "registers")
    plan = build_plan(graph, cell_budget=64, boundary_budget=128, domain_budget=128, arity=4,
                      shared_prefix_budget=4096, prefix_banks=None, ports_at_root=True,
                      facade=True, port_budget=port_budget)
    context = facade._Context(plan, -61, 285)
    context.compact_routes = context.group_port_nets = True
    context.finalize_tracks = partial(shorten_data_branches, clock_bits={2},
                                      clock_port_entities=context.clock_port_entities)

    def place(cid, limit):
        ids = context.clusters[cid]["children"]
        if ids:
            children = tuple(place(i, limit - context.route_height(cid)) for i in ids)
            return facade._parent(context, cid, children, limit)
        leaf = base._leaf(context, cid, finalize_tracks=context.finalize_tracks)
        return facade.EgressCluster(**vars(leaf), exposed_ports=dict(leaf.ports))

    root = plan["root_cluster"]
    children = tuple(place(i, 285 - context.route_height(root)) for i in context.clusters[root]["children"])
    return graph, context, root, children


@pytest.mark.parametrize("count,budget", [(43, 16), (20, 4)], ids=["wide", "nested-port-groups"])
def test_routed_root_preserves_original_signals_and_clocks(tmp_path, count, budget):
    graph, context, root, children = _registers(tmp_path, count, budget)
    original = facade._parent(context, root, children, 285)
    if count == 43:
        assert children[0].bounds.size.x >= 1024
    else:
        assert all(child.children for child in children[1:])
    before = deepcopy(children)
    candidate = io.try_compact_io(context, root, children, 285, baseline=original)
    assert candidate.packing["horizontal_layout"] == "front-median-io"
    assert candidate.unique_blocks < original.unique_blocks
    assert candidate.packing["occupied_chunks"] < candidate.packing["baseline_occupied_chunks"]
    assert candidate.packing["io_terminal_x_span"] < candidate.packing["row_terminal_x_span"]
    core, *ports = candidate.children
    assert all(child.bounds.min.z > core.bounds.max.z for child in ports)
    assert len({child.bounds.max.z for child in ports}) == 1

    ready = trial_children(context, root, children)
    preview = io.try_compact_io(context, root, ready, 285, fallback=facade._parent)
    assert children == before
    assert io._measure(preview) == io._measure(candidate)
    placed = finish_parent(preview)
    assert placed == candidate
    assert base.audit_placement(graph, context.plan, placed)["shared_contacts"] == len(placed.shared_contacts)
    assert facade.audit_egress(graph, placed)["original_port_bits"] == count + 2
    assert set(placed.ports) == set(original.ports) == set(placed.exposed_ports)
    assert base.balance_partition_clocks(context.plan, placed)[2]["clock_leaves"] == count
    assert placed == candidate
    states = base._literal_states(placed.iter_placements())
    assert len(states) == placed.unique_blocks
    assert len({(p.x // 16, p.z // 16) for p in states}) == placed.packing["occupied_chunks"]


def test_narrow_row_keeps_smaller_footprint_even_when_wires_shorten(tmp_path):
    _, context, root, children = _registers(tmp_path, 5, 8)
    original = facade._parent(context, root, children, 285)
    attempt = io._route(context, root, children, 285, (32,))
    assert attempt.unique_blocks < original.unique_blocks
    assert io._measure(attempt)[0] > io._measure(original)[0]
    assert io.try_compact_io(context, root, children, 285, baseline=original) is None
    assert io.try_compact_io(context, root, children, 285, fallback=lambda *_: original) is original


def test_failed_clock_trial_cannot_change_the_fallback(tmp_path, monkeypatch):
    _, context, root, children = _registers(tmp_path, 16, 8)
    before = deepcopy(children)
    original = facade._parent(context, root, children, 285)
    match = facade._match_subtree
    attempts = []

    def fail_after_matching(context, placed):
        report = match(context, placed)
        if placed.packing["horizontal_layout"] == "front-median-io":
            attempts.append(placed.packing["io_row_clearance"])
            for tile in placed.children[0].matched.values():
                tile.clock_delays.clear()
                tile.overrides.clear()
            raise base.PlacementError("blocked clock branch")
        return report

    monkeypatch.setattr(facade, "_match_subtree", fail_after_matching)
    ready = trial_children(context, root, children)
    fallback = io.try_compact_io(context, root, ready, 285, clearances=(32, 48), fallback=facade._parent)
    assert attempts == [32, 48]
    assert children == before
    assert finish_parent(fallback) == original


def test_unsupported_layouts_and_invalid_inventories(tmp_path, monkeypatch):
    _, context, root, children = _registers(tmp_path, 16, 8)
    assert io.try_compact_io(context, children[0].cluster_id, (), 285) is None
    assert io.try_compact_io(context, root, children, -40) is None
    context.front_io_row = True
    assert io.try_compact_io(context, root, children, 285) is None
    context.front_io_row = False
    with pytest.raises(ValueError, match="corridor"):
        io.try_compact_io(context, root, children, 285, clearances=(32, True))
    with pytest.raises(base.PlacementError, match="exactly once"):
        io.try_compact_io(context, root, children[:-1], 285)
    monkeypatch.setattr(facade, "_match_subtree", lambda *_: {})
    with pytest.raises(base.PlacementError, match="clock sink"):
        io.try_compact_io(context, root, children, 285)
    children[-1].exposed_ports.popitem()
    with pytest.raises(base.PlacementError, match="port inventory"):
        io.try_compact_io(context, root, children, 285)


def test_median_search_matches_exhaustive_nonoverlapping_fanout_layouts():
    widths = {0: 40, 1: 5, 2: 6}
    nets = ({0: 34, 1: 2}, {0: 4, 2: 1}, {0: 20, 1: 3, 2: 2}, {1: 0, 2: 3})
    best = min(io._span(nets, {0: 0, a: x, b: y}) for a, b in permutations((1, 2))
               for x in range(41 - widths[a]) for y in range(x + widths[a] + 16, 41 - widths[b]))
    span, order, left = io._front_offsets(0, (1, 2), widths, nets)
    assert best == span == io._span(nets, left)
    assert order == (2, 1)
    assert left[2] + widths[2] + 16 <= left[1]
