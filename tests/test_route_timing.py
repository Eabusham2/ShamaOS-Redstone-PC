"""Compare planned redstone ticks with the emitted repeaters, without an engine."""
from copy import deepcopy
from dataclasses import replace
import json

import pytest

from shamaos.hardware import external_router
from shamaos.hardware.bounded_facade import place_with_egress
from shamaos.hardware.external_router import _Escape, _trunk
from shamaos.hardware.local_router import LocalTile
from shamaos.hardware.logic import template_for
from shamaos.hardware.memory import DUST, SUPPORT, repeater
from shamaos.hardware.partition_placement import PlacementError, place_partition
from shamaos.hardware.partition_planner import Graph, build_plan
from shamaos.hardware.route_timing import input_clock_loads, iter_net_delays, iter_route_delays
from shamaos.model import Vec3
from shamaos.synthesis import Endpoint, PhysicalNetlist, RoutedNet


def _literal(tile):
    """Select each path's coordinates, then read states from the final emitter."""
    states = {p.pos: p.block for p in tile.iter_placements()}

    def ticks(blocks):
        return sum(int(dict(states[p.pos].properties)["delay"]) for p in blocks
                   if p.block != SUPPORT and states[p.pos].name == "minecraft:repeater")

    for net in tile.physical.nets:
        origin, source = tile.endpoint_route(net, net.source)
        paths = [tile.endpoint_route(net, end) for end in net.sinks]
        trunk = list(_trunk(origin, tuple(tap for tap, _ in paths), component="reference"))
        for sink, (tap, blocks) in zip(net.sinks, paths, strict=True):
            lo, hi = sorted((origin.x, tap.x))
            yield net, sink, (ticks(source), ticks(p for p in trunk if lo < p.pos.x < hi), ticks(blocks))


def _fanout(extension=0):
    """Two-sided fanout, all three escape styles and 24-block climbs."""
    source = Endpoint("source", "Y", Vec3(-32, -40, 0), True)
    escapes = {source.pos: _Escape(source.pos, -20, 0)}
    sinks = []
    for i, x in enumerate((-47 - extension, 11, 50 + extension, -11)):
        z = 100 * (i + 1)
        if i == 1:
            pos = Vec3(x + 40, -40, z)
            escape = _Escape(pos, z - 32, x, escape_x=x + 22)
        elif i == 3:
            pos = Vec3(x - 28, -40, z)
            escape = _Escape(pos, z - 52, x, wall_lead_z=z - 20)
        else:
            pos = Vec3(x - 32, -40, z)
            escape = _Escape(pos, z - 25, x)
        escapes[pos] = escape
        sinks.append(Endpoint(str(i), "A", pos, False))
    net = RoutedNet(7, source, tuple(sinks), 0)
    physical = PhysicalNetlist("fanout", Vec3(0, -41, 0), {}, {}, {}, {}, (net,), ())
    return LocalTile(physical, escapes, {7: 2}, -108 - extension, -12, -8)


def test_local_paths_count_series_repeaters_and_overrides():
    tile = _fanout()
    net, = tile.physical.nets
    # Replace both dust and repeaters on the common branch, a real stair
    # plateau, a reversed X run, and each direction of the shared trunk.
    tile.overrides = {
        Vec3(0, -12, -28): repeater("north", delay=3),
        Vec3(0, -12, -36): DUST,
        Vec3(-21, -30, -20): repeater("east", delay=4),
        Vec3(41, -40, 200): repeater("east", delay=2),
        Vec3(-1, -8, -100): DUST,
        Vec3(-10, -8, -100): repeater("west", delay=2),
        Vec3(12, -8, -100): repeater("east", delay=4),
        Vec3(17, -8, -100): repeater("east", delay=3),
        Vec3(99, -8, -100): repeater("east", delay=4),  # outside the net
    }
    expected = list(_literal(tile))
    actual = list(iter_net_delays(tile, net))
    assert len(actual) == len(net.sinks)
    for row, (_, sink, parts) in zip(actual, expected, strict=True):
        assert (row.bit, row.source, row.sink) == (net.bit, net.source, sink)
        assert (row.source_ticks, row.trunk_ticks, row.sink_ticks) == parts
        assert row.ticks == sum(parts)


def test_long_flat_runs_use_intervals_even_with_overrides(monkeypatch):
    base = _fanout()
    extension = 1_000_000
    long = _fanout(extension)
    for tile in (base, long):
        tile.overrides[Vec3(0, -12, -28)] = repeater("north", delay=2)
    expected = [sum(parts) for _, _, parts in _literal(base)]

    def forbidden(*args, **kwargs):
        pytest.fail("expanded a flat run")

    monkeypatch.setattr(external_router, "Placement", forbidden)
    rows = list(iter_net_delays(long, long.physical.nets[0]))
    # Both endpoint branches grow. Only the outermost taps also move out in X.
    assert [row.ticks - old for row, old in zip(rows, expected, strict=True)] == [
        count * (extension // 10) for count in (3, 2, 3, 2)]


@pytest.fixture(scope="module")
def pair(tmp_path_factory):
    # Bus[0] drives two clocks and C[1]. Port entity 2 is C[0] on data bit 3.
    module = {"ports": {
        "bus": {"direction": "input", "bits": [2, 3]},
        "C": {"direction": "output", "bits": [3, 2]},
        "q": {"direction": "output", "bits": [6, 8]},
    }, "cells": {
        "a": {"type": "$_DFF_P_", "connections": {"C": [2], "D": [3], "Q": [6]}},
        "b": {"type": "$_DFF_P_", "connections": {"C": [2], "D": [6], "Q": [8]}},
    }}
    path = tmp_path_factory.mktemp("route-timing") / "mapped.json"
    path.write_text(json.dumps({"modules": {"pair": module}}))
    graph = Graph.read(path, "pair")
    plan = build_plan(graph, cell_budget=1, boundary_budget=8, domain_budget=5, arity=4)
    return graph, plan, place_with_egress(graph, plan)


def _literal_edges(tiles):
    # Join physically coincident endpoints without consulting plan links.
    edges = {}
    for tile in tiles:
        for net, sink, parts in _literal(tile):
            edges.setdefault((net.bit, net.source.pos), {})[sink.pos] = sum(parts)
    return edges


def _walk(edges, bit, point):
    if (bit, point) not in edges:
        return {point: 0}
    return {end: ticks + tail for sink, ticks in edges[bit, point].items()
            for end, tail in _walk(edges, bit, sink).items()}


@pytest.mark.parametrize("exterior", [False, True])
def test_complete_hierarchy_matches_literal_wires_for_every_mapped_use(pair, exterior):
    graph, plan, facade = pair
    placed = facade if exterior else place_partition(graph, plan)
    modules = placed.all_modules()
    wires = _literal_edges(modules.values())
    ports = _literal_edges(facade.all_facade_modules().values()) if exterior else {}

    def point(end):
        entity = graph.entities[end.entity]
        if entity["kind"] == "port":
            return placed.ports[end.entity]
        tile = modules["leaf", plan["entity_leaf"][end.entity]]
        origin = tile.physical.cell_origins[entity["name"]]
        offset = template_for(entity["cell_type"]).pins[end.pin]
        return origin.offset(offset.x, offset.y, offset.z)

    expected = [(signal.bit, signal.source, sink)
                for signal in graph.signals.values() for sink in signal.sinks]
    rows = list(iter_route_delays(plan, placed))
    assert [(row.bit, row.source, row.sink) for row in rows] == expected
    assert sum(row.is_clock for row in rows) == 2
    assert len({row.ticks for row in rows if row.is_clock}) == 1
    clocks = [row for row in rows if row.is_clock]
    pin = clocks[0].source
    assert input_clock_loads(plan, placed) == {(pin.pin, pin.index): (clocks[0].ticks, 2)}
    for row in rows:
        source, sink = row.source, row.sink
        mapped = _walk(wires, row.bit, point(source))[point(sink)]
        prefix = suffix = 0
        if exterior and source.entity in placed.ports:
            prefix = _walk(ports, source.entity, placed.exposed_ports[source.entity])[point(source)]
        if exterior and sink.entity in placed.ports:
            suffix = _walk(ports, sink.entity, point(sink))[placed.exposed_ports[sink.entity]]
        assert row.is_clock == (sink.entity < graph.cell_count and sink.pin == "C")
        assert (row.input_ticks, row.mapped_ticks, row.output_ticks) == (prefix, mapped, suffix)
        assert row.ticks == prefix + mapped + suffix
    assert list(iter_route_delays(plan, placed, include_facade=False)) == [
        replace(row, input_ticks=0, output_ticks=0) for row in rows]


def test_stale_clock_report_cannot_hide_changed_wire_or_trigger_rebalancing(pair):
    _, plan, facade = pair
    placed = deepcopy(facade)
    clocks = lambda: [r.ticks for r in iter_route_delays(plan, placed) if r.is_clock]
    first, second = clocks()
    assert first == second
    tile = next(t for t in placed.all_modules().values() if t.overrides)
    tile.overrides.clear()
    saved = deepcopy(placed)
    assert len(set(clocks())) == 2
    with pytest.raises(PlacementError, match="unequal routed arrivals"):
        input_clock_loads(plan, placed)
    assert placed == saved


def test_partial_root_and_disconnected_routes_are_rejected(pair):
    _, plan, facade = pair
    with pytest.raises(PlacementError, match="complete root"):
        list(iter_route_delays(plan, facade.children[0]))
    placed = deepcopy(facade)
    placed.facade_modules.clear()
    with pytest.raises(PlacementError, match="exterior ports"):
        list(iter_route_delays(plan, placed))
    placed = deepcopy(facade)
    terminal = plan["signals"][0]["boundary_links"][0]["sink"]["terminal_id"]
    placed.terminals[terminal] = placed.terminals[terminal].offset(dx=1)
    with pytest.raises(PlacementError, match="disconnected boundary"):
        list(iter_route_delays(plan, placed))
