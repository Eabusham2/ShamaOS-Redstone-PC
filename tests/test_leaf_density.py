"""Compare occupied positions and directed paths on small synthetic circuits."""
from dataclasses import replace
from functools import partial
import json

import pytest

from shamaos.hardware import bounded_facade, partition_placement as placement, route_timing
from shamaos.hardware.external_router import _nearby_wire_points
from shamaos.hardware.memory import SUPPORT
from shamaos.hardware.partition_planner import Graph, build_plan
from shamaos.hardware.register_timing import analyze_register_timing
from shamaos.hardware.track_compaction import compact_data_branches
from test_low_profile_wiring import _routed
from test_narrow_logic import _chain


def _bank(tmp_path, count):
    # Both clock and data fan out to every register. Only the clock can
    # exhaust its private matching space on the wide version of this row.
    outputs = list(range(4, 4 + count))
    module = {
        "ports": {"clk": {"direction": "input", "bits": [2]},
                  "data": {"direction": "input", "bits": [3]},
                  "q": {"direction": "output", "bits": outputs}},
        "cells": {f"ff_{i:03}": {"type": "$_DFF_P_",
                                 "connections": {"C": [2], "D": [3], "Q": [q]}}
                  for i, q in enumerate(outputs)},
    }
    path = tmp_path / "bank.json"
    path.write_text(json.dumps({"modules": {"bank": module}}))
    plan = build_plan(Graph.read(path, "bank"), cell_budget=64, boundary_budget=128,
                      domain_budget=64, arity=4, shared_prefix_budget=4096, prefix_banks=None,
                      ports_at_root=True, facade=True, port_budget=8)
    ctx = bounded_facade._Context(plan, -61, 287)
    ctx.compact_routes = ctx.low_profile = ctx.group_port_nets = True
    ctx.finalize_tracks = partial(compact_data_branches, clock_bits={2}, short_landings=True,
                                  clock_port_entities=ctx.clock_port_entities)
    return ctx


def _row(ctx, *, dense, ports=False):
    cid = next(i for i, c in ctx.clusters.items() if c["port_ids" if ports else "cell_ids"])
    ctx.dense_leaves = dense
    return placement._leaf(ctx, cid, finalize_tracks=ctx.finalize_tracks)


def _literal_paths(leaf):
    tile, = leaf.modules.values()
    states = placement._literal_states(tile.iter_placements())
    assert len(states) == leaf.unique_blocks
    chunks = {(p.x // 16, p.z // 16) for p in states}
    # Walk only the interconnect, including actual pin contacts and
    # programmed repeater overrides. No path may cross through a gate.
    owners = {}
    for block in tile.iter_routes():
        if block.block != SUPPORT:
            assert owners.setdefault(block.pos, block.component) == block.component
    for net in tile.physical.nets:
        for pin in (net.source, *net.sinks):
            name = f"local-tile:net-{net.bit}"
            assert owners.setdefault(pin.pos, name) == name
    # Traverse a shared trunk only once, regardless of its fanout. Repeater
    # facing must permit each hop at both ends, including branches on stairs.
    directions = {(1, 0): "west", (-1, 0): "east", (0, 1): "north", (0, -1): "south"}
    props = {p: dict(states[p].properties) for p in owners}
    reached = {net.source.pos: 0 for net in tile.physical.nets}
    pending = list(reached)
    while pending:
        p = pending.pop()
        if "up" in props[p].values():
            assert p.offset(dy=1) not in states
        for q in _nearby_wire_points(p):
            if q not in owners:
                continue
            assert owners[q] == owners[p]
            if q in reached or (q.x == p.x and q.z == p.z):
                continue
            facing = directions[q.x - p.x, q.z - p.z]
            if props[p].get("facing", facing) == facing == props[q].get("facing", facing):
                reached[q] = reached[p] + int(props[q].get("delay", 0))
                pending.append(q)
    assert reached.keys() == owners.keys()
    delays = {}
    read = route_timing.delay_reader(tile)
    for net in tile.physical.nets:
        for path in read(net):
            src, dst = path.source, path.sink
            key = path.bit, src.name, src.pin, dst.name, dst.pin
            assert key not in delays
            assert reached[dst.pos] == path.ticks
            delays[key] = path.ticks
    return len(chunks), delays


@pytest.mark.parametrize("ports", [False, True], ids=["clock-fanout", "paired-ports"])
def test_smaller_leaf_preserves_every_directed_path(tmp_path, ports):
    ctx = _bank(tmp_path, 6 if ports else 64)
    original = _row(ctx, dense=False, ports=ports)
    current = _row(ctx, dense=True, ports=ports)
    before, old = _literal_paths(original)
    after, new = _literal_paths(current)
    assert current.packing["dense_leaf"]
    assert current.packing["previous_chunks"] == before
    assert current.packing["occupied_chunks"] == after < before
    assert current.unique_blocks < original.unique_blocks
    assert current.bounds.size.y < original.bounds.size.y
    assert current.ports.keys() == original.ports.keys()
    assert current.terminals.keys() == original.terminals.keys()
    assert old.keys() == new.keys()
    assert all(new[k] <= old[k] for k in old)
    if ports:
        assert len(new) == 8
        assert all(delay == (old[key] if key[0] == 2 else 2) for key, delay in new.items())
        assert sum(new.values()) < sum(old.values())
        tile, = current.modules.values()
        assert set(tile.tracks) == {2}
        assert current.bounds.size.x * 4 <= original.bounds.size.x * 3
    else:
        assert len(new) == 192
        assert len({t for k, t in new.items() if k[0] == 2}) == 1
        assert 0 < current.packing["clock_padding_blocks"] < original.packing["clock_padding_blocks"]
        assert current.unique_blocks * 3 < original.unique_blocks * 2


def test_dense_leaf_falls_back_on_one_slower_sink(tmp_path, monkeypatch):
    ctx = _bank(tmp_path, 6)
    original = _row(ctx, dense=False)
    candidate = _row(ctx, dense=True)
    assert candidate.packing["dense_leaf"]
    reader = route_timing.delay_reader

    def delayed(tile):
        read = reader(tile)
        if tile.branch_y != next(iter(candidate.modules.values())).branch_y:
            return read

        def changed(net):
            for path in read(net):
                yield replace(path, sink_ticks=999) if path.bit == 4 else path
        return changed

    monkeypatch.setattr(route_timing, "delay_reader", delayed)
    assert _row(ctx, dense=True) == original


def test_complete_mixed_logic_preserves_register_timing(tmp_path, monkeypatch):
    graph = _chain(tmp_path, 18, "mixed")
    before, old = _routed(graph, low=True, budget=64)
    monkeypatch.setattr(bounded_facade._Context, "dense_leaves", True, raising=False)
    after, new = _routed(graph, low=True, budget=64)
    baseline = analyze_register_timing(before.plan, before.placed)
    timing = analyze_register_timing(after.plan, after.placed)
    assert before.plan == after.plan
    assert timing["registers"] == baseline["registers"] == 2
    assert timing["complete"] and timing["hold_ok"]
    assert timing["minimum_period_ticks"] <= baseline["minimum_period_ticks"]
    assert len(list(route_timing.iter_route_delays(after.plan, after.placed))) == (
        after.plan["summary"]["original_sink_uses"])
    states = placement._literal_states(after.placed.iter_placements())
    assert len(states) == after.placed.unique_blocks < before.placed.unique_blocks
    assert len({(p.x // 16, p.z // 16) for p in states}) == new < old


def test_adjacent_narrow_gates_expose_six_block_handoffs_without_a_trunk(tmp_path):
    from itertools import product
    from test_logic_cells import BoundedRedstone
    from test_partition_density import _read

    graph = _read(tmp_path, {
        "g1": {"type": "$_AND_", "connections": {"A": [2], "B": [3], "Y": [5]}},
        "g2": {"type": "$_NOR_", "connections": {"A": [5], "B": [4], "Y": [6]}},
    }, {"a": {"direction": "input", "bits": [2,3,4]}, "y": {"direction": "output", "bits": [6]}})
    plan = build_plan(graph, ports_at_root=True, facade=True)
    ctx = bounded_facade._Context(plan,-61,287)
    ctx.compact_routes = ctx.low_profile = ctx.group_port_nets = True
    ctx.finalize_tracks = partial(compact_data_branches,clock_bits=set(),short_landings=True,
                                  clock_port_entities=set())
    old, new = _row(ctx,dense=False), _row(ctx,dense=True)
    before, after = _literal_paths(old), _literal_paths(new)
    assert after[0] < before[0]
    assert new.unique_blocks < old.unique_blocks and new.bounds.max.z == 6
    tile, = new.modules.values()
    assert not tile.tracks and len(after[1]) == 5
    circuit = BoundedRedstone(tile.iter_placements())
    paths = {net.bit:net for net in tile.physical.nets}
    for bits in product((0,1), repeat=3):
        for i, value in enumerate(bits, 2):
            circuit.set_pin(paths[i].source.pos, value)
        circuit.advance(32)
        a,b,c = bits
        assert bool(circuit.level(paths[5].sinks[0].pos)) == bool(a and b)
        assert bool(circuit.level(paths[6].sinks[0].pos)) == (not ((a and b) or c))


@pytest.mark.parametrize("success", [0,64,128])
def test_a_crowded_row_can_escape_before_widening_all_cells(tmp_path,monkeypatch,success):
    ctx = _bank(tmp_path,8)
    ctx.dense_leaves = ctx.dense_logic = True
    original = placement._place_leaf
    trials = []
    def blocked(*args,**options):
        trials.append(options)
        if not options.get("packed_cells") or (options.get("contact_clearance") or 0)<success:
            raise ValueError("cannot isolate physical endpoint")
        return original(*args,**options)
    monkeypatch.setattr(placement,"_place_leaf",blocked)
    leaf = placement._leaf(ctx,0,finalize_tracks=ctx.finalize_tracks)
    assert len(trials)>=3 and leaf.packing["packed_cells"]
    assert leaf.packing.get("contact_clearance",0) == success
    assert all(p.z==leaf.bounds.max.z for p in (*leaf.terminals.values(),*leaf.ports.values()))
    _literal_paths(leaf)
