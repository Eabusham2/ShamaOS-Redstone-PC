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


def test_unused_counter_taps_stay_obstacles_without_getting_their_own_wire(monkeypatch):
    from shamaos.hardware import register_bank_boundary
    nets,links = _array(4)
    spare = Vec3(140,-59,0)
    links = replace(links,access={**links.access,spare:("south",)},
                    obstacles=(*links.obstacles,Placement(spare,DUST,"unselected")))
    monkeypatch.setattr(register_bank_boundary,"plan_register_prefixes",lambda *a,**kw:{})
    proposal = shell_columns.Approach(early=frozenset((spare,)),front=-30,ordered=True,tiers=(-65,20))
    plan = _plan(nets,links,register_bank=object(),column_pitch=2,column_center=10,approach=proposal)
    assert plan.escapes.keys()==set(links.access)-{spare}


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


def test_two_block_parallel_branches_keep_three_block_turns_and_clock_clearance():
    from shamaos.hardware.compact_links import close_shell_tracks
    from test_wall_routes import _check_isolation

    nets, links = _array(32)
    base = _plan(nets,links)
    trial = close_shell_tracks(_plan(nets,links,column_pitch=2),links)
    coords = sorted(e.branch_x for e in trial.escapes.values())
    assert min(b-a for a,b in zip(coords,coords[1:]))==2
    assert trial.track_spacing==3 and len(set(z%3 for z in trial.track_zs))==1
    assert trial.report()["emitted_route_placements"]<base.report()["emitted_route_placements"]
    _check_isolation(trial,links.obstacles)
    states = _literal_states(chain(links.obstacles,trial.iter_placements()))
    limits = {d.name:d.ticks for d in trial.iter_delays()}
    for n in nets:
        assert _literal_ticks(states,n.source,n.sinks[0])==limits[n.name]
    for invalid in (1,True,2.0,4):
        with pytest.raises(ValueError,match="dedicated"):
            _plan(nets,links,column_pitch=invalid)
    with pytest.raises(ValueError,match="dedicated"):
        _plan(nets,links,column_pitch=2,shell_columns=False)


def test_two_block_receivers_remain_isolated_in_redstone_engine():
    from shamaos.hardware.compact_links import close_shell_tracks
    from test_mchprs_runtime import run_case

    nets,links = _array(16)
    plan = close_shell_tracks(_plan(nets,links,column_pitch=2),links)
    def move(p):
        return p.offset(300,80,180)
    inputs = {n.name:move(n.source).offset(dz=-2) for n in nets}
    outputs = {n.name:move(n.sinks[0]) for n in nets}
    blocks = [replace(p,pos=move(p.pos)) for p in chain(links.obstacles,plan.iter_placements())]
    steps = [dict(drive={n.name:bool(word&(1<<i)) for i,n in enumerate(nets)},ticks=100)
             for word in (0xaaaa,0x5555,0x00ff,0xff00,0xffff,0)]
    observed = run_case(blocks,inputs,outputs,steps,capture_trace=True)
    for path in plan.iter_delays():
        key = path.name
        expected = [False]*(path.ticks-1)+[s["drive"][key] for s in steps for _ in range(s["ticks"])]
        assert observed["traces"][key]==expected[:600]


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


def test_smaller_lower_tier_can_search_past_an_entire_busy_upper_tier(monkeypatch):
    pins = [Vec3(i*6,17,0) for i in range(150)] + [Vec3(2020,-59,0)]
    access = dict.fromkeys(pins,("south",))
    calls = []
    real = shell_columns._plan_escapes
    def plan(points,*args,**kwargs):
        points = list(points)
        if kwargs.get("branch_columns") is not None:
            calls.append(len(points))
        return real(points,*args,**kwargs)
    monkeypatch.setattr(shell_columns,"_plan_escapes",plan)
    result = shell_columns.shell_prefixes(pins,(),access=access,branch_y=32,
        minimum_y=-60,maximum_y=319,endpoint_bounds={},boxes=(),register_bank=None)
    assert calls==[151] and set(result)==set(pins)


def test_clearance_jumps_only_past_boxes_the_actual_stair_would_hit():
    from random import Random
    from shamaos.hardware.routing import _build_stair_points
    rng = Random(913)
    jumps = 0
    for _ in range(500):
        point = Vec3(rng.randrange(-50,50), rng.randrange(-55,110), rng.randrange(-33,40))
        rise = rng.randrange(1,135)
        branch = point.y+rise+4
        reach = shell_columns._reach(point,branch)
        end = point.offset(dx=rng.choice((-1,1))*(reach+rng.randrange(45)),dy=rise)
        path = _build_stair_points(point,end,axis="x")
        assert all(q.y==point.y+shell_columns._rise(i,rise) for i,q in enumerate(path))
        step = rng.choice((-1,1))
        access = {point:("south",) if step==1 else ("north",)}
        boxes = []
        for i in range(5):
            pin = rng.choice(path)
            low = pin.offset(rng.randrange(-10,6),rng.randrange(-6,5),step*rng.randrange(2,50)-12)
            boxes.append(Box(low,low.offset(12,8,24)))
        def blocked(distance):
            return any(b.min.z-1<=point.z+step*distance<=b.max.z+1
                       and any(b.min.x-1<=p.x<=b.max.x+1 and b.min.y-1<=p.y<=b.max.y+2
                               for p in path[1:]) for b in boxes)
        expected = 6
        while blocked(expected):
            expected += 3
        result = shell_columns.clear_runs({point:end.x},access,branch,boxes,{})
        assert result[point]==expected
        jumps += expected>6
    assert jumps>250


def test_interval_coloring_leaves_a_three_block_gap_between_overlapping_flats():
    a,b,c = Vec3(0,-59,2), Vec3(4,-59,2), Vec3(31,-59,2)
    runs = shell_columns.approach_runs({a:61,b:54,c:118},dict.fromkeys((a,b,c),("south",)),-30)
    # C starts at X=60. Only the shorter of the two slots is free.
    assert runs[a] == 6 and runs[b] == runs[c] == 9
