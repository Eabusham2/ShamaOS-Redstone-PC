"""Prove the new shell escapes stay isolated and never reuse a moved contact."""
from dataclasses import replace
from itertools import chain

import pytest

from shamaos.hardware import shell_columns
from shamaos.hardware.external_router import ExternalNet
from shamaos.hardware.fabric_routes import plan_fabric_routes
from shamaos.hardware.interfaces import RoutingInterfaces
from shamaos.hardware.memory import DUST, SUPPORT
from shamaos.hardware.partition_placement import _literal_states
from shamaos.model import Box, Placement, Vec3
from test_fabric_routes import _literal_ticks


def _array(count=24):
    sources = tuple(Vec3(i*2,-59,0) for i in range(count))
    sinks = tuple(Vec3(i*3,-22,240) for i in range(count))
    nets = tuple(ExternalNet("s"+str(i),p,(q,)) for i,(p,q) in enumerate(zip(sources,sinks,strict=True)))
    box = Box(Vec3(0,-60,-8),Vec3(sources[-1].x,-59,0))
    pins = tuple(block for p in (*sources,*sinks) for block in
                 (Placement(p,DUST,"terminal"),Placement(p.offset(dy=-1),SUPPORT,"terminal")))
    links = RoutingInterfaces({**dict.fromkeys(sources, ("south",)), **dict.fromkeys(sinks, ("north",))},
                              pins,dict.fromkeys(sources,box),(box,),-60)
    return nets, links


def _plan(nets, links, **changes):
    options = dict(branch_y=-16,trunk_y=-12,minimum_y=-60,maximum_y=319,short_landings=True,
                   access=links.access,endpoint_bounds=links.endpoint_bounds,
                   obstacles=iter(links.obstacles),obstacle_bounds=links.obstacle_bounds,shell_columns=True)
    return plan_fabric_routes(nets,**{**options,**changes})


def test_adjacent_pins_keep_independent_signals_and_strength():
    nets, links = _array()
    plan = _plan(nets,links)
    cols = sorted(e.branch_x for e in plan.escapes.values())
    assert len(cols)==2*len(nets)
    assert min(b-a for a,b in zip(cols,cols[1:]))>=3
    states = _literal_states(chain(links.obstacles,plan.iter_placements()))
    estimates = {d.name:d.ticks for d in plan.iter_delays()}
    for n in nets:
        assert _literal_ticks(states,n.source,n.sinks[0]) == estimates[n.name]


def test_only_identical_geometry_can_reuse_prefixes(monkeypatch):
    nets, links = _array(8)
    real = shell_columns._route
    calls = []
    def checked(*args):
        calls.append(True)
        return real(*args)
    monkeypatch.setattr(shell_columns,"_route",checked)
    cache = []
    with shell_columns.repeat_geometry(cache):
        original = _plan(nets,links)
        moved = tuple(replace(n,sinks=nets[-1-i].sinks) for i,n in enumerate(nets))
        remapped = _plan(moved,links)
        assert len(calls)==1
        assert remapped.escapes==original.escapes and remapped.escapes is not original.escapes
        assert remapped.nets==moved and remapped.track_zs!=original.track_zs
        obstacle = Placement(nets[0].source.offset(dz=1),DUST,"other wire")
        with pytest.raises(ValueError,match="isolate physical endpoint"):
            _plan(nets,replace(links,obstacles=(*links.obstacles,obstacle)))
        assert len(calls)==2
        _plan(nets,links,branch_y=-15,trunk_y=-11)
        assert len(calls)==3
    _plan(nets,links)
    assert len(calls)==4
    with pytest.raises(ValueError,match="short landings"):
        _plan(nets,links,track_base_z=-100)


def test_interval_coloring_leaves_a_three_block_gap_between_overlapping_flats():
    a,b,c = Vec3(0,-59,2), Vec3(4,-59,2), Vec3(31,-59,2)
    runs = shell_columns.approach_runs({a:61,b:54,c:118},dict.fromkeys((a,b,c),("south",)),-30)
    # C starts at X=60. Only the shorter of the two slots is free.
    assert runs[a] == 6 and runs[b] == runs[c] == 9
