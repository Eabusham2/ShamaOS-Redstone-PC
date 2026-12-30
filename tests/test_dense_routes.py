"""Literal direction, strength, delay, electrical separation and area of short handoffs."""
from dataclasses import replace
from random import Random
from types import SimpleNamespace

import pytest

from shamaos.hardware import partition_placement as base
from shamaos.hardware.local_router import plan_bounded_domains
from shamaos.hardware.memory import DUST, SUPPORT
from shamaos.hardware.packed_parent_union import PackedParentUnion
from shamaos.hardware.parent_density import _Columns, export_columns, interior_tracks
from shamaos.hardware.register_timing import analyze_register_timing
from shamaos.hardware.route_timing import input_clock_loads, iter_net_delays, iter_route_delays
from shamaos.hardware.track_compaction import compact_data_branches
from shamaos.machine_timing import period_for
from shamaos.model import Box, Placement, Vec3
from shamaos.placement_footprint import ChunkFootprint
from shamaos.synthesis import Endpoint, PhysicalNetlist, RoutedNet
from test_io_compaction import _registers
from test_leaf_density import _literal_paths
from test_low_profile_wiring import _routed


def _contacts(a, b, *, bit=7, inward=False, facade=False):
    source, sink = (b, a) if inward else (a, b)
    net = RoutedNet(bit, Endpoint("driver", "out", source, True), (Endpoint("load", "in", sink, False),), 0)
    return PhysicalNetlist("original-io-1-0" if facade else "domain-0", Vec3(0, -60, b.z),
        {}, {}, {"in": (b,)} if inward else {}, {} if inward else {"out": (b,)},
        (net,), (), minimum_build_y=-60)


def _trial(*domains, clocks=(), pins=(), obstacles=(), **kwargs):
    pairs = [(net.source.pos, net.sinks[0].pos) for physical in domains for net in physical.nets]
    endpoints = {p for pair in pairs for p in pair}
    box = Box(Vec3(-150, -60, -12), Vec3(150, -18, 0))
    access = {p: (("south",) if p.z == 0 else ("north",)) for p in endpoints}
    bounds = {p: box for p in endpoints if p.z == 0}
    native = [op for d in domains for op in d._iter_local_placements("domain-native")]
    tiles = plan_bounded_domains(domains, branch_y=-10, trunk_y=-6, obstacles=[*native, *obstacles],
        access=access, obstacle_bounds=[box], endpoint_bounds=bounds, compact_prefixes=True,
        tiered_prefixes=True, dense_prefixes=True, clock_bits=clocks, clock_port_entities=pins, **kwargs)
    compact_data_branches(tiles, clocks, pins, short_landings=True)
    return tiles, (access, [box], bounds, clocks, pins)


def _literal(tile):
    states = base._literal_states(tile.iter_placements())
    packed = PackedParentUnion()
    packed.add_tile(tile)
    summary = packed.finish(minimum_y=-60, maximum_y=319)
    assert summary.unique_blocks == len(states)
    assert summary.bounds == base._box(states)
    fp = ChunkFootprint()
    fp.add_tile(tile)
    expected = ChunkFootprint()
    for p in states:
        expected.point(p.x, p.z)
    assert fp.regions == expected.regions
    _literal_paths(SimpleNamespace(modules={0: tile}, unique_blocks=len(states)))
    return states


@pytest.mark.parametrize("inward", (True, False))
@pytest.mark.parametrize("rise,gap", [(0, 6), (2, 16), (10, 15), (12, 18), (32, 80), (43, 512),
                                       (0, 513), (0, 1421), (0, 6144)])
def test_direct_wire_has_power_in_both_directions_and_exact_projection(inward, rise, gap):
    a, b = Vec3(-15, -16-rise, 0), Vec3(-15, -16, gap)
    physical = _contacts(a, b, inward=inward)
    (tile,), _ = _trial(physical)
    assert not tile.tracks
    net, = physical.nets
    states = _literal(tile)
    assert len(states) == 2*(gap+1) and states[a] == states[b] == DUST
    assert states[a.offset(dy=-1)] == states[b.offset(dy=-1)] == SUPPORT
    signals = sorted((p for p, state in states.items() if state != SUPPORT),
                     key=lambda p: p.z, reverse=inward)
    assert len(signals) == gap+1
    assert signals[0] == net.source.pos and signals[-1] == net.sinks[0].pos
    refresh = []
    for i, p in enumerate(signals):
        if states[p].name == "minecraft:repeater":
            assert dict(states[p].properties)["facing"] == ("south" if inward else "north")
            assert signals[i-1].y == p.y == signals[i+1].y
            refresh.append(i)
    assert refresh[0] == 1 and refresh[-1] == gap-1
    assert max(j-i for i, j in zip(refresh, refresh[1:])) <= 14
    assert next(iter_net_delays(tile, net)).ticks == len(refresh)
    with pytest.raises(ValueError, match="clock"):
        tile.balance_net(7, {signals[-1]: 0})
    _literal(base.translate_tile(tile, Vec3(522, 10, -513)))
    tile.escapes[a] = replace(tile.escapes[a], escape_z=gap+1)
    with pytest.raises(ValueError, match="inconsistent"):
        list(tile.iter_placements())


def test_clocks_sharing_numeric_ids_with_data_still_get_real_branches():
    data = _contacts(Vec3(-50, -28, 0), Vec3(-50, -16, 48))
    clock = _contacts(Vec3(50, -28, 0), Vec3(50, -16, 48), inward=True, facade=True)
    for clocks, pins, active in [({7}, set(), 0), (set(), {7}, 1)]:
        tiles, _ = _trial(data, clock, clocks=clocks, pins=pins, max_shared_terminals=2, prefix_banks=2)
        assert set(tiles[active].tracks) == {7} and not tiles[1-active].tracks
        for tile in tiles:
            _literal(tile)
    with pytest.raises(ValueError, match="budget"):
        _trial(data, clock, max_shared_terminals=2, prefix_banks=1)


def test_obstacle_forces_real_track_and_two_rows_can_use_their_interior():
    path = _contacts(Vec3(0, -28, 0), Vec3(0, -16, 100))
    (blocked,), _ = _trial(path, obstacles=[Placement(Vec3(0, -28, 31), DUST, "keepout")])
    assert 7 in blocked.tracks
    assert Vec3(0, -28, 31) not in _literal(blocked)
    across = _contacts(Vec3(-42, -28, 0), Vec3(38, -16, 100), bit=8)
    clock = _contacts(Vec3(102, -28, 0), Vec3(109, -16, 100), bit=9)
    original, options = _trial(path, across, clock, clocks={9})
    changed, count = interior_tracks(original, *options)
    assert count == 1 and changed[0] == original[0] and changed[2] == original[2]
    assert len(_literal(changed[1])) < len(_literal(original[1]))
    assert 1 in {e.branch_direction for e in changed[1].escapes.values()}
    union = PackedParentUnion()
    for tile in changed:
        union.add_tile(tile)
    union.finish(minimum_y=-60, maximum_y=319)


def test_both_sides_find_the_nearest_free_column_even_on_tall_repeated_buses():
    rng = Random(416)
    slots = _Columns()
    taken = set()
    for _ in range(600):
        x, reach, target = rng.randrange(-510, 511), rng.randrange(300), rng.randrange(-500, 501)
        left, right = x-reach, x+reach
        while left in taken:
            left -= 1
        while right in taken:
            right += 1
        actual = slots.take(x, reach, target)
        assert actual in (left, right)
        assert abs(actual-x)+abs(actual-target) == min(abs(z-x)+abs(z-target) for z in (left,right))
        taken.update(range(actual-2, actual+3))
    requests = [(x, i) for i, x in enumerate([-5, -2, -5, -2, 1, 4, 7, 7])]
    assigned = export_columns(requests)
    assert assigned == export_columns(reversed(requests))
    assert all(x in assigned.values() for x, _ in requests)
    ordered = sorted(assigned.values())
    assert all(y-x >= 3 for x, y in zip(ordered, ordered[1:]))


@pytest.mark.parametrize("count,limit", [(8,4096), (12,24), (20,4096), (32,4096)])
def test_whole_small_hierarchy_compacts_with_the_same_registers_and_ports(tmp_path, count, limit):
    graph, *_ = _registers(tmp_path, count, 8)
    before, n = _routed(graph, low=True, limit=limit)
    after, m = _routed(graph, low=True, limit=limit, dense=True)
    assert m < n and after.placed.unique_blocks < before.placed.unique_blocks
    for key in ("native_cells", "original_signal_endpoints_sha256", "original_sink_uses", "clock_leaf_uses"):
        assert before.plan["summary"][key] == after.plan["summary"][key]
    assert input_clock_loads(after.plan, after.placed)["clk", 0][1] == count
    assert len(list(iter_route_delays(after.plan, after.placed))) == after.plan["summary"]["original_sink_uses"]
    for tile in (*after.placed.all_modules().values(), *after.placed.all_facade_modules().values()):
        _literal(tile)
    states = base._literal_states(after.placed.iter_placements())
    assert len(states) == after.placed.unique_blocks
    assert m == len({(p.x//16, p.z//16) for p in states})
    assert -60 == after.bounds.min.y <= after.bounds.max.y <= 287
    status = analyze_register_timing(after.plan, after.placed, period_ticks=period_for("u_cpu"))
    assert status["registers"] == count and status["setup_ok"] and status["hold_ok"] and status["clock_period_ok"]
    if count == 32:
        # Both root candidates are now smaller. The arrangement named
        # "stacked-io" used to win with 305 chunks and 109 ticks. Check
        # the measured footprint and period regardless of the winner.
        assert m <= 305 and status["minimum_period_ticks"] <= 109
        assert after.bounds.size.x * after.bounds.size.z <= 423*201


def test_real_leaf_budgets_keep_the_narrow_gate_row_after_a_blocked_stair(tmp_path):
    from test_partition_density import _read, _lanes
    graph = _read(tmp_path, *_lanes(8))
    params = dict(low=True, budget=64, domain_budget=128, port_budget=120)
    before, n = _routed(graph, **params)
    after, m = _routed(graph, dense=True, **params)
    assert m < n and after.placed.unique_blocks < before.placed.unique_blocks
    assert before.plan["summary"]["native_cells"] == after.plan["summary"]["native_cells"] == 104
    assert before.plan["summary"]["original_signal_endpoints_sha256"] == (
        after.plan["summary"]["original_signal_endpoints_sha256"])
    leaf, = [t for t in after.placed.all_modules().values() if len(t.physical.cell_types) == 40]
    assert leaf.physical.narrow_gates and len(leaf.tracks) < len(leaf.physical.nets)
    _literal(leaf)
    previous = analyze_register_timing(before.plan, before.placed)
    timing = analyze_register_timing(after.plan, after.placed, period_ticks=period_for("u_cpu"))
    assert timing["registers"] == previous["registers"] == 16
    assert timing["minimum_period_ticks"] <= previous["minimum_period_ticks"]
    assert timing["setup_ok"] and timing["hold_ok"] and timing["clock_period_ok"]


def test_data_order_follows_short_paths_and_preserves_feedback_and_unused_cells():
    from shamaos.hardware.local_router import compact_tile, data_order

    origin = Vec3(0, -60, 0)
    names = ["a", "e", "c", "d", "b", "f", "idle"]
    cells = {name: "DFF" for name in names}
    points = {name: origin.offset(24*i) for i, name in enumerate(names)}
    def edge(bit, first, last):
        driver = Endpoint(first, "Q", points[first].offset(6, 1), True)
        sink = Endpoint(last, "D", points[last].offset(0, 1), False)
        return RoutedNet(bit, driver, (sink,), 0)

    nets = tuple(edge(i, *pair) for i, pair in enumerate(("ab", "bc", "de", "ef"), 2))
    body = PhysicalNetlist("two-pipes", origin, points, cells, {}, {}, nets, (),
                           narrow_registers=True, packed_cells=True)
    result = data_order(body, names)
    assert all(result.index(out) == result.index(inp)+1 for inp, out in ("ab","bc","de","ef"))
    cycle = replace(body, nets=(*nets, edge(6, "c", "a")))
    alternative = data_order(cycle, names)
    assert sorted(alternative) == sorted(names)
    assert alternative == data_order(replace(cycle, nets=cycle.nets[::-1]), names)
    with pytest.raises(ValueError, match="every native cell"):
        compact_tile(body, cell_order=result[:-1])
    with pytest.raises(ValueError, match="every native cell"):
        compact_tile(body, cell_order=result+[result[0]])


def test_long_data_bus_reserves_the_middle_and_both_ends():
    from shamaos.hardware.external_router import _PrefixReservations
    from shamaos.hardware.parent_density import _reserve
    a,b = Vec3(3,0,0),Vec3(3,0,1751)
    net, = _contacts(a,b).nets
    for intrusion in (Vec3(2,1,891),Vec3(3,-1,1720),Vec3(3,0,1)):
        blocked = _PrefixReservations([a,b],[Placement(intrusion,DUST,"neighbor")])
        assert not _reserve(net,a,b,blocked)
        assert not blocked.reserved.planes
        assert a in blocked.blocked_wires and b in blocked.blocked_wires
    good = _PrefixReservations([a,b],[])
    assert _reserve(net,a,b,good)
    assert all(a.offset(dz=i) in good.reserved for i in range(b.z+1))


def test_large_level_lanes_do_not_admit_crossing_slopes():
    # The vertical climb belongs to the outer routing plane. An incidental
    # matching X column cannot replace the crossing with a sloping shortcut.
    first = _contacts(Vec3(0,-42,0),Vec3(0,-16,256))
    others = [_contacts(Vec3(-128+4*i,-16,0),Vec3(-128+4*i,-16,256),bit=50+i)
              for i in range(65) if i!=32]
    tiles,_ = _trial(first,*others,stair_sides={})
    assert 7 in tiles[0].tracks
    assert all(not t.tracks for t in tiles[1:])
    _literal(tiles[0])
