"""Compare repeated native leaf inventories with the actual block emitter."""
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

import pytest

from shamaos.hardware import partition_placement as placement
from shamaos.hardware.external_router import _Escape
from shamaos.hardware.leaf_summary import _endpoint_pattern
from shamaos.hardware.local_router import LocalTile, compact_tile
from shamaos.hardware.memory import SUPPORT, repeater
from shamaos.hardware.packed_parent_union import PackedParentUnion
from shamaos.model import Placement, Vec3
from shamaos.synthesis import Endpoint, PhysicalNetlist, RoutedNet, build_physical_netlist


ROOT = Path(__file__).resolve().parents[1]


def _mapped_tile(path, top, compact):
    mapped = build_physical_netlist(ROOT / path, top=top, origin=Vec3(0, -60, 0))
    tile = compact_tile(mapped, compact_cell_pitch=compact)
    tile.balance_clock_routes()
    return tile


@pytest.fixture
def pipeline_tile():
    return _mapped_tile("experiments/partition_placement/raised_exports/evidence/pipeline-mapped.json",
                        "pipeline", True)


def _literal(tile):
    states = placement._literal_states(tile.iter_placements())
    return placement._box(states), len(states)


def _same_failure(tile, error):
    with pytest.raises(error) as expected:
        _literal(tile)
    with pytest.raises(error) as actual:
        placement._leaf_literal_summary(tile)
    assert str(actual.value) == str(expected.value)


@pytest.mark.parametrize("compact", [False, True])
def test_repeated_assembler_escapes_count_all_distinct_positions(compact, monkeypatch):
    tile = _mapped_tile("tests/fixtures/asm_dma_data_cut.json", "dma_data_bit0", compact)
    _endpoint_pattern.cache_clear()
    states = placement._literal_states(tile.iter_placements())
    operations = sum(1 for _ in tile.iter_placements())
    assert len(states) < operations  # Native and routed contacts overlap.
    finish = PackedParentUnion.finish
    checked = []

    def verify(inventory, **limits):
        summary = finish(inventory, **limits)
        assert dict(inventory.iter_states()) == states
        checked.append(summary.emitted_operations)
        return summary

    monkeypatch.setattr(PackedParentUnion, "finish", verify)
    assert placement._leaf_literal_summary(tile) == (placement._box(states), len(states))
    assert checked == [operations]
    info = _endpoint_pattern.cache_info()
    assert info.hits > info.misses > 0


def test_cached_geometry_translates_across_pages_but_uses_live_clock_state(pipeline_tile):
    assert pipeline_tile.overrides
    _endpoint_pattern.cache_clear()
    assert placement._leaf_literal_summary(pipeline_tile) == _literal(pipeline_tile)
    before = _endpoint_pattern.cache_info()
    for delta in (Vec3(-33, 7, 31), Vec3(2**60 + 15, 500, -2**60 - 1)):
        moved = placement.translate_tile(pipeline_tile, delta)
        original = deepcopy(moved)
        assert placement._leaf_literal_summary(moved) == _literal(moved)
        assert moved == original
    after = _endpoint_pattern.cache_info()
    assert after.misses == before.misses and after.hits > before.hits


@pytest.mark.parametrize("dy", [0, -1])
def test_cache_hit_rechecks_route_overrides_against_native_contacts(pipeline_tile, dy):
    assert placement._leaf_literal_summary(pipeline_tile) == _literal(pipeline_tile)
    # A collision at a native contact must keep its literal witness even when
    # another contact also fails, regardless of descriptor iteration order.
    for net in reversed(pipeline_tile.physical.nets):
        pipeline_tile.overrides[net.source.pos.offset(dy=dy)] = repeater("south", delay=3)
    _same_failure(pipeline_tile, placement.PlacementError)


def test_cache_hit_still_consumes_native_emitter_and_honors_custom_routes(pipeline_tile):
    assert placement._leaf_literal_summary(pipeline_tile) == _literal(pipeline_tile)
    native = pipeline_tile.physical._iter_local_placements
    extra = Placement(Vec3(-500, 100, 400), SUPPORT, "extra-native")

    def extended(name):
        yield from native(name)
        yield extra
        yield extra

    pipeline_tile.physical._iter_local_placements = extended
    assert placement._leaf_literal_summary(pipeline_tile) == _literal(pipeline_tile)

    def interrupted():
        yield extra
        raise RuntimeError("custom route interrupted")

    pipeline_tile.iter_routes = interrupted
    with pytest.raises(RuntimeError, match="custom route interrupted"):
        placement._leaf_literal_summary(pipeline_tile)


def test_changed_escapes_keep_original_stair_error(pipeline_tile):
    placement._leaf_literal_summary(pipeline_tile)
    point = pipeline_tile.physical.nets[0].source.pos
    pipeline_tile.escapes[point] = replace(pipeline_tile.escapes[point], branch_x=point.x)
    _same_failure(pipeline_tile, ValueError)


def test_side_and_wall_escapes_keep_general_inventory():
    a, b = Vec3(0, 1, 0), Vec3(128, 1, 0)
    net = RoutedNet(2, Endpoint("a", "I", a, True), (Endpoint("b", "O", b, False),), 0)
    physical = PhysicalNetlist("sides", Vec3(0, 0, 0), {}, {}, {"I": (a,)}, {"O": (b,)}, (net,), ())
    escapes = {a: _Escape(a, -20, 32, escape_x=12), b: _Escape(b, -20, 144, wall_lead_z=-4)}
    tile = LocalTile(physical, escapes, {2: 0}, -48, 15, 19)
    assert placement._leaf_literal_summary(tile) == _literal(tile)
