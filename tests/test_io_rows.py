"""Exercise routed controller pin rows and the adjacent logic face."""
from copy import deepcopy

import pytest

from shamaos import bounded_checkpoint, placement_restart, port_shelf, processor_refresh
from shamaos.bounded_system import BoundedPartition
from shamaos.geometry_archive import ChunkedWriter
from shamaos.hardware import bounded_facade, bridge_stack, io_rows
from shamaos.hardware.deferred_translation import finish_parent
from shamaos.hardware.partition_placement import PlacementError
from shamaos.hardware.route_timing import iter_route_delays
from shamaos.model import Vec3
from test_io_compaction import _registers
from test_mchprs_runtime import run_case
from test_pin_array import _checked
from test_port_shelf import _example


def _bridge(tmp_path):
    graph, ctx, base = _example(tmp_path)
    core, lower, upper = base.children
    tree = bridge_stack._row(ctx, base, ((core, lower), (upper,)), 285, 64)
    return BoundedPartition(graph, ctx.plan, tree, -61, 285), ctx


def _compare(original, moved):
    result = _checked(original, moved)
    assert result.native_cell_counts() == original.native_cell_counts()
    assert moved.exposed_ports == original.placed.exposed_ports
    assert moved.bounds.size.z < original.bounds.size.z
    assert moved.unique_blocks < original.placed.unique_blocks
    assert result.input_clock_loads()["clk",0][0] <= original.input_clock_loads()["clk",0][0]
    old = iter_route_delays(original.plan, original.placed)
    new = iter_route_delays(original.plan, moved)
    faster = 0
    for a,b in zip(old, new, strict=True):
        assert (a.bit, a.source, a.sink, a.is_clock) == (b.bit, b.source, b.sink, b.is_clock)
        assert b.ticks <= a.ticks
        faster += b.ticks < a.ticks
    assert faster


def test_bridge_replays_both_port_banks_and_all_clock_leaves(tmp_path):
    part, ctx = _bridge(tmp_path)
    # The synthetic bank exercises the same routes but has no lamp outputs.
    new = processor_refresh._route(ctx, deepcopy(part.placed), "u_display_bridge")
    path = tmp_path/"row.pickle"
    with path.open("wb") as stream:
        ChunkedWriter(stream, protocol=5).dump(new)
    restored = placement_restart._read(path, bounded_checkpoint.sha(path),
                                        bounded_checkpoint.geometry_reader(path.stat().st_size, path))
    placement_restart._verify_subtree(ctx, restored, restored.cluster_id, 285)
    assert new == restored
    _compare(part, restored)


def test_port_leaves_allow_a_second_cut_without_moving_the_external_interface(tmp_path):
    graph, ctx, cid, children = _registers(tmp_path, 43, 16)
    ctx.low_profile = ctx.dense_logic = ctx.compact_wiring = ctx.native_layout = ctx.stacked_rows = True
    base = bounded_facade._parent(ctx, cid, children, 285)
    root = finish_parent(port_shelf.centered_root(ctx, base, 285))
    part = BoundedPartition(graph, ctx.plan, root, -61, 285)
    part.audit()
    new = io_rows.connect(ctx, deepcopy(root))
    def gaps(node):
        rear, front = sorted({c.bounds.max.z for c in node.children})
        return node.bounds.max.z-front, min(c.bounds.min.z for c in node.children if c.exposed_ports)-rear
    assert all(0 < b < a for a,b in zip(gaps(root), gaps(new), strict=True))
    _compare(part, new)


def test_rejected_port_cut_cannot_change_original_clock_overrides(tmp_path, monkeypatch):
    part, ctx = _bridge(tmp_path)
    saved = deepcopy(part.placed)
    attempted = []

    def blocked(context, trial):
        attempted.append(trial.bounds)
        for tile in trial.all_modules().values():
            tile.clock_delays.clear()
            tile.overrides.clear()
        raise PlacementError("blocked approach")

    monkeypatch.setattr(io_rows, "_isolate", blocked)
    assert io_rows._cut(ctx, part.placed, advance=True) is part.placed
    assert attempted and part.placed == saved


def test_refresh_rejects_other_receipts_and_incompatible_layouts(tmp_path):
    with pytest.raises(ValueError, match="matching"):
        processor_refresh.refresh({"top":"shama_input"}, "u_input_capture", tmp_path/"empty")
    with pytest.raises(ValueError, match="new destination"):
        processor_refresh.refresh({"top":"shama_shell_logic"}, "u_shell_logic", tmp_path)
    part, ctx = _bridge(tmp_path)
    with pytest.raises(PlacementError, match="fitted I/O"):
        processor_refresh.optimize(ctx, part.graph, part.placed, 285, "u_input")
    with pytest.raises(PlacementError, match="display register launch"):
        processor_refresh.optimize(ctx, part.graph, part.placed, 285, "u_display_bridge")
    assert not (tmp_path/"empty").exists()


def test_tight_mixed_stairs_shift_data_in_the_interpreted_engine(tmp_path):
    part, ctx = _bridge(tmp_path)
    moved = processor_refresh._route(ctx, part.placed, "u_display_bridge")
    origin = moved.bounds.min
    unit = BoundedPartition(part.graph, part.plan, moved, -61, 285).translated(
        Vec3(16-origin.x, 16-origin.y, 16-origin.z))
    inputs = {k:p[0] for k,p in unit.input_ports.items()}
    outputs = {str(i):p for i,p in enumerate(unit.output_ports["q"])}
    ticks = unit.input_clock_loads()["clk",0][0]+256
    word = 0
    steps = []
    for bit in (1,0,1,1,0,0,1,0,1,1,0,0,1,0,0,1,1,1,0,1,0,0):
        steps.append(dict(ticks=ticks, drive={"d":bool(bit)}))
        word = (word << 1) | bit
        expect = {str(i):bool(word & (1<<i)) for i in range(20)}
        steps.append(dict(ticks=ticks, drive={"clk":True}, expect=expect))
        steps.append(dict(ticks=ticks, drive={"clk":False}, expect=expect, continuous=True))
    result = run_case(unit.iter_placements(), inputs, outputs, steps, initial_ticks=ticks*2)
    assert not result["has_pending_ticks_after_scenario"]
