"""Exercise a tall outward input arm and an already occupied stair bank."""
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

from shamaos.hardware import io_fringe
from shamaos.hardware.bounded_facade import EgressCluster
from shamaos.hardware.partition_placement import _literal_states
from shamaos.hardware.processor_channels import _isolate
from shamaos.hardware.route_timing import iter_net_delays
from shamaos.model import Box, Vec3
from test_fabric_routes import _literal_ticks
from test_mchprs_runtime import run_case
from test_processor_refresh import _tile


def _body():
    ctx = SimpleNamespace(clock_signals={}, minimum_y=2)
    pins = [(k, Vec3(x,5,74)) for k,x in (("send",306), ("a",620), ("b",900))]
    tile = _tile(1, {8:(pins,[80,96,114])}, 32, 186, {8:[-216,216,216]})
    point = Vec3(254,2,74)
    child = EgressCluster(0, Box(point,point), (), {}, {}, {}, 0)
    group = EgressCluster(1, Box(Vec3(0,2,23), Vec3(1116,190,114)), (child,),
                          {("domain",1):tile}, {}, {}, 0)
    return ctx, _isolate(ctx, group)


def _paths(body):
    tile, = body.modules.values()
    return list(iter_net_delays(tile, tile.physical.nets[0]))


def test_inward_arm_retains_fanout_contacts_and_matched_clock():
    ctx, body = _body()
    original = deepcopy(body)
    moved = io_fringe._inset(ctx, body)
    assert original == body
    assert moved.bounds.size.x < body.bounds.size.x-100
    assert moved.unique_blocks < body.unique_blocks
    states = _literal_states(moved.iter_placements())
    assert len(states) == moved.unique_blocks
    for a,b in zip(_paths(body), _paths(moved), strict=True):
        assert (a.source, a.sink) == (b.source, b.sink)
        assert _literal_ticks(states,b.source.pos,b.sink.pos) == b.ticks < a.ticks
    ctx.clock_signals = {8}
    assert io_fringe._inset(ctx, body) is body


def test_stair_search_uses_gaps_and_respects_headroom():
    # A wire on row 7 blocks 6, 7 and 8. The protected head at row 4
    # and the dust under the adjacent slope at row 9 leave row 5 free.
    active = {(14,9):1 << 7, (15,12):1 << 9}
    air = {(14,9):1 << 4}
    path = [Vec3(14,9,0)]
    heads = [Vec3(15,12,0)]
    assert io_fringe._slot(active, air, 4, 12, path, heads) == 5
    assert io_fringe._slot(active, air, 6, 12, path, heads) == 10
    assert io_fringe._slot(active, air, 6, 9, path, heads) == 9
    assert io_fringe._slot(active, air, 7, 10, [Vec3(14,9,-2)], ()) == 7


def test_interleaved_bank_shortens_the_rises_without_reprogramming_clocks():
    ctx, body = _body()
    moved = _isolate(ctx, io_fringe._repack(ctx, body, 74))
    assert moved.unique_blocks < body.unique_blocks
    states = _literal_states(moved.iter_placements())
    for a,b in zip(_paths(body), _paths(moved), strict=True):
        assert _literal_ticks(states,b.source.pos,b.sink.pos) == b.ticks <= a.ticks
    tile, = body.modules.values()
    ctx.clock_signals = {8}
    assert io_fringe._repack(ctx, body, 74) is body
    protected = replace(body, modules={("domain",1):replace(tile, clock_delays={8:{}})})
    ctx.clock_signals = {}
    assert io_fringe._repack(ctx, protected, 74) is protected


def test_reflected_turn_transmits_both_edges_to_both_receivers():
    ctx, body = _body()
    moved = io_fringe._inset(ctx, body)
    assert moved is not body
    paths = _paths(moved)
    duration = max(p.ticks for p in paths)+10
    pattern = [True,False,True,False]
    report = run_case(moved.iter_placements(), {"send":paths[0].source.pos.offset(dz=-2)},
                      {p.sink.pin:p.sink.pos for p in paths},
                      [dict(ticks=duration,drive={"send":v}) for v in pattern], capture_trace=True)
    waveform = [v for v in pattern for _ in range(duration)]
    for path in paths:
        expected = ([False]*(path.ticks-1)+waveform)[:len(waveform)]
        assert report["traces"][path.sink.pin] == expected
