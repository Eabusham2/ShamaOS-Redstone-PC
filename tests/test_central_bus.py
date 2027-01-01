"""Control contacts around the lower chip rows and the elevated connector."""
from dataclasses import replace
from types import SimpleNamespace as NS

import pytest

from shamaos.bounded_system import logic_interfaces
from shamaos.hardware.face_lanes import SpareColumns, outward_rows
from shamaos.hardware.low_wires import forward_level, volumes
from shamaos.hardware.external_router import _escape_points
from shamaos.model import Box,Vec3
from test_shell_reflow import _separate_rows


def test_lower_rows_turn_outward_by_contact_and_partner_position():
    a,b,c,d = (Vec3(10*i,3,0) for i in range(4))
    e,f = Vec3(-15,23,0),Vec3(0,3,-10)
    columns = {a:-9,b:19,c:29,d:39,e:-30,f:8}
    partners = {b:NS(branch_x=-10),c:NS(branch_x=90)}
    assert outward_rows([c,f,a,b,d,e],columns,partners)=={a:-1,b:-1,c:1,d:1,e:-1,f:1}
    slots = SpareColumns()
    assert slots.choices(b,-1,19)==[19]
    for x in (-15,-7,4,6,25,64):
        slots.commit(x,x+200)
    assert slots.choices(b,-1,19)==[4,-7,19]
    assert slots.choices(b,1,19)==[19,25,64]
    slots.commit(19,4)
    assert slots.choices(b,-1,75)==[-7,-15,75]
    assert slots.choices(c,1,41)==[41,64]  # five blocks cannot fit a complete turn


def test_all_projecting_wires_and_their_supports_fit_under_the_operator_pins():
    wiring,_ = _separate_rows()
    routes = wiring.routes
    front = max(e.escape_z for e in routes.escapes.values())+12
    pin = Vec3(136,22,front)
    assert front<routes.bounds.max.z
    physical = NS(minimum_build_y=2,_iter_local_placements=lambda label:())
    shell = NS(wiring=wiring,physical=physical,local_banks=True,
               input_ports={"key":(pin,)},output_ports={},source={"height_buses":"central-rows"})
    logic = NS(shell=shell,partitions=())
    routing = logic_interfaces(logic,routes.bounds)
    body,under = routing.obstacle_bounds
    assert routing.endpoint_bounds[pin]==body and body.max.z==front
    assert body.max.z+1==under.min.z and under.max.z==routes.bounds.max.z
    assert under.max.y+4<pin.y
    def inside(p,b):
        return all(getattr(b.min,k)<=getattr(p,k)<=getattr(b.max,k) for k in "xyz")
    projected = {op.pos for op in routes.iter_placements() if op.pos.z>front}
    assert projected and all(inside(p,under) for p in projected)
    for e in routes.escapes.values():
        points = _escape_points(e.endpoint,e.escape_z,e.branch_x,routes.branch_y,
                                wall_lead_z=e.wall_lead_z,branch_direction=e.branch_direction)
        assert all(inside(p,body) or inside(p,under) for p in points)
    # A high wire remains blocked, even when the old low wires fit.
    with pytest.raises(ValueError,match="clearance"):
        forward_level(routes,front,under.max.y+4)
    with pytest.raises(ValueError,match="trunk"):
        forward_level(replace(routes,track_zs=(front,*routes.track_zs[1:])),front,pin.y)
    p,arm = next(iter(routes.escapes.items()))
    with pytest.raises(ValueError,match="high motherboard"):
        forward_level(replace(routes,escapes={**routes.escapes,p:replace(arm,escape_z=front+1)}),
                      front,pin.y)
    with pytest.raises(ValueError,match="component"):
        volumes(NS(shell=shell,partitions=(("other",NS(bounds=routes.bounds)),)),routes.bounds,front,pin.y)
    shell.source["height_buses"]="parallel-rows"
    with pytest.raises(ValueError,match="buried"):
        logic_interfaces(logic,routes.bounds)
