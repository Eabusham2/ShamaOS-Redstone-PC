"""An indexed prefix search must preserve the literal electrical routes."""
from dataclasses import asdict
from pathlib import Path
import sys

import pytest

from experiments.partition_planner.audit_prefix_precheck import cases, load_module
from shamaos.hardware import external_router
from shamaos.hardware.memory import DUST, SUPPORT
from shamaos.model import BlockState, Box, Placement, Vec3


@pytest.fixture(scope="module")
def reference():
    root = Path(__file__).resolve().parents[1]
    name = "shamaos.hardware._baseline_escape_clearance"
    previous = sys.modules.get(name)
    try:
        yield load_module(name,
            root / "experiments/partition_placement/prefix_precheck/baseline_external_router.py")
    finally:
        # The historical implementation must not leak into later tests
        # that attest the live generator against its exact source tree.
        if previous is None:
            sys.modules.pop(name,None)
        else:
            sys.modules[name] = previous


@pytest.mark.parametrize("args,kwargs", [pytest.param(args, kwargs, id=name)
    for name, args, kwargs, _, _ in cases()])
def test_retained_clearance_cases_keep_original_paths_or_rejection(reference, args, kwargs):
    def solve(router):
        try:
            return {p: asdict(e) for p, e in router._plan_escapes(*args, **kwargs).items()}
        except ValueError as error:
            return str(error)
    assert solve(external_router) == solve(reference)


@pytest.mark.parametrize("height", [-65, -64, -1, 0, 63, 64, 319])
def test_wire_column_sections_include_exact_electrical_neighbors(height):
    point = Vec3(-17, height, 13)
    columns = external_router._WireColumns([point])
    allowed = set(external_router._nearby_wire_points(point))
    for dx in range(-2, 3):
        for dz in range(-2, 3):
            for dy in range(-2, 3):
                other = point.offset(dx, dy, dz)
                assert columns.nearby(other) == (other in allowed)
    columns.discard(point)
    assert not any(columns.nearby(q) for q in allowed)


def test_large_envelopes_use_bounded_space_and_match_physical_clearance(reference):
    # At fixed 128-block spacing the first envelope would allocate over 54
    # billion buckets, before the router checked even one physical terminal.
    edge = 15_000_000
    large = Box(Vec3(-edge, -60, -edge), Vec3(edge, 280, edge))
    local = Box(Vec3(126, -10, -129), Vec3(131, 30, -127))
    index = external_router._VolumeIndex([large, local])
    assert sum(len(group) for buckets in index.levels.values() for group in buckets.values()) <= 8
    assert index.blocking(Vec3(edge + 1, 282, 0), own=None, endpoint=large.max)
    assert not index.blocking(Vec3(edge + 2, 282, 0), own=None, endpoint=large.max)

    moderate = Box(Vec3(-513, -60, -1025), Vec3(640, 280, 514))
    before, after = reference._VolumeIndex([moderate, local]), external_router._VolumeIndex([moderate, local])
    endpoint = Vec3(126, 30, -129)
    for x in (-515, -514, -513, 126, 128, 131, 641, 642):
        for z in (-1027, -1026, -129, -128, -127, 515, 516):
            for y in (-62, -61, -10, 30, 32, 282, 283):
                point = Vec3(x, y, z)
                for own in (None, local, moderate):
                    kwargs = dict(own=own, endpoint=endpoint, flat_leg_z=-127)
                    assert before.blocking(point, **kwargs) == after.blocking(point, **kwargs)


@pytest.mark.parametrize("x,lo,hi", [(-33, -33, -33), (-32, -32, -1), (31, -61, 32), (32, 31, 64)])
def test_flat_interval_reservation_and_halo_match_literal_points(x, lo, hi):
    p = Vec3(x, -12, 0)
    points = [p.offset(dz=z) for z in range(lo, hi + 1)]
    mask = external_router._PointMask()
    mask.update_z(p, lo, hi)
    assert mask.planes == external_router._PointMask(points).planes
    expected = {neighbor for q in points for neighbor in external_router._nearby_wire_points(q)}
    for z in (lo-1, lo, lo+1, hi-1, hi, hi+1):
        for dx in range(-2, 3):
            for dy in range(-2, 3):
                other = p.offset(dx, dy, z)
                columns = external_router._WireColumns([other])
                assert columns.nearby_z(p, lo, hi) == (other in expected)


@pytest.mark.parametrize("mode,step,x", [("north", -1, -32), ("south", 1, 31)])
def test_long_approach_keeps_literal_turn_and_reservations(reference, mode, step, x):
    p = Vec3(x, 11, -1)
    end = p.offset(dz=step * 381)
    own = Box(*sorted((p, end)))
    blocks = [Placement(p, DUST, "pin"),
              Placement(p.offset(dy=-1, dz=step * 129), SUPPORT, "floor"),
              Placement(p.offset(dy=1, dz=step * 384), SUPPORT, "first-climb-ceiling")]
    kwargs = dict(access={p: (mode,)}, endpoint_bounds={p: own}, obstacle_bounds=(own,))
    expected = reference._plan_escapes([p], 20, blocks, **kwargs)[p]
    reservations = external_router._PrefixReservations([p], blocks)
    actual = external_router._plan_escapes([p], 20, reservations=reservations, **kwargs)[p]
    assert asdict(actual) == asdict(expected)
    assert actual.escape_z == p.z + step * 390
    points = reference._escape_points(p, expected.escape_z, expected.branch_x, 20)
    assert reservations.reserved.planes == external_router._PointMask(points).planes
    assert reservations.blocked_wires.planes == reservations.reserved.planes
    assert reservations.heads.planes == external_router._PointMask(reference._climb_headroom(points)).planes


@pytest.mark.parametrize("conflict", ["wire", "support", "below", "volume", "head", "endpoint-head"])
def test_long_approach_rejects_fixed_obstructions(conflict):
    p = Vec3(-1, 10, 31)
    q = p.offset(dz=-95)
    obstacles = {
        "wire": [Placement(q.offset(dx=1, dy=-1), DUST, "adjacent")],
        "support": [Placement(q, SUPPORT, "solid")],
        "below": [Placement(q.offset(dy=-1), BlockState.of(SUPPORT.name, variant="other"), "different")],
    }
    reservations = external_router._PrefixReservations([p], obstacles.get(conflict, ()))
    if conflict in ("head", "endpoint-head"):
        reservations.heads.add(q if conflict == "head" else p)
    edge = q.offset(dx=1, dy=-2)
    boxes = [Box(edge, edge)] if conflict == "volume" else []
    with pytest.raises(ValueError, match="cannot isolate physical endpoint"):
        external_router._plan_escapes([p], 24, reservations=reservations, access={p: ("north",)},
            delivery_runs={p: 320}, obstacle_bounds=boxes, north_lane_limit=3)
    assert not reservations.reserved.planes


def test_flat_interval_reads_the_current_exact_support_state():
    p = Vec3(-32, 8, 0)
    below = p.offset(dy=-1, dz=-32)
    states = external_router._StateIndex()
    for state in (SUPPORT, BlockState.of(SUPPORT.name, variant="other"), SUPPORT):
        states.add(below, state)
        assert states.blocking_z(p, -160, -1) == (state != SUPPORT)


def test_long_approach_rejects_turn_back_over_itself():
    # No X run or climb before the turn. A southbound branch doubles back
    # over the north approach and must still be rejected.
    p = Vec3(0, 8, 0)
    with pytest.raises(ValueError, match="cannot isolate physical endpoint"):
        external_router._plan_escapes([p], 12, access={p: ("north",)}, delivery_runs={p: 300},
            track_targets={p: 0}, north_lane_limit=2)


def test_long_mixed_approach_can_reverse_after_obstruction():
    p = Vec3(0, 8, 0)
    blocks = [Placement(p.offset(dz=-128), SUPPORT, "north-only")]
    route = external_router._plan_escapes([p], 24, blocks,
        access={p: ("north", "south")}, delivery_runs={p: 300})[p]
    assert route.escape_z == 300


def test_very_long_delivery_retries_only_materialize_the_turn(monkeypatch):
    p = Vec3(0, 1, 0)
    run = 100_003
    blocks = [Placement(p.offset(dy=1, dz=z), SUPPORT, "ceiling") for z in (run, run+6)]
    attempts = []
    literal = external_router._escape_points

    def record(start, escape_z, *args):
        assert escape_z - start.z == 6
        attempts.append(escape_z)
        return literal(start, escape_z, *args)

    monkeypatch.setattr(external_router, "_escape_points", record)
    reservations = external_router._PrefixReservations([p], blocks)
    route = external_router._plan_escapes([p], 9, reservations=reservations,
        access={p: ("south",)}, delivery_runs={p: run})[p]
    assert attempts == [run, run+6, run+12]
    assert route.escape_z == run+12
    assert sum(mask.bit_count() for mask in reservations.reserved.planes.values()) == route.escape_z+11


@pytest.mark.parametrize("mode,step", [("north", -1), ("south", 1)])
@pytest.mark.parametrize("obstruction", ["head", "wire", "terminal"])
def test_repeated_stair_conflict_skips_only_proven_blocked_lanes(monkeypatch, mode, step, obstruction):
    p = Vec3(-40, 10, -8)
    # The ascending X stair at x+5 has wire at y+5 and headroom at y+7.
    hits = [p.offset(dx=5, dy=5 if obstruction == "wire" else 7, dz=step*6*i)
            for i in range(1, 126)]
    reservations = external_router._PrefixReservations([p], [])
    if obstruction == "head":
        reservations.reserved.update(hits)
    elif obstruction == "wire":
        reservations.heads.update(hits)
    else:
        reservations.terminals.update(hits)
    literal = external_router._escape_points
    attempts = []

    def record(start, escape_z, *args):
        attempts.append(escape_z)
        return literal(start, escape_z, *args)

    monkeypatch.setattr(external_router, "_escape_points", record)
    route = external_router._plan_escapes([p], 32, reservations=reservations, access={p: (mode,)})[p]
    assert attempts == [p.z + step*6, p.z + step*6*126]
    assert route.escape_z == attempts[-1]
    path = literal(p, route.escape_z, route.branch_x, 32)
    assert all(point in reservations.reserved for point in path)
    assert all(point in reservations.heads for point in external_router._climb_headroom(path))


@pytest.mark.parametrize("z,lo,hi", [(-33,-33,-33),(-32,-32,-1),(31,-61,32),(32,31,64)])
def test_flat_x_reservation_and_halo_match_literal_points(z,lo,hi):
    p = Vec3(0,-12,z)
    points = [p.offset(dx=x) for x in range(lo,hi+1)]
    mask = external_router._PointMask()
    mask.update_x(p,lo,hi)
    assert mask.planes == external_router._PointMask(points).planes
    expected = {n for q in points for n in external_router._nearby_wire_points(q)}
    for x in (lo-1,lo,lo+1,hi-1,hi,hi+1):
        for dz in range(-2,3):
            for dy in range(-2,3):
                other = p.offset(x,dy,dz)
                columns = external_router._WireColumns([other])
                assert columns.nearby_x(p,lo,hi) == (other in expected)


@pytest.mark.parametrize("sign", [-1,1])
@pytest.mark.parametrize("conflict", ["clear","head","occupied","wire","below","volume"])
def test_packed_wall_spans_match_literal_reservations(monkeypatch,sign,conflict):
    p = Vec3(39,8,-40)
    middle = p.offset(dx=sign*178,dz=6)
    edge = middle.offset(dz=-1,dy=-2)
    obstacles = {
        "occupied":[Placement(middle,SUPPORT,"obstacle")],
        "wire":[Placement(middle.offset(dz=1,dy=1),DUST,"neighbor")],
        "below":[Placement(middle.offset(dy=-1),DUST,"unusable")],
    }.get(conflict,())
    boxes = [Box(edge,edge)] if conflict=="volume" else []
    def trial(threshold):
        monkeypatch.setattr(external_router,"_LONG_FLAT_RUN",threshold)
        reserved = external_router._PrefixReservations([p],obstacles)
        if conflict=="head":
            reserved.heads.add(middle)
        exits = external_router._plan_escapes([p],36,access={p:("wall-south",)},
            branch_columns={p:p.x+sign*600},reservations=reserved,obstacle_bounds=boxes)
        return (exits[p],reserved.reserved.planes,reserved.blocked_wires.planes,reserved.heads.planes)
    packed = trial(256)
    assert packed == trial(4096)
    assert (packed[0].wall_lead_z == middle.z) == (conflict=="clear")


@pytest.mark.parametrize("sign", [-1, 1])
@pytest.mark.parametrize("face", ["north", "south"])
@pytest.mark.parametrize("conflict", ["clear", "head", "occupied", "wire", "below", "volume"])
def test_long_upper_stair_landings_match_literal_reservations(monkeypatch, sign, face, conflict):
    p = Vec3(-29, -52, 60)
    middle = Vec3(p.x+sign*600, 244, p.z+(6 if face=="south" else -6))
    edge = middle.offset(dz=-1, dy=-2)
    obstacles = {
        "occupied":[Placement(middle,SUPPORT,"obstacle")],
        "wire":[Placement(middle.offset(dz=1,dy=1),DUST,"neighbor")],
        "below":[Placement(middle.offset(dy=-1),DUST,"unusable")],
    }.get(conflict, ())
    boxes = [Box(edge, edge)] if conflict == "volume" else []
    def trial(threshold):
        monkeypatch.setattr(external_router, "_LONG_FLAT_RUN", threshold)
        reserved = external_router._PrefixReservations([p], obstacles)
        if conflict == "head":
            reserved.heads.add(middle)
        exits = external_router._plan_escapes([p], 248, access={p:(face,)},
            branch_columns={p:p.x+sign*1031}, reservations=reserved, obstacle_bounds=boxes)
        return (exits[p], reserved.reserved.planes, reserved.blocked_wires.planes, reserved.heads.planes)
    packed = trial(256)
    assert packed == trial(4096)
    assert (packed[0].escape_z == middle.z) == (conflict == "clear")
