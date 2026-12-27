"""Reclaim unoccupied clock tracks and audit all actual repeater arrivals."""
from dataclasses import replace

import pytest

from shamaos.hardware.fabric_routes import _bounds
from shamaos.hardware.interfaces import RoutingInterfaces
from shamaos.hardware.partition_placement import _literal_states
from shamaos.hardware.route_timing import iter_net_delays
from shamaos.hardware.shell_clock import (
    _routed_resources, check_clock_arrivals, match_shell_clocks, shorten_data_trunks, wire_shell,
)
from shamaos.hardware.short_clock import _shared_ticks, reclaim_clock_rows
from shamaos.model import Vec3
from shamaos.synthesis import PhysicalNetlist, Endpoint, RoutedNet
from test_fabric_routes import _literal_ticks
from test_shell_clock import _ticket
from test_wall_routes import _check_isolation


def _clock_bus(n, tail):
    def pin(x,z,drive,name="unit",label="d"):
        return Endpoint(f"macro:{name}[0]",label,Vec3(x,1,z),drive)

    class Receiver:
        input_ports = {"clk":(Vec3(600,1,0),Vec3(720,1,0))}

        def input_clock_loads(self):
            return {("clk",0):(0,12), ("clk",1):(tail,5)}

    nets = [RoutedNet(i+1,pin(i*4,0,True),(pin(860+i*4,720,False),pin(1130+i*4,720,False)),i)
            for i in range(n)]
    receivers = tuple(pin(x,0,False,"receiver","clk") for x in (600,720))
    nets.append(RoutedNet(1000,pin(450,0,True,"control","core_clk"),receivers,n))
    physical = PhysicalNetlist("demo",Vec3(0,-60,0),{},{},{},{},tuple(nets),(),
                               routing_branch_y=36,routing_trunk_y=40,minimum_build_y=-60)
    access = {p.pos:("south",) for net in nets for p in (net.source,*net.sinks)}
    routing = RoutingInterfaces(access,(),{},(),-60)
    first = wire_shell(physical,routing,{"receiver":Receiver()},maximum_y=319,compact_links=True)
    return first, routing


def _wire_delays(tile):
    return [(r.source, r.sink, r.ticks) for n in tile.physical.nets for r in iter_net_delays(tile,n)]


def test_clock_uses_rows_freed_by_data_and_preserves_each_delay():
    first,routing = _clock_bus(32,20)
    data = shorten_data_trunks(first,routing,maximum_y=319)
    old = _wire_delays(data.tile)
    original_settings = dict(data.tile.overrides)
    last = reclaim_clock_rows(data,routing)
    assert last.resources["shortened_clock_trunks"] == 1
    assert data.tile.overrides == original_settings
    assert data.routes.track_zs[:-1] == last.routes.track_zs[:-1]
    assert data.routes.track_zs[-1] < last.routes.track_zs[-1]
    assert last.timing["registers"] == 17
    assert last.timing["domains"] == first.timing["domains"]
    assert _wire_delays(last.tile) == old
    old_maximums = {}
    for p,state in original_settings.items():
        old_maximums[p.x] = max(old_maximums.get(p.x,1), int(dict(state.properties)["delay"]))
    for point,state in last.tile.overrides.items():
        assert int(dict(state.properties)["delay"]) <= old_maximums.get(point.x,1)
    _check_isolation(last.routes, ())
    counts = []
    for wiring in (data,last):
        net = wiring.tile.physical.nets[-1]
        states = _literal_states(p for p in wiring.iter_placements("test")
                                 if p.component.endswith("shell-bit-1000"))
        counts.append(len(states))
        assert [_literal_ticks(states,net.source.pos,s.pos) for s in net.sinks] == [82,62]
        assert wiring.timing["domains"][0]["ticks"] == 82
    assert counts[0] == 1456 and counts[1] <= 760


@pytest.mark.parametrize("tail",[17,1703])
def test_repacking_matches_the_received_step_clock_and_ticket_with_different_path_lengths(tail):
    original = _ticket(tail)
    routing = RoutingInterfaces({p:("south",) for p in original.tile.escapes},
                                tuple(original.tile.physical._iter_local_placements("local")),{},(),-60)
    blank = replace(original.tile,overrides={},clock_delays={},_balanced_positions={})
    tile,report = match_shell_clocks(blank,original.loads,step=True)
    tracks = tuple(tile.track_base_z+4*tile.tracks[n.bit] for n in tile.physical.nets)
    routes = replace(original.routes, track_zs=tracks,
                     bounds=_bounds(tile.escapes,tracks,tile.branch_y,tile.trunk_y))
    original = replace(original,tile=tile,timing=report,resources=_routed_resources(tile,routes),routes=routes)
    last = reclaim_clock_rows(original,routing)
    assert last.resources["emitted_route_placements"] < original.resources["emitted_route_placements"]
    assert last.timing["step"] == report["step"]
    assert last.timing["domains"] == report["domains"]
    assert check_clock_arrivals(last.tile,last.loads,step=True) == last.timing
    assert _wire_delays(last.tile) == _wire_delays(original.tile)
    states = _literal_states(last.iter_placements("verify"))
    for src,dst,delay in _wire_delays(original.tile):
        assert _literal_ticks(states,src.pos,dst.pos) == delay


def test_no_available_rows_keeps_original_clock():
    original,routing = _clock_bus(1,0)
    # All nearer rows are still reserved for a data conductor.
    assert reclaim_clock_rows(original,routing) is original


def test_unit_repeaters_never_add_ticks_to_a_satisfied_neighbor_on_either_side():
    def end(x, drive):
        return Endpoint(f"tap{x}", "data", Vec3(x,1,0), drive)
    sinks = tuple(end(x,False) for x in (-146,-84,-48,64,105,167))
    net = RoutedNet(1,end(0,True),sinks,0)
    pins = {p.pos:("south",) for p in (net.source,*sinks)}
    physical = PhysicalNetlist("two-sided",Vec3(0,-60,0),{},{},{},{},(net,),(),
                               routing_branch_y=36,routing_trunk_y=40,minimum_build_y=-60)
    wiring = wire_shell(physical,RoutingInterfaces(pins,(),{},(),-60),{},maximum_y=319)
    tile = replace(wiring.tile, overrides={})
    original = {r.sink:r.ticks for r in iter_net_delays(tile,net)}
    needed = dict(zip(sinks,(8,2,0,3,3,13),strict=True))
    programmed = set()
    assert _shared_ticks(tile,net,needed,programmed) == needed
    assert len(programmed)==8+13
    assert all(dict(tile.overrides[p].properties)["delay"]=="1" for p in programmed)
    states = _literal_states(tile.iter_placements())
    for r in iter_net_delays(tile,net):
        assert r.ticks == original[r.sink]+needed[r.sink]
        assert _literal_ticks(states,r.source.pos,r.sink.pos) == r.ticks
