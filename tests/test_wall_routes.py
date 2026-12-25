"""Compact automatic routes for a small literal wall and nearby native controls."""
from itertools import chain

import pytest

from shamaos.hardware.controls import (
    control_bounds, control_ports, control_route_access, iter_controls,
)
from shamaos.hardware.debug import debug_ports, iter_debug_panel
from shamaos.hardware.external_router import ExternalNet, _nearby_wire_points
from shamaos.hardware.fabric_routes import _wire_length, iter_fabric_routes, plan_fabric_routes
from shamaos.hardware.memory import DUST, SUPPORT
from shamaos.hardware.partition_placement import _literal_states
from shamaos.model import Box, Placement, Vec3
from test_fabric_routes import _check_emission


def _wall(source_x=-200, fields=(("state", 12),)):
    origin = Vec3(0, 0, 0)
    groups = debug_ports(origin, fields=fields, columns=4)
    pins = tuple(p for group in groups.values() for p in group)
    devices = tuple(iter_debug_panel(origin, fields=fields, columns=4))
    nets = tuple(ExternalNet(str(i), Vec3(source_x + 12 * i, 0, -128), (pin,))
                 for i, pin in enumerate(pins))
    access = dict.fromkeys(pins, ("wall-south",)) | dict.fromkeys((n.source for n in nets), ("south",))
    return pins, nets, dict(branch_y=30, trunk_y=34, access=access, obstacles=devices)


def _check_isolation(plan, obstacles):
    blocks = list(plan.iter_placements())
    states = _literal_states(chain(obstacles, blocks))
    active = {p.pos: p.component for p in blocks if p.block != SUPPORT}
    for p in blocks:
        if p.block == SUPPORT:
            continue
        if "up" in dict(p.block.properties).values():
            assert p.pos.offset(dy=1) not in states
        for q in _nearby_wire_points(p.pos):
            if q in active:
                assert active[q] == p.component


def test_split_ragged_debug_rows_preserve_control_access_and_every_wire():
    pins, nets, options = _wall(-350, (("state", 11), ("tail", 2)))
    origin = Vec3(0, 0, 224)
    ports = control_ports(origin)
    controls = control_route_access(origin)
    nets += (ExternalNet("reset", ports.reset, (Vec3(-390, 0, -128),)),
             ExternalNet("power", ports.power, (Vec3(-440, 0, -128),)))
    bounds = control_bounds(origin)
    obstacles = (*options["obstacles"], *iter_controls(origin))
    options.update(branch_y=60, trunk_y=64, access=options["access"] | controls,
                   obstacles=obstacles, endpoint_bounds=dict.fromkeys(controls, bounds),
                   obstacle_bounds=(bounds,))
    base = plan_fabric_routes(nets, **options)
    trial = plan_fabric_routes(nets, compact_walls=True, **dict(options, obstacles=iter(obstacles)))
    assert trial.nets == base.nets
    assert set(trial.escapes) == set(base.escapes)
    assert trial.report()["west_wall_exits"] == 8
    for p in pins:
        e = trial.escapes[p]
        assert e.wall_lead_z > p.z
        assert e.branch_x <= -8 if p.x < 6 else e.branch_x >= 20
    assert trial.escapes[ports.reset].branch_x > bounds.max.x
    assert trial.escapes[ports.power].escape_x is not None
    assert all(p.branch_x != q.branch_x and abs(p.branch_x - q.branch_x) >= 3
               for p in trial.escapes.values() for q in trial.escapes.values() if p != q)
    assert _wire_length(trial) < _wire_length(base)
    saved = base.report()["emitted_route_placements"] - trial.report()["emitted_route_placements"]
    assert saved == 2 * (_wire_length(base) - _wire_length(trial))
    _check_isolation(trial, obstacles)
    _check_emission(trial)
    assert list(iter_fabric_routes(nets, compact_walls=True, **options)) == list(trial.iter_placements())


@pytest.mark.parametrize("pos,state", [
    (Vec3(-4, 9, 5), DUST),     # live halo next to the horizontal west leg
    (Vec3(-4, 9, 6), SUPPORT),  # block in the middle of that leg
    (Vec3(-8, 10, 6), SUPPORT), # headroom over the first rising stair
])
def test_reflected_wire_respects_full_leg_halo_and_stair_headroom(pos, state):
    pins, nets, options = _wall()
    options["obstacles"] += (Placement(pos, state, "obstruction"),)
    plan = plan_fabric_routes(nets, compact_walls=True, **options)
    e = plan.escapes[pins[8]]
    assert (e.branch_x, e.wall_lead_z) == (-8, 12)
    _check_isolation(plan, options["obstacles"])
    _check_emission(plan)


def test_blocked_or_longer_split_keeps_the_original_plan():
    _, nets, options = _wall()
    # The rising columns remain free. Only the middle of every west leg is blocked.
    options["obstacle_bounds"] = (Box(Vec3(-5, 0, 0), Vec3(-4, 20, 2000)),)
    base = plan_fabric_routes(nets, **options)
    assert plan_fabric_routes(nets, compact_walls=True, **options) == base
    _, east_nets, options = _wall(70)
    base = plan_fabric_routes(east_nets, **options)
    assert plan_fabric_routes(east_nets, compact_walls=True, **options) == base
    assert base.report()["west_wall_exits"] == 0


def test_non_template_wall_and_explicit_tracks_are_unchanged_and_bad_contacts_fail():
    pins, nets, options = _wall()
    explicit = dict(options, track_base_z=-300)
    assert plan_fabric_routes(nets, compact_walls=True, **explicit) == plan_fabric_routes(nets, **explicit)
    partial = dict(options, obstacles=options["obstacles"][:-1])
    assert plan_fabric_routes(nets, compact_walls=True, **partial) == plan_fabric_routes(nets, **partial)
    options["obstacles"] += (Placement(pins[0], SUPPORT, "wrong-contact"),)
    with pytest.raises(ValueError, match="conflicting state at wall terminal"):
        plan_fabric_routes(nets, compact_walls=True, **options)


def test_split_can_clear_an_east_keepout_but_never_drops_a_blocked_row():
    pins, nets, options = _wall()
    options["obstacle_bounds"] = (Box(Vec3(55, 0, 0), Vec3(56, 20, 2000)),)
    with pytest.raises(ValueError, match="cannot isolate"):
        plan_fabric_routes(nets, **options)
    split = plan_fabric_routes(nets, compact_walls=True, **options)
    assert set(pins) <= split.escapes.keys()
    assert split.report()["west_wall_exits"] == 6
    _check_emission(split)
    options["obstacle_bounds"] += (Box(Vec3(-5, 0, 0), Vec3(-4, 20, 2000)),)
    with pytest.raises(ValueError, match="cannot isolate"):
        plan_fabric_routes(nets, compact_walls=True, **options)
