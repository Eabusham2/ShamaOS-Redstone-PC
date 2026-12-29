"""Literal geometry, isolation, matching and fallback for tight gate rows."""
from copy import deepcopy

import pytest

from shamaos import placement_restart
from shamaos.hardware import bounded_facade as facade, logic_compaction as logic
from shamaos.hardware.local_router import ClockCapacityError
from shamaos.hardware.partition_placement import _literal_states
from shamaos.hardware.register_timing import analyze_register_timing
from shamaos.hardware.route_timing import input_clock_loads
from shamaos.hardware.track_compaction import clock_row_moves
from shamaos.model import Vec3
from test_dense_routes import _literal
from test_frontier_order import _rotate_word
from test_inner_gate_placement import OPTIONS
from test_leaf_density import _literal_paths
from test_level_exports import _masked_word
from test_low_profile_wiring import _routed


def _run(monkeypatch, graph):
    captured = []
    compact = logic._close_clock_gaps

    def trial(ctx, node):
        result = compact(ctx, node)
        if node.cluster_id == ctx.plan["root_cluster"]:
            captured.append((ctx, node))
        return result

    with monkeypatch.context() as patch:
        patch.setattr(logic, "_close_clock_gaps", trial)
        part, chunks = _routed(graph, **OPTIONS)
    (ctx, old), = captured
    target = part.placed
    placement_restart._verify_subtree(ctx, target, target.cluster_id, 287)
    assert target.ports.keys() == old.ports.keys()
    assert target.terminals.keys() == old.terminals.keys()
    assert target.shared_contacts.keys() == old.shared_contacts.keys()
    assert target.facade_contacts.keys() == old.facade_contacts.keys()
    assert target.unique_blocks < old.unique_blocks
    before, after = [analyze_register_timing(part.plan, n, period_ticks=512) for n in (old, target)]
    assert after["complete"] and after["hold_ok"] and after["setup_ok"]
    assert after["registers"] == before["registers"]
    assert after["minimum_period_ticks"] <= before["minimum_period_ticks"]
    old_time, old_count = input_clock_loads(part.plan, old)["clk", 0]
    time, count = input_clock_loads(part.plan, target)["clk", 0]
    assert time <= old_time and count == old_count == after["registers"]
    return ctx, old, target, chunks


def test_shared_clock_moves_to_a_vacated_row_and_replays_every_path(tmp_path, monkeypatch):
    ctx, old, target, chunks = _run(monkeypatch, _rotate_word(tmp_path))
    assert target.bounds.size.z < old.bounds.size.z
    assert target.ports == old.ports
    original, = old.modules.values()
    tile, = target.modules.values()
    assert tile.escapes == original.escapes and tile.physical == original.physical
    assert target.packing["tightened_tracks"] > 0
    assert tile.track_z(2) > original.track_z(2) and 2 not in tile.row_offsets
    before_area, before = _literal_paths(old)
    after_area, after = _literal_paths(target)
    assert after_area == chunks <= before_area and after.keys() == before.keys()
    assert all(after[k] <= before[k] for k in before)
    assert len({value for k, value in after.items() if k[0] == 2}) == 1
    shifted = target.translated(Vec3(-513, 64, 300))
    placement_restart._verify_subtree(ctx, shifted, target.cluster_id, 287)
    assert _literal_paths(shifted)[1] == after

    # A matched producer with insufficient private delay must leave the
    # working dictionary of positions, overrides and contacts untouched.
    preserved = deepcopy(old)
    net, = [net for net in original.physical.nets if net.bit == 2]
    calls = []

    def block(ctx, candidate):
        calls.append(candidate.cluster_id)
        raise ClockCapacityError("probe", 2, net.sinks[0], 1)

    monkeypatch.setattr(facade, "_match_subtree", block)
    assert logic._close_clock_gaps(ctx, old) is old
    assert calls == [old.cluster_id] and old == preserved


def test_isolated_clock_port_goes_above_the_same_pixel_lanes(tmp_path, monkeypatch):
    _, old, target, chunks = _run(monkeypatch, _masked_word(tmp_path, 16))
    assert target.packing["clock_port_inset"] > 0
    assert target.bounds.size.x < old.bounds.size.x
    assert target.packing["unused_chunks_after"] < target.packing["unused_chunks_before"]
    assert all(p.z == target.bounds.max.z for p in target.exposed_ports.values())
    assert len(_literal_states(target.iter_placements())) == target.unique_blocks
    for tile in (*target.all_modules().values(), *target.all_facade_modules().values()):
        _literal(tile)
    assert chunks < logic._measure(old)[0]


def test_hidden_or_unmatched_clock_cannot_be_moved_as_data(tmp_path):
    part, _ = _routed(_rotate_word(tmp_path), **OPTIONS)
    tile, = part.placed.modules.values()
    assert tile.clock_delays
    assert not clock_row_moves(part.placed.modules, (), ())
    assert not clock_row_moves({("egress", 0, 0): tile}, (), (2,))
    tile.clock_delays.clear()
    assert not clock_row_moves(part.placed.modules, (2,), ())


def test_following_data_row_uses_the_released_clock_space():
    from itertools import chain
    from shamaos.hardware.external_router import _Escape
    from shamaos.hardware.local_router import LocalTile
    from shamaos.hardware.packed_parent_union import PackedParentUnion
    from shamaos.hardware.route_timing import iter_net_delays
    from test_fabric_routes import _literal_ticks
    from test_local_router import _prefix_domains

    domains, _, _, _ = _prefix_domains((0, 0))
    tiles = {}
    for i, physical in enumerate(domains[:2]):
        net, = physical.nets
        turns = {p.pos: _Escape(p.pos, p.pos.z + (6 if p.is_source else -6), p.pos.x + 16)
                 for p in (net.source, *net.sinks)}
        tile = LocalTile(physical, turns, {i: 1 + 4*i}, -44, -36, -32)
        if i == 1:
            tile.balance_net(i, {net.sinks[0].pos: 0})
        tiles["domain", i] = tile

    def inspect():
        volume = PackedParentUnion()
        for t in tiles.values():
            volume.add_tile(t)
        result = volume.finish(minimum_y=-60, maximum_y=319)
        states = _literal_states(chain.from_iterable(t.iter_placements() for t in tiles.values()))
        assert len(states) == result.unique_blocks
        ticks = {}
        for t in tiles.values():
            n, = t.physical.nets
            path, = iter_net_delays(t, n)
            ticks[n.bit] = _literal_ticks(states, path.source.pos, path.sink.pos)
            assert ticks[n.bit] == path.ticks
        return len(states), ticks

    blocks, before = inspect()
    moves = clock_row_moves(tiles, {1}, ())
    assert len(moves) == 2
    for key, bit, clock, delta in moves:
        tile = tiles[key]
        if clock:
            assert bit == 1 and delta % 4 == 0
            tile.tracks[bit] += delta // 4
            net, = tile.physical.nets
            tile.balance_net(bit, {net.sinks[0].pos: 0})
        else:
            assert bit == 0
            tile.row_offsets[bit] = delta
    # Data can reclaim one additional block beyond a four-block pitch.
    assert tiles["domain", 1].track_z(1) == tiles["domain", 0].track_z(0) + 3
    assert not clock_row_moves(tiles, {1}, ())
    reduced, after = inspect()
    assert reduced < blocks
    assert all(after[bit] < ticks for bit, ticks in before.items())
