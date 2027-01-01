"""A long data run may cross the gap once in the recipient's direction."""
from dataclasses import replace
from itertools import chain

import pytest

from shamaos.hardware.external_router import ExternalNet, _Escape
from shamaos.hardware.fabric_routes import FabricRoutes, _bounds
from shamaos.hardware.interfaces import RoutingInterfaces
from shamaos.hardware.memory import DUST, SUPPORT
from shamaos.hardware.shell_columns import _reach
from shamaos.hardware.shell_reflow import _qualify
from shamaos.hardware.through_rows import _coverage, through_rows
from shamaos.model import Placement, Vec3
from test_fabric_routes import _check_emission
from test_mchprs_runtime import run_case
from test_shell_reflow import _shell, _check_timing
from test_wall_routes import _check_isolation


def _link(reverse=False,spread=False,dx=0):
    a,b = Vec3(6+dx,5,80), Vec3(44+dx+96*spread,5,232)
    src,sink = (b,a) if reverse else (a,b)
    net = ExternalNet("shell-bit-1",src,(sink,))
    exits = {}
    for p,x in ((a,21+dx),(b,27+dx+96*spread)):
        lead = p.z+8
        exits[p] = _Escape(p,lead-_reach(p,28),x,wall_lead_z=lead)
    plan = FabricRoutes((net,),"test",28,32,3,(4,),exits,_bounds(exits,(4,),28,32),column_pitch=2)
    pads = tuple(b for p in (a,b) for b in (Placement(p,DUST,"contact"),
                                            Placement(p.offset(dy=-1),SUPPORT,"contact")))
    return _shell(plan),RoutingInterfaces(dict.fromkeys(exits,("south",)),pads,{},{},2)


@pytest.mark.parametrize("reverse",[False,True])
@pytest.mark.parametrize("dx",[-560,0])
def test_isolated_direction_change_matches_literal_cost_and_timing(reverse,dx):
    old,links = _link(reverse,dx=dx)
    new = through_rows(old,links)
    assert new is not old and new.resources["through_rows"]["turned_climbs"]==1
    assert through_rows(new,links) is new
    west,rows = _coverage(old.routes)
    new_west,new_rows = _coverage(new.routes)
    assert west==new_west and all(not bits & ~rows[z] for z,bits in new_rows.items())
    assert sum(v.branch_direction==1 for v in new.routes.escapes.values())==1
    _check_isolation(new.routes,links.obstacles)
    _check_emission(new.routes)
    _check_timing(old,new,detail="through_rows")
    p = next(p for p,e in new.routes.escapes.items() if e.branch_direction==1)
    broken = replace(new.routes,escapes=new.routes.escapes|{p:replace(new.routes.escapes[p],branch_x=p.x)})
    with pytest.raises(ValueError):
        _qualify(old,links,broken,set(),through={p})


@pytest.mark.parametrize("reverse",[False,True])
def test_complete_waveform_in_both_directions(reverse):
    old,links = _link(reverse)
    new = through_rows(old,links)
    assert new is not old
    path, = new.routes.iter_delays()
    steps = [dict(ticks=90,drive={"in":v}) for v in (True,False,True,True,False)]
    result = run_case(chain(links.obstacles,new.iter_placements("test")),
                      {"in":path.source.offset(dz=-2)},{"out":path.sink},steps,capture_trace=True)
    expected = [False]*(path.ticks-1)+[v["drive"]["in"] for v in steps for _ in range(v["ticks"])]
    assert result["traces"]["out"]==expected[:450]
    assert not result["has_pending_ticks_after_scenario"]


def test_fixed_connections_new_chunks_and_stair_collisions_are_ineligible():
    old,routing = _link()
    assert through_rows(old,routing,preserve_macros={"data"}) is old
    blocker = Placement(Vec3(21,9,92),DUST,"obstacle")
    assert through_rows(old,replace(routing,obstacles=(*routing.obstacles,blocker))) is old
    wide,links = _link(spread=True)
    assert through_rows(wide,links) is wide
