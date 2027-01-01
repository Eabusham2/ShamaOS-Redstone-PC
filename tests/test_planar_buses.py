"""Exercise simultaneous replacements, hold constraints and a live underpass."""
from dataclasses import replace
from itertools import product

import pytest

from shamaos.hardware import hold_budget, leaf_bridges, planar_buses as buses
from shamaos.hardware.local_router import plan_existing_layout
from shamaos.hardware.partition_placement import translate_tile
from shamaos.hardware.route_timing import iter_net_delays
from shamaos.model import Vec3
from shamaos import processor_refresh

from test_dense_routes import _literal
from test_leaf_bridges import _fixture
from test_mchprs_runtime import run_case


def test_replacements_commit_a_valid_dependency_cycle_together():
    columns = [(5, 20, (5, 20), ()), (9, 24, (9, 24), ())]
    assert buses._pack(columns, [[(10,4,50)], [(13,2,40)]]) == {0:10, 1:13}
    assert not buses._pack(columns, [[(10,4,50)], [(11,2,40)]])
    assert not buses._pack(columns, [[(10,4,50)], []])


def test_floor_increase_is_covered_by_each_original_arc():
    for first,wire,last in product(range(0,39,2), range(1,22), range(0,39,2)):
        if first+wire+last < 17:
            continue
        low = hold_budget._level(first, wire+last, 17)
        high = hold_budget._level(first+wire, last, 17)
        assert 0 <= low <= high <= 17
        assert high-low <= wire


def _waiting():
    original, net = _fixture()
    _, flat = original.physical.nets
    native = list(original.physical._iter_local_placements("fixed"))+list(original.direct_run(flat))
    trial = plan_existing_layout(replace(original.physical, nets=(net,)),
        branch_y=original.branch_y, trunk_y=original.trunk_y, dense_columns=True,
        obstacles=native, access={})
    escapes = original.escapes | trial.escapes
    return replace(trial, physical=original.physical, escapes=escapes), net


def test_rail_replacement_preserves_every_delay_and_blocks_an_unsafe_shortcut():
    before, net = _waiting()
    assert net.bit in before.tracks
    assert buses._replace(before, {net.bit}, {}) is before
    assert buses._replace(before, set(), {net.bit:100}) is before
    after = buses._replace(before, set(), {})
    assert net.bit not in after.tracks and leaf_bridges.is_bridge(after, net)
    assert len(_literal(after)) < len(_literal(before))
    for a,b in zip(iter_net_delays(before,net), iter_net_delays(after,net), strict=True):
        assert (a.source, a.sink) == (b.source, b.sink)
        assert b.ticks <= a.ticks
    delta = Vec3(27, -5, 34)
    assert _literal(translate_tile(after, delta)) == {
        p.offset(delta.x, delta.y, delta.z):v for p,v in _literal(after).items()}


def test_three_step_tap_drives_both_sides_over_live_independent_lead():
    before, net = _waiting()
    after = buses._replace(before, set(), {})
    assert net.bit not in after.tracks
    origins = after.physical.cell_origins
    drives = {k:origins[k].offset(dy=1) for k in ("source","under")}
    outputs = {s.name:s.pos.offset(dx=2) for s in net.sinks}
    outputs["flat"] = after.physical.output_ports["q"][0]
    steps = [dict(ticks=28,drive=dict(source=a, under=b),
                  expect={**{s.name:a for s in net.sinks}, "flat":b})
             for a,b in product((False, True), repeat=2)]
    result = run_case(after.iter_placements(), drives, outputs, steps+steps[::-1])
    assert not result["has_pending_ticks_after_scenario"]


def test_recipe_is_an_independent_pass(tmp_path):
    for options in ({"tiered":True}, {"fold_channels":True}):
        with pytest.raises(ValueError, match="separate CPU or GPU"):
            processor_refresh.refresh({}, "u_cpu", tmp_path/"data", planar=True, **options)
    with pytest.raises(ValueError, match="separate CPU or GPU"):
        processor_refresh.refresh({}, "u_shell_logic", tmp_path/"data", planar=True)
