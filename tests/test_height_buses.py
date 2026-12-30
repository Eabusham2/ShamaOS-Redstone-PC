"""Exercise the vertical bus fanout using actual blocks, repeaters and turns."""
from dataclasses import replace
from itertools import chain

import pytest

from shamaos.hardware.compact_links import close_shell_tracks
from shamaos.hardware.external_router import ExternalNet
from shamaos.hardware.fabric_routes import plan_fabric_routes
from shamaos.hardware.interfaces import RoutingInterfaces
from shamaos.hardware.memory import DUST,SUPPORT
from shamaos.hardware.partition_placement import _literal_states
from shamaos.hardware.shell_columns import Approach,repeat_geometry
from shamaos.model import Box,Placement,Vec3
from test_fabric_routes import _literal_ticks
from test_mchprs_runtime import run_case
from test_wall_routes import _check_isolation


@pytest.mark.parametrize("step",[-1,1])
def test_projection_skips_only_true_contacts_in_riser_or_flat_wire(step):
    from random import Random
    from shamaos.hardware.external_router import _escape_points
    from shamaos.hardware.height_buses import _blocked_leads
    from shamaos.hardware.shell_columns import _reach
    rng = Random(354)
    hits = 0
    for _ in range(60):
        p = Vec3(rng.randrange(120),rng.randrange(-59,180),-46)
        x = p.x+rng.choice((-1,1))*rng.randrange(30,190)
        height = rng.randrange(9,310-p.y)
        level = p.y+height
        arms = [(a,a+rng.randrange(25,215),rng.randrange(p.y-2,level+3),rng.randrange(-90,210))
                for a in (rng.randrange(-180,180) for _ in range(70))]
        skip = _blocked_leads(arms,p,x,level,-24,130,step)
        for i,flag in enumerate(skip):
            if not flag:
                continue
            hits += 1
            z = -24+3*i
            points = _escape_points(p,z+step*_reach(p,level),x,level,wall_lead_z=z,branch_direction=step)
            assert any(abs(q.y-y)<=1 and abs(q.z-row)+max(0,left-q.x,q.x-right)<=1
                       for left,right,y,row in arms for q in points)
    assert hits>100


def rack(layers=4):
    def point(i,side):
        return Vec3(120+6*(i%6)+135*side,5+12*(i//6),100)
    wires = [ExternalNet(f"row{i}",point(i,0),(point(i,1),)) for i in range(layers*6)]
    points = {p for n in wires for p in (n.source,*n.sinks)}
    shell = Box(Vec3(100,4,50),Vec3(300,max(p.y for p in points)+1,100))
    blocks = [item for p in points for item in (Placement(p,DUST,"pin"),Placement(p.offset(dy=-1),SUPPORT,"pin"))]
    routing = RoutingInterfaces(dict.fromkeys(points,("south",)),tuple(blocks),dict.fromkeys(points,shell),(shell,),2)
    return wires,routing


def test_tiered_connectors_keep_a_full_rise_and_never_reorder_a_fixed_target():
    from shamaos.hardware.height_buses import _ordered_rows
    from shamaos.hardware.shell_columns import _reach
    pins = [Vec3(10+12*i,42,100) for i in range(5)]
    columns = dict(zip(pins,(190,178,200,-108,-94)))
    _ordered_rows(pins,columns,72,{pins[1]:object()})
    assert [columns[p] for p in pins]==[-108,178,-94,190,200]
    assert all(abs(p.x-x)>=_reach(p,72) for p,x in columns.items())
    # A fully sorted row would put x=10 back at the first pin.
    initial = dict(zip(pins,(190,110,140,10,100)))
    _ordered_rows(pins,initial,72,None)
    assert all(abs(p.x-x)>=_reach(p,72) for p,x in initial.items())


def route(wires,links,*,pitch=3,stacked=True):
    routes = plan_fabric_routes(wires,branch_y=72,trunk_y=76,minimum_y=2,maximum_y=319,
        obstacles=links.obstacles,endpoint_bounds=links.endpoint_bounds,access=links.access,
        obstacle_bounds=links.obstacle_bounds,shell_columns=True,short_landings=True,
        column_pitch=pitch,approach=Approach(front=50) if stacked else None)
    return close_shell_tracks(routes,links)


@pytest.mark.parametrize("pitch",[2,3])
def test_independent_elevations_and_exact_landing_intervals(pitch):
    wires,links = rack()
    with repeat_geometry([]):
        stacked = route(wires,links,pitch=pitch)
        regular = route(wires,links,pitch=pitch,stacked=False)
        assert all(e.wall_lead_z is None for e in regular.escapes.values())
        assert set(stacked.escapes)==set(regular.escapes)
        elevations = {p.y for p,e in stacked.escapes.items() if e.wall_lead_z is not None}
        assert elevations=={5,17,29,41}
        assert any(e.branch_x<p.x and e.wall_lead_z is not None for p,e in stacked.escapes.items())
        assert any(e.branch_x>p.x and e.wall_lead_z is not None for p,e in stacked.escapes.items())
        _check_isolation(stacked,links.obstacles)
        states = _literal_states(chain(links.obstacles,stacked.iter_placements()))
        expected = {s.name:s.ticks for s in stacked.iter_delays()}
        for net in wires:
            assert expected[net.name]==_literal_ticks(states,net.source,net.sinks[0])
        point = wires[5].source.offset(dz=1)
        impediment = replace(links,obstacles=(*links.obstacles,Placement(point,DUST,"foreign")))
        with pytest.raises(ValueError, match="isolate physical endpoint"):
            route(wires,impediment,pitch=pitch)


@pytest.mark.parametrize("pitch",[2,3])
@pytest.mark.parametrize("layers",[3,4])
def test_stacked_live_buses_through_each_climb_in_both_directions(pitch,layers):
    wires,links = rack(layers)
    plan = route(wires,links,pitch=pitch)
    # The fourth tier also exercises a mixed landing. One obstructed
    # contact must keep the original lateral stair through the stack.
    assert sum(e.wall_lead_z is None for e in plan.escapes.values())==layers-3
    steps = [dict(ticks=120,drive={n.name:bool(mask&(1<<i)) for i,n in enumerate(wires)})
             for mask in (0xaaaaaa,0x555555,0xf0f0f0,0x0f0f0f,0xffffff,0)]
    inputs = {n.name:n.source.offset(dz=-2) for n in wires}
    outputs = {n.name:n.sinks[0] for n in wires}
    result = run_case(chain(links.obstacles,plan.iter_placements()),inputs,outputs,steps,capture_trace=True)
    assert not result["has_pending_ticks_after_scenario"]
    for row in plan.iter_delays():
        expected = [False]*(row.ticks-1)+[s["drive"][row.name] for s in steps for _ in range(s["ticks"])]
        assert result["traces"][row.name]==expected[:720]
