"""Check the exact stair/trunk contacts and directed delays of compact links."""
from dataclasses import replace
from itertools import product
from random import Random

import pytest

from shamaos.hardware.compact_links import _choose_west, _nearest_rows, shorter_links
from shamaos.hardware.external_router import ExternalNet, _nearby_wire_points
from shamaos.hardware.fabric_routes import _assign, _wire_length, plan_fabric_routes
from shamaos.hardware.interfaces import RoutingInterfaces
from shamaos.model import Vec3
from test_fabric_routes import _check_emission


@pytest.mark.parametrize("span,clearance", [(98,6),(44,12)])
def test_disjoint_stair_groups_need_no_shared_height_reservation(span,clearance):
    from shamaos.hardware.compact_links import _approach_runs
    from test_wall_routes import _check_isolation
    low, mid, high = Vec3(0,1,40),Vec3(4,9,40),Vec3(96,13,40)
    access = dict.fromkeys((low, mid, high), ("south",))
    assert _approach_runs({low:42,mid:37,high:121},access) == {low:12, mid:6, high:6}
    # At span 44 one pair of opposing stairs crosses and has to use
    # two lanes even though other groups can share the original one.
    nets = tuple(ExternalNet(str(i), Vec3(i*288, 1+i*6, 0), (Vec3(i*288+span,1+i*6,0),)) for i in range(4))
    routing = RoutingInterfaces({p:("south",) for n in nets for p in (n.source,*n.sinks)},(),{},(),-60)
    old = plan_fabric_routes(nets, branch_y=36,trunk_y=40,access=routing.access,short_landings=True)
    trial = shorter_links(old,routing)
    assert max(e.escape_z for e in trial.escapes.values()) == clearance
    assert old.bounds.max.z == 24
    assert _wire_length(trial)<_wire_length(old)
    _check_isolation(trial,())
    _check_emission(trial)


def test_landing_choice_agrees_with_exhaustive_net_orientations():
    rng = Random(322)
    for n in range(1,9):
        for _ in range(25):
            options = [tuple(sorted(rng.choices(range(-37,50),k=rng.randint(1,2)))) for i in range(n)]
            center = rng.randrange(-130,130)
            def cost(xs):
                return max(xs)-min(xs), abs(max(xs)+min(xs)-center), -min(xs)
            chosen = _choose_west(options, center)
            assert cost([pair[0] if flag else pair[-1] for pair,flag in zip(options,chosen)]) == min(
                cost(xs) for xs in product(*options))


def test_weighted_track_sweep_preserves_clearance_reuses_lanes_and_shortens_fanout():
    rng = Random(187)
    improved = 0
    for n in (2, 7, 30, 170):
        for _ in range(8):
            spans = []
            for i in range(n):
                x = rng.randrange(-112,112)
                spans.append((x, x+rng.randint(3,80), rng.randrange(-100,22), i))
            weights = [rng.randint(2,15) for i in range(n)]
            prior = _assign(spans,4)
            rows = _nearest_rows(spans,weights,4)
            assert len({z%4 for z in rows}) == 1 and min(rows) >= min(prior)
            saving = sum(n*(new-old) for n,new,old in zip(weights,rows,prior))
            assert saving >= 0
            improved += saving>0
            for left,right,limit,i in spans:
                assert rows[i] <= limit
                for other,last,_,j in spans[:i]:
                    assert rows[i] != rows[j] or last+4 <= left or right+4 <= other
    assert improved > 0


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("base", [0, -135])
def test_inward_stairs_preserve_direction_clearance_and_actual_repeaters(base,reverse):
    nets = tuple(ExternalNet(f"test{i}",Vec3(base,1,i*14),
                 (Vec3(base+123,1,i*14),Vec3(base+92,1,i*14)), wired_or=reverse) for i in range(3))
    access = {p:("south",) for n in nets for p in (n.source,*n.sinks)}
    routing = RoutingInterfaces(access, (), {}, (), -60)
    old = plan_fabric_routes(nets,branch_y=32,trunk_y=36,access=access,short_landings=True,minimum_y=-60)
    plan = shorter_links(old,routing)
    assert plan.nets == old.nets
    assert sum(e.branch_x < p.x for p,e in plan.escapes.items()) == 6
    assert all(e.branch_x > p.x for p,e in old.escapes.items())
    old_count, new_count = (p.report()["emitted_route_placements"] for p in (old,plan))
    assert (old_count,new_count) == (1728,1308)
    assert old_count-new_count == 2*(_wire_length(old)-_wire_length(plan))
    _check_emission(plan)
    active = {}
    for block in plan.iter_placements():
        if block.block.name in ("minecraft:redstone_wire","minecraft:repeater"):
            assert active.setdefault(block.pos, block.component) == block.component
    for p, owner in active.items():
        assert all(active[q] == owner for q in _nearby_wire_points(p) if q in active)
    with pytest.raises(ValueError, match="before programming"):
        shorter_links(replace(plan,extra_ticks={nets[0].sinks[0]:2}),routing)


@pytest.mark.parametrize("offset,changes", [(-350,False),(-110,True),(120,True)])
def test_real_debug_lamps_keep_every_reserved_wall_exit(offset,changes):
    from test_wall_routes import _wall, _check_isolation
    pins, nets, options = _wall(offset, (("state",11),("tail",2)))
    old = plan_fabric_routes(nets, compact_walls=True, short_landings=True, **options)
    routing = RoutingInterfaces(options["access"],tuple(options["obstacles"]),{},(),-64)
    new = shorter_links(old, routing)
    assert (new is not old) == changes
    assert new.nets == old.nets
    assert {p:new.escapes[p] for p in pins} == {p:old.escapes[p] for p in pins}
    assert _wire_length(new) <= _wire_length(old)
    _check_isolation(new,options["obstacles"])
    _check_emission(new)


@pytest.mark.parametrize("reverse", [False, True])
def test_parallel_memory_delivery_recomputed_for_compacted_routes(reverse):
    from shamaos.hardware.bus_timing import match_bus_routes
    from shamaos.hardware.partition_placement import _literal_states
    from test_fabric_routes import _literal_ticks

    family = "ram_selected_word" if reverse else "ram_write_data"
    nets = tuple(ExternalNet(f"{family}[{i}]", Vec3(0,1,14*i),
                 (Vec3(123,1,14*i),Vec3(92,1,14*i)),wired_or=reverse) for i in range(3))
    access = {p:("south",) for n in nets for p in (n.source,*n.sinks)}
    routing = RoutingInterfaces(access, (), {}, (), -60)
    base = plan_fabric_routes(nets,branch_y=32,trunk_y=36,access=access,short_landings=True,minimum_y=-60)
    offsets = {n.source:i*3 for i,n in enumerate(nets)}
    prior = match_bus_routes(base,offsets)
    short = match_bus_routes(shorter_links(base,routing),offsets)
    assert _wire_length(short) < _wire_length(prior)
    assert short.bus_timing[family]["matched_ticks"] <= prior.bus_timing[family]["matched_ticks"]
    states = _literal_states(short.iter_placements())
    arrivals = []
    for wire in short.iter_delays():
        ticks = _literal_ticks(states,wire.source,wire.sink)
        assert ticks == wire.ticks
        arrivals.append(ticks+offsets[wire.sink if reverse else wire.source])
    assert len(arrivals) == 6 and set(arrivals) == {short.bus_timing[family]["matched_ticks"]}


def test_programmed_device_trial_reuses_logical_pins_and_keeps_a_timing_fallback(monkeypatch):
    from types import SimpleNamespace
    from shamaos import machine_timing, system_build, system_compaction as opt
    from shamaos.hardware import bus_timing
    from shamaos.hardware.local_router import LocalTile
    from shamaos.synthesis import PhysicalNetlist
    from test_wall_routes import _wall

    pins, nets, kw = _wall(120, (("state",11),("tail",2)))
    routes = plan_fabric_routes(nets, compact_walls=True, short_landings=True, **kw)
    access = kw["access"]
    routing = RoutingInterfaces(access,tuple(kw["obstacles"]),{},(),-64)
    marker = Vec3(0,0,0)
    physical = PhysicalNetlist("ports",marker,{}, {}, {}, {}, (), ())
    tile = LocalTile(physical,{}, {},0,30,34)
    wired = SimpleNamespace(wiring=SimpleNamespace(tile=tile))
    logic = SimpleNamespace(partitions=[],shell=wired)
    system = system_build.PreparedSystem(logic,nets,marker,marker,
        {"external_wiring":routes.report(),"device_connections":len(access)},routing,routes,object())
    monkeypatch.setattr(opt,"planned_bounds",lambda p:None)
    monkeypatch.setattr(opt,"logic_interfaces",lambda *a:RoutingInterfaces({},(),{},(),-64))
    monkeypatch.setattr(opt,"_devices",lambda g:())
    monkeypatch.setattr(system_build,"check_device_connections",lambda p:len(p.routing.access))
    chosen, base = opt._chunk_alignments(system,None)
    assert base[0] is system and chosen[0].nets == system.nets
    assert chosen[0].fabric_routes.report()["emitted_route_placements"] == 10838
    assert chosen[1]["device_wire_comparison"]["selected"]
    assert chosen[1]["computer"]["occupied_horizontal_chunks"] <= base[1]["computer"]["occupied_horizontal_chunks"]
    def qualify(p, *, geometry):
        return dict(static_violations=[] if p is system else ["display-latches"])
    monkeypatch.setattr(machine_timing,"machine_timing",qualify)
    selected, report, timing = opt.choose_timed_alignment(system, None)
    assert selected is system and not timing["static_violations"]
    assert report["device_wire_comparison"]["trial_timing_violations"] == ["display-latches"]
    def no_room(*a, **kw):
        raise ValueError("no room for the requested repeater delay")
    monkeypatch.setattr(bus_timing,"match_bus_routes",no_room)
    assert opt._shorter_devices(system) is None
    with pytest.raises(ValueError, match="inventory changed"):
        opt._shorter_devices(replace(system,nets=nets[:-1]))
