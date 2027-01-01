"""Exercise uninterrupted data crossings, independent clocks and pin identity."""
from copy import deepcopy
from dataclasses import replace
from itertools import chain

import pytest

from shamaos import bounded_checkpoint, placement_restart, port_shelf
from shamaos.bounded_system import BoundedPartition
from shamaos.geometry_archive import ChunkedWriter
from shamaos.hardware import bounded_facade, logic_compaction, pin_array
from shamaos.hardware.deferred_translation import finish_parent, trial_children
from shamaos.hardware import group_wires, processor_array, processor_channels
from shamaos.hardware.local_router import LocalTile
from shamaos.hardware.partition_placement import PlacementError, _literal_states, translate_tile
from shamaos.hardware.route_timing import iter_net_delays
from shamaos.model import Vec3
from test_fabric_routes import _literal_ticks
from test_group_wires import _domains
from test_mchprs_runtime import run_case
from test_middle_stacks import _register_array
from test_pin_array import _checked, _context


def _two_rows():
    # Four independently routed domains. Move the receivers across an
    # additional row of logic and retain each original northbound escape.
    ctx, _, folded = _domains()
    modules = {}
    for k, tile in folded.modules.items():
        routes = tile.escapes.copy()
        nets = []
        for net in tile.physical.nets:
            sink, = net.sinks
            p = sink.pos.offset(dz=140)
            e = routes.pop(sink.pos)
            routes[p] = replace(e, endpoint=p, escape_z=e.escape_z+140)
            nets.append(replace(net, sinks=(replace(sink, pos=p),)))
        modules[k] = replace(tile, physical=replace(tile.physical, nets=tuple(nets)), escapes=routes)
    return ctx, group_wires._recount(ctx, replace(folded, modules=modules))


def _blocks(node):
    return chain.from_iterable(t.iter_placements() for t in node.modules.values())


def test_two_rows_keep_every_endpoint_and_each_clock_repeater():
    ctx, original = _two_rows()
    saved = deepcopy(original)
    trial = processor_channels.cross_rows(ctx, original)
    assert original == saved and trial.unique_blocks < original.unique_blocks
    assert trial.packing["interior_turns"] == 23
    assert processor_channels.cross_rows(ctx, trial) is trial
    literal = _literal_states(_blocks(trial))
    assert len(literal) == trial.unique_blocks
    assert group_wires._recount(ctx, trial) == trial
    shift = Vec3(-29, 6, -17)
    for k, tile in trial.modules.items():
        prior = original.modules[k]
        assert tile.physical == prior.physical
        bounded_checkpoint.checked_dataclass(tile, LocalTile)
        bounded_checkpoint.checked_dataclass(translate_tile(tile, shift), LocalTile)
        for net in tile.physical.nets:
            old, = iter_net_delays(prior, net)
            new, = iter_net_delays(tile, net)
            assert (old.source, old.sink) == (new.source, new.sink)
            assert _literal_ticks(literal, new.source.pos, new.sink.pos) == new.ticks <= old.ticks
            if net.bit in ctx.clock_signals:
                assert tile.escapes[new.source.pos] == prior.escapes[new.source.pos]
                assert old == new
            else:
                assert tile.escapes[new.source.pos].branch_direction == 1
                assert tile.escapes[new.sink.pos].branch_direction == -1


def test_opposite_turns_deliver_transitions_without_glitches():
    ctx, original = _two_rows()
    trial = processor_channels.cross_rows(ctx, original)
    assert trial.unique_blocks < original.unique_blocks
    nets = [(t, n) for t in trial.modules.values() for n in t.physical.nets]
    src = {str(n.bit):n.source.pos.offset(dz=-2) for _,n in nets}
    dst = {str(n.bit):n.sinks[0].pos for _,n in nets}
    steps = [dict(ticks=110, drive={k:bool(word & (1<<(int(k)-1))) for k in src})
             for word in (0x555555, 0xaaaaaa, 0xffffff, 0x020802, 0)]
    trace = run_case(_blocks(trial), src, dst, steps, capture_trace=True)
    for t, n in nets:
        key = str(n.bit)
        delay, = iter_net_delays(t, n)
        levels = [s["drive"][key] for s in steps for _ in range(s["ticks"])]
        expected = [False]*(delay.ticks-1) + levels
        assert trace["traces"][key] == expected[:len(levels)]


def test_bad_isolation_returns_the_original_without_mutation(monkeypatch):
    ctx, original = _two_rows()
    saved = deepcopy(original)

    def obstructed(context, trial):
        raise PlacementError("occupied stair head")

    monkeypatch.setattr(processor_channels, "_isolate", obstructed)
    assert processor_channels.cross_rows(ctx, original) is original
    assert saved == original


def test_blocked_bend_and_near_receiver_limit_the_transfer_window():
    _, node = _two_rows()
    tile = next(iter(node.modules.values()))
    net = tile.physical.nets[0]
    assert len(processor_channels._windows(tile, net, set()).ranges) == 1
    run = processor_channels._windows(tile, net, {net.source.pos})
    assert len(run.ranges) == 2
    for lo, hi in run.ranges:
        for z in range(lo, hi+1):
            assert all(abs(q-z) >= 12 for q in run.taps)
            assert sum(abs(q-z) for q in run.taps) <= sum(q-run.old for q in run.taps)


def test_projection_check_rejects_a_single_slow_pin_lost_output_or_changed_tie():
    prior = dict(input_to_register=[dict(port="d", index=i, max_ticks=delay)
                                    for i, delay in enumerate((23, 80))],
                 register_to_output=[dict(port="q", index=0, max_ticks=32)],
                 input_to_output=[], constant_outputs=[dict(port="flag", index=0, value=1)])
    revised = deepcopy(prior)
    revised["input_to_register"][0]["max_ticks"] -= 1
    assert port_shelf._preserves_projections(prior, revised)
    revised["input_to_register"][0]["max_ticks"] += 2
    assert not port_shelf._preserves_projections(prior, revised)
    assert not port_shelf._preserves_projections(prior, dict(prior, register_to_output=[]))
    assert not port_shelf._preserves_projections(prior, dict(prior, constant_outputs=[]))


@pytest.mark.parametrize("option,array", [(1,True), (True,False), (True,1)])
def test_processor_rows_require_an_explicit_pin_array(tmp_path, option, array):
    with pytest.raises(ValueError, match="processor rows"):
        port_shelf.recenter({}, "u_cpu", tmp_path/"untouched", fold=True, middle=True,
                            pin_array=array, processor_rows=option)
    assert not (tmp_path/"untouched").exists()


def test_unplaceable_wire_keeps_its_whole_domain_and_existing_lower_plane():
    from types import SimpleNamespace
    run = processor_channels._Run
    fixed = (0, 5)
    cramped = (1, 7)
    other = (1, 9)
    independent = (2, 10)
    runs = {
        fixed:run(1, 12, 0, (12, 12), ((0, 0),)),
        cramped:run(1, 12, 0, (12, 12), ((0, 0),)),
        other:run(6, 25, 16, (40, 40), ((16, 28),)),
        independent:run(9, 20, 4, (28, 28), ((4, 16),)),
    }
    tiles = {i:SimpleNamespace(lower_bits={7} if i == 1 else set()) for i in range(3)}
    rows, blocked = processor_channels._schedule(runs, tiles, {fixed})
    assert blocked == {1}
    assert rows[fixed] == rows[cramped] == 0
    assert rows[other] == 16 and rows[independent] == 13


def test_fanout_keeps_both_receivers_and_their_independent_delays():
    ctx, node = _two_rows()
    k, tile = next(iter(node.modules.items()))
    driver, peer, *tail = tile.physical.nets
    shared = replace(driver, sinks=(*driver.sinks, *peer.sinks))
    revised = replace(tile, physical=replace(tile.physical, nets=(shared, *tail)),
                      escapes={p:e for p,e in tile.escapes.items() if p != peer.source.pos},
                      tracks={b:x for b,x in tile.tracks.items() if b != peer.bit},
                      row_offsets={b:x for b,x in tile.row_offsets.items() if b != peer.bit},
                      lower_bits=tile.lower_bits-{peer.bit})
    body = group_wires._recount(ctx, replace(node, modules={**node.modules, k:revised}))
    new = processor_channels.cross_rows(ctx, body)
    assert new.unique_blocks < body.unique_blocks
    states = _literal_states(_blocks(new))
    before = list(iter_net_delays(revised, shared))
    after = list(iter_net_delays(new.modules[k], shared))
    assert len(after) == 2
    for a, b in zip(before, after, strict=True):
        assert a.sink == b.sink and a.source == b.source
        assert _literal_ticks(states, b.source.pos, b.sink.pos) == b.ticks <= a.ticks


def _registered_pair(tmp_path):
    """Two paired logic rows, a deliberately long landing and eight real DFFs."""
    part = _register_array(tmp_path)
    ctx = _context(part.plan)
    root = part.placed
    core, = [c for c in root.children if not c.exposed_ports]
    kids = trial_children(ctx, core.cluster_id, core.children)
    keys = [c.cluster_id for c in kids]
    rows = [[(k,) for k in pair] for pair in (keys[:2], keys[2:])]
    sizes = {c.cluster_id:c.bounds.size for c in kids}
    offsets = logic_compaction._positions(rows, sizes, 64, 290)
    moved = []
    for c in kids:
        p, q = offsets[c.cluster_id], c.bounds.min
        moved.append(c.translated(Vec3(p.x-q.x, ctx.minimum_y+p.y-q.y, p.z-q.z)))
    fresh = bounded_facade._connect_attempt(ctx, core.cluster_id, tuple(moved), 145, {}, 136,
                                            dense="levels", clock_padding=32)
    bounded_facade._match_subtree(ctx, fresh)
    body = finish_parent(fresh)
    groups = tuple(body if c is core else c.translated(Vec3(0, 0, body.bounds.max.z+74-c.bounds.max.z))
                   for c in root.children)
    rebuilt = bounded_facade._connect_attempt(ctx, root.cluster_id, groups, 150, {}, 86, dense="levels")
    bounded_facade._match_subtree(ctx, rebuilt)
    aligned = pin_array.connect(ctx, rebuilt, 82, "u_cpu")
    unit = BoundedPartition(part.graph, part.plan, aligned, -61, 287)
    unit.audit()
    return unit, ctx


def test_real_aligned_processor_replays_its_clocks_and_directed_contacts(tmp_path):
    part, ctx = _registered_pair(tmp_path)
    original = deepcopy(part)
    selected, cost, timing = port_shelf.processor_row_root(ctx, part.graph, part.placed, 82, "u_cpu")
    assert cost[1] < original.placed.unique_blocks and timing["registers"] == 8
    assert timing["complete"] and timing["hold_ok"] and timing["setup_ok"]
    dz = selected.bounds.max.z-original.bounds.max.z
    assert dz < 0
    assert selected.exposed_ports == {k:p.offset(dz=dz) for k,p in original.placed.exposed_ports.items()}
    path = tmp_path/"replay.pickle"
    with path.open("wb") as stream:
        ChunkedWriter(stream, protocol=5).dump(selected)
    loaded = placement_restart._read(path, bounded_checkpoint.sha(path),
                                     bounded_checkpoint.geometry_reader(path.stat().st_size, path))
    placement_restart._verify_subtree(ctx, loaded, loaded.cluster_id, 82)
    result = _checked(original, loaded)
    assert result.input_clock_loads()["clk", 0][1] == 8
    assert result.input_clock_loads()["clk", 0][0] <= original.input_clock_loads()["clk", 0][0]
    assert loaded == selected


def test_processor_clocks_and_both_rows_run_without_lost_words(tmp_path):
    part, ctx = _registered_pair(tmp_path)
    new = processor_array.connect(ctx, part.placed, 82, "u_cpu")
    origin = new.bounds.min
    unit = BoundedPartition(part.graph, part.plan, new, -61, 287).translated(
        Vec3(16-origin.x, 16-origin.y, 16-origin.z))
    inputs = {f"{k}{i}":p for k,pins in unit.input_ports.items() for i,p in enumerate(pins)}
    outputs = {f"q{i}":p for i,p in enumerate(unit.output_ports["q"])}
    ticks = unit.input_clock_loads()["clk", 0][0]+256
    steps = []
    for word in (15, 0, 1, 7, 11, 6, 9, 14):
        steps.append(dict(ticks=ticks, drive={f"d{i}":bool(word & (1<<i)) for i in range(4)}))
        for _ in range(2):
            word &= (word << 1) | (word >> 3)
            steps.extend((dict(ticks=ticks, drive={"clk0":True}), dict(ticks=ticks, drive={"clk0":False})))
        steps[-1]["expect"] = {f"q{i}":bool(word & (1<<i)) for i in range(4)}
    report = run_case(unit.iter_placements(), inputs, outputs, steps, initial_ticks=2*ticks)
    assert not report["has_pending_ticks_after_scenario"]


def test_checked_promotion_refuses_one_late_contact_even_when_period_passes(tmp_path, monkeypatch):
    part, ctx = _registered_pair(tmp_path)
    original = port_shelf._timing

    def damaged(plan, node, name):
        row = original(plan, node, name)
        if node.packing.get("processor_rows"):
            row["input_to_register"][0]["max_ticks"] += 1000
        return row

    monkeypatch.setattr(port_shelf, "_timing", damaged)
    with pytest.raises(PlacementError, match="timing margin"):
        port_shelf.processor_row_root(ctx, part.graph, part.placed, 82, "u_cpu")


def test_prior_branch_budget_follows_the_actual_landing_translation():
    ctx, body = _two_rows()
    t = next(iter(body.modules.values()))
    net = t.physical.nets[0]
    translated = translate_tile(t, Vec3(21, 0, -36))
    moved = translated.physical.nets[0]
    # Deliberately back up the provisional trunk on both endpoints.
    candidate = replace(translated, track_base_z=translated.track_base_z-40)
    run = processor_channels._windows(candidate, moved, set(), t)
    assert run.old == candidate.track_z(net.bit)
    assert run.ranges[0][0] == t.track_z(net.bit)-36 == run.old+40
    assert processor_array._preserves_links(body, processor_channels.cross_rows(ctx, body, reference=body))
    k = next(iter(body.modules))
    assert not processor_array._preserves_links(body, replace(body, modules={**body.modules, k:candidate}))


def test_matched_clock_return_preserves_all_its_real_downstream_sinks(tmp_path):
    part, ctx = _registered_pair(tmp_path)
    body, = [c for c in part.placed.children if not c.exposed_ports]
    saved = deepcopy(body)
    trial = processor_array.shorten_clock(ctx, body)
    assert saved == body and trial.unique_blocks < body.unique_blocks
    assert trial.terminals == body.terminals
    assert trial.packing["clock_return_saved"] > 0
    assert trial.packing["clock_return_saved"] % 4 == 0
    literal = _literal_states(trial.iter_placements())
    assert len(literal) == trial.unique_blocks
    for k, tile in trial.modules.items():
        old = body.modules[k]
        if not old.clock_delays:
            assert tile == old
        for n in tile.physical.nets:
            for a,b in zip(iter_net_delays(old, n), iter_net_delays(tile, n), strict=True):
                if n.bit not in old.clock_delays:
                    assert a == b
                assert _literal_ticks(literal, b.source.pos, b.sink.pos) == b.ticks
    assert bounded_facade._match_subtree(ctx, trial)[2]["clock_leaves"] == 8
