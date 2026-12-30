"""Physical bus isolation, strength, per-tap timing, replay and cost on a fixed map."""
from collections import Counter
from dataclasses import replace
from itertools import product

import pytest

from experiments.partition_placement.raised_exports.geometry_manifest import write_manifest
from shamaos import bounded_checkpoint as cp
from shamaos.hardware import leaf_bridges as bridges
from shamaos.hardware.local_router import LocalTile, _direct_escapes
from shamaos.hardware.memory import DUST, SUPPORT
from shamaos.hardware.partition_placement import PlacedCluster, translate_tile
from shamaos.hardware.register_timing import analyze_register_timing
from shamaos.hardware.route_timing import iter_net_delays, iter_route_delays
from shamaos.model import Vec3
from shamaos.synthesis import Endpoint, PhysicalNetlist, RoutedNet
from test_dense_routes import _literal
from test_geometry_manifest_replay import REPLAY
from test_inner_gate_placement import OPTIONS
from test_low_profile_wiring import _routed
from test_mchprs_runtime import run_case
from test_partition_density import _lanes, _read


def _fixture():
    # Middle driver feeds both directions. A second, unrelated value travels
    # beneath the common bus, through both aperture edges.
    origin = Vec3(32,20,32)
    lanes = {"source": 70, "near": 74, "left": 8, "middle": 36, "right": 125, "under": 56}
    bases = {key: origin.offset(dx=x) for key,x in lanes.items()}
    source = Endpoint("source","Y",bases["source"].offset(2,1),True)
    sinks = tuple(Endpoint(k, "A", bases[k].offset(dy=1), False)
                  for k in ("near","right","middle","left"))
    bus = RoutedNet(8,source,sinks,0)
    below = Endpoint("under","Y",bases["under"].offset(2,1),True)
    outer = Endpoint("port:q[0]","q",below.pos.offset(dz=14),False)
    flat = RoutedNet(9, below, (outer,), 0)
    netlist = PhysicalNetlist("leaf-0",origin,bases,dict.fromkeys(lanes,"BUF"),{},{"q":(outer.pos,)},
                               (bus,flat),(),packed_cells=True,folded_gates=True)
    all_escapes = bridges._escapes(bus,origin.z+5) | _direct_escapes(below.pos,outer.pos)
    return LocalTile(netlist,all_escapes,{},0,origin.y+7,origin.y+11), bus


def test_two_sided_rail_exact_geometry_and_clock_exclusion():
    tile, net = _fixture()
    states = _literal(tile)
    ops = tuple(tile.direct_run(net))
    assert len({p.pos for p in ops}) == len(ops)
    assert all(p.pos.offset(dy=-1) in states for p in ops if p.block != SUPPORT)
    arcs = {arc.sink.name:arc.ticks for arc in iter_net_delays(tile,net)}
    # The two diodes at the nearest tap are the send and receive legs.
    assert arcs["near"] == 2 < arcs["middle"] < arcs["left"]
    assert arcs["right"] > arcs["middle"]
    delta = Vec3(-132, 11, -68)
    assert {p.offset(delta.x,delta.y,delta.z):s for p,s in states.items()} == _literal(translate_tile(tile,delta))
    bad = tile.escapes.copy()
    pin = net.sinks[0].pos
    bad[pin] = replace(bad[pin], escape_z=bad[pin].escape_z+1)
    for bad_tile in (replace(tile,escapes=bad), replace(tile,tracks={8:0}), replace(tile,clock_delays={8:{}}),
                     replace(tile,overrides={net.source.pos:DUST})):
        with pytest.raises(ValueError,match="bus"):
            list(bad_tile.direct_run(net))


def test_refresh_budget_covers_each_uphill_and_downhill_run():
    src = Vec3(45,9,0)
    for step in (-1,1):
        for first in range(2,63):
            taps = (first, first+2, first+5, first+17, first+31)
            out = [src.offset(dx=i*step) for i in taps]
            rows = {step*(p.pos.x-src.x):p.block for p in bridges._rail(src,out,"rail") if p.block != SUPPORT}
            assert rows[0] == DUST
            # Include the four initial dust blocks and every descending stair.
            length = 4
            for i in range(1,max(taps)+1):
                if rows[i] == DUST:
                    length += 1
                else:
                    assert dict(rows[i].properties)["facing"] == ("west" if step == 1 else "east")
                    length = 0
                assert length <= 12
                if i in taps:
                    assert rows[i] == DUST and length+3 <= 12


def test_real_two_sided_bus_and_flat_underpass():
    tile, net = _fixture()
    origins = tile.physical.cell_origins
    inputs = {name:origins[name].offset(dy=1) for name in ("source","under")}
    outputs = {pin.name:pin.pos.offset(dx=2) for pin in net.sinks}
    outputs["flat"] = tile.physical.output_ports["q"][0]
    stages = []
    for a,b in product((False,True), repeat=2):
        stages.append(dict(ticks=28,drive={"source":a,"under":b},
                           expect={**{pin.name:a for pin in net.sinks},"flat":b}))
    result = run_case(tile.iter_placements(), inputs,outputs,stages+stages[::-1])
    assert not result["has_pending_ticks_after_scenario"]


def test_routed_bank_respects_the_same_handoff_and_replays_without_search(tmp_path,monkeypatch):
    graph = _read(tmp_path, *_lanes(6,4))
    with monkeypatch.context() as disabled:
        disabled.setattr(bridges,"rewire",lambda *args,**kwargs:None)
        before, area = _routed(graph,native=True,**OPTIONS)
    after, used = _routed(graph,native=True,**OPTIONS)
    assert after.plan == before.plan
    assert after.placed.unique_blocks < before.placed.unique_blocks and used <= area
    first, last = [analyze_register_timing(p.plan,p.placed,period_ticks=512) for p in (before,after)]
    assert first["registers"] == last["registers"] == 12
    assert last["hold_ok"] and last["setup_ok"] and last["complete"]
    assert last["minimum_clock_period_ticks"] <= first["minimum_clock_period_ticks"]
    assert len(list(iter_route_delays(after.plan,after.placed))) == after.plan["summary"]["original_sink_uses"]
    tile, = after.placed.modules.values()
    assert any(bridges.is_bridge(tile,n) and len(n.sinks)>1 for n in tile.physical.nets)
    assert not set(tile.clock_delays) - tile.tracks.keys()
    assert len(_literal(tile)) == after.placed.unique_blocks
    leaf = PlacedCluster(**{k:getattr(after.placed,k) for k in PlacedCluster.__dataclass_fields__})
    output = tmp_path/"bridge.json.gz"
    write_manifest(output,leaf,provenance={"scope":"paired leaves"})
    data = REPLAY.read_manifest(output,cp.sha(output))
    monkeypatch.setattr(bridges,"rewire",lambda *a,**kw:pytest.fail("replay triggered routing"))
    copy = REPLAY.restore_manifest(data)
    assert Counter(copy.iter_placements()) == Counter(leaf.iter_placements())
