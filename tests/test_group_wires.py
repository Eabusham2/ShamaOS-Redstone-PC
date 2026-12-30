"""Independently check shared data levels across several routed domains."""
from collections import defaultdict
from dataclasses import replace
from itertools import chain
from random import Random
from types import SimpleNamespace

import pytest

from shamaos.hardware import group_wires
from shamaos.hardware.bounded_facade import EgressCluster
from shamaos.hardware.leaf_trunks import verify_lower_rows
from shamaos.hardware.partition_placement import _literal_states
from shamaos.hardware.route_timing import iter_net_delays
from shamaos.model import Box, Vec3
from test_fabric_routes import _literal_ticks
from test_layered_trunks import _bus
from test_mchprs_runtime import run_case


def test_conflicting_intervals_do_not_share_a_trunk_or_touch_adjacent_stairs():
    rng = Random(805)
    for _ in range(100):
        spans = {}
        rows = {}
        keys = [(i%3,i//3) for i in range(64)]
        for i,key in enumerate(keys):
            west = rng.randint(-80,80)
            spans[key] = (west,west+rng.randrange(1,80),38,rng.randint(2,8))
            rows[key] = 34-3*i
        fixed = set(rng.sample(keys,4))
        moves,lowered = group_wires._place_rows(spans,rows,fixed,12)
        assert moves and lowered and not fixed.intersection(moves)
        assert all(z>rows[k] and z<=(12 if k in lowered else 38) for k,z in moves.items())
        planes = defaultdict(list)
        for key,(left,right,*_) in spans.items():
            z = moves.get(key,rows[key])
            low = key in lowered
            for x0,x1,z0 in planes[low]:
                if not (right+2<x0 or x1+2<left):
                    assert abs(z-z0)>=(4 if low else 3)
            planes[low].append((left,right,z))


def _domains():
    source,_ = _bus(24,4)
    base = source.tile
    tiles = {}
    for i in range(4):
        nets = base.physical.nets[i::4]
        ports = {p.pos for n in nets for p in (n.source,*n.sinks)}
        tiles["domain",i] = replace(base, physical=replace(base.physical,top=f"domain-{i}",nets=nets),
            escapes={p:base.escapes[p] for p in ports},tracks={n.bit:base.tracks[n.bit] for n in nets})
    ctx = SimpleNamespace(minimum_y=2,clock_signals={23})
    child = SimpleNamespace(bounds=Box(Vec3(0,2,97),Vec3(140,5,97)),unique_blocks=0)
    parent = EgressCluster(cluster_id=8,children=(child,),modules=tiles,ports={},terminals={},
        bounds=Box(Vec3(0,2,-8),Vec3(360,28,120)),unique_blocks=0,shared_contacts={},packing={})
    original = group_wires._recount(ctx,parent)
    return ctx,original,group_wires.fold_wires(ctx,original,minimum_blocks=1,recursive=False)


def test_banked_data_recounts_full_literal_union_and_keeps_reserved_clock():
    ctx,old,new = _domains()
    assert set(old.modules)==set(new.modules)
    assert all(t.lower_bits for t in new.modules.values())
    assert not any(t.lower_bits for t in old.modules.values())
    assert new.unique_blocks < old.unique_blocks
    assert group_wires.fold_wires(ctx,new,minimum_blocks=1,recursive=False) is new
    literal = _literal_states(chain.from_iterable(t.iter_placements() for t in new.modules.values()))
    assert len(literal)==new.unique_blocks
    for key,tile in new.modules.items():
        verify_lower_rows(tile)
        for net in tile.physical.nets:
            delay, = iter_net_delays(tile,net)
            former, = iter_net_delays(old.modules[key],net)
            assert _literal_ticks(literal,delay.source.pos,delay.sink.pos)==delay.ticks<=former.ticks
            if net.bit in ctx.clock_signals:
                assert net.bit not in tile.lower_bits
                assert tile.track_z(net.bit)==old.modules[key].track_z(net.bit)
                assert delay==former


def test_both_levels_and_all_four_domains_propagate_concurrently():
    _,_,new = _domains()
    assert new.packing["folded_data_trunks"]>=4
    wires = [(tile,net) for tile in new.modules.values() for net in tile.physical.nets]
    inputs = {str(n.bit):n.source.pos.offset(dz=-2) for _,n in wires}
    outputs = {str(n.bit):n.sinks[0].pos for _,n in wires}
    steps = [dict(drive={k:bool(mask&1<<(int(k)-1)) for k in inputs},ticks=90)
             for mask in (0xaaaaaa,0x555555,0x0f0f0f,0xf0f0f0,0xffffff,0)]
    blocks = chain.from_iterable(t.iter_placements() for t in new.modules.values())
    result = run_case(blocks,inputs,outputs,steps,capture_trace=True)
    for tile,net in wires:
        delay, = iter_net_delays(tile,net)
        key = str(net.bit)
        expected = [False]*(delay.ticks-1)+[s["drive"][key] for s in steps for _ in range(s["ticks"])]
        assert result["traces"][key]==expected[:540]
