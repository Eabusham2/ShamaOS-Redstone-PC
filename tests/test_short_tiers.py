"""Direct electrical and geometric checks for compact front approaches."""
from dataclasses import replace
from itertools import chain
from random import Random
from types import SimpleNamespace

import pytest

from shamaos.hardware.compact_links import close_shell_tracks
from shamaos.hardware.external_router import _VolumeIndex, _escape_points
from shamaos.hardware.fabric_routes import _wire_length, plan_fabric_routes
from shamaos.hardware.height_buses import _blocked_leads, _rise_order, _skip_boxes
from shamaos.hardware.shell_columns import Approach, _reach, processor_approach, repeat_geometry
from shamaos.model import Box, Vec3
from test_fabric_routes import _check_emission
from test_height_buses import rack, route
from test_mchprs_runtime import run_case
from test_wall_routes import _check_isolation


def compact(wires, links, pitch):
    plan = plan_fabric_routes(
        wires, branch_y=72, trunk_y=76, minimum_y=2, maximum_y=319,
        obstacles=links.obstacles, endpoint_bounds=links.endpoint_bounds, access=links.access,
        obstacle_bounds=links.obstacle_bounds, shell_columns=True, short_landings=True,
        column_pitch=pitch, approach=Approach(front=50, ordered=True, short_rises=True))
    return close_shell_tracks(plan, links)


def test_front_approach_is_opt_in_and_keeps_every_landing():
    def box(z):
        return Box(Vec3(0,0,z-12), Vec3(100,60,z))
    parts = dict(u_cpu=SimpleNamespace(bounds=box(-40)),u_gpu=SimpleNamespace(bounds=box(-250)),
                 u_registers=SimpleNamespace(bounds=box(70)),
                 u_clock_control=SimpleNamespace(collision_boxes=(box(60),),input_ports={},
                                                  output_ports={"core_clk":(Vec3(3,5,60),)}))
    options = parts, Vec3(0,281,0)
    current = processor_approach(*options,layered="tiers")
    trial = processor_approach(*options,layered="short-tiers")
    assert trial.short_rises and replace(trial,short_rises=False)==current
    assert not processor_approach(*options,layered="ordered").short_rises
    pins = [Vec3(10,5,16),Vec3(20,5,16),Vec3(15,17,16),Vec3(25,17,16)]
    untouched = Vec3(5,50,1)
    for sign in (-1,1):
        columns = {p:sign*x for p,x in zip(pins,(150,160,170,180),strict=True)}
        columns[untouched] = 0
        _rise_order(pins,columns)
        assert columns[untouched]==0
        assert sorted(columns.values()) == sorted([0,150*sign,160*sign,170*sign,180*sign])
        assert sign*columns[pins[0]] > sign*columns[pins[3]]
        assert columns[pins[0]] > columns[pins[1]]
        assert columns[pins[2]] > columns[pins[3]]


@pytest.mark.parametrize("destination", [183, -16])
@pytest.mark.parametrize("step", [-1, 1])
def test_each_projected_obstacle_corresponds_to_a_real_lane_or_climb(destination,step):
    rng = Random(917)
    hits = 0
    for _ in range(18):
        p = Vec3(64,rng.randrange(5,18),100)
        level = 72
        first = p.z+6
        mask = bytearray(80)
        boxes = []
        for _ in range(12):
            low = Vec3(rng.choice([destination, 63, 78]),rng.randrange(0,72),rng.randrange(30,260))
            boxes.append(Box(low, low.offset(2,4,6)))
        _skip_boxes(mask,boxes,p,destination,level,first,2,step)
        occupied = _VolumeIndex(boxes)
        for i,hit in enumerate(mask):
            if not hit:
                continue
            hits += 1
            lead = first+2*i
            path = _escape_points(p,lead+step*_reach(p,level),destination,level,wall_lead_z=lead,
                                  branch_direction=step)
            assert any(occupied.blocking(q,own=None,endpoint=p) for q in path)
    assert hits > 100


def test_pitch_two_obstruction_can_block_both_adjacent_lanes():
    p = Vec3(0, 5, 0)
    mask = _blocked_leads([(12,24,5,51)],p,90,72,46,58,-1,pitch=2)
    assert list(mask) == [0,0,1,1,0,0]
    with pytest.raises(ValueError,match="pitch"):
        _blocked_leads([],p,90,72,46,58,-1,pitch=1)


def test_homogeneous_debug_rows_can_face_the_panel_without_reversing_other_cpu_pins():
    def box(z):
        return Box(Vec3(0,0,z-12),Vec3(100,75,z))
    status = (Vec3(3,52,-80),Vec3(5,52,-80),Vec3(3,56,-80))
    mixed = Vec3(9,56,-80)
    data = (Vec3(9,6,221),Vec3(11,6,221))
    parts = dict(u_cpu=SimpleNamespace(bounds=box(-80),input_ports={"other":(mixed,)},
                                        output_ports={"debug_sha_state":status}),
                 u_gpu=SimpleNamespace(bounds=box(-440)),u_registers=SimpleNamespace(bounds=box(72)),
                 u_display_bridge=SimpleNamespace(bounds=box(221),output_ports={"row_data":data}),
                 u_clock_control=SimpleNamespace(collision_boxes=(box(-500),),input_ports={},
                                                  output_ports={"core_clk":(Vec3(3,5,-500),)}))
    args = parts,Vec3(0,281,0)
    normal = processor_approach(*args,layered="graphics-row")
    directed = processor_approach(*args,layered="direct-rows")
    assert normal.row_outputs==directed.row_outputs==set(data)
    assert not normal.debug_rows and directed.debug_rows==set(status[:2])


@pytest.mark.parametrize("pitch", [2,3])
@pytest.mark.parametrize("layers", [3,4])
def test_short_front_has_full_contact_inventory_and_shorter_safe_paths(pitch,layers):
    wires, links = rack(layers)
    with repeat_geometry([]):
        before = route(wires, links, pitch=pitch)
        after = compact(wires, links, pitch)
        assert compact(wires, links, pitch) == after
        assert route(wires, links, pitch=pitch) == before
    assert before.nets == after.nets
    assert before.escapes.keys() == after.escapes.keys()
    assert len({e.branch_x for e in after.escapes.values()}) == len(after.escapes)
    assert after.bounds.max.z < before.bounds.max.z
    assert _wire_length(after) < _wire_length(before)
    assert after.report()["exact_chunk_count"] < before.report()["exact_chunk_count"]
    assert after.report()["maximum_single_net_repeater_ticks"] <= before.report()["maximum_single_net_repeater_ticks"]
    # The ascent can start before the common old front plane and pass
    # north of the original terminals when there is real clearance at X.
    assert any(e.escape_z<p.z for p,e in after.escapes.items())
    _check_isolation(after, links.obstacles)
    _check_emission(after)


@pytest.mark.parametrize("pitch", [2,3])
def test_all_short_front_signals_have_exact_native_delays(pitch):
    wires, links = rack(4)
    board = compact(wires, links, pitch)
    inputs = {n.name:n.source.offset(dz=-2) for n in wires}
    outputs = {n.name:n.sinks[0] for n in wires}
    steps = [dict(ticks=100,drive={n.name:bool(mask & (1<<i)) for i,n in enumerate(wires)})
             for mask in (0xaaaaaa,0x555555,0xf0f0f0,0x0f0f0f,0xffffff,0)]
    result = run_case(chain(links.obstacles,board.iter_placements()),inputs,outputs,steps,capture_trace=True)
    assert not result["has_pending_ticks_after_scenario"]
    for row in board.iter_delays():
        expected = [False]*(row.ticks-1)+[step["drive"][row.name] for step in steps for _ in range(step["ticks"])]
        assert result["traces"][row.name] == expected[:600]
