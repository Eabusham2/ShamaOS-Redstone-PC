"""Simultaneous, opposite-direction data on exclusive shared columns."""
from dataclasses import replace
from itertools import chain

import pytest

from shamaos.hardware import column_pairs
from shamaos.hardware.compact_links import close_shell_tracks
from shamaos.hardware.external_router import ExternalNet
from shamaos.hardware.fabric_routes import plan_fabric_routes,_wire_length
from shamaos.hardware.interfaces import RoutingInterfaces
from shamaos.hardware.memory import DUST,SUPPORT
from shamaos.hardware.partition_placement import _literal_states
from shamaos.hardware.shell_columns import Approach
from shamaos.model import Box,Placement,Vec3
from test_mchprs_runtime import run_case
from test_wall_routes import _check_isolation
from test_fabric_routes import _literal_ticks


def array(width):
    nets = []
    owners = {}
    access = {}
    body = Box(Vec3(26,4,20),Vec3(184,52,140))
    for i in range(width):
        p = Vec3(140+5*(i%8),5+12*(i//8),140)
        q = Vec3(82+3*i,66,492)
        access[p],access[q] = ("south",),("north",)
        owners[p] = body
        a,b = (p,q) if i%2 else (q,p)
        nets.append(ExternalNet(f"d{i}",a,(b,)))
    pins = tuple(b for p in access for b in
                 (Placement(p,DUST,"contact"),Placement(p.offset(dy=-1),SUPPORT,"contact")))
    return nets,RoutingInterfaces(access,pins,owners,(body,),2)


def routed(nets,links,*,joined=True,pitch=2):
    a = Approach(front=80,pairs=column_pairs.contacts(nets) if joined else ())
    plan = plan_fabric_routes(nets,branch_y=72,trunk_y=76,short_landings=True,shell_columns=True,
        access=links.access,obstacles=links.obstacles,endpoint_bounds=links.endpoint_bounds,minimum_y=2,
        obstacle_bounds=links.obstacle_bounds,approach=a,column_pitch=pitch)
    return close_shell_tracks(plan,links)


def test_clock_programming_preserves_data_pairs_but_rejects_a_shared_clock():
    from shamaos.hardware.shell_clock import match_shell_clocks, ClockLoad
    from shamaos.hardware.local_router import LocalTile
    from shamaos.synthesis import Endpoint,PhysicalNetlist,RoutedNet
    nets,links = array(8)
    layout = routed(nets,links)
    paths = tuple(RoutedNet(i,Endpoint("driver","Q",n.source,True),
                            (Endpoint("consumer","D",n.sinks[0],False),),0)
                  for i,n in enumerate(nets))
    circuit = PhysicalNetlist("paired",Vec3(0,2,0),{},{},{},{},paths,(),track_pitch=3,
                               routing_branch_y=72,routing_trunk_y=76,minimum_build_y=2)
    base = min(layout.track_zs)
    tracks = {i:(z-base)//3 for i,z in enumerate(layout.track_zs)}
    tile = LocalTile(circuit,layout.escapes,tracks,base,72,76)
    fitted,report = match_shell_clocks(tile,{})
    assert fitted.escapes==tile.escapes and report["registers"]==0
    with pytest.raises(ValueError,match="northbound"):
        match_shell_clocks(tile,{nets[0].sinks[0]:ClockLoad(0,1,"clock")})


@pytest.mark.parametrize("pitch",[2,3])
def test_only_opposite_ends_of_one_signal_can_share_a_column(pitch):
    nets,links = array(24)
    layout = routed(nets,links,pitch=pitch)
    pairs = column_pairs.inventory(layout.nets,layout.escapes)
    assert len(pairs)==len(nets)
    assert len(layout.escapes)==48
    _check_isolation(layout,links.obstacles)
    states = _literal_states(chain(layout.iter_placements(),links.obstacles))
    delays = {d.name:d.ticks for d in layout.iter_delays()}
    assert _wire_length(layout)<_wire_length(routed(nets,links,joined=False,pitch=pitch))
    for n in nets:
        assert _literal_ticks(states,n.source,n.sinks[0])==delays[n.name]
    i = next(iter(pairs))
    x = layout.escapes[nets[i].source].branch_x
    duplicate = nets[(i+1)%len(nets)].source
    wrong = layout.escapes | {duplicate:replace(layout.escapes[duplicate],branch_x=x)}
    with pytest.raises(ValueError,match="share a branch|facing"):
        column_pairs.inventory(nets,wrong)
    with pytest.raises(ValueError,match="cross a terminal stair"):
        column_pairs.check([0]*len(nets),pairs)


@pytest.mark.parametrize("pitch",[2,3])
def test_both_polarities_on_shared_columns_receive_every_pulse(pitch):
    nets,links = array(24)
    layout = routed(nets,links,pitch=pitch)
    assert len(column_pairs.inventory(layout.nets,layout.escapes))==len(nets)
    inputs = {n.name:n.source.offset(dz=-2) if i%2 else n.source for i,n in enumerate(nets)}
    outputs = {n.name:n.sinks[0] for n in nets}
    steps = [dict(ticks=110,drive={n.name:bool(mask&(1<<i)) for i,n in enumerate(nets)})
             for mask in (0xffffff,0xaaaaaa,0x555555,0xf0f0f0,0x0f0f0f,0xffffff,0)]
    result = run_case(chain(links.obstacles,layout.iter_placements()),inputs,outputs,steps,capture_trace=True)
    for row in layout.iter_delays():
        expected = [False]*(row.ticks-1)+[s["drive"][row.name] for s in steps for _ in range(s["ticks"])]
        assert result["traces"][row.name]==expected[:770]
