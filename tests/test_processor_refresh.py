"""Directed contact, stair and spacing tests without creating a Minecraft save."""
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import pytest

from shamaos import processor_refresh
from shamaos.hardware import nested_tracks, processor_gap, stair_handoffs, terminal_handoffs
from shamaos.hardware.bounded_facade import EgressCluster
from shamaos.hardware.external_router import _Escape
from shamaos.hardware.local_router import LocalTile, _direct_escapes
from shamaos.hardware.partition_placement import PlacementError, _literal_states
from shamaos.hardware.processor_channels import _isolate
from shamaos.hardware.route_timing import iter_net_delays
from shamaos.model import Box, Vec3
from shamaos.synthesis import Endpoint, PhysicalNetlist, RoutedNet
from test_fabric_routes import _literal_ticks
from test_mchprs_runtime import run_case


def _tile(number, points, rows, y, runs):
    escapes, tracks, nets = {}, {}, []
    for bit, (positions, turns) in points.items():
        ends = [Endpoint(f"boundary:{name}", name, p, i == 0)
                for i,(name,p) in enumerate(positions)]
        nets.append(RoutedNet(bit, ends[0], tuple(ends[1:]), 0))
        if turns is None:
            escapes.update(_direct_escapes(ends[0].pos, ends[1].pos))
        else:
            tracks[bit] = 0
            for p,turn,reach in zip(ends, turns, runs[bit], strict=True):
                escapes[p.pos] = _Escape(p.pos, turn, p.pos.x+reach)
    physical = PhysicalNetlist(f"domain-{number}", Vec3(0,2,0), {}, {}, {}, {}, tuple(nets), (),
                               minimum_build_y=2)
    return LocalTile(physical, escapes, tracks, rows, y, y+4)


def _fixture(*, direct=False):
    ctx = SimpleNamespace(clock_signals={}, minimum_y=2)
    point = Vec3(300,5,180)
    source = Vec3(12,5,228)
    targets = [Vec3(x,5,74) for x in ((300,) if direct else (30,580))]
    pin = {"contact":dict(position=point, source_terminal="outside", sink_terminal="inside",
                           bit=3, parent_cluster=2, child_cluster=1)}
    front = _tile(2, {3:([("source", source), ("outside", point)], [234,186])},
                  120, 120 if direct else 44, {3:[134,134] if direct else [42,42]})
    pins = [("inside", point), *((f"target{i}", p) for i,p in enumerate(targets))]
    if direct:
        back = _tile(1, {3:(pins, None), 4:([("p", Vec3(490,5,74)), ("q", Vec3(580,5,74))], [80,80])},
                     32, 52, {4:[54,54]})
    else:
        back = _tile(1, {3:(pins, [174,80,80])}, 32, 20, {3:[16,16,16]})
    ghost = EgressCluster(0, Box(Vec3(36,2,23), Vec3(36,2,23)), (), {}, {}, {}, 0)
    inner = EgressCluster(1, Box(Vec3(0,2,0), Vec3(700,56,180)), (ghost,),
                         {("domain",1):back}, {"inside":point}, {}, 0)
    inner = _isolate(ctx, inner)
    outer = EgressCluster(2, Box(Vec3(0,2,0), Vec3(700,130,260)), (inner,), {("domain",2):front},
                         {"outside":point, "inside":point}, {}, 0, pin)
    return ctx, _isolate(ctx, outer), source, targets


def _ticks(root):
    first, second = [root.all_modules()["domain", i] for i in (2,1)]
    leg, = iter_net_delays(first, first.physical.nets[0])
    tail = list(iter_net_delays(second, second.physical.nets[0]))
    assert all(leg.sink.pos == t.source.pos for t in tail)
    return [leg.ticks+t.ticks for t in tail]


@pytest.mark.parametrize("direct", [False, True])
def test_shared_contact_preserves_all_directed_sinks_and_literal_delays(direct):
    ctx, before, source, targets = _fixture(direct=direct)
    saved = deepcopy(before)
    build = stair_handoffs.lift if direct else terminal_handoffs.shift_handoffs
    after = build(ctx, before)
    assert before == saved
    assert after.unique_blocks < before.unique_blocks
    origin = before.terminals["inside"]
    new = after.terminals["inside"]
    assert new == after.children[0].terminals["inside"] == after.terminals["outside"]
    assert new == after.shared_contacts["contact"]["position"]
    if direct:
        assert new.y > origin.y and new.x == origin.x
    else:
        assert new.x < origin.x and new.y == origin.y
    old, current = _ticks(before), _ticks(after)
    assert current[0] < old[0] and all(a <= b for a,b in zip(current, old, strict=True))
    states = _literal_states(after.iter_placements())
    assert len(states) == after.unique_blocks
    for pin,delay in zip(targets, current, strict=True):
        assert _literal_ticks(states, source, pin) == delay


@pytest.mark.parametrize("direct", [False, True])
def test_rising_and_fanout_handoffs_switch_without_lost_transitions(direct):
    ctx, root, source, targets = _fixture(direct=direct)
    build = stair_handoffs.lift if direct else terminal_handoffs.shift_handoffs
    new = build(ctx, root)
    assert new.unique_blocks < root.unique_blocks
    delays = _ticks(new)
    step = max(delays)+10
    steps = [dict(drive={"x":v}, ticks=step) for v in (True, False, True, False)]
    result = run_case(new.iter_placements(), {"x":source.offset(dz=-2)},
                      {str(i):p for i,p in enumerate(targets)}, steps, capture_trace=True)
    pattern = [s["drive"]["x"] for s in steps for _ in range(step)]
    for i,d in enumerate(delays):
        assert result["traces"][str(i)] == ([False]*(d-1)+pattern)[:len(pattern)]


def test_a_reserved_clock_never_moves_as_ordinary_data():
    ctx, root, _, _ = _fixture()
    ctx.clock_signals = {3}
    assert terminal_handoffs.shift_handoffs(ctx, root) is root


def test_tight_pitch_requires_the_northern_bends_to_clear_the_southern_rail():
    a = (("domain",1),1)
    b = (("domain",2),2)
    starts = {a:(16,54,(40,100),False,False), b:(10,54,(20,120),False,False)}
    assert nested_tracks._order(starts, hold=True) == {a:54, b:52}
    same = (("domain",1),2)
    old = {a:starts[a], same:starts[b]}
    assert nested_tracks._order(old, hold=True)[same] <= 51
    outer = {a:starts[a], b:(10,54,(20,60,120),False,True)}
    assert nested_tracks._order(outer, hold=True)[b] == 10


def test_recipe_rejects_other_components_and_existing_destinations(tmp_path):
    with pytest.raises(ValueError, match="CPU or GPU"):
        processor_refresh.refresh({}, "u_panel", tmp_path)
    with pytest.raises(ValueError, match="new destination"):
        processor_refresh.refresh({"top":"shama_cpu"}, "u_cpu", tmp_path)


def _nested():
    ctx = SimpleNamespace(clock_signals={}, minimum_y=2)
    modules = {}
    for i,(a,b,z) in enumerate(((22,560,35), (90,470,43))):
        locations = [(f"a{i}", Vec3(a,5,74)), (f"b{i}", Vec3(b,5,74))]
        modules["domain",i] = _tile(i, {i: (locations, [80,80])}, z, 20, {i:[16,16]})
    ghost = EgressCluster(0, Box(Vec3(36,2,23), Vec3(36,2,23)), (), {}, {}, {}, 0)
    body = EgressCluster(1, Box(Vec3(0,2,0), Vec3(700,56,180)), (ghost,), modules, {}, {}, 0)
    return ctx, _isolate(ctx, body)


def test_two_block_spacing_checks_the_actual_direction_of_each_tap():
    ctx, body = _nested()
    new = nested_tracks._fit(ctx, body, 1)
    assert new.unique_blocks < body.unique_blocks
    outer, inner = [new.modules["domain",i] for i in range(2)]
    assert inner.track_z(1)-outer.track_z(0) == 2
    bad = {("domain",0):replace(outer, row_offsets={0:inner.track_z(1)-outer.track_base_z}),
           ("domain",1):replace(inner, row_offsets={1:outer.track_z(0)-inner.track_base_z})}
    with pytest.raises(PlacementError):
        _isolate(ctx, replace(new, modules=bad))


def test_neighbors_on_tight_rows_alternate_without_glitches():
    ctx, body = _nested()
    new = nested_tracks._fit(ctx, body, 1)
    assert new.unique_blocks < body.unique_blocks
    paths = [next(iter_net_delays(t, t.physical.nets[0])) for t in new.modules.values()]
    src = {str(p.bit):p.source.pos.offset(dz=-2) for p in paths}
    dst = {str(p.bit):p.sink.pos for p in paths}
    steps = [dict(ticks=105, drive={str(i):bool(word & (1<<i)) for i in range(2)}) for word in (1,2,3,0)]
    report = run_case(new.iter_placements(), src, dst, steps, capture_trace=True)
    for path in paths:
        key = str(path.bit)
        pattern = [s["drive"][key] for s in steps for _ in range(s["ticks"])]
        assert report["traces"][key] == ([False]*(path.ticks-1)+pattern)[:len(pattern)]


def test_gap_bounds_never_cross_an_existing_turn():
    run = 44, ((14, 20, 1, 1), (100, 106, 120, -1))
    for distance in range(4, 56, 4):
        low, high = processor_gap._bounds(run, 14, distance)
        for z in range(low, high+1):
            assert z >= 20+distance+12 and z <= 106-12
            assert abs(z-20-distance)+abs(106-z) <= 86


def test_complete_processor_reopens_and_replays_the_directed_clock(tmp_path):
    from shamaos import bounded_checkpoint, placement_restart, port_shelf
    from shamaos.geometry_archive import ChunkedWriter
    from test_interior_rows import _processor
    from test_pin_array import _checked

    part, ctx = _processor(tmp_path, 8)
    active, _, _ = port_shelf.interior_row_root(ctx, part.graph, part.placed, 114, "u_cpu")
    original = replace(part, placed=deepcopy(active))
    adjusted = processor_refresh.optimize(ctx, part.graph, active, 114, "u_cpu")
    assert adjusted.unique_blocks < original.placed.unique_blocks
    file = tmp_path/"processor.pickle"
    with file.open("wb") as out:
        ChunkedWriter(out, protocol=5).dump(adjusted)
    replay = placement_restart._read(file, bounded_checkpoint.sha(file),
                                     bounded_checkpoint.geometry_reader(file.stat().st_size, file))
    assert replay == adjusted
    placement_restart._verify_subtree(ctx, replay, replay.cluster_id, 114)
    result = _checked(original, replay)
    assert result.input_clock_loads()["clk", 0][1] == 16
