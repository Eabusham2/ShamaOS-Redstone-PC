"""Dense height-bus shells and isolated, translated redstone runs."""
from dataclasses import replace
from itertools import chain

import pytest

from shamaos.hardware import shell_reflow as reflow
from shamaos.hardware.external_router import ExternalNet, _Escape
from shamaos.hardware.fabric_routes import FabricRoutes, _bounds, _wire_length
from shamaos.hardware.interfaces import RoutingInterfaces
from shamaos.hardware.partition_placement import _literal_states, translate_tile
from shamaos.hardware.route_timing import delay_reader
from shamaos.hardware.shell_clock import _program_shell, fixed_wires
from shamaos.hardware.shell_columns import _reach
from shamaos.model import Box, Vec3
from shamaos.placement_footprint import ChunkFootprint
from shamaos.synthesis import Endpoint, PhysicalNetlist, RoutedNet
from test_fabric_routes import _check_emission, _literal_ticks
from test_height_buses import rack, route
from test_mchprs_runtime import run_case
from test_wall_routes import _check_isolation


def _shell(plan, *, receiver=None):
    def endpoint(p, source, bit):
        name = {3:"u_cache", 4:"u_vram"}.get(bit,"data")
        label = "d"
        if bit == 1 and receiver:
            name, label = "receiver","clk"
        return Endpoint(f"macro:{name}[{bit}]",label,p,source)

    nets = tuple(RoutedNet(i, endpoint(n.source,True,i),
                           tuple(endpoint(p,False,i) for p in n.sinks),i)
                 for i,n in enumerate(plan.nets,1))
    physical = PhysicalNetlist("demo",Vec3(0,2,0),{},{},{},{},nets,(),
                               routing_branch_y=plan.branch_y,routing_trunk_y=plan.trunk_y,
                               minimum_build_y=2,track_pitch=plan.track_spacing)
    return _program_shell(physical, {"receiver":receiver} if receiver else {}, plan)


def _rack(layers=4, pitch=2, *, clocks=False):
    nets, links = rack(layers)
    receiver = None
    if clocks:
        # Retain the first driver and use two unequal receiver delays.
        a, b = nets[:2]
        nodes = a.sinks+b.sinks
        nets[:2] = [replace(a,sinks=nodes)]

        class Receiver:
            input_ports = {"clk":nodes}

            def input_clock_loads(self):
                return {("clk",0):(0,12),("clk",1):(12,4)}
        receiver = Receiver()
    wires = tuple(replace(net,name=f"shell-bit-{i}") for i,net in enumerate(nets,1))
    return _shell(route(wires,links,pitch=pitch),receiver=receiver), links


def _separate_rows():
    # The initial four columns are globally unique. Both pairs can move
    # to the same X coordinates with over a hundred free Z positions
    # between their independent, complete climbs.
    nets, escapes, rows = [], {}, []
    for bit, origin in enumerate((0,240),1):
        a,b = Vec3(90,5,origin+80),Vec3(210,5,origin+80)
        nets.append(ExternalNet(f"shell-bit-{bit}",a,(b,)))
        for p, x in ((a,20+bit*5),(b,280-bit*5)):
            z = p.z+8
            escapes[p] = _Escape(p,z,x,wall_lead_z=z+_reach(p,28))
        rows.append(origin+4)
    bounds = _bounds(escapes,rows,28,32)
    plan = FabricRoutes(tuple(nets),"test",28,32,3,tuple(rows),escapes,bounds,column_pitch=2)
    return _shell(plan), RoutingInterfaces(dict.fromkeys(escapes,("south",)),(),{},(),2)


def _check_timing(old, new, *, detail="height_bus_reflow"):
    assert old.timing == new.timing
    assert old.acknowledgment == new.acknowledgment
    assert old.panel_report == new.panel_report
    assert new.tile.overrides == old.tile.overrides
    assert new.routes.nets == old.routes.nets
    assert new.tile.physical is old.tile.physical
    assert old.resources["exact_chunk_count"] >= new.resources["exact_chunk_count"]
    assert old.resources["maximum_single_net_repeater_ticks"] >= new.resources["maximum_single_net_repeater_ticks"]
    delta = _wire_length(old.routes)-_wire_length(new.routes)
    assert delta > 0 and delta == new.resources[detail]["horizontal_steps_saved"]
    assert old.resources["emitted_route_placements"]-new.resources["emitted_route_placements"] == 2*delta
    before, after = delay_reader(old.tile), delay_reader(new.tile)
    blocks = list(new.iter_placements("assembled"))
    states = _literal_states(iter(blocks))
    assert _literal_states(new.tile.iter_placements()) == states
    assert len(blocks) == new.resources["emitted_route_placements"]
    for n in old.tile.physical.nets:
        for a,b in zip(before(n),after(n),strict=True):
            assert (a.source,a.sink)==(b.source,b.sink)
            assert b.ticks == _literal_ticks(states,b.source.pos,b.sink.pos) <= a.ticks
    fp = ChunkFootprint()
    fp.add_tile(new.tile)
    assert fp.report()["occupied_horizontal_chunks"] == new.resources["exact_chunk_count"]
    return states


@pytest.mark.parametrize("pitch", [2,3])
@pytest.mark.parametrize("layers", [3,4])
def test_wall_runs_plane_moves_pin_order_and_literal_geometry(pitch,layers):
    old, routing = _rack(layers,pitch)
    new = reflow.retune_shell(old,routing)
    assert new is not old and new.routes.lowered
    assert not old.routes.lowered
    assert new.resources["height_bus_reflow"]["shorter_wall_leads"]
    assert reflow.retune_shell(new,routing) is new
    _check_isolation(new.routes,routing.obstacles)
    _check_emission(new.routes)
    states = _check_timing(old,new)
    offset = Vec3(-70,13,9)
    moved = translate_tile(new.tile,offset)
    assert _literal_states(moved.iter_placements()) == {
        p.offset(offset.x,offset.y,offset.z):b for p,b in states.items()}


def test_disjoint_climbs_can_use_the_same_x_but_not_touch():
    old,routing = _separate_rows()
    new = reflow.retune_shell(old,routing)
    assert new.resources["height_bus_reflow"]["reused_columns"] == 2
    _check_isolation(new.routes,())
    _check_timing(old,new)
    rows = (new.routes.track_zs[0],new.routes.track_zs[0]+3)
    unsafe = replace(new.routes,track_zs=rows)
    with pytest.raises(ValueError,match="column interval"):
        reflow._verify_columns(unsafe)


def test_two_sided_column_stays_occupied_while_other_taps_move():
    old,links = _separate_rows()
    plan = old.routes
    p,q = Vec3(351,5,80), Vec3(398,22,458)
    net = ExternalNet("shell-bit-3",p,(q,))
    near = _Escape(p,88+_reach(p,28),400,wall_lead_z=88,branch_direction=1)
    far = _Escape(q,452,400)
    both = plan.escapes|{p:near,q:far}
    rows = (*plan.track_zs,340)
    mixed = replace(plan, nets=(*plan.nets,net),track_zs=rows,escapes=both,
                    bounds=_bounds(both,rows,28,32))
    links = replace(links,access=links.access|{p:("south",),q:("north",)})
    before = _shell(mixed)
    after = reflow.retune_shell(before,links)
    assert after is not before
    assert after.routes.track_zs[2]==340
    assert after.routes.escapes[p]==near and after.routes.escapes[q]==far
    assert net.name not in after.routes.lowered
    _check_isolation(after.routes,())
    _check_timing(before,after)
    broken = replace(mixed,escapes=both|{q:replace(far,branch_x=404)})
    with pytest.raises(ValueError,match="unpaired"):
        reflow._verify_columns(broken)
    for row in (126, 370):
        # Check for a conflict on both sides of the join.
        a = plan.nets[0].source
        changed = both|{a:_Escape(a,row+15,399)}
        with pytest.raises(ValueError,match="column interval"):
            reflow._verify_columns(replace(mixed,escapes=changed,track_zs=(row,244,340)))


@pytest.mark.parametrize("layout", ["mixed", "stack", "reuse"])
def test_native_all_lanes_match_static_arrival_without_neighbor_updates(layout):
    old,links = _separate_rows() if layout=="reuse" else _rack(4 if layout=="mixed" else 3)
    new = reflow.retune_shell(old,links)
    assert new is not old and new.routes.lowered
    nets = new.routes.nets
    steps = [dict(ticks=120,drive={n.name:bool(mask & (1<<i)) for i,n in enumerate(nets)})
             for mask in (0xaaaaaa,0x555555,0xf0f0f0,0x0f0f0f,0xffffff,0)]
    src = {n.name:n.source.offset(dz=-2) for n in nets}
    dst = {n.name:n.sinks[0] for n in nets}
    result = run_case(chain(links.obstacles,new.iter_placements("shell")),src,dst,steps,capture_trace=True)
    assert not result["has_pending_ticks_after_scenario"]
    for row in new.routes.iter_delays():
        expected = [False]*(row.ticks-1)+[s["drive"][row.name] for s in steps for _ in range(s["ticks"])]
        assert result["traces"][row.name]==expected[:720]


def test_protected_fanout_control_and_local_memory_wires_do_not_move():
    old,routing = _rack(clocks=True)
    point = old.routes.nets[6].source
    new = reflow.retune_shell(old,routing,preserve_leads={point},
                              preserve_macros={"u_cache","u_vram"})
    assert new is not old and old.tile.overrides
    assert 0 in fixed_wires(old)
    assert reflow._protected(old,{point},{"u_cache","u_vram"}) == {0,2,3,6}
    for i in (0,2,3,6):
        net = old.routes.nets[i]
        assert old.routes.track_zs[i] == new.routes.track_zs[i]
        assert net.name not in new.routes.lowered
        for pin in (net.source,*net.sinks):
            assert new.routes.escapes[pin]==old.routes.escapes[pin]
    _check_isolation(new.routes,routing.obstacles)
    _check_timing(old,new)
    assert reflow.retune_shell(old,routing,preserve_leads=set(old.routes.escapes)) is old
    with pytest.raises(ValueError,match="protected lead"):
        reflow.retune_shell(old,routing,preserve_leads={point.offset(dx=1)})


def test_obstacle_on_candidate_lower_track_rejects_that_track():
    old,routing = _separate_rows()
    fit = reflow.retune_shell(old,routing)
    z, *_ = [row for net,row in zip(fit.routes.nets,fit.routes.track_zs,strict=True)
              if net.name in fit.routes.lowered]
    block = Vec3(140,fit.routes.branch_y-4,z)
    blocked = replace(routing,obstacle_bounds=(Box(block,block),))
    with pytest.raises(ValueError,match="occupied lower"):
        reflow._qualify(old,blocked,fit.routes,set())
    changed = reflow.retune_shell(old,blocked)
    assert block not in _literal_states(changed.iter_placements("safe"))
    _check_isolation(changed.routes,())


def test_endpoint_tamper_crossed_taps_and_unsafe_fallback(monkeypatch):
    old,routing = _separate_rows()
    fit = reflow.retune_shell(old,routing)
    with pytest.raises(ValueError,match="protected"):
        reflow._qualify(old,routing,fit.routes,{0,1})
    a,b = old.routes.nets[0].source,old.routes.nets[0].sinks[0]
    exits = dict(fit.routes.escapes)
    exits[a] = replace(exits[a],branch_x=exits[b].branch_x)
    with pytest.raises(ValueError,match="crossed"):
        reflow._qualify(old,routing,reflow._layout(fit.routes,escapes=exits),set())
    with pytest.raises(ValueError,match="pin changed"):
        reflow.retune_shell(replace(old,routes=replace(old.routes,nets=old.routes.nets[::-1])),routing)
    assert reflow.retune_shell(old,routing,maximum_y=old.routes.trunk_y-1) is old
    # A later measured critical path can still invalidate a geometric win.
    prior = reflow.delay_reader

    def penalize(tile):
        if tile is old.tile:
            return prior(tile)
        return lambda n: (replace(d,trunk_ticks=d.trunk_ticks+5000) for d in prior(tile)(n))

    monkeypatch.setattr(reflow,"delay_reader",penalize)
    assert reflow.retune_shell(old,routing) is old
