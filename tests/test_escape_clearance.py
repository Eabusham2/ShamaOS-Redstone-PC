"""An indexed prefix search must preserve the literal electrical routes."""
from dataclasses import asdict
from pathlib import Path

import pytest

from experiments.partition_planner.audit_prefix_precheck import cases, load_module
from shamaos.hardware import external_router
from shamaos.model import Vec3


@pytest.fixture(scope="module")
def reference():
    root = Path(__file__).resolve().parents[1]
    return load_module("shamaos.hardware._baseline_escape_clearance",
        root / "experiments/partition_placement/prefix_precheck/baseline_external_router.py")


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
    from shamaos.model import Box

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
