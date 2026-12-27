"""Targeted clock space must retain all sibling wires and the real matcher."""
from copy import deepcopy
from functools import partial
from pathlib import Path
import hashlib
import json
import subprocess
import sys
import zipfile

import pytest

from experiments.memory_controller_runtime.clock_reserve import reserve_clock_tracks
from experiments.partition_placement.clock_capacity import diagnose_clock_capacity
from experiments.partition_placement.port_egress import place_with_egress
from experiments.partition_placement.targeted_clock_reserve import parse_domain_padding, reserve_targeted_clock_tracks
from shamaos.bounded_system import BoundedPartition
from shamaos.hardware import bounded_facade as facade, partition_placement as base
from shamaos.hardware.local_router import shorten_data_branches
from shamaos.hardware.partition_planner import Endpoint, Graph, Signal, build_plan
from test_port_egress_placement import test_actual_exterior_io_pipeline_and_too_fast_negative as _actual_pipeline_case


@pytest.fixture(scope="module")
def clock_graph_plan():
    path = Path(__file__).resolve().parents[1] / "experiments/partition_placement/raised_exports/evidence/pipeline-mapped.json"
    graph = Graph.read(path, "pipeline")
    plan = build_plan(graph, cell_budget=1, boundary_budget=8, domain_budget=5, arity=4)
    target = next(record["id"] for record in plan["routing_domains"] if any(segment["net"] == 2 for segment in record["segments"]))
    return graph, plan, target


def _literal_footprint(placed):
    states = base._literal_states(placed.iter_placements())
    assert len(states) == placed.unique_blocks
    return len(states), len({(p.x // 16, p.z // 16) for p in states})


@pytest.fixture
def banked_clock_parent(clock_graph_plan):
    graph, _, _ = clock_graph_plan
    plan = build_plan(graph, cell_budget=3, boundary_budget=8, domain_budget=5, arity=4,
                      shared_prefix_budget=12, prefix_banks=None, facade=True)
    placed = facade.place_with_egress(graph, plan, maximum_y=285, local_data_tracks=True, compact_routes=True)
    context = facade._Context(plan, -61, 285)
    context.compact_routes = True
    assert context.prefix_options(placed.cluster_id)["prefix_banks"] == 2
    assert set(context.clock_signals) == {2} and context.clock_port_entities == {3}
    context.finalize_tracks = partial(shorten_data_branches, clock_bits={2}, clock_port_entities={3})

    def connect(padding):
        return facade._connect_parent(context, placed.cluster_id, placed.children, 285,
                                      dict(placed.packing), clock_padding=padding)

    return graph, context, placed, connect


def test_clock_only_padding_preserves_every_clock_and_unpadded_data_wire(banked_clock_parent):
    graph, context, initial, connect = banked_clock_parent
    assert context.clock_only_padding is False
    uniform = connect(256)
    context.clock_only_padding = True
    unchanged = connect(0)
    base.balance_partition_clocks(context.plan, unchanged)
    assert unchanged == initial
    selected = connect(256)
    reports = []
    for placed in (uniform, selected):
        reports.append(base.balance_partition_clocks(context.plan, placed))
        BoundedPartition(graph, context.plan, placed, -61, 285).audit()
    assert reports[0] == reports[1]
    assert reports[0][2]["clock_leaves"] == 2
    assert reports[0][2]["balanced_repeater_delay"] == 115
    assert [_literal_footprint(p) for p in (initial, uniform, selected)] == [
        (7030, 78), (17270, 191), (9078, 123)]

    # This graph deliberately reuses ID 3 for a data bit and the clock port.
    # Compare complete emitted net states, including stairs and repeaters.
    def wires(tile, bit):
        return base._literal_states(p for p in tile.iter_placements() if p.component == f"local-tile:net-{bit}")

    previous = {}
    for attr, clock in (("modules", 2), ("facade_modules", 3)):
        for key, tile in getattr(selected, attr).items():
            before, padded = getattr(initial, attr)[key], getattr(uniform, attr)[key]
            assert padded.track_base_z == before.track_base_z - 256 and padded.tracks == before.tracks
            assert tile.physical == before.physical and tile.escapes == before.escapes
            assert tile.clock_delays == padded.clock_delays and tile.overrides == padded.overrides
            for net in tile.physical.nets:
                actual = wires(tile, net.bit)
                assert actual and actual == wires(padded if net.bit == clock else before, net.bit)
                base._check_domain_isolation(previous, actual)
                previous.update(actual)


def test_clock_only_padding_requires_boolean_opt_in(clock_graph_plan):
    graph, plan, _ = clock_graph_plan
    with pytest.raises(ValueError, match="clock_only_padding must be a boolean"):
        facade.place_with_egress(graph, plan, compact_routes=True, clock_only_padding="false")


@pytest.mark.parametrize("collision,padding", [("other-domain", 16), ("same-domain", 32), ("off-pitch", 33)])
def test_clock_only_padding_retries_uniform_on_unsafe_tracks(banked_clock_parent, collision, padding):
    _, context, _, connect = banked_clock_parent
    # A 16-block move lands on another bank's data trunk. To test the same
    # domain, give its data wire the position 32 blocks north of the clock.
    if collision == "same-domain":
        finalize = context.finalize_tracks

        def separate(tiles, **kwargs):
            finalize(tiles, **kwargs)
            for tile in tiles:
                if tile.physical.top == "domain-0":
                    tile.track_base_z -= 32
                    tile.tracks.update({2: 8, 3: 0})

        context.finalize_tracks = separate
    uniform = connect(padding)
    context.clock_only_padding = True
    retried = connect(padding)
    assert retried == uniform
    assert _literal_footprint(retried) == _literal_footprint(uniform)


def test_clock_only_padding_retries_real_parent_shortfall(clock_graph_plan, monkeypatch):
    graph, _, _ = clock_graph_plan
    plan = build_plan(graph, cell_budget=1, boundary_budget=8, domain_budget=5, arity=4,
                      shared_prefix_budget=12, prefix_banks=None, facade=True)

    def long_child(tiles, **kwargs):
        shorten_data_branches(tiles, **kwargs)
        for tile in tiles:
            if "a" in tile.physical.cell_types:
                tile.track_base_z -= 384

    # Add real wire to just one register's leaf before computing its envelope.
    # The normal capacity probe, retry, parent union and final matcher all run.
    monkeypatch.setattr(facade, "shorten_data_branches", long_child)
    options = dict(maximum_y=285, local_data_tracks=True, compact_routes=True)
    uniform = facade.place_with_egress(graph, plan, **options)
    assert uniform == facade.place_with_egress(graph, plan, **options, clock_only_padding=False)
    selected = facade.place_with_egress(graph, plan, **options, clock_only_padding=True)
    assert selected.children[0].packing == uniform.children[0].packing
    assert selected.children[0].packing["clock_padding_blocks"] == 32
    assert "26 additional delay ticks" in selected.children[0].packing["rejected_layouts"][0]["error"]
    assert _literal_footprint(uniform) == (19876, 303)
    assert _literal_footprint(selected) == (19300, 300)
    expected = base.balance_partition_clocks(plan, uniform)
    assert expected[2]["balanced_repeater_delay"] == 152
    assert base.balance_partition_clocks(plan, selected) == expected


def test_empty_override_is_exactly_the_original_clock_reservation(clock_graph_plan):
    graph, plan, _ = clock_graph_plan
    with reserve_clock_tracks({2}, 8):
        old = place_with_egress(graph, plan)
    with reserve_targeted_clock_tracks({2}, 8, {}):
        new = place_with_egress(graph, plan)
    assert base._literal_states(old.iter_placements()) == base._literal_states(new.iter_placements())
    assert old.all_modules() == new.all_modules()
    assert old.all_facade_modules() == new.all_facade_modules()
    assert old.bounds == new.bounds and old.unique_blocks == new.unique_blocks


def test_target_moves_every_sibling_including_facade_and_nothing_else(clock_graph_plan, monkeypatch):
    graph, plan, target = clock_graph_plan
    original = base.plan_bounded_domains
    events = []
    def observe(*args, **kwargs):
        tiles = original(*args, **kwargs)
        events.append((tiles, deepcopy(tiles)))
        return tiles
    monkeypatch.setattr(base, "plan_bounded_domains", observe)
    with reserve_targeted_clock_tracks({2}, 8, {target: 32}) as applications:
        placed = place_with_egress(graph, plan, balance_clocks=False)
    assert base.plan_bounded_domains is observe
    targeted_facade = False
    for tiles, before in events:
        targeted = any(tile.physical.top == f"domain-{target}" for tile in tiles)
        has_clock = any(net.bit == 2 for tile in tiles for net in tile.physical.nets)
        shift = 32 if targeted else 8 if has_clock else 0
        for new, old in zip(tiles, before, strict=True):
            assert new.physical == old.physical
            assert new.escapes == old.escapes and new.tracks == old.tracks
            assert new.branch_y == old.branch_y and new.trunk_y == old.trunk_y
            assert new.overrides == old.overrides and new.clock_delays == old.clock_delays
            assert new.track_base_z == old.track_base_z - shift
            targeted_facade |= targeted and new.physical.top.startswith("original-io-")
    assert targeted_facade
    assert any(record["targeted_domains"] == [target] and record["absolute_padding_blocks"] == 32
               for record in applications.values())
    assert len(base._literal_states(placed.iter_placements())) == placed.unique_blocks
    before = {key: (dict(tile.overrides), deepcopy(tile.clock_delays), deepcopy(tile._balanced_positions))
              for key, tile in placed.all_modules().items()}
    diagnosis = diagnose_clock_capacity(plan, placed)
    assert diagnosis["maximum_shortfall"] == 0
    assert before == {key: (tile.overrides, tile.clock_delays, tile._balanced_positions)
                      for key, tile in placed.all_modules().items()}
    actual = base.balance_partition_clocks(plan, placed)
    assert diagnosis["clocks"]["2"]["ideal_original_pin_to_register_delay"] == actual[2]["balanced_repeater_delay"]
    first = base._literal_states(placed.iter_placements())
    assert base.balance_partition_clocks(plan, placed) == actual
    assert base._literal_states(placed.iter_placements()) == first


@pytest.mark.parametrize("bad", [{True: 640}, {-1: 640}, {4: True}, {4: 3}, {4: 64}, {4: 4100}, {4: 640.0}, []])
def test_invalid_target_rejected_before_changing_any_placer(bad):
    originals = base.compact_tile, base.plan_bounded_domains
    with pytest.raises(ValueError):
        with reserve_targeted_clock_tracks({2}, 128, bad):
            pytest.fail("invalid target entered placement")
    assert (base.compact_tile, base.plan_bounded_domains) == originals


@pytest.mark.parametrize("values", [["4=640", "4=644"], ["04=640"], ["4=0640"], ["4:640"], ["4=True"]])
def test_cli_target_identity_is_exact(values):
    with pytest.raises(ValueError):
        parse_domain_padding(values, 128)
    assert parse_domain_padding(["4=640"], 128) == {4: 640}


def test_missing_target_and_body_failure_restore_placer_hooks(clock_graph_plan):
    graph, plan, target = clock_graph_plan
    originals = base.compact_tile, base.plan_bounded_domains
    with pytest.raises(ValueError, match="did not encounter"):
        with reserve_targeted_clock_tracks({2}, 8, {999: 32}):
            place_with_egress(graph, plan)
    assert (base.compact_tile, base.plan_bounded_domains) == originals
    with pytest.raises(RuntimeError, match="injected"):
        with reserve_targeted_clock_tracks({2}, 8, {target: 32}):
            raise RuntimeError("injected builder failure")
    assert (base.compact_tile, base.plan_bounded_domains) == originals
    with pytest.raises(ValueError, match="integer signal"):
        with reserve_targeted_clock_tracks((0, False), 8, {}):
            pytest.fail("boolean clock alias entered placement")
    assert (base.compact_tile, base.plan_bounded_domains) == originals


@pytest.fixture(scope="module")
def targeted_pipeline(clock_graph_plan):
    graph, plan, target = clock_graph_plan
    with reserve_targeted_clock_tracks({2}, 8, {target: 32}):
        placed = place_with_egress(graph, plan)
    return graph, plan, placed


@pytest.mark.parametrize("half_period,should_pass", [(512, True), (20, False)])
def test_targeted_real_clock_routes_preserve_pipeline_and_reject_fast_input(targeted_pipeline, half_period, should_pass, tmp_path):
    _actual_pipeline_case(targeted_pipeline, half_period, should_pass, tmp_path)


def _archived_cache_graph(folder, relative="inputs/cache-controller-c331.json.gz"):
    """Rebuild the graph with the verified bundle's exact lowering source.

    Its manifest pins the whole synthesis file, including unrelated later
    edits. Compare every converted cell and connection against the live
    loader before running the current timing matcher on archived geometry.
    """
    path = folder / relative
    script = """
from dataclasses import asdict
import json, sys
from pathlib import Path
sys.path.insert(0, str(Path('src').resolve()))
from shamaos.hardware.partition_planner import Graph
print(json.dumps(asdict(Graph.read(sys.argv[1], 'shama_cache_adapter'))))
"""
    data = json.loads(subprocess.check_output(
        [sys.executable, "-I", "-S", "-B", "-c", script, str(path)],
        cwd=folder, timeout=30))
    signals = {int(key): Signal(s["bit"], Endpoint(**s["source"]), tuple(Endpoint(**p) for p in s["sinks"]))
               for key,s in data["signals"].items()}
    archived = Graph(data["entities"], data["cell_count"], signals,
                     [(v,Endpoint(**end)) for v,end in data["constants"]], data["source"])
    live = Graph.read(path, "shama_cache_adapter")
    assert archived.source["lowering_source_sha256"] == hashlib.sha256(
        (folder / "src/shamaos/synthesis.py").read_bytes()).hexdigest()
    assert archived.entities == live.entities and archived.cell_count == live.cell_count
    assert archived.signals == live.signals and archived.constants == live.constants
    return archived


def test_retained_full_shortfall_still_rejects_and_rolls_back_all_matches(tmp_path):
    from experiments.partition_placement.port_egress_manifest import read_egress_manifest
    evidence = Path(__file__).resolve().parents[1] / "experiments/partition_placement/evidence"
    prepared = json.loads((evidence / "cache-facade-packed-prepared.json").read_text())
    report = json.loads((evidence / "cache-facade-packed-unbalanced-report.json").read_text())
    archive = evidence / "cache-facade-packed-source-bundle.zip"
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == prepared["source_bundle_sha256"]
    with zipfile.ZipFile(archive) as bundle:
        assert all(not Path(name).is_absolute() and ".." not in Path(name).parts for name in bundle.namelist())
        bundle.extractall(tmp_path)
    graph = _archived_cache_graph(tmp_path)
    plan = json.loads((tmp_path / "inputs/plan.json").read_text())
    placed = read_egress_manifest(evidence / "cache-facade-packed-unbalanced-manifest.json.gz",
        report["unbalanced_manifest"]["sha256"], graph, plan, source_root=tmp_path)
    snapshot = lambda: {key: (dict(tile.overrides), deepcopy(tile.clock_delays), deepcopy(tile._balanced_positions))
                        for key, tile in placed.all_modules().items()}
    before = snapshot()
    for _ in range(2):
        with pytest.raises(ValueError, match="1677 additional delay ticks"):
            base.balance_partition_clocks(plan, placed)
        assert snapshot() == before
