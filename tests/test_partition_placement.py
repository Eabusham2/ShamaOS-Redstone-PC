"""Connected placement proofs; the complete production system is a later gate."""
from dataclasses import replace
from copy import deepcopy
import json
from pathlib import Path

import pytest

from shamaos.hardware.bounded_facade import place_with_egress
from shamaos.hardware.logic import template_for
from shamaos.hardware import partition_placement
from shamaos.hardware.external_router import _plan_escapes, _wire_z
from shamaos.hardware.memory import SUPPORT
from shamaos.hardware.routing import iter_stair
from shamaos.hardware.partition_planner import Graph, build_plan
from shamaos.hardware.partition_placement import (
    PlacementError, _check_domain_isolation, _literal_states, audit_placement, balance_partition_clocks,
    place_partition,
)
from shamaos.model import Placement, Vec3
from test_mchprs_runtime import high_runs, run_case, west_driver


@pytest.fixture(scope="module", params=[16, 5], ids=["single-domain", "multiple-domains"])
def connected_pipeline(tmp_path_factory, request):
    directory = tmp_path_factory.mktemp("complete-partition-pipeline")
    module = {"ports": {
        "clk": {"direction": "input", "bits": [2]},
        "d": {"direction": "input", "bits": [3]},
        "q": {"direction": "output", "bits": [5, 6]},
        "one": {"direction": "output", "bits": ["1"]},
        "zero": {"direction": "output", "bits": ["0"]},
    }, "cells": {
        "enabled": {"type": "$_AND_", "connections": {"A": [3], "B": ["1"], "Y": [4]}},
        "a": {"type": "$_DFF_P_", "connections": {"C": [2], "D": [4], "Q": [5]}},
        "b": {"type": "$_DFF_P_", "connections": {"C": [2], "D": [5], "Q": [6]}},
    }}
    path = directory / "mapped.json"
    path.write_text(json.dumps({"modules": {"pipeline": module}}))
    graph = Graph.read(path, "pipeline")
    plan = build_plan(graph, cell_budget=1, boundary_budget=8, domain_budget=request.param, arity=4)
    placed = place_partition(graph, plan)
    return graph, plan, placed


def test_two_level_partition_preserves_all_native_pins_contacts_constants_and_ports(connected_pipeline):
    graph, plan, placed = connected_pipeline
    assert plan["summary"]["hierarchy_depth"] == 2
    assert audit_placement(graph, plan, placed)["shared_contacts"] == 18
    assert placed.bounds.min.y == -60
    assert placed.bounds.max.y <= 319
    states = _literal_states(placed.iter_placements())
    assert len(states) == placed.unique_blocks
    assert len(placed.all_modules()) == plan["summary"]["leaf_clusters"] + plan["summary"]["bounded_router_domains"]
    assert balance_partition_clocks(plan, placed)[2]["clock_leaves"] == 2
    # All original port bits remain physical, including unconnected constants.
    assert len(placed.ports) == 6


def test_resume_interrupted_placement_replays_the_same_circuit(connected_pipeline, tmp_path):
    import pickle
    from shamaos import placement_restart as restart
    from shamaos.bounded_checkpoint import GeometryReader, sha

    graph, plan, _ = connected_pipeline
    bundle = tmp_path / "graph-plan.pickle"
    bundle.write_bytes(pickle.dumps((graph, plan), protocol=5))
    directory = tmp_path / "placement"
    args = dict(mapped=graph.source["path"], mapped_sha256=graph.source["container_sha256"],
                top="pipeline", bundle=bundle, bundle_sha256=sha(bundle), directory=directory,
                checkpoint_leaves=1, reserve_bytes=0)
    def stop(stage, **fields):
        if stage == "checkpoint":
            raise InterruptedError

    with pytest.raises(InterruptedError):
        restart.place_saved_plan(**args, progress=stop)
    index = directory / "frontier.json"
    previous = sha(index)
    assert not (directory / "complete.json").exists()
    with pytest.raises(ValueError, match="source, plan, map or policy"):
        restart.place_saved_plan(**args, resume_sha256=previous, shorter_row=True)
    with pytest.raises(ValueError, match="source, plan, map or policy"):
        restart.place_saved_plan(**args, resume_sha256=previous, group_port_nets=True)
    record, = json.loads(index.read_text())["roots"].values()
    path = Path(record["path"])
    data = path.read_bytes()
    path.write_bytes(bytes([data[0] ^ 1]) + data[1:])
    with pytest.raises(ValueError, match="pinned component"):
        restart.place_saved_plan(**args, resume_sha256=previous)
    assert not (directory / "complete.json").exists()
    path.write_bytes(data)
    events = []
    result = restart.place_saved_plan(**args, resume_sha256=sha(index),
        progress=lambda stage, **fields: events.append((stage, fields["cluster"]))
        if stage in ("placed", "restored") else None)
    assert ("restored", 0) in events and ("placed", 0) not in events
    with Path(result["placement"]["path"]).open("rb") as stream:
        resumed = GeometryReader(stream).load()
    direct = place_with_egress(graph, plan, surface_y=-61, maximum_y=285,
                               local_data_tracks=True, compact_routes=True)
    assert list(resumed.iter_placements()) == list(direct.iter_placements())
    assert resumed.exposed_ports == direct.exposed_ports
    assert result["native_timing_verified"] is result["whole_machine_verified"] is False


def test_deferred_parent_only_translates_selected_tiles(connected_pipeline, monkeypatch):
    from shamaos.hardware import bounded_facade as facade
    from shamaos.hardware.deferred_translation import finish_parent, trial_children

    graph, plan, _ = connected_pipeline
    context = facade._Context(plan, -61, 285)
    context.compact_routes = True
    root = plan["root_cluster"]
    original = place_with_egress(graph, plan, surface_y=-61, maximum_y=285, compact_routes=True)
    children = tuple(child.translated(Vec3(-199, 3, 37)) for child in original.children)
    expected = facade._parent(context, root, deepcopy(children), 285)
    before = deepcopy(children)
    calls = []
    move = partition_placement.translate_tile

    def count(tile, delta):
        calls.append((tile.physical.top, delta))
        return move(tile, delta)

    monkeypatch.setattr(partition_placement, "translate_tile", count)
    previews = trial_children(context, root, children)
    assert sum(len(p.terminals) for p in previews) < sum(len(c.terminals) for c in children)
    # The discarded attempt's clock mutation must never reach a real tile.
    failed = previews[0].translated(Vec3(239, 2, 1))
    for tile in failed.all_modules().values():
        tile.overrides.clear()
        tile.clock_delays.clear()
        tile._balanced_positions.clear()
    candidate = facade._parent(context, root, previews, 285)
    assert not calls and children == before
    result = finish_parent(candidate)
    assert result == expected
    assert len(calls) == sum(len(c.all_modules()) + len(c.all_facade_modules()) for c in children)
    assert list(result.iter_placements()) == list(expected.iter_placements())
    assert audit_placement(graph, plan, result)["shared_contacts"] == len(result.shared_contacts)


def test_independent_subtrees_rejoin_with_identical_clock_and_bus_routes(connected_pipeline, tmp_path):
    import pickle
    from shamaos import bounded_checkpoint as cp, placement_parts as parts, placement_restart as restart

    graph, original, _ = connected_pipeline
    plan = build_plan(graph, cell_budget=1, boundary_budget=8, domain_budget=original["budgets"]["routing_terminals_per_domain"],
                      arity=4, ports_at_root=True, port_budget=2, shared_prefix_budget=32,
                      prefix_banks=None, facade=True)
    bundle = tmp_path / "graph-plan.pickle"
    bundle.write_bytes(pickle.dumps((graph, plan), protocol=5))
    args = dict(mapped=graph.source["path"], mapped_sha256=graph.source["container_sha256"],
                top="pipeline", bundle=bundle, bundle_sha256=cp.sha(bundle), reserve_bytes=0)
    jobs = tmp_path / "jobs"
    index = jobs / "parts.json"
    manifest = parts.split_plan(**args, directory=jobs, max_leaves=3)
    assert len(manifest["jobs"]) > 1
    seeds, receipts = {}, {}
    for key in manifest["jobs"]:
        job = manifest["jobs"][key]
        request = restart._read(job["path"], job["sha256"], restart._PlanReader)
        assert all(set(s) == {"bit", "source", "sinks", "boundary_links"}
                   for s in request["plan"]["signals"])
        result = parts.place_job(index, cp.sha(index), int(key), jobs, reserve_bytes=0)
        seeds[key] = result["placement"]
        path = jobs / f"subtree-{key}.json"
        receipts[key] = (path, cp.sha(path))
    missing = parts.split_plan(**args, directory=tmp_path / "missing", max_leaves=3,
                               retained=[int(next(iter(seeds)))])
    assert missing["saved"] + sum(v["leaves"] for v in missing["jobs"].values()) == manifest["total"]
    assert next(iter(seeds)) not in missing["jobs"]
    output = tmp_path / "rejoined"
    with pytest.raises(ValueError, match="coverage"):
        parts.join_jobs(index, cp.sha(index), {}, **args, directory=output)
    with pytest.raises(ValueError, match="receipt"):
        parts.join_jobs(index, cp.sha(index), receipts, **args, directory=output, shorter_row=True)
    assert not output.exists()
    record = parts.join_jobs(index, cp.sha(index), receipts, **args, directory=output)["placement"]
    placed = restart._read(record["path"], record["sha256"], cp.GeometryReader)
    direct = place_with_egress(graph, plan, surface_y=-61, maximum_y=285,
                               local_data_tracks=True, compact_routes=True)
    assert placed == direct
    assert list(placed.iter_placements()) == list(direct.iter_placements())


def test_restart_rejects_changed_clock_before_parent_work(connected_pipeline, tmp_path, monkeypatch):
    import pickle
    from shamaos import placement_restart as restart
    from shamaos.bounded_checkpoint import sha

    graph, plan, _ = connected_pipeline
    placed = place_with_egress(graph, plan, maximum_y=285, local_data_tracks=True, compact_routes=True)
    tile = next(t for t in placed.all_modules().values() if t.clock_delays)
    next(iter(tile.clock_delays.values()))["balanced_repeater_delay"] += 1
    seed, bundle = tmp_path / "bad-clock.pickle", tmp_path / "plan.pickle"
    seed.write_bytes(pickle.dumps(placed, protocol=5))
    bundle.write_bytes(pickle.dumps((graph, plan), protocol=5))
    seeds = {str(placed.cluster_id): dict(path=str(seed), bytes=seed.stat().st_size, sha256=sha(seed))}
    monkeypatch.setattr(restart.BoundedPartition, "audit", lambda *_: pytest.fail("bad seed reached full audit"))
    with pytest.raises(ValueError, match="clock matching"):
        restart.place_saved_plan(mapped=graph.source["path"], mapped_sha256=graph.source["container_sha256"],
            top="pipeline", bundle=bundle, bundle_sha256=sha(bundle), directory=tmp_path / "new",
            seeds=seeds, reserve_bytes=0)
    assert not (tmp_path / "new/frontier.json").exists()
    assert not (tmp_path / "new/complete.json").exists()


def test_frontier_publication_preserves_previous_checkpoint_at_disk_limit(tmp_path, monkeypatch):
    from shamaos import placement_restart as restart
    from types import SimpleNamespace

    index = tmp_path / "frontier.json"
    index.write_bytes(b"previous")
    free = iter((200, 200, 110))
    monkeypatch.setattr(restart.shutil, "disk_usage", lambda _: SimpleNamespace(free=next(free)))
    def write(stream):
        stream.write(b"first")
        stream.write(b"second block would exceed the floor")
    with pytest.raises(OSError, match="disk reserve"):
        restart._publish(index, write, 100)
    assert index.read_bytes() == b"previous"
    assert list(tmp_path.iterdir()) == [index]


def test_rejected_parent_clock_probe_preserves_accepted_child_matching(connected_pipeline):
    from shamaos.hardware import bounded_facade
    from shamaos.hardware.local_router import ClockCapacityError

    _, plan, placed = connected_pipeline
    modules = placed.all_modules()
    inventories = lambda: {key: deepcopy((tile.overrides, tile.clock_delays, tile._balanced_positions))
                           for key, tile in modules.items()}
    expected = inventories()
    tile = next(tile for tile in modules.values() if any(
        sink.pin == "C" for net in tile.physical.nets for sink in net.sinks))
    old_z = tile.track_base_z
    try:
        # Real extra wire in one child's clock tail exceeds its ancestor's
        # private matching space. This is a negative clock-planning fixture.
        tile.track_base_z -= 10000
        context = bounded_facade._Context(plan, -61, 319)
        with pytest.raises(ClockCapacityError):
            bounded_facade._check_parent_clock_capacity(context, placed.cluster_id,
                placed.children, placed.modules)
        assert inventories() == expected
    finally:
        tile.track_base_z = old_z


@pytest.mark.parametrize("front_io", [False, True])
def test_parent_clock_reservation_can_grow_past_512_after_front_row_rejection(connected_pipeline, monkeypatch, front_io):
    from shamaos.hardware import bounded_facade
    from shamaos.hardware.local_router import ClockCapacityError

    _, plan, placed = connected_pipeline
    context = bounded_facade._Context(plan, -61, 319)
    context.compact_routes, context.front_io_row = True, front_io
    sink = next(sink for tile in placed.all_modules().values()
                for net in tile.physical.nets for sink in net.sinks if sink.pin == "C")
    attempts = []

    def connect(context, cluster_id, children, maximum_y, packing, *, clock_padding=0):
        attempts.append((packing["horizontal_layout"], clock_padding))
        if clock_padding < 640:
            raise ClockCapacityError("test-clock", 2, sink, 1920 - 3 * clock_padding)
        return replace(placed, packing=dict(packing))

    monkeypatch.setattr(bounded_facade, "_front_io_row", lambda context, children: children)
    monkeypatch.setattr(bounded_facade, "_connect_parent", connect)
    result = bounded_facade._parent(context, plan["root_cluster"], placed.children, 319)
    assert result.packing["clock_padding_blocks"] >= 640
    assert any(padding >= 640 for _, padding in attempts)
    assert (attempts[0][0] == "front-io-row") == front_io
    assert result.packing["rejected_layouts"]


@pytest.mark.parametrize("width,compact,obstructed,expected", [
    (2000, True, False, ["two-rows"]),
    (2000, True, True, ["two-rows", "row"]),
    (80, True, False, ["row"]),
    (2000, False, False, ["row"]),
])
def test_banked_facade_tries_a_shorter_courtyard_and_retains_the_row_fallback(
    monkeypatch, width, compact, obstructed, expected,
):
    from types import SimpleNamespace
    from shamaos.hardware import bounded_facade
    from shamaos.model import Box

    bounds = Box(Vec3(0, -60, 0), Vec3(width-1, 20, 95))
    children = tuple(partition_placement.PlacedCluster(i, bounds, (), {}, {}, {}, 0) for i in range(2))
    context = SimpleNamespace(front_io_row=False, compact_routes=compact, minimum_y=-60,
                              prefix_options=lambda _: {"prefix_banks": 2}, route_height=lambda _: 18)
    attempted = []

    def connect(context, cluster_id, packed, maximum_y, packing, *, clock_padding):
        attempted.append(packing["horizontal_layout"])
        first, second = (child.bounds for child in packed)
        if packing["horizontal_layout"] == "two-rows":
            assert first.min.x == second.min.x
            assert second.min.z - first.max.z - 1 >= 512
            if obstructed:
                raise PlacementError("blocked child access")
        else:
            assert first.max.x < second.min.x and first.max.z == second.max.z
        return replace(packed[0], packing=packing)

    monkeypatch.setattr(bounded_facade, "_connect_parent", connect)
    monkeypatch.setattr(bounded_facade, "_match_subtree", lambda *_: {})
    result = bounded_facade._parent(context, 2, children, 285)
    assert attempted == expected
    assert result.packing["horizontal_layout"] == expected[-1]


def _layout_policy_children(width, *, native, exposed):
    from shamaos.hardware.bounded_facade import EgressCluster
    from shamaos.hardware.local_router import LocalTile
    from shamaos.model import Box
    from shamaos.synthesis import PhysicalNetlist

    children = []
    for index in range(2):
        point = Vec3(0, -59, 95)
        physical = PhysicalNetlist(f"layout-policy-{index}", Vec3(0, -60, 0),
            {"gate": Vec3(0, -60, 0)} if native else {}, {"gate": "AND"} if native else {},
            {}, {}, (), (), minimum_build_y=-60)
        modules = {("leaf", index): LocalTile(physical, {}, {}, 0, 24, 28)} if native else {}
        ports = {index: point} if exposed else {}
        children.append(EgressCluster(index, Box(Vec3(0, -60, 0), Vec3(width - 1, 20, 95)),
            (), modules, {}, ports, 0, exposed_ports=dict(ports)))
    return tuple(children)


@pytest.mark.parametrize("width,compact,obstructed,expected", [
    (80, True, False, ["compact"]),
    (1023, True, False, ["compact"]),
    (1024, True, False, ["two-rows"]),
    (2000, True, True, ["two-rows", "compact"]),
    (2000, False, False, ["compact"]),
])
@pytest.mark.parametrize("exposed", [False, True], ids=["logic-only", "logic-and-original-ports"])
def test_unbanked_logic_keeps_small_compact_layouts_and_wide_shallow_fallback(
    monkeypatch, width, compact, obstructed, expected, exposed,
):
    from types import SimpleNamespace
    from shamaos.hardware import bounded_facade

    children = _layout_policy_children(width, native=True, exposed=exposed)
    context = SimpleNamespace(front_io_row=False, compact_routes=compact, minimum_y=-60,
                              prefix_options=lambda _: {"prefix_banks": 1}, route_height=lambda _: 18)
    attempted = []

    def connect(context, cluster_id, packed, maximum_y, packing, *, clock_padding):
        attempted.append(packing["horizontal_layout"])
        if packing["horizontal_layout"] == "two-rows":
            assert packing["row_gap"] == 192
            assert packing["vertical_tiers"] == 1
            if obstructed:
                raise PlacementError("blocked shallow courtyard")
        return replace(packed[0], packing=packing)

    monkeypatch.setattr(bounded_facade, "_connect_parent", connect)
    monkeypatch.setattr(bounded_facade, "_match_subtree", lambda *_: {})
    result = bounded_facade._parent(context, 2, children, 285)
    assert attempted == expected
    assert result.packing["horizontal_layout"] == expected[-1]


@pytest.mark.parametrize("rejections", [0, 1, 2, 3])
def test_compact_original_port_only_groups_try_flat_rows_before_depth(monkeypatch, rejections):
    from types import SimpleNamespace
    from shamaos.hardware import bounded_facade

    children = _layout_policy_children(80, native=False, exposed=True)
    context = SimpleNamespace(front_io_row=False, compact_routes=True, minimum_y=-60,
                              prefix_options=lambda _: {"prefix_banks": 1}, route_height=lambda _: 18)
    attempted = []

    def connect(context, cluster_id, packed, maximum_y, packing, *, clock_padding):
        attempted.append((packing["horizontal_layout"], packing["horizontal_gap"]))
        if packing["horizontal_layout"] == "two-rows":
            assert packing["row_gap"] == 2048
        if len(attempted) <= rejections:
            raise PlacementError("blocked original-port approach")
        return replace(packed[0], packing=packing)

    monkeypatch.setattr(bounded_facade, "_connect_parent", connect)
    monkeypatch.setattr(bounded_facade, "_match_subtree", lambda *_: {})
    bounded_facade._parent(context, 2, children, 285)
    assert attempted == [("row", 16), ("row", 64), ("two-rows", 16), ("compact", 16)][:rejections + 1]


def _south_row_pair(*, width=1024, depths=(2000, 4000), height=8):
    from types import SimpleNamespace
    from shamaos.model import Box

    children = tuple(partition_placement.PlacedCluster(index,
        Box(Vec3(17, 3, -24), Vec3(16 + width, 2 + height, depth - 25)),
        (), {}, {}, {}, 0) for index, depth in enumerate(depths))
    context = SimpleNamespace(front_io_row=False, compact_routes=True, minimum_y=-60,
        plan={"root_cluster": 99}, prefix_options=lambda _: {"prefix_banks": 1},
        route_height=lambda _: 18)
    return context, children


@pytest.mark.parametrize("depths,expected_depth", [((2000, 4000), 4000), ((849, 849), 849)])
def test_deep_wide_pair_tries_shorter_south_row_through_routing_and_clock_gates(
    monkeypatch, depths, expected_depth,
):
    from shamaos.hardware import bounded_facade

    context, children = _south_row_pair(depths=depths)
    pack = partition_placement._pack_children
    calls = []

    def pack_row(original, **options):
        assert original is children
        assert options == {"minimum_y": -60, "maximum_y": 267, "vertical_gap": 384,
            "horizontal_gap": 16, "horizontal_layout": "row", "align_south": True}
        calls.append("pack")
        return pack(original, **options)

    def connect(actual_context, cluster_id, packed, maximum_y, packing, *, clock_padding):
        assert actual_context is context and cluster_id == 99 and maximum_y == 285
        assert clock_padding == 0 and packing["horizontal_layout"] == "row"
        assert packing["horizontal_gap"] == 16
        assert [child.bounds.min.x for child in packed] == [0, 1040]
        assert [child.bounds.max.z for child in packed] == [expected_depth - 1] * 2
        assert all(child.bounds.min.y == -60 for child in packed)
        calls.append("route")
        return replace(packed[0], cluster_id=cluster_id, children=packed, packing=packing)

    def match(actual_context, placed):
        assert actual_context is context and placed.packing["horizontal_layout"] == "row"
        calls.append("clock")

    def fallback(*_):
        pytest.fail("the original placement was attempted before accepting the shorter checked row")

    def no_module_walk(*_):
        pytest.fail("row eligibility must use bounds rather than walking child geometry")

    monkeypatch.setattr(partition_placement, "_pack_children", pack_row)
    monkeypatch.setattr(partition_placement.PlacedCluster, "all_modules", no_module_walk)
    monkeypatch.setattr(bounded_facade, "_connect_parent", connect)
    monkeypatch.setattr(bounded_facade, "_match_subtree", match)
    placed = partition_placement._parent_with_shorter_south_row(context, 99, children, 285,
        fallback=fallback)
    assert calls == ["pack", "route", "clock"]
    assert placed.packing["horizontal_layout"] == "row"


@pytest.mark.parametrize("case", ["shallow", "tie", "rounded-tie", "narrow", "stackable",
    "too-tall", "banked", "not-compact", "front-io", "three-children"])
def test_south_row_preference_preserves_useful_tied_and_other_existing_layouts(monkeypatch, case):
    context, children = _south_row_pair(depths=(16, 24) if case == "shallow"
        else (848, 848) if case == "tie" else (847, 847) if case == "rounded-tie" else (2000, 4000),
        width=1023 if case == "narrow" else 1024, height=500 if case == "too-tall" else 8)
    maximum_y = 500 if case == "stackable" else 285
    if case == "banked":
        context.prefix_options = lambda _: {"prefix_banks": 2}
    elif case == "not-compact":
        context.compact_routes = False
    elif case == "front-io":
        context.front_io_row = True
    elif case == "three-children":
        children = (*children, replace(children[0], cluster_id=2))
    sentinel = object()
    calls = []

    def fallback(actual_context, cluster_id, original, actual_maximum):
        assert actual_context is context and cluster_id == 99
        assert original is children and actual_maximum == maximum_y
        calls.append("original")
        return sentinel

    def no_candidate(*_, **__):
        pytest.fail("an unproved row candidate was constructed")

    monkeypatch.setattr(partition_placement, "_pack_children", no_candidate)
    assert partition_placement._parent_with_shorter_south_row(context, 99, children, maximum_y,
        fallback=fallback) is sentinel
    assert calls == ["original"]


@pytest.mark.parametrize("stage,clock_error", [("pack", False), ("route", False),
    ("route", True), ("match", True)])
def test_failed_south_row_releases_candidate_before_unchanged_original_fallback(
    monkeypatch, stage, clock_error,
):
    from types import SimpleNamespace
    import weakref
    from shamaos.hardware import bounded_facade
    from shamaos.hardware.local_router import ClockCapacityError

    context, children = _south_row_pair()
    pack, references, calls = partition_placement._pack_children, [], []

    def fail():
        if clock_error:
            raise ClockCapacityError("row", 2, SimpleNamespace(name="ff", pin="C"), 32)
        raise PlacementError("the shorter row has a blocked approach")

    def pack_row(*args, **options):
        if stage == "pack":
            fail()
        packed, packing = pack(*args, **options)
        references.extend(weakref.ref(child) for child in packed)
        return packed, packing

    def connect(_, cluster_id, packed, maximum_y, packing, *, clock_padding):
        if stage == "route":
            fail()
        placed = replace(packed[0], cluster_id=cluster_id, children=packed, packing=packing)
        references.append(weakref.ref(placed))
        return placed

    def match(*_):
        fail()

    sentinel = object()

    def fallback(actual_context, cluster_id, original, maximum_y):
        assert actual_context is context and cluster_id == 99 and maximum_y == 285
        assert original is children
        assert all(reference() is None for reference in references)
        calls.append("original")
        return sentinel

    monkeypatch.setattr(partition_placement, "_pack_children", pack_row)
    monkeypatch.setattr(bounded_facade, "_connect_parent", connect)
    monkeypatch.setattr(bounded_facade, "_match_subtree", match)
    assert partition_placement._parent_with_shorter_south_row(context, 99, children, 285,
        fallback=fallback) is sentinel
    assert calls == ["original"]


def test_blocked_shorter_row_retains_the_original_routable_two_row_candidate(monkeypatch):
    from shamaos.hardware import bounded_facade

    context, children = _south_row_pair()
    original_parent = bounded_facade._parent
    attempts = []

    def connect(_, cluster_id, packed, maximum_y, packing, *, clock_padding):
        layout = packing["horizontal_layout"]
        attempts.append(layout)
        if layout == "row":
            raise PlacementError("the shorter one-row approach is obstructed")
        assert layout == "two-rows"
        return replace(packed[0], cluster_id=cluster_id, children=packed, packing=packing)

    monkeypatch.setattr(bounded_facade, "_connect_parent", connect)
    monkeypatch.setattr(bounded_facade, "_match_subtree", lambda *_: {})
    placed = partition_placement._parent_with_shorter_south_row(context, 99, children, 285,
        fallback=original_parent)
    assert attempts == ["row", "two-rows"]
    assert placed.packing["horizontal_layout"] == "two-rows"


@pytest.mark.parametrize("stage", ["pack", "route", "match"])
@pytest.mark.parametrize("error_type", [ValueError, RuntimeError])
def test_south_row_does_not_hide_unknown_programming_errors(monkeypatch, stage, error_type):
    from shamaos.hardware import bounded_facade

    context, children = _south_row_pair()
    pack = partition_placement._pack_children
    error = error_type("unexpected candidate failure")

    def pack_row(*args, **options):
        if stage == "pack":
            raise error
        return pack(*args, **options)

    def connect(_, cluster_id, packed, maximum_y, packing, *, clock_padding):
        if stage == "route":
            raise error
        return replace(packed[0], cluster_id=cluster_id, children=packed, packing=packing)

    def match(*_):
        raise error

    def no_fallback(*_):
        pytest.fail("unknown errors cannot select the original-placement fallback")

    monkeypatch.setattr(partition_placement, "_pack_children", pack_row)
    monkeypatch.setattr(bounded_facade, "_connect_parent", connect)
    monkeypatch.setattr(bounded_facade, "_match_subtree", match)
    with pytest.raises(error_type) as failure:
        partition_placement._parent_with_shorter_south_row(context, 99, children, 285,
            fallback=no_fallback)
    assert failure.value is error


def test_opt_in_south_row_helper_keeps_tiny_complete_facade_clock_and_port_audits(
    connected_pipeline, monkeypatch,
):
    from shamaos.hardware import bounded_facade

    graph, plan, _ = connected_pipeline
    original_parent = bounded_facade._parent

    def opt_in(context, cluster_id, children, maximum_y):
        return partition_placement._parent_with_shorter_south_row(context, cluster_id,
            children, maximum_y, fallback=original_parent)

    monkeypatch.setattr(bounded_facade, "_parent", opt_in)
    placed = place_with_egress(graph, plan, compact_routes=True)
    assert audit_placement(graph, plan, placed)["native_cells"] == 3
    assert bounded_facade.audit_egress(graph, placed)["original_port_bits"] == 6
    assert len(placed.ports) == len(placed.exposed_ports) == 6
    assert len(_literal_states(placed.iter_placements())) == placed.unique_blocks
    assert balance_partition_clocks(plan, placed)[2]["clock_leaves"] == 2


def test_parent_rejects_clock_shortfall_that_padding_cannot_improve(connected_pipeline, monkeypatch):
    from shamaos.hardware import bounded_facade
    from shamaos.hardware.local_router import ClockCapacityError

    _, plan, placed = connected_pipeline
    context = bounded_facade._Context(plan, -61, 319)
    context.compact_routes = True
    sink = next(sink for tile in placed.all_modules().values()
                for net in tile.physical.nets for sink in net.sinks if sink.pin == "C")
    attempts = []

    def connect(context, cluster_id, children, maximum_y, packing, *, clock_padding=0):
        attempts.append(clock_padding)
        raise ClockCapacityError("unchanged-child-clock", 2, sink, 512)

    monkeypatch.setattr(bounded_facade, "_connect_parent", connect)
    with pytest.raises(PlacementError, match="private branch capacity"):
        bounded_facade._parent(context, plan["root_cluster"], placed.children, 319)
    assert 0 < max(attempts)
    assert len(attempts) < 16


def test_tighter_native_row_falls_back_with_the_same_wiring(connected_pipeline, monkeypatch):
    graph, _, _ = connected_pipeline
    plan = build_plan(graph, cell_budget=3, boundary_budget=16, domain_budget=16)
    context = partition_placement._Context(plan, -61, 319)
    context.compact_routes = True
    cluster = next(c["id"] for c in plan["clusters"] if len(c["cell_ids"]) > 1)
    route = partition_placement.compact_tile
    attempts = []

    def reject_tighter_row(physical, *, compact_cell_pitch, **options):
        attempts.append(compact_cell_pitch)
        if compact_cell_pitch:
            raise ValueError("test obstructed a pin escape")
        return route(physical, compact_cell_pitch=False, **options)

    monkeypatch.setattr(partition_placement, "compact_tile", reject_tighter_row)
    placed = partition_placement._leaf(context, cluster)
    assert attempts == [True, False]
    assert placed.packing["uniform_cell_pitch_reason"] == "test obstructed a pin escape"
    uniform = partition_placement._place_leaf(context, cluster, None, compact_cell_pitch=False)
    assert placed.modules == uniform.modules and placed.terminals == uniform.terminals
    assert _literal_states(placed.iter_placements()) == _literal_states(uniform.iter_placements())


def test_leaf_bulk_envelope_preserves_existing_ordered_emission_and_clock_state(connected_pipeline):
    _, _, placed = connected_pipeline
    for key, original in placed.all_modules().items():
        if key[0] != "leaf":
            continue
        for delta in (Vec3(0, 0, 0), Vec3(-33, 7, -65), Vec3(2**60, 500, -2**60)):
            tile = partition_placement.translate_tile(original, delta)
            before = list(tile.iter_placements())
            states = _literal_states(iter(before))
            matching = deepcopy((tile.overrides, tile.clock_delays, tile._balanced_positions))
            assert partition_placement._leaf_literal_summary(tile) == (partition_placement._box(states), len(states))
            assert list(tile.iter_placements()) == before
            assert (tile.overrides, tile.clock_delays, tile._balanced_positions) == matching


def _summary_tile(*, origins=None, kinds=None, inputs=None):
    from shamaos.hardware.local_router import LocalTile
    from shamaos.synthesis import PhysicalNetlist

    physical = PhysicalNetlist("leaf-summary", Vec3(0, 32, 0), origins or {}, kinds or {},
        inputs or {}, {}, (), (), minimum_build_y=32)
    return LocalTile(physical, {}, {}, 0, 47, 51)


def test_leaf_bulk_envelope_preserves_first_literal_collision_diagnostic():
    origin = Vec3(0, 32, 0)
    tile = _summary_tile(origins={"buffer": origin, "inverter": origin},
                         kinds={"buffer": "BUF", "inverter": "NOT"})
    with pytest.raises(PlacementError) as expected:
        _literal_states(tile.iter_placements())
    with pytest.raises(PlacementError) as actual:
        partition_placement._leaf_literal_summary(tile)
    assert str(actual.value) == str(expected.value)


def test_leaf_bulk_envelope_keeps_empty_and_nonstandard_coordinate_semantics():
    with pytest.raises(PlacementError, match="empty physical module"):
        partition_placement._leaf_literal_summary(_summary_tile())
    # The old envelope pass is intentionally independent of the caller's
    # height/type gates. Keep that behavior even for a direct private call.
    tile = _summary_tile(inputs={"floating": (Vec3(-33, 500.5, 2**60),)})
    states = _literal_states(tile.iter_placements())
    assert partition_placement._leaf_literal_summary(tile) == (partition_placement._box(states), len(states))


@pytest.mark.parametrize("override", ["instance-emitter", "class-routes"])
def test_leaf_summary_respects_custom_emission_and_propagates_iterator_failure(monkeypatch, override):
    from shamaos.hardware.local_router import LocalTile

    tile = _summary_tile(inputs={"unused": (Vec3(0, 33, 0),)})
    calls = []

    def failing(*_):
        calls.append(1)
        yield Placement(Vec3(1, 33, 0), SUPPORT, "partial-custom-leaf")
        raise RuntimeError("custom leaf emission interrupted")

    if override == "instance-emitter":
        tile.iter_placements = failing
    else:
        monkeypatch.setattr(LocalTile, "iter_routes", failing)
    with pytest.raises(RuntimeError, match="custom leaf emission interrupted"):
        partition_placement._leaf_literal_summary(tile)
    assert len(calls) == 1


@pytest.mark.parametrize("compact,pitch", [(False, 32), (True, 12)])
def test_constant_only_buffers_keep_their_values_and_port_bit_order(tmp_path, compact, pitch):
    module = {"ports": {"fixed": {"direction": "output", "bits": ["1", "0", "1"]},
                        "unused": {"direction": "input", "bits": [11]}}, "cells": {}}
    for index, value in enumerate(("1", "0", "1")):
        module["cells"][f"buf{index}"] = {"type": "BUF", "connections": {"A": [value], "Y": [2 + index]}}
    mapped = tmp_path / "constant-only.json"
    mapped.write_text(json.dumps({"modules": {"constant_only": module}}))
    graph = Graph.read(mapped, "constant_only")
    plan = build_plan(graph, cell_budget=7, boundary_budget=16, domain_budget=16,
                      ports_at_root=True, facade=True)
    placed = place_with_egress(graph, plan, surface_y=31, compact_routes=compact)
    placed = placed.translated(Vec3(16 - placed.bounds.min.x, 0, 16 - placed.bounds.min.z))
    native, = (tile.physical for tile in placed.all_modules().values() if tile.physical.cell_types)
    assert not native.nets and native.cell_stride == pitch
    origins = [native.cell_origins[f"buf{i}"] for i in range(3)]
    assert origins == [origins[0].offset(i * pitch) for i in range(3)]
    assert set(native.constant_high) == {origins[i].offset(dy=1) for i in (0, 2)}
    outputs = {f"buf{i}": pos.offset(3, 1) for i, pos in enumerate(origins)}
    inputs = {}
    for port_id, pos in placed.exposed_ports.items():
        port = graph.entities[port_id]
        if port["direction"] == "input":
            inputs[port["port_name"]] = west_driver(pos)
        else:
            outputs[f"fixed{port['port_index']}"] = pos
    expected = {"buf0": True, "buf1": False, "buf2": True, "fixed0": True, "fixed1": False, "fixed2": True}
    run_case(placed.iter_placements(), inputs, outputs,
             [{"drive": {"unused": value}, "ticks": 256, "expect": expected} for value in (True, False)])


def test_sibling_domains_keep_bounded_inventory_with_separate_columns_and_track_bands(connected_pipeline):
    _, plan, placed = connected_pipeline
    pending = [placed]
    while pending:
        cluster = pending.pop()
        tiles = [tile for key, tile in cluster.modules.items() if key[0] == "domain"]
        assert len({(tile.branch_y, tile.trunk_y) for tile in tiles}) <= 1
        used = set()
        last_band = None
        for tile in tiles:
            assert sum(1 + len(net.sinks) for net in tile.physical.nets) <= plan["budgets"]["routing_terminals_per_domain"]
            columns = {escape.branch_x for escape in tile.escapes.values()}
            assert not any(abs(column - old) < 3 for column in columns for old in used)
            used.update(columns)
            maximum_track = tile.track_base_z + 4 * max(tile.tracks.values(), default=0)
            if last_band is not None:
                assert maximum_track <= last_band - 8
            last_band = tile.track_base_z
        pending.extend(cluster.children)


def test_insufficient_vertical_room_moves_complete_child_groups_horizontally(connected_pipeline):
    graph, plan, _ = connected_pipeline
    placed = place_partition(graph, plan, maximum_y=63)
    assert placed.bounds.min.y == -60
    assert placed.bounds.max.y <= 63
    assert placed.packing["horizontal_stacks"] > 1
    assert audit_placement(graph, plan, placed)["native_cells"] == graph.cell_count
    assert len(_literal_states(placed.iter_placements())) == placed.unique_blocks


def test_existing_high_grass_is_preserved_or_rejected_without_clipping(connected_pipeline):
    graph, plan, _ = connected_pipeline
    placed = place_partition(graph, plan, surface_y=63)
    assert placed.bounds.min.y == 64
    assert placed.bounds.max.y <= 319
    assert all(64 <= point.y <= 319 for point in _literal_states(placed.iter_placements()))
    with pytest.raises(PlacementError, match="build height"):
        place_partition(graph, plan, surface_y=300)


@pytest.mark.parametrize("fault", ["pin", "constant", "contact", "face", "zero-leaf", "duplicate-net", "extra-terminal", "duplicate-module", "contact-parent", "actual-face"])
def test_physical_conservation_audit_rejects_changed_wiring(connected_pipeline, fault):
    from copy import deepcopy
    graph, plan, original = connected_pipeline
    placed = deepcopy(original)
    if fault == "pin":
        tile = next(tile for tile in placed.all_modules().values() if "a" in tile.physical.cell_types)
        net = next(net for net in tile.physical.nets if any(sink.name == "a" and sink.pin == "D" for sink in net.sinks))
        broken = replace(net, sinks=tuple(replace(sink, pos=sink.pos.offset(dx=1)) if sink.name == "a" and sink.pin == "D" else sink for sink in net.sinks))
        tile.physical = replace(tile.physical, nets=tuple(broken if entry is net else entry for entry in tile.physical.nets))
    elif fault == "constant":
        tile = next(tile for tile in placed.all_modules().values() if tile.physical.constant_high)
        tile.physical = replace(tile.physical, constant_high=())
    elif fault == "contact":
        link = next(iter(placed.shared_contacts.values()))
        placed.terminals[link["sink_terminal"]] = link["position"].offset(dx=1)
    elif fault == "face":
        next(iter(placed.shared_contacts.values()))["parent_access"] = "north"
    elif fault in ("zero-leaf", "duplicate-module"):
        pending = [placed]
        while pending:
            cluster = pending.pop()
            if ("leaf", 8) in cluster.modules:
                tile = cluster.modules[("leaf", 8)]
                if fault == "zero-leaf":
                    del cluster.modules[("leaf", 8)]
                else:
                    placed.modules[("leaf", 8)] = tile
                break
            pending.extend(cluster.children)
    elif fault == "duplicate-net":
        tile = next(tile for tile in placed.all_modules().values() if tile.physical.nets)
        tile.physical = replace(tile.physical, nets=(*tile.physical.nets, tile.physical.nets[0]))
    elif fault == "extra-terminal":
        placed.terminals["invented"] = Vec3(10000, 0, 10000)
    elif fault == "contact-parent":
        next(iter(placed.shared_contacts.values()))["parent_cluster"] = -100
    else:
        link = next(iter(placed.shared_contacts.values()))
        child = link["child_cluster"]
        tile = placed.all_modules()[("leaf", child)]
        point = link["position"]
        tile.escapes[point] = replace(tile.escapes[point], escape_z=point.z + 6)
    with pytest.raises(PlacementError):
        audit_placement(graph, plan, placed)


def partition_pipeline_case(graph, plan, placed, half_period, *, verify_outputs=True):
    # Dense TestWorld requires nonnegative coordinates; this exact translation
    # is reversible for saved/reopened native-world replay.
    delta = Vec3(32 - placed.bounds.min.x, 32 - placed.bounds.min.y, 32 - placed.bounds.min.z)
    translated = placed.translated(delta)
    entities = {entity["id"]: entity for entity in graph.entities}
    inputs, outputs = {}, {}
    for entity_id, point in translated.ports.items():
        entity = entities[entity_id]
        name = entity["port_name"]
        if name == "q":
            name += str(entity["port_index"])
        (inputs if entity["direction"] == "input" else outputs)[name] = west_driver(point) if entity["direction"] == "input" else point
    for tile in translated.all_modules().values():
        for name, base in tile.physical.cell_origins.items():
            if template_for(tile.physical.cell_types[name]).cell_type == "DFF":
                for pin, offset in template_for("DFF").pins.items():
                    outputs[f"{name}:{pin}"] = base.offset(offset.x, offset.y, offset.z)
    for link, contact in translated.shared_contacts.items():
        outputs[f"handoff:{link}"] = contact["position"]
    expected, steps, state = [], [], [False, False]
    for data, cycles in ((False, 2), (True, 4), (False, 4), (True, 3), (False, 3)):
        steps.append({"drive": {"clk": False, "d": data}, "ticks": 1024,
                      "expect": {"one": True, "zero": False}, "continuous": True})
        for _ in range(cycles):
            state = [data, state[0]]
            expected.append(tuple(state))
            steps.extend([{"drive": {"clk": True}, "ticks": half_period,
                           "expect": {"one": True, "zero": False}, "continuous": True},
                          {"drive": {"clk": False}, "ticks": half_period,
                           "expect": {"one": True, "zero": False}, "continuous": True}])
        final = {"one": True, "zero": False}
        if verify_outputs:
            final.update(q0=state[0], q1=state[1])
        steps.append({"ticks": 1024, "expect": final})
    return translated, inputs, outputs, steps, expected, delta


def analyze_pipeline_trace(result, expected, half_period):
    clocks = [result["traces"][f"{name}:C"] for name in ("a", "b")]
    assert clocks[0] == clocks[1], "actual register clock pins have scheduled-engine skew"
    edges = [index for index, value in enumerate(clocks[0]) if value and (not index or not clocks[0][index - 1])]
    assert len(edges) == len(expected), "a parent-child handoff lost or invented a clock edge"
    assert set(high_runs(clocks[0])) == {half_period}
    failures, setup, hold = [], [], []
    for edge, wanted in zip(edges, expected):
        for index, name in enumerate(("a", "b")):
            q = result["traces"][f"{name}:Q"]
            d = result["traces"][f"{name}:D"]
            if q[edge + 12] != wanted[index]:
                failures.append({"edge": edge, "register": name, "expected": wanted[index], "actual": q[edge + 12]})
            setup.append(next((delta for delta in range(1, edge + 1) if d[edge - delta] != d[edge]), edge))
            hold.append(next((delta for delta in range(1, len(d) - edge) if d[edge + delta] != d[edge]), len(d) - edge))
    return {"clock_skew_ticks": 0, "clock_edges": len(edges), "half_period_redstone_ticks": half_period,
            "minimum_setup_ticks": min(setup), "minimum_hold_ticks": min(hold),
            "pipeline_failures": failures, "actual_ticks": result["ticks"]}


@pytest.mark.parametrize("half_period, should_pass", [(512, True), (20, False)])
def test_actual_connected_two_level_pipeline_transfers_and_too_fast_negative(connected_pipeline, half_period, should_pass, tmp_path):
    graph, plan, placed = connected_pipeline
    translated, inputs, outputs, steps, expected, delta = partition_pipeline_case(
        graph, plan, placed, half_period, verify_outputs=should_pass)
    result = run_case(translated.iter_placements(), inputs, outputs, steps,
                      initial_ticks=1024, capture_trace=True)
    report = analyze_pipeline_trace(result, expected, half_period)
    report.update(native_to_dense_translation=vars(delta), topology_sha256=plan["summary"]["topology_sha256"])
    (tmp_path / "connected-partition-runtime.json").write_text(json.dumps(report, indent=2))
    if should_pass:
        assert not report["pipeline_failures"], report
        assert report["minimum_setup_ticks"] >= template_for("DFF").setup_ticks
        assert report["minimum_hold_ticks"] >= template_for("DFF").hold_ticks
    else:
        assert report["pipeline_failures"], "too-fast negative failed to expose a lost transfer"


@pytest.mark.parametrize("pitch", [3, 2])
def test_actual_crossing_wire_headroom_preserves_independence_or_exposes_a_short(pitch):
    start = Vec3(32, 32, 32)
    finish = start.offset(4, 4, 0)
    lower = list(iter_stair(start, finish, axis="x", signal_forward=True, component="lower"))
    source, sink = start.offset(0, pitch, -8), start.offset(0, pitch, 8)
    upper = list(_wire_z(source, sink, signal_forward=True, component="upper"))
    if pitch == 3:
        # Support two above the lower rising wire leaves the needed air gap.
        _check_domain_isolation(_literal_states(lower), _literal_states(upper))
    else:
        with pytest.raises(PlacementError, match="adjacent active wires|climbing headroom"):
            _check_domain_isolation(_literal_states(lower), _literal_states(upper))
    steps = []
    for a, b in ((False, False), (True, False), (False, True), (True, True), (False, False)):
        steps.append({"drive": {"lower": a, "upper": b}, "ticks": 32,
                      "expect": {"lower": a if pitch == 3 else b, "upper": b}})
    # At the deliberately invalid pitch, the upper circuit controls the lower
    # output. The negative proves a real short, not merely a conservative gate.
    run_case([*lower, *upper], {"lower": west_driver(start), "upper": west_driver(source)},
             {"lower": finish, "upper": sink}, steps)


def test_actual_solid_block_directly_above_rising_wire_blocks_the_signal():
    start = Vec3(32, 32, 32)
    finish = start.offset(4, 4, 0)
    lower = list(iter_stair(start, finish, axis="x", signal_forward=True, component="lower"))
    blocker = Placement(start.offset(dy=1), SUPPORT, "blocked-headroom")
    with pytest.raises(PlacementError, match="climbing headroom"):
        _check_domain_isolation(_literal_states(lower), _literal_states([blocker]))
    run_case([*lower, blocker], {"lower": west_driver(start)}, {"lower": finish},
             [{"drive": {"lower": value}, "ticks": 32, "expect": {"lower": False}}
              for value in (False, True, False, True)])


def test_explicit_north_budget_crosses_a_measured_wall_without_changing_the_default():
    pin = Vec3(0, 16, 0)
    # All first 128 North lanes collide with this solid wall during the climb.
    # The 129th lane is physically clear; a larger budget must keep the same
    # collision/headroom rules and the unchanged default must still reject it.
    wall = [Placement(Vec3(5, 21, z), SUPPORT, "wall") for z in range(-768, -5)]
    with pytest.raises(ValueError, match="cannot isolate"):
        _plan_escapes([pin], 30, wall, access={pin: ("north",)}, minimum_y=0)
    escapes = _plan_escapes([pin], 30, wall, access={pin: ("north",)}, minimum_y=0,
                            north_lane_limit=129)
    assert escapes[pin].escape_z == -774
    # Extending North search must not silently extend other access modes.
    south_wall = [Placement(Vec3(5, 21, z), SUPPORT, "south-wall") for z in range(6, 769)]
    with pytest.raises(ValueError, match="cannot isolate"):
        _plan_escapes([pin], 30, south_wall, access={pin: ("south",)}, minimum_y=0,
                      north_lane_limit=512)


@pytest.mark.parametrize("budget", [0, -1, True, 1.5])
def test_north_budget_rejects_invalid_values_before_allocating_geometry(budget):
    with pytest.raises(ValueError, match="positive integer"):
        _plan_escapes([Vec3(0, 16, 0)], 30, north_lane_limit=budget)
