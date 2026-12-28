"""Exercise both physical gate spacing and the enclosing stack router."""
from itertools import product

import pytest

from shamaos.hardware import logic_compaction, partition_placement as placement
from shamaos.hardware.logic import TEMPLATES, template_for
from shamaos.hardware.parent_density import export_columns
from shamaos.hardware.register_timing import analyze_register_timing
from shamaos.hardware.route_timing import input_clock_loads, iter_route_delays
from shamaos.model import Vec3
from test_dense_routes import _literal
from test_leaf_density import _literal_paths
from test_level_exports import _masked_word
from test_logic_cells import BoundedRedstone
from test_low_profile_wiring import _routed
from test_partition_density import _read


OPTIONS = dict(low=True, dense=True, inline=True, budget=64, domain_budget=128, port_budget=120)


def test_packed_templates_leave_one_unused_column_and_contacts_are_isolated():
    for kind in TEMPLATES:
        template = template_for(kind, narrow=True, packed=True)
        xs = [p.pos.x for p in template.emitter(Vec3(0, 0, 0), kind)]
        assert 0 <= min(xs) <= max(xs) < template.width
    pins = [(x, i) for i, x in enumerate((-7, -5, -5, 0, 0, 1, 2, 3, 4, 6))]
    result = export_columns(pins, pitch=2)
    assert result == export_columns(reversed(pins), pitch=2)
    xs = sorted(result.values())
    assert min(b-a for a, b in zip(xs, xs[1:])) == 2
    for pitch in (0, 1, True, 2.0):
        with pytest.raises(ValueError, match="isolate"):
            export_columns(pins, pitch=pitch)


def test_direct_two_column_handoff_preserves_both_inputs_on_adjacent_gates(tmp_path):
    graph = _read(tmp_path, {
        "a": {"type":"$_NAND_", "connections":{"A":[2], "B":[3], "Y":[5]}},
        "b": {"type":"$_NAND_", "connections":{"A":[5], "B":[4], "Y":[6]}},
    }, {"x":{"direction":"input","bits":[2,3,4]}, "y":{"direction":"output","bits":[6]}})
    part, area = _routed(graph, **OPTIONS)
    leaf = part.placed
    assert leaf.packing["gate_gap"] == 1
    tile, = leaf.modules.values()
    assert not tile.tracks
    for invalid in (dict(single_gap=True), dict(single_gap=1), dict(compact_contacts=True)):
        with pytest.raises(ValueError, match="packed gate rows"):
            placement.compact_tile(tile.physical, **invalid)
    nets = {n.bit:n for n in tile.physical.nets}
    assert nets[5].sinks[0].pos.x - nets[5].source.pos.x == 2
    assert _literal_paths(leaf)[0] == area
    assert len(_literal(placement.translate_tile(tile, Vec3(-185, 10, 37)))) == leaf.unique_blocks
    model = BoundedRedstone(tile.iter_placements())
    for a, b, c in product((0, 1), repeat=3):
        for bit, value in enumerate((a, b, c), 2):
            model.set_pin(nets[bit].source.pos, value)
        model.advance(28)
        assert bool(model.level(nets[5].sinks[0].pos)) == (not (a and b))
        assert bool(model.level(nets[6].sinks[0].pos)) == (not (c and not (a and b)))


def test_shifted_tiers_follow_median_within_original_stack():
    sizes = {0:Vec3(40,8,27), 1:Vec3(10,9,25), 2:Vec3(6,8,40)}
    origins = {0:Vec3(0,0,13), 1:Vec3(0,10,15), 2:Vec3(0,21,0)}
    nets = [[(0, a, 1), (1, b, 2)] for a,b in [(1,3), (15,8), (37,5)]]
    nets.append([(0,39,1), (2,1,2)])
    assert dict(logic_compaction._align_stack(origins, sizes, nets)) == {
        "center": {0:origins[0],1:origins[1].offset(dx=15),2:origins[2].offset(dx=17)},
        "contacts": {0:origins[0],1:origins[1].offset(dx=7),2:origins[2].offset(dx=34)},
    }
    assert all(p.x == 0 for p in origins.values())


def test_real_masked_word_tightens_without_changing_registers_or_pins(tmp_path, monkeypatch):
    graph = _masked_word(tmp_path, 16)
    after, new = _routed(graph, **OPTIONS)
    original = placement.compact_tile

    def keep_original(*args, **kwargs):
        if kwargs.get("single_gap"):
            raise ValueError("forced blocked landing")
        return original(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(placement, "compact_tile", keep_original)
        patch.setattr(logic_compaction, "_align_stack", lambda *args: ())
        before, old = _routed(graph, **OPTIONS)
    assert before.plan == after.plan
    assert new < old and after.placed.unique_blocks < before.placed.unique_blocks
    assert input_clock_loads(after.plan, after.placed)["clk",0][1] == 64
    assert len(list(iter_route_delays(after.plan, after.placed))) == after.plan["summary"]["original_sink_uses"]
    assert -60 == after.bounds.min.y and after.bounds.max.y <= 287
    for tile in (*after.placed.all_modules().values(), *after.placed.all_facade_modules().values()):
        _literal(tile)
    timing = analyze_register_timing(after.plan, after.placed, period_ticks=512)
    assert timing["registers"] == 64
    assert all(timing[k] for k in ("complete", "setup_ok", "hold_ok", "clock_period_ok"))
    previous = analyze_register_timing(before.plan, before.placed, period_ticks=512)
    assert timing["minimum_period_ticks"] <= previous["minimum_period_ticks"]
