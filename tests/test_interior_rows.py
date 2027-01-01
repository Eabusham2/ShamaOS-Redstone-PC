"""Literal, timing, archive and electrical tests for interior processor wiring."""
from copy import deepcopy
from dataclasses import replace

import pytest

from shamaos import bounded_checkpoint as checkpoint, placement_restart, port_shelf
from shamaos.bounded_system import BoundedPartition
from shamaos.geometry_archive import ChunkedWriter
from shamaos.hardware import bounded_facade as facade, interior_rows, logic_compaction
from shamaos.hardware import middle_stacks, pin_array, processor_array
from shamaos.hardware.deferred_translation import finish_parent, trial_children
from shamaos.hardware.partition_planner import build_plan
from shamaos.hardware.partition_placement import PlacementError, _literal_states
from shamaos.hardware.route_timing import iter_net_delays, iter_route_delays
from shamaos.model import Vec3
from test_fabric_routes import _literal_ticks
from test_mchprs_runtime import run_case
from test_partition_density import _lanes, _read
from test_pin_array import _checked, _context


def _processor(path, lanes=8):
    graph = _read(path, *_lanes(lanes, 4))
    plan = build_plan(graph, cell_budget=lanes//4, boundary_budget=128, domain_budget=128,
                      arity=4, ports_at_root=True, shared_prefix_budget=4096, prefix_banks=None,
                      facade=True, port_budget=64)
    ctx = _context(plan)
    root = plan["root_cluster"]
    children = []
    for cid in ctx.clusters[root]["children"]:
        arms = ctx.clusters[cid]["children"]
        if not arms:
            children.append(placement_restart._leaf(ctx, cid, 229))
            continue
        bodies = []
        for arm in arms:
            leaves = tuple(placement_restart._leaf(ctx, k, 180) for k in ctx.clusters[arm]["children"])
            kids = trial_children(ctx, arm, leaves)
            choices = middle_stacks._choices(ctx, arm, kids, 196, pairs=True)
            trial = middle_stacks._connect(ctx, arm, kids, 196, choices[0], 100)
            assert trial is not None
            bodies.append(finish_parent(trial))
        kids = trial_children(ctx, cid, bodies)
        rows = [[(k,) for k in q] for q in (arms[:2], arms[2:])]
        positions = logic_compaction._positions(rows, {c.cluster_id:c.bounds.size for c in kids}, 32, 250)
        moved = []
        for c in kids:
            p, b = positions[c.cluster_id], c.bounds.min
            moved.append(c.translated(Vec3(p.x-b.x, ctx.minimum_y+p.y-b.y, p.z-b.z)))
        body = facade._connect_attempt(ctx, cid, tuple(moved), 220, {}, 100, dense="levels", clock_padding=24)
        facade._match_subtree(ctx, body)
        children.append(finish_parent(body))
    base = facade._parent(ctx, root, tuple(children), 230)
    aligned = pin_array.connect(ctx, base, 114, "u_cpu")
    before = processor_array.connect(ctx, aligned, 114, "u_cpu")
    result = BoundedPartition(graph, plan, before, -61, 287)
    result.audit()
    return result, ctx


@pytest.mark.parametrize("lanes", [8, 16])
def test_four_interior_groups_reopen_all_arcs_and_rematch_clocks(tmp_path, lanes):
    part, ctx = _processor(tmp_path, lanes)
    original = deepcopy(part)
    new, cost, timing = port_shelf.interior_row_root(ctx, part.graph, part.placed, 114, "u_cpu")
    old = original.placed
    assert timing["registers"] == 2*lanes and timing["minimum_hold_margin_ticks"] >= 0
    assert cost[1] < old.unique_blocks and cost[0] <= new.packing["processor_occupied_chunks"]
    assert new.packing["processor_blocks"] == old.unique_blocks
    assert new.packing["interior_rows"] is True
    dz = new.bounds.max.z-old.bounds.max.z
    assert dz < 0 and {k:p.offset(dz=dz) for k,p in old.exposed_ports.items()} == new.exposed_ports
    path = tmp_path/"interior.pickle"
    with path.open("wb") as out:
        ChunkedWriter(out, protocol=5).dump(new)
    restored = placement_restart._read(path, checkpoint.sha(path),
                                       checkpoint.geometry_reader(path.stat().st_size, path))
    placement_restart._verify_subtree(ctx, restored, restored.cluster_id, 114)
    assert restored == new
    result = _checked(original, restored)
    assert result.native_cell_counts() == original.native_cell_counts()
    assert result.input_clock_loads()["clk", 0][1] == 2*lanes
    assert result.input_clock_loads()["clk", 0][0] <= original.input_clock_loads()["clk", 0][0]

    def delays(body):
        return {(p.bit, p.source, p.sink):p.ticks for p in iter_route_delays(part.plan, body)}

    before, after = delays(old), delays(restored)
    assert before.keys() == after.keys() and all(after[k] <= v for k,v in before.items())
    literal = _literal_states(restored.iter_placements())
    for key, tile in restored.all_modules().items():
        if key[0] == "domain":
            for net in tile.physical.nets:
                for arc in iter_net_delays(tile, net):
                    assert _literal_ticks(literal, arc.source.pos, arc.sink.pos) == arc.ticks


def test_interior_registers_capture_and_retire_eight_words(tmp_path):
    part, ctx = _processor(tmp_path)
    new = interior_rows.connect(ctx, part.placed, 114, "u_cpu")
    origin = new.bounds.min
    unit = BoundedPartition(part.graph, part.plan, new, -61, 287).translated(
        Vec3(16-origin.x, 16-origin.y, 16-origin.z))
    inputs = {f"{k}{i}":p for k,pins in unit.input_ports.items() for i,p in enumerate(pins)}
    outputs = {f"q{i}":p for i,p in enumerate(unit.output_ports["q"])}
    ticks = unit.input_clock_loads()["clk", 0][0]+300
    steps = []
    for word in (255, 0, 119, 219, 63, 170, 110, 129):
        steps.append(dict(ticks=ticks, drive={f"d{i}":bool(word & (1<<i)) for i in range(8)}))
        for _ in range(2):
            word &= (word << 1) | (word >> 7)
            steps.extend((dict(ticks=ticks, drive={"clk0":True}), dict(ticks=ticks, drive={"clk0":False})))
        steps[-1]["expect"] = {f"q{i}":bool(word & (1<<i)) for i in range(8)}
    report = run_case(unit.iter_placements(), inputs, outputs, steps, initial_ticks=ticks*2)
    assert not report["has_pending_ticks_after_scenario"]


def test_an_obstructed_group_retains_its_existing_clock_and_geometry(tmp_path, monkeypatch):
    part, ctx = _processor(tmp_path)
    core, = [c for c in part.placed.children if not c.exposed_ports]
    body = core.children[0]
    snapshot = deepcopy(body)
    visited = []

    def block(context, candidate):
        visited.append(candidate.cluster_id)
        raise PlacementError("blocked clearance")

    monkeypatch.setattr(interior_rows, "_isolate", block)
    assert interior_rows._shorten(ctx, body) is body
    assert visited == [body.cluster_id] and snapshot == body


@pytest.mark.parametrize("processor,interior", [(1,True), (False,True), (True,1)])
def test_interiors_require_an_explicit_processor_recipe(tmp_path, processor, interior):
    with pytest.raises(ValueError, match="interior rows"):
        port_shelf.recenter({}, "u_gpu", tmp_path/"untouched", fold=True, middle=True, pin_array=True,
                            processor_rows=processor, interior_rows=interior)
    assert not (tmp_path/"untouched").exists()
