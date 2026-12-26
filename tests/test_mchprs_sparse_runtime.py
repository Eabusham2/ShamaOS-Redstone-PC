"""Exact native Anvil imports execute in one all-loaded actual-engine world."""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import shutil
import subprocess

import nbtlib
import pytest

from shamaos.generator import create_runtime_fixture_world, write_placement_stages
from shamaos.hardware.appearance import AppearancePlan
from shamaos.hardware.controls import iter_controls
from shamaos.hardware.display import LampPanelSpec, iter_lamp_panel, panel_pixel, panel_ports, panel_row_inverted
from shamaos.mchprs_import import digest, export_world
from shamaos.memory_fixture import create_stacked_runtime_fixture_world
from shamaos.model import BlockState, Placement, Vec3
from shamaos.worldio import NativeWorldReader, NativeWorldWriter, WorldWriteError, _Region
from test_appearance import region_for
from test_mchprs_runtime import assert_compact_console_trace, compact_console_case
from test_upright_display import _panel_steps


def _runner(variable):
    path = os.environ.get(variable)
    if not path or not Path(path).is_file():
        if variable == "SHAMA_MCHPRS_SPARSE_COMPILED_RUNNER" and os.environ.get("SHAMA_REQUIRE_OWNED_RUNTIME") == "1":
            pytest.fail("required prepared owned sparse runner is unavailable")
        if variable.startswith("SHAMA_MCHPRS_TRACE_") and os.environ.get("SHAMA_REQUIRE_OWNED_RUNTIME") == "1":
            pytest.fail(f"required streamed trace runner is unavailable: {variable}")
        pytest.skip(f"{variable} unavailable; native all-loaded runtime is unverified")
    return path


def _coords(point):
    return [point.x, point.y, point.z]


def _scenario(case, y_translation=0):
    result = {key: copy.deepcopy(value) for key, value in case.items() if key != "blocks"}
    result["capture_trace"] = True
    for field in ("inputs", "outputs"):
        result[field] = {name: [p[0], p[1] - y_translation, p[2]] for name, p in result.get(field, {}).items()}
    for step in result["steps"]:
        step["use_blocks"] = [[p[0], p[1] - y_translation, p[2]] for p in step.get("use_blocks", ())]
    return result


def _run_sparse(runner, stream, scenario, directory, limit=100000, *, succeeds=True, status="passed"):
    scenario_path = directory / "scenario.json"
    scenario_path.write_text(json.dumps(scenario, separators=(",", ":")))
    result = subprocess.run([runner, str(stream), str(scenario_path), str(limit)], text=True,
                            capture_output=True, timeout=60)
    if not succeeds:
        assert result.returncode != 0
        assert '"status":"passed"' not in result.stdout
        return result.stderr
    assert result.returncode == 0, result.stdout[-4000:] + result.stderr[-4000:]
    report = json.loads(result.stdout)
    assert report["status"] == status
    assert report["imported_stream_sha256"] == digest(stream)
    assert report["scenario_sha256"] == digest(scenario_path)
    assert report["complete_machine_runtime_verified"] is False
    assert report["decoded_nonair_blocks"] == report["initialized_nonair_blocks"]
    return report


def _dense_case(world, scenario):
    blocks = list(NativeWorldReader(world).iter_blocks())
    dx = max(0, 32 - min(p.pos.x for p in blocks))
    dz = max(0, 32 - min(p.pos.z for p in blocks))
    convert = lambda p: [p[0] + dx, p[1] + 64, p[2] + dz]
    case = copy.deepcopy(scenario)
    case["blocks"] = [{"pos": convert(_coords(p.pos)), "name": p.block.name,
                       "properties": dict(p.block.properties)} for p in blocks]
    for field in ("inputs", "outputs"):
        case[field] = {name: convert(p) for name, p in case.get(field, {}).items()}
    for step in case["steps"]:
        step["use_blocks"] = [convert(p) for p in step.get("use_blocks", ())]
    return case


def _compare_dense(world, scenario, sparse, *, runner=None):
    selected = _runner("SHAMA_MCHPRS_RUNNER") if runner is None else runner
    result = subprocess.run([selected], input=json.dumps(_dense_case(world, scenario)),
                            text=True, capture_output=True, timeout=60)
    assert result.returncode == 0, result.stdout[-4000:] + result.stderr[-4000:]
    reference = json.loads(result.stdout)
    assert sparse["traces"] == reference["traces"]
    return sum(map(len, sparse["traces"].values()))


def _record(directory, name, report):
    path = Path(os.environ.get("SHAMA_VALIDATION_REPORT_DIR", directory))
    path.mkdir(parents=True, exist_ok=True)
    compact = {key: value for key, value in report.items() if key != "traces"}
    (path / name).write_text(json.dumps(compact, indent=2) + "\n")


@pytest.fixture(scope="module")
def saved_logic(tmp_path_factory):
    directory = tmp_path_factory.mktemp("sparse-native-logic")
    world = directory / "world"
    create_runtime_fixture_world(world)
    scenario = _scenario(json.loads((world / "shamaos/runtime_case.json").read_text()))
    stream = directory / "world.jsonl"
    manifest = export_world(world, stream)
    return world, stream, scenario, manifest


@pytest.fixture(scope="module")
def saved_memory(tmp_path_factory):
    directory = tmp_path_factory.mktemp("sparse-native-memory")
    world = directory / "world"
    fixture = create_stacked_runtime_fixture_world(world)
    scenario = _scenario(json.loads((world / "shamaos/runtime_case.json").read_text()),
                         fixture["runtime_coordinate_translation_y"])
    stream = directory / "world.jsonl"
    manifest = export_world(world, stream)
    return world, stream, scenario, manifest


def test_native_export_covers_every_saved_section_terrain_and_comparator(saved_memory):
    world, stream, _, manifest = saved_memory
    records = [json.loads(line) for line in stream.read_text().splitlines()]
    assert records[0]["surface_y"] == -61
    assert records[0]["source"]["saved_native_pending_ticks"] == 0
    sections = [record for record in records if record["kind"] in ("section", "uniform_section")]
    chunks = {tuple(record["chunk"]) for record in sections}
    assert len(sections) == len(chunks) * 24 == manifest["sections"]
    for chunk in chunks:
        assert {record["y"] for record in sections if tuple(record["chunk"]) == chunk} == set(range(-4, 20))
    assert manifest["nonair"] == sum(1 for _ in NativeWorldReader(world).iter_blocks())
    assert manifest["comparators"] == len([record for record in records if record["kind"] == "comparator"]) == 192
    states = {entry["name"] for section in sections
              for entry in (section["palette"] if section["kind"] == "section" else [section["state"]])}
    assert {"minecraft:bedrock", "minecraft:dirt", "minecraft:grass_block"} <= states
    assert records[-1] == {"kind": "complete", **{key: manifest[key] for key in ("chunks", "sections", "nonair", "comparators")}}


def test_native_export_rejects_saved_pending_ticks_instead_of_dropping_them(saved_logic, tmp_path):
    world = tmp_path / "world"
    shutil.copytree(saved_logic[0], world)
    region = _Region(next((world / "region").glob("*.mca")))
    slot = next(region.locations())
    root = region.read(slot)
    root["block_ticks"] = nbtlib.List[nbtlib.Compound]([nbtlib.Compound({"i": nbtlib.String("minecraft:repeater")})])
    region.write(slot, root)
    destination = tmp_path / "world.jsonl"
    with pytest.raises(WorldWriteError, match="refusing to discard"):
        export_world(world, destination)
    assert not destination.exists()


def test_native_export_rejects_source_changes_during_read(saved_logic, tmp_path, monkeypatch):
    world = tmp_path / "world"
    shutil.copytree(saved_logic[0], world)
    original = _Region.read
    changed = False

    def read_then_change_source(region, slot):
        nonlocal changed
        result = original(region, slot)
        if not changed:
            changed = True
            path = world / "level.dat"
            path.write_bytes(path.read_bytes() + b"source-changed-during-export")
        return result

    monkeypatch.setattr(_Region, "read", read_then_change_source)
    destination = tmp_path / "world.jsonl"
    with pytest.raises(WorldWriteError, match="source changed during export"):
        export_world(world, destination)
    assert not destination.exists()


def test_actual_sparse_saved_logic_matches_every_dense_tick(saved_logic, tmp_path):
    world, stream, scenario, manifest = saved_logic
    result = _run_sparse(_runner("SHAMA_MCHPRS_SPARSE_RUNNER"), stream, scenario, tmp_path)
    assert result["loaded_chunks"] == manifest["chunks"]
    assert _compare_dense(world, scenario, result) == 128
    _record(tmp_path, "sparse-native-logic.json", result)


def test_uniform_encoding_preserves_every_imported_state_and_legacy_tick_trace(saved_logic, tmp_path):
    world, compact_stream, scenario, _ = saved_logic
    legacy_stream = tmp_path / "legacy.jsonl"
    legacy_manifest = export_world(world, legacy_stream, compact_sections=False)
    legacy_records = [json.loads(line) for line in legacy_stream.read_text().splitlines()]
    compact_records = [json.loads(line) for line in compact_stream.read_text().splitlines()]
    assert len(legacy_records) == len(compact_records)
    assert legacy_records[0]["schema"] == "shama-native-anvil-sections-v1"
    assert compact_records[0]["schema"] == "shama-native-anvil-sections-v2"
    assert legacy_records[0]["source"] == compact_records[0]["source"]
    for old, new in zip(legacy_records[1:], compact_records[1:]):
        if new["kind"] != "uniform_section":
            assert old == new
            continue
        assert old["kind"] == "section"
        assert (old["chunk"], old["y"], old["nonair"]) == (new["chunk"], new["y"], new["nonair"])
        bits = old["bits"]
        per_long = 64 // bits
        for index in range(4096):
            palette_id = (old["data"][index // per_long] >> ((index % per_long) * bits)) & ((1 << bits) - 1)
            assert old["palette"][palette_id] == new["state"]
    assert compact_stream.stat().st_size < legacy_manifest["stream_bytes"] // 2
    runner = _runner("SHAMA_MCHPRS_SPARSE_RUNNER")
    old = _run_sparse(runner, legacy_stream, scenario, tmp_path)
    new = _run_sparse(runner, compact_stream, scenario, tmp_path)
    assert old["traces"] == new["traces"]
    assert old["uniform_sections"] == 0 and new["uniform_sections"] > 0


def test_actual_uniform_nonair_section_preserves_all_solid_blocks(tmp_path):
    world = tmp_path / "world"
    with NativeWorldWriter(world, spawn=Vec3(0, 32, 0), spawn_platform=False) as writer:
        for x in range(16, 32):
            for y in range(16):
                for z in range(16, 32):
                    writer.set_block(Placement(Vec3(x, y, z), BlockState.of("minecraft:stone"), "uniform-solid-section"))
        assert writer.validate()["status"] == "passed"
    stream = tmp_path / "world.jsonl"
    manifest = export_world(world, stream)
    assert manifest["uniform_sections"] == manifest["sections"] == 24
    assert manifest["nonair"] == 4096
    scenario = dict(outputs={"solid": [20, 8, 20]}, inputs={}, initial_ticks=1,
                    steps=[{"ticks": 1, "expect": {"solid": False}}], capture_trace=True)
    result = _run_sparse(_runner("SHAMA_MCHPRS_SPARSE_RUNNER"), stream, scenario, tmp_path)
    assert result["decoded_nonair_blocks"] == 4096
    assert result["uniform_sections"] == 24


def test_actual_sparse_native_console_all_controls_and_distant_negative_coordinates(tmp_path):
    runner = _runner("SHAMA_MCHPRS_SPARSE_RUNNER")
    origin = Vec3(96, 32, 96)
    blocks = list(iter_controls(origin))
    world = tmp_path / "world"
    write_placement_stages(world, [("console", blocks)], spawn=Vec3(64, 32, 64),
                           appearance=AppearancePlan((region_for(blocks, "input"),), origin))
    outputs, steps, selected = compact_console_case(origin)
    scenario = dict(inputs={}, outputs={name: _coords(p) for name, p in outputs.items()},
                    initial_ticks=128, steps=steps, capture_trace=True)
    stream = tmp_path / "world.jsonl"
    manifest = export_world(world, stream)
    result = _run_sparse(runner, stream, scenario, tmp_path)
    assert_compact_console_trace(result, selected)
    assert _compare_dense(world, scenario, result) == 705000

    distant = tmp_path / "distant-world"
    dx, dz = -1_000_000, 1_000_000
    with NativeWorldWriter(distant, spawn=Vec3(64 + dx, 32, 64 + dz), spawn_platform=False) as writer:
        for p in NativeWorldReader(world).iter_blocks():
            writer.set_block(Placement(p.pos.offset(dx, 0, dz), p.block, "exact-relocation"))
        assert writer.validate()["status"] == "passed"
    relocated = copy.deepcopy(scenario)
    convert = lambda p: [p[0] + dx, p[1], p[2] + dz]
    relocated["outputs"] = {name: convert(p) for name, p in scenario["outputs"].items()}
    for step in relocated["steps"]:
        step["use_blocks"] = [convert(p) for p in step.get("use_blocks", ())]
    distant_stream = tmp_path / "distant-world.jsonl"
    distant_manifest = export_world(distant, distant_stream)
    far = _run_sparse(runner, distant_stream, relocated, tmp_path)
    assert far["traces"] == result["traces"]
    assert far["loaded_chunks"] == manifest["chunks"] == distant_manifest["chunks"] == 42
    assert far["decoded_nonair_blocks"] == result["decoded_nonair_blocks"]
    assert far["scheduled_ticks_total"] == result["scheduled_ticks_total"]
    _record(tmp_path, "sparse-native-console.json", result)
    _record(tmp_path, "sparse-native-console-distant.json", far)


def test_actual_sparse_upright_screen_preserves_all_lamps_every_tick(tmp_path):
    origin = Vec3(489, -54, 512)
    spec = LampPanelSpec(8, 4, 3, 2, "upright")
    world = tmp_path / "world"
    write_placement_stages(world, [("upright-panel", iter_lamp_panel(origin, spec=spec))], spawn=Vec3(464, -58, 480))
    updates = []
    for row, value in [(0, 0xA5), (1, 0x5A), (2, 0xFF), (3, 0), (0, 0), (3, 0xA5), (1, 0), (2, 0x5A)]:
        logical = [bool(value >> bit & 1) for bit in range(8)]
        physical = value ^ (255 if panel_row_inverted(spec, row) else 0)
        updates.append(((row, physical), (row, logical)))
    pins = panel_ports(origin, spec)
    scenario = dict(inputs={f"D{i}": _coords(p) for i, p in enumerate(pins.data_in)} |
                           {f"R{i}": _coords(p) for i, p in enumerate(pins.row_select)},
                    outputs={f"P{row}:{col}": _coords(panel_pixel(origin, spec, row, col)) for row in range(4) for col in range(8)},
                    initial_ticks=1024, steps=_panel_steps(spec, updates), capture_trace=True)
    stream = tmp_path / "world.jsonl"
    export_world(world, stream)
    result = _run_sparse(_runner("SHAMA_MCHPRS_SPARSE_RUNNER"), stream, scenario, tmp_path)
    assert _compare_dense(world, scenario, result) == 819200
    _record(tmp_path, "sparse-native-upright.json", result)


def test_actual_terrain_sparse_world_preserves_stacked_memory_and_native_entities(saved_memory, tmp_path):
    _, stream, scenario, manifest = saved_memory
    result = _run_sparse(_runner("SHAMA_MCHPRS_TERRAIN_RUNNER"), stream, scenario, tmp_path)
    # Four-block bit columns retain the same six full words and comparator
    # entities in a smaller saved footprint, including the superflat terrain.
    assert result["loaded_chunks"] == manifest["chunks"] == 44
    assert result["decoded_nonair_blocks"] == manifest["nonair"] == 65159
    assert result["comparator_entities"] == 192
    assert result["steps"] == 25 and result["ticks"] == 6656
    assert result["engine_registry_patch_sha256"] == "8ebd0e097d07e93a6b2b158e08ad19c2660b0b7e2521c6b6d34a4583a10bfbdc"
    _record(tmp_path, "sparse-native-terrain-memory.json", result)


def test_unmodified_engine_explicitly_rejects_unsupported_superflat_terrain(saved_memory, tmp_path):
    error = _run_sparse(_runner("SHAMA_MCHPRS_SPARSE_RUNNER"), saved_memory[1], saved_memory[2], tmp_path, succeeds=False)
    assert "refusing to omit or replace" in error


def test_terrain_registry_preserves_all_existing_states_and_properties():
    registries = []
    for variable in ("SHAMA_MCHPRS_SPARSE_RUNNER", "SHAMA_MCHPRS_TERRAIN_RUNNER"):
        result = subprocess.run([_runner(variable), "--registry"], text=True, capture_output=True, check=True)
        registries.append({state["id"]: state for state in json.loads(result.stdout)["states"]})
    old, new = registries
    assert len(old) == 3327
    assert set(new) - set(old) == {8, 9, 10, 79}
    assert {key: new[key] for key in old} == old
    assert new[8]["properties"] == {"snowy": "true"}
    assert new[9]["properties"] == {"snowy": "false"}
    assert all(new[index]["solid"] and new[index]["cube"] and not new[index]["transparent"] for index in (8, 9, 10, 79))


@pytest.mark.parametrize("corruption", (
    "truncated", "duplicate", "trailing", "count", "palette", "unknown", "property", "missing_section",
    "uniform_count", "uniform_legacy_schema", "duplicate_palette", "palette_bits",
))
def test_sparse_import_rejects_incomplete_or_unrepresentable_source(saved_logic, tmp_path, corruption):
    _, stream, scenario, _ = saved_logic
    records = [json.loads(line) for line in stream.read_text().splitlines()]
    packed = next(record for record in records if record["kind"] == "section")
    uniform = next(record for record in records if record["kind"] == "uniform_section")
    if corruption == "truncated":
        records.pop()
    elif corruption == "duplicate":
        records.insert(2, copy.deepcopy(records[1]))
    elif corruption == "trailing":
        records.append(copy.deepcopy(records[1]))
    elif corruption == "count":
        records[-1]["nonair"] += 1
    elif corruption == "palette":
        packed["data"][0] = (1 << packed["bits"]) - 1
    elif corruption == "unknown":
        uniform["state"]["name"] = "minecraft:not_a_block"
    elif corruption == "property":
        uniform["state"]["properties"]["fictional"] = "true"
    elif corruption == "missing_section":
        index = next(i for i, record in enumerate(records) if record["kind"] == "uniform_section" and record["nonair"] == 0)
        records.pop(index)
        records[-1]["sections"] -= 1
    elif corruption == "uniform_count":
        uniform["nonair"] = 1
    elif corruption == "uniform_legacy_schema":
        records[0]["schema"] = "shama-native-anvil-sections-v1"
    elif corruption == "duplicate_palette":
        packed["palette"].append(copy.deepcopy(packed["palette"][0]))
    elif corruption == "palette_bits":
        packed["bits"] = 8
    broken = tmp_path / "broken.jsonl"
    broken.write_text("".join(json.dumps(record) + "\n" for record in records))
    _run_sparse(_runner("SHAMA_MCHPRS_SPARSE_RUNNER"), broken, scenario, tmp_path, succeeds=False)


def test_sparse_memory_limit_and_wrong_output_fail_instead_of_partial_success(saved_logic, tmp_path):
    _, stream, scenario, _ = saved_logic
    runner = _runner("SHAMA_MCHPRS_SPARSE_RUNNER")
    assert "explicit loaded-chunk memory limit" in _run_sparse(runner, stream, scenario, tmp_path, limit=2, succeeds=False)
    wrong = copy.deepcopy(scenario)
    name = next(iter(wrong["steps"][0]["expect"]))
    wrong["steps"][0]["expect"][name] = not wrong["steps"][0]["expect"][name]
    assert "output=" in _run_sparse(runner, stream, wrong, tmp_path, succeeds=False)


@pytest.mark.parametrize("invalid", (
    "output_height", "output_border", "input_height", "use_height", "absent_output",
    "air_output", "air_actuator", "solid_actuator", "overwrite_pad", "duplicate_pad",
    "no_outputs", "no_steps", "unobserved", "no_ticks",
))
def test_sparse_scenario_rejects_invalid_coordinates_pads_and_empty_evidence(saved_logic, tmp_path, invalid):
    _, stream, original, _ = saved_logic
    scenario = copy.deepcopy(original)
    name = next(iter(scenario["outputs"]))
    output = scenario["outputs"][name]
    if invalid == "output_height":
        scenario["outputs"][name][1] = 320
    elif invalid == "output_border":
        scenario["outputs"][name][0] = 30_000_000
    elif invalid == "input_height":
        scenario["inputs"]["bad"] = [0, -65, 0]
    elif invalid == "use_height":
        scenario["steps"][0]["use_blocks"] = [[0, 320, 0]]
    elif invalid == "absent_output":
        scenario["outputs"][name] = [900_000, 64, 900_000]
    elif invalid == "air_output":
        scenario["outputs"][name] = [output[0], output[1] + 10, output[2]]
    elif invalid == "air_actuator":
        scenario["steps"][0]["use_blocks"] = [[output[0], output[1] + 10, output[2]]]
    elif invalid == "solid_actuator":
        scenario["steps"][0]["use_blocks"] = [[-16, 63, -16]]
    elif invalid == "overwrite_pad":
        scenario["inputs"]["bad"] = [output[0], output[1], output[2] - 1]
    elif invalid == "duplicate_pad":
        scenario["inputs"] = {"one": [512, 64, 512], "two": [512, 64, 512]}
    elif invalid == "no_outputs":
        scenario["outputs"] = {}
    elif invalid == "no_steps":
        scenario["steps"] = []
    elif invalid == "unobserved":
        scenario["capture_trace"] = False
        for step in scenario["steps"]:
            step["expect"] = {}
    elif invalid == "no_ticks":
        scenario["initial_ticks"] = 0
        for step in scenario["steps"]:
            step["ticks"] = 0
    _run_sparse(_runner("SHAMA_MCHPRS_SPARSE_RUNNER"), stream, scenario, tmp_path, succeeds=False)


def test_trace_only_execution_is_distinguished_from_asserted_success(saved_logic, tmp_path):
    _, stream, original, _ = saved_logic
    scenario = copy.deepcopy(original)
    for step in scenario["steps"]:
        step["expect"] = {}
    result = _run_sparse(_runner("SHAMA_MCHPRS_SPARSE_RUNNER"), stream, scenario, tmp_path,
                         status="executed-trace-only")
    assert result["assertions"] == 0
    assert sum(map(len, result["traces"].values())) == 128


def test_actual_prepared_sparse_direct_matches_all_saved_logic_ticks(saved_logic, tmp_path):
    _, stream, scenario, manifest = saved_logic
    runner = _runner("SHAMA_MCHPRS_SPARSE_COMPILED_RUNNER")
    interpreted = _run_sparse(runner, stream, scenario | {"backend": "interpreted"}, tmp_path)
    compiled = _run_sparse(runner, stream, scenario | {"backend": "compiled"}, tmp_path)
    assert interpreted["backend"] == "interpreted"
    assert compiled["backend"] == "compiled_direct"
    assert compiled["traces"] == interpreted["traces"]
    assert compiled["loaded_chunks"] == manifest["chunks"]
    assert compiled["decoded_nonair_blocks"] == compiled["initialized_nonair_blocks"] == manifest["nonair"]
    assert len(compiled["owned_compiler_patch_sha256"]) == 64
    assert compiled["pending_ticks_after_scenario"] == interpreted["pending_ticks_after_scenario"] == 0


@pytest.mark.parametrize("backend", ("unknown", None))
def test_actual_sparse_rejects_unknown_and_null_backend_modes(saved_logic, tmp_path, backend):
    _, stream, scenario, _ = saved_logic
    error = _run_sparse(_runner("SHAMA_MCHPRS_SPARSE_COMPILED_RUNNER"), stream,
                        scenario | {"backend": backend}, tmp_path, succeeds=False)
    assert "scenario JSON" in error


def test_actual_unprepared_sparse_compiled_mode_is_unavailable(saved_logic, tmp_path):
    _, stream, scenario, _ = saved_logic
    error = _run_sparse(_runner("SHAMA_MCHPRS_SPARSE_RUNNER"), stream,
                        scenario | {"backend": "compiled"}, tmp_path, succeeds=False)
    assert "prepared owned engine" in error


def test_prepared_owned_engine_is_relative_exact_and_no_overwrite(tmp_path):
    import importlib.util
    import tomllib
    source = os.environ.get("SHAMA_PINNED_MCHPRS_SOURCE")
    if not source:
        pytest.skip("pinned source tree unavailable; preparation is unverified")
    module_path = Path("tools/prepare_mchprs_terrain_registry.py").resolve()
    specification = importlib.util.spec_from_file_location("prepare_owned_test", module_path)
    module = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(module)
    destination = tmp_path / "owned"
    report = module.prepare(Path(source), destination, owned_compiler=True)
    assert report["engine_revision"] == module.PINNED_REVISION
    assert report["owned_compiler_patch_sha256"] == digest(Path("tools/mchprs-owned-compiler.patch"))
    for runner in report["runners"].values():
        manifest = tomllib.loads(Path(runner["manifest"]).read_text())
        assert manifest["bin"][0]["path"] == "src/main.rs"
        assert all(not Path(value["path"]).is_absolute() for value in manifest["patch"]["https://github.com/MCHPR/MCHPRS"].values())
        assert runner["features"] == ["owned_compiler"]
        for relative, digest_value in runner["source_files_sha256"].items():
            assert digest(Path(runner["manifest"]).parent / relative) == digest_value
    with pytest.raises(ValueError, match="already exists"):
        module.prepare(Path(source), destination, owned_compiler=True)
    copied = Path(report["runners"]["sparse"]["manifest"]).parent / "src/main.rs"
    copied.write_text(copied.read_text() + "\n// changed prepared harness\n")
    with pytest.raises(ValueError, match="prepared harness source changed before build"):
        module.build_prepared(report, destination)
    bad = tmp_path / "changed-source"
    shutil.copytree(source, bad)
    owned_file = bad / "crates/redpiler/src/lib.rs"
    owned_file.write_text(owned_file.read_text() + "\n// changed pinned compiler\n")
    with pytest.raises(ValueError, match="pinned engine source changed"):
        module.prepare(bad, tmp_path / "refuse", owned_compiler=True)


def _trace_fixture_records(samples=3):
    header = {"kind": "header", "schema": "shama-mchprs-trace-jsonl-v1", "encoding": "lsb0-hex",
        "source": {"fixture": "actual-source-binding"}, "imported_stream_sha256": "a" * 64,
        "scenario_sha256": "b" * 64, "runner_source_sha256": "c" * 64,
        "runner_source_kind": "named-sparse-harness-v1",
        "engine_revision": "f9e10d2572116bf5dcb9a36a305f28e40641a61a",
        "engine_registry": "unmodified pinned registry", "engine_registry_patch_sha256": None,
        "owned_compiler_patch_sha256": None, "owned_sparse_runtime_source_sha256": None,
        "requested_backend": "interpreted", "backend": "interpreted", "native_to_runtime_translation_y": 64,
        "trace_mode": "all", "declared_outputs": 9, "initial_ticks": 2, "sample_count": samples,
        "contacts": [{"name": f"q{index}", "pos": [1, 0, index]} for index in range(9)]}
    rows = [{"kind": "sample", "sequence": sequence, "tick": sequence + 3,
             "bits": ("0101", "0200", "ff01")[sequence % 3]} for sequence in range(samples)]
    footer = {"kind": "complete", "samples": samples, "contacts": 9, "observations": samples * 9,
        "ticks": samples + 2, "backend": "interpreted", "pending_ticks_after_scenario": 1,
        "has_pending_ticks_after_scenario": True, "scheduled_ticks_total": 6, "peak_pending_ticks": 2,
        "compiler": {"compile_seconds": 0.0, "publication_seconds": 0.0}, "snapshot_requested": False}
    return [header, *rows, footer]


def _write_trace_fixture(tmp_path, records=None, *, raw=None, header=None):
    import hashlib

    records = _trace_fixture_records() if records is None else records
    path = tmp_path / "trace.jsonl"
    data = ("".join(json.dumps(record, separators=(",", ":")) + "\n" for record in records).encode()
            if raw is None else raw)
    path.write_bytes(data)
    return path, dict(expected_sha256=hashlib.sha256(data).hexdigest(), expected_bytes=len(data),
                      expected_header=copy.deepcopy(records[0] if header is None else header))


def _split_trace_stat_ctime(monkeypatch, path):
    """Model Windows 3.12 fstat change time versus stat creation time."""
    from types import SimpleNamespace

    target = path.stat()
    original_fstat, original_stat = os.fstat, Path.stat
    changes = {"fd": {"st_ctime_ns": 1_000_000_000}, "path": {}}

    def result(info, source):
        if (info.st_dev, info.st_ino) != (target.st_dev, target.st_ino):
            return info
        values = {name: getattr(info, name) for name in dir(info) if name.startswith("st_")}
        for name, delta in changes[source].items():
            values[name] += delta
        values["st_ctime"] = values["st_ctime_ns"] / 1_000_000_000
        return SimpleNamespace(**values)

    monkeypatch.setattr(os, "fstat", lambda fd: result(original_fstat(fd), "fd"))
    monkeypatch.setattr(Path, "stat", lambda value, *args, **kwargs:
                        result(original_stat(value, *args, **kwargs), "path"))
    return changes


def test_stream_trace_reader_accepts_stable_stat_fstat_ctime_difference(tmp_path, monkeypatch):
    from shamaos.mchprs_trace import TraceReader

    path, pins = _write_trace_fixture(tmp_path)
    _split_trace_stat_ctime(monkeypatch, path)
    with TraceReader(path, **pins) as trace:
        for _ in trace: pass
        assert trace.verified and trace.footer["observations"] == 27


@pytest.mark.parametrize("source", ["fd", "path"])
def test_stream_trace_reader_retains_each_api_ctime_mutation_check(tmp_path, monkeypatch, source):
    from shamaos.mchprs_trace import TraceError, TraceReader

    path, pins = _write_trace_fixture(tmp_path)
    changes = _split_trace_stat_ctime(monkeypatch, path)
    with pytest.raises(TraceError, match="identity|changed"):
        with TraceReader(path, **pins) as trace:
            next(trace)
            changes[source]["st_ctime_ns"] = changes[source].get("st_ctime_ns", 0) + 100
            for _ in trace: pass
    assert not trace.verified


def test_stream_trace_reader_rejects_mtime_change_with_split_ctime(tmp_path, monkeypatch):
    from shamaos.mchprs_trace import TraceError, TraceReader

    path, pins = _write_trace_fixture(tmp_path)
    _split_trace_stat_ctime(monkeypatch, path)
    with pytest.raises(TraceError, match="identity|changed"):
        with TraceReader(path, **pins) as trace:
            next(trace)
            info = path.stat()
            os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns + 1_000_000_000))
            for _ in trace: pass
    assert not trace.verified


def test_stream_trace_reader_still_requires_path_to_identify_open_file(tmp_path, monkeypatch):
    from shamaos.mchprs_trace import TraceError, TraceReader

    path, pins = _write_trace_fixture(tmp_path)
    changes = _split_trace_stat_ctime(monkeypatch, path)
    changes["path"]["st_ino"] = 1
    with pytest.raises(TraceError, match="identity|changed"):
        TraceReader(path, **pins)


def test_stream_trace_reader_checks_every_sample_then_footer_before_verification(tmp_path):
    from shamaos.mchprs_trace import TraceReader

    path, pins = _write_trace_fixture(tmp_path)
    with TraceReader(path, **pins) as trace:
        assert not trace.verified and trace.footer is None
        assert trace.contacts == tuple((f"q{i}", (1, 0, i)) for i in range(9))
        first = next(trace)
        assert (first.sequence, first.tick, first.bits) == (0, 3, b"\x01\x01")
        assert first.value("q0") and first.value("q8") and not first.value("q1")
        assert not trace.verified
        assert [(row.sequence, row.tick, row.bits) for row in trace] == [(1, 4, b"\x02\x00"), (2, 5, b"\xff\x01")]
        assert trace.verified and trace.footer["observations"] == 27
        with pytest.raises(TypeError):
            trace.header["backend"] = "forged"


def test_casing_registry_requires_the_exact_tinted_glass_patch(tmp_path):
    from shamaos.mchprs_trace import CASED_PATCH, TERRAIN_PATCH, TraceReader, TraceError

    assert digest(Path("tests/mchprs_sparse_runtime/native-cased-registry.patch")) == CASED_PATCH
    records = _trace_fixture_records()
    records[0].update(engine_registry="pinned registry plus native terrain and tinted glass",
                      engine_registry_patch_sha256=CASED_PATCH)
    path, pins = _write_trace_fixture(tmp_path, records)
    with TraceReader(path, **pins) as trace:
        assert len(list(trace)) == 3 and trace.verified
    records[0]["engine_registry_patch_sha256"] = TERRAIN_PATCH
    path, pins = _write_trace_fixture(tmp_path, records)
    with pytest.raises(TraceError, match="tinted glass registry"):
        with TraceReader(path, **pins) as trace:
            list(trace)


def test_stream_trace_reader_provenance_and_verification_properties_are_read_only(tmp_path):
    from shamaos.mchprs_trace import TraceReader

    path, pins = _write_trace_fixture(tmp_path)
    with TraceReader(path, **pins) as trace:
        for name in ("header", "contacts", "footer", "verified"):
            with pytest.raises(AttributeError):
                setattr(trace, name, True)
        for _ in trace: pass
        assert trace.verified


@pytest.mark.parametrize("fault", ["schema", "world", "scenario", "source", "engine", "terrain", "backend",
    "duplicate-contact", "height", "boolean-coordinate", "border", "all-contact-count",
    "duplicate-sample", "reorder", "missing-sample", "tick-gap", "boolean-sequence", "bits-length",
    "bits-hex", "unused-bits", "summary-only", "unknown-field", "footer-count", "footer-pending",
    "duplicate-footer", "truncated", "missing-newline", "duplicate-key"])
def test_stream_trace_reader_rejects_false_or_incomplete_evidence(tmp_path, fault):
    from shamaos.mchprs_trace import TraceError, TraceReader

    rows = _trace_fixture_records()
    expected = copy.deepcopy(rows[0])
    raw = None
    if fault == "schema": rows[0]["schema"] = "invented"
    elif fault == "world": rows[0]["imported_stream_sha256"] = "d" * 64
    elif fault == "scenario": rows[0]["scenario_sha256"] = "e" * 64
    elif fault == "source": rows[0]["source"] = {"other": True}
    elif fault == "engine": rows[0]["engine_revision"] = "f" * 40
    elif fault == "terrain": rows[0]["engine_registry_patch_sha256"] = "f" * 64
    elif fault == "backend": rows[0]["backend"] = "compiled_direct"
    elif fault == "duplicate-contact": rows[0]["contacts"][1]["name"] = "q0"
    elif fault == "height": rows[0]["contacts"][0]["pos"][1] = 320
    elif fault == "boolean-coordinate": rows[0]["contacts"][0]["pos"][0] = True
    elif fault == "border": rows[0]["contacts"][0]["pos"][2] = 30_000_000
    elif fault == "all-contact-count": rows[0]["declared_outputs"] = 10
    elif fault == "duplicate-sample": rows.insert(2, copy.deepcopy(rows[1]))
    elif fault == "reorder": rows[1], rows[2] = rows[2], rows[1]
    elif fault == "missing-sample": rows.pop(2)
    elif fault == "tick-gap": rows[2]["tick"] += 1
    elif fault == "boolean-sequence": rows[1]["sequence"] = False
    elif fault == "bits-length": rows[1]["bits"] = "01"
    elif fault == "bits-hex": rows[1]["bits"] = "xx01"
    elif fault == "unused-bits": rows[1]["bits"] = "0181"
    elif fault == "summary-only": rows = [rows[0], rows[-1]]
    elif fault == "unknown-field": rows[1]["accepted"] = True
    elif fault == "footer-count": rows[-1]["observations"] -= 1
    elif fault == "footer-pending": rows[-1]["has_pending_ticks_after_scenario"] = False
    elif fault == "duplicate-footer": rows.append(copy.deepcopy(rows[-1]))
    elif fault == "truncated": rows.pop()
    else:
        raw = "".join(json.dumps(row, separators=(",", ":")) + "\n" for row in rows).encode()
        if fault == "missing-newline": raw = raw[:-1]
        else: raw = raw.replace(b'"sequence":0', b'"sequence":0,"sequence":0', 1)
    path, pins = _write_trace_fixture(tmp_path, rows, raw=raw, header=expected)
    with pytest.raises(TraceError):
        with TraceReader(path, **pins) as trace:
            for _ in trace: pass


@pytest.mark.parametrize("pin", ["expected_sha256", "expected_bytes"])
def test_stream_trace_reader_requires_whole_file_hash_and_byte_pin(tmp_path, pin):
    from shamaos.mchprs_trace import TraceError, TraceReader

    path, pins = _write_trace_fixture(tmp_path)
    pins[pin] = "0" * 64 if pin == "expected_sha256" else pins[pin] + 1
    with pytest.raises(TraceError):
        with TraceReader(path, **pins) as trace:
            for _ in trace: pass


@pytest.mark.parametrize("deny_open_replacement", [False, True])
def test_stream_trace_reader_refuses_early_consumption_and_replaced_same_content_inode(
        tmp_path, monkeypatch, deny_open_replacement):
    from shamaos.mchprs_trace import TraceError, TraceReader

    path, pins = _write_trace_fixture(tmp_path)
    with pytest.raises(TraceError, match="fully consumed"):
        with TraceReader(path, **pins) as trace:
            next(trace)
    assert not trace.verified
    if deny_open_replacement:
        def sharing_violation(*args):
            raise PermissionError("open-file sharing violation")
        monkeypatch.setattr(Path, "replace", sharing_violation)
    try:
        with pytest.raises(TraceError, match="identity|changed"):
            with TraceReader(path, **pins) as trace:
                next(trace)
                replacement = tmp_path / "replacement.jsonl"
                replacement.write_bytes(path.read_bytes())
                replacement.replace(path)
                for _ in trace: pass
        assert not trace.verified
    except PermissionError:
        if os.name != "nt" and not deny_open_replacement:
            raise
        # Windows can protect the open path before the reader's inode check.
        # Neither outcome may produce verification of an incomplete reader.
        assert not trace.verified and replacement.is_file()
        assert path.read_bytes() == replacement.read_bytes()
        with TraceReader(path, **pins) as reopened:
            for _ in reopened: pass
        assert reopened.verified


def test_stream_trace_reader_memory_does_not_grow_with_sample_count(tmp_path):
    import tracemalloc
    from shamaos.mchprs_trace import TraceReader

    path, pins = _write_trace_fixture(tmp_path, _trace_fixture_records(10000))
    tracemalloc.start()
    try:
        with TraceReader(path, **pins) as trace:
            for row in trace: pass
            assert row.sequence == 9999 and trace.verified
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 2 * 1024 * 1024


@pytest.mark.parametrize("field", ["data-version-float", "region-bytes-bool", "region-present-int"])
def test_stream_trace_reader_binds_nested_json_types_exactly(tmp_path, field):
    from shamaos.mchprs_trace import TraceError, TraceReader

    rows = _trace_fixture_records()
    rows[0]["source"] = {"data_version": 3700, "regions": [{"bytes": 1, "present": True}]}
    expected = copy.deepcopy(rows[0])
    if field == "data-version-float":
        rows[0]["source"]["data_version"] = 3700.0
    elif field == "region-bytes-bool":
        rows[0]["source"]["regions"][0]["bytes"] = True
    else:
        rows[0]["source"]["regions"][0]["present"] = 1
    path, pins = _write_trace_fixture(tmp_path, rows, header=expected)
    with pytest.raises(TraceError, match="header differs"):
        with TraceReader(path, **pins) as trace:
            for _ in trace: pass


@pytest.mark.parametrize("invalid", ["tuple-array", "integer-object-key"])
def test_stream_trace_reader_rejects_non_json_expected_binding_types(tmp_path, invalid):
    from shamaos.mchprs_trace import TraceError, TraceReader

    rows = _trace_fixture_records()
    rows[0]["source"] = {"regions": []} if invalid == "tuple-array" else {"1": "region"}
    expected = copy.deepcopy(rows[0])
    expected["source"] = {"regions": ()} if invalid == "tuple-array" else {1: "region"}
    path, pins = _write_trace_fixture(tmp_path, rows, header=expected)
    with pytest.raises(TraceError):
        with TraceReader(path, **pins) as trace:
            for _ in trace: pass


def test_stream_trace_reader_ignores_json_object_key_order_without_changing_array_order(tmp_path):
    from shamaos.mchprs_trace import TraceReader

    rows = _trace_fixture_records()
    rows[0]["source"] = {"data_version": 3700, "regions": [{"bytes": 1, "present": True}]}
    expected = copy.deepcopy(rows[0])
    expected["source"] = {"regions": [{"present": True, "bytes": 1}], "data_version": 3700}
    expected = dict(reversed(list(expected.items())))
    path, pins = _write_trace_fixture(tmp_path, rows, header=expected)
    with TraceReader(path, **pins) as trace:
        for _ in trace: pass
        assert trace.verified


def test_stream_trace_reader_rejects_impossible_peak_pending_total(tmp_path):
    from shamaos.mchprs_trace import TraceError, TraceReader

    rows = _trace_fixture_records()
    rows[-1]["peak_pending_ticks"] = 1000
    assert rows[-1]["scheduled_ticks_total"] == 6 and rows[-1]["pending_ticks_after_scenario"] == 1
    path, pins = _write_trace_fixture(tmp_path, rows)
    with pytest.raises(TraceError, match="pending native backend state"):
        with TraceReader(path, **pins) as trace:
            for _ in trace: pass


@pytest.fixture
def tiny_stream_trace_world(tmp_path):
    origin = Vec3(-15, -60, -15)
    points = {"lever": origin, "wire": origin.offset(dx=1), "lamp": origin.offset(dx=2),
              "button": origin.offset(dx=4)}
    blocks = [Placement(point.offset(dy=-1), BlockState.of("minecraft:stone"), "tiny-support")
              for point in points.values()]
    blocks += [Placement(points["lever"], BlockState.of("minecraft:lever", face="floor", facing="south", powered="false"), "tiny-actuator"),
        Placement(points["wire"], BlockState.of("minecraft:redstone_wire", north="none", south="none", east="none", west="none", power="0"), "tiny-wire"),
        Placement(points["lamp"], BlockState.of("minecraft:redstone_lamp", lit="false"), "tiny-lamp"),
        Placement(points["button"], BlockState.of("minecraft:stone_button", face="floor", facing="south", powered="false"), "tiny-actuator")]
    world = tmp_path / "tiny-world"
    with NativeWorldWriter(world, spawn=origin.offset(dy=2), spawn_platform=False) as writer:
        for block in blocks: writer.set_block(block)
        assert writer.validate()["status"] == "passed"
    stream = tmp_path / "tiny-world.jsonl"
    manifest = export_world(world, stream)
    assert manifest["chunks"] <= 4 and manifest["nonair"] == 8
    scenario = dict(inputs={}, outputs={name: _coords(point) for name, point in points.items()}, initial_ticks=2,
        capture_trace=True, trace_outputs=["wire", "button", "lamp", "lever"], steps=[
            {"use_blocks": [_coords(points["lever"]), _coords(points["button"])], "ticks": 1,
             "expect": {"lever": True, "button": True}},
            {"ticks": 2}, {"use_blocks": [_coords(points["lever"])], "ticks": 10,
             "expect": {"lever": False, "button": False}},
            {"use_blocks": [_coords(points["button"])], "ticks": 1, "expect": {"button": True}}])
    return stream, scenario


def _small_trace_run(stream, scenario, directory, *, trace=None, snapshot=None, succeeds=True):
    import re
    import signal
    import sys

    runner = _runner("SHAMA_MCHPRS_TRACE_RUNNER")
    directory.mkdir()
    scenario_path = directory / "scenario.json"
    scenario_path.write_text(json.dumps(scenario, separators=(",", ":")))
    command = [runner, str(stream), str(scenario_path), "4"]
    if trace is not None: command += ["--trace-jsonl", str(trace)]
    if snapshot is not None: command += ["--snapshot", str(snapshot)]
    if sys.platform == "darwin":
        command = ["/usr/bin/time", "-l", *command]
    elif sys.platform.startswith("linux"):
        command = ["/usr/bin/time", "-f", "SHAMA_MAX_RSS_KIB=%M", *command]
    else:
        pytest.skip("tiny native check requires a measured POSIX child RSS bound")
    child = subprocess.Popen(command, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
    try:
        output, errors = child.communicate(timeout=30)
    except subprocess.TimeoutExpired:
        os.killpg(child.pid, signal.SIGKILL)  # Only this test's own process group.
        child.communicate()
        pytest.fail("tiny trace runner exceeded its explicit 30 second limit")
    if sys.platform == "darwin":
        match = re.search(r"(?m)^\s*(\d+)\s+maximum resident set size\s*$", errors)
        peak = int(match[1]) if match else None
    else:
        match = re.search(r"SHAMA_MAX_RSS_KIB=(\d+)", errors)
        peak = int(match[1]) * 1024 if match else None
    assert peak is not None and peak <= 256 * 1024 * 1024, errors[-4000:]
    if not succeeds:
        assert child.returncode != 0 and '"status":"passed"' not in output
        return errors, scenario_path, peak
    assert child.returncode == 0, output[-4000:] + errors[-4000:]
    report = json.loads(output)
    assert report["imported_stream_sha256"] == digest(stream)
    assert report["scenario_sha256"] == digest(scenario_path)
    assert report["loaded_chunks"] <= 4 and report["decoded_nonair_blocks"] == 8
    assert report["complete_machine_runtime_verified"] is False
    return report, scenario_path, peak


def _expected_small_trace_header(stream, scenario, scenario_path):
    import hashlib

    crate = Path(os.environ["SHAMA_MCHPRS_TRACE_CRATE"])
    source_set = hashlib.sha256()
    for name in ("Cargo.toml", "Cargo.lock", "src/lazy_storage.rs", "src/main.rs", "src/pending.rs", "src/snapshot.rs"):
        data = (crate / name).read_bytes()
        source_set.update(name.encode() + b"\0" + len(data).to_bytes(8, "little") + data)
    with stream.open() as incoming:
        source = json.loads(next(incoming))["source"]
    names = scenario.get("trace_outputs", sorted(scenario["outputs"]))
    return dict(kind="header", schema="shama-mchprs-trace-jsonl-v1", encoding="lsb0-hex", source=source,
        imported_stream_sha256=digest(stream), scenario_sha256=digest(scenario_path), runner_source_sha256=source_set.hexdigest(),
        runner_source_kind="named-sparse-harness-v1", engine_revision="f9e10d2572116bf5dcb9a36a305f28e40641a61a",
        engine_registry="pinned registry plus explicit native bedrock/dirt/grass states",
        engine_registry_patch_sha256="8ebd0e097d07e93a6b2b158e08ad19c2660b0b7e2521c6b6d34a4583a10bfbdc",
        owned_compiler_patch_sha256="e83b3c24aac0bec97195972cf7e77ff23b3fd7748b36f6d8bb9b65c60af554a2",
        owned_sparse_runtime_source_sha256=os.environ["SHAMA_MCHPRS_TRACE_SOURCE_SHA256"],
        requested_backend=scenario.get("backend", "interpreted"),
        backend="compiled_direct" if scenario.get("backend") == "compiled" else "interpreted",
        native_to_runtime_translation_y=64, trace_mode="selected" if "trace_outputs" in scenario else "all",
        declared_outputs=len(scenario["outputs"]), initial_ticks=scenario["initial_ticks"],
        sample_count=sum(step["ticks"] for step in scenario["steps"]),
        contacts=[dict(name=name, pos=scenario["outputs"][name]) for name in names])


@pytest.mark.parametrize("backend", ["interpreted", "compiled"])
def test_stream_trace_native_matches_every_default_sample_and_preserves_pending_work(tiny_stream_trace_world, tmp_path, backend):
    from shamaos.mchprs_trace import TraceReader

    stream, original = tiny_stream_trace_world
    scenario = original | {"backend": backend}
    legacy, _, _ = _small_trace_run(stream, scenario, tmp_path / "legacy")
    path = tmp_path / "streamed.jsonl"
    streamed, scenario_path, _ = _small_trace_run(stream, scenario, tmp_path / "streamed", trace=path)
    assert "trace_jsonl" not in legacy and "storage" not in legacy["trace_capture"]
    binding = streamed["trace_jsonl"]
    expected = _expected_small_trace_header(stream, scenario, scenario_path)
    assert binding["header"] == expected
    assert streamed["traces"] == {} and streamed["trace_capture"]["storage"] == "jsonl"
    assert binding["bytes"] == path.stat().st_size and binding["sha256"] == digest(path)
    with TraceReader(path, expected_sha256=binding["sha256"], expected_bytes=binding["bytes"], expected_header=expected) as trace:
        for row in trace:
            for name, _ in trace.contacts:
                assert row.value(name) == legacy["traces"][name][row.sequence]
        assert trace.verified and trace.footer["pending_ticks_after_scenario"] > 0
        for field in ("pending_ticks_after_scenario", "has_pending_ticks_after_scenario", "scheduled_ticks_total", "peak_pending_ticks"):
            assert trace.footer[field] == streamed[field] == legacy[field]
    assert streamed["ticks"] == legacy["ticks"] == 16
    assert binding["samples"] == 14 and binding["contacts"] == 4 and binding["observations"] == 56


def test_stream_trace_native_retains_all1692_contacts_in_exact_selected_order(tiny_stream_trace_world, tmp_path):
    from shamaos.mchprs_trace import TraceReader

    stream, original = tiny_stream_trace_world
    base = original | {"backend": "compiled"}
    reference, _, _ = _small_trace_run(stream, base, tmp_path / "reference")
    names = list(base["outputs"])
    # Many explicit labels exercise complete row packing on this same tiny
    # circuit; these aliases make no claim about full-machine register coverage.
    outputs = {f"contact{index:04d}": base["outputs"][names[index % 4]] for index in range(1692)}
    scenario = base | {"outputs": outputs, "trace_outputs": sorted(outputs)}
    scenario["steps"] = [{key: value for key, value in step.items() if key != "expect"} for step in base["steps"]]
    path = tmp_path / "all1692.jsonl"
    report, scenario_path, _ = _small_trace_run(stream, scenario, tmp_path / "all1692", trace=path)
    binding = report["trace_jsonl"]
    expected = _expected_small_trace_header(stream, scenario, scenario_path)
    with TraceReader(path, expected_sha256=binding["sha256"], expected_bytes=binding["bytes"], expected_header=expected) as trace:
        assert len(trace.contacts) == 1692
        for row in trace:
            assert len(row.bits) == 212
            for index, (name, _) in enumerate(trace.contacts):
                assert row.value(name) == reference["traces"][names[index % 4]][row.sequence]
        assert trace.verified and trace.footer["observations"] == 1692 * 14
    assert report["status"] == "executed-trace-only" and report["traces"] == {}


def test_stream_trace_native_keeps_snapshot_bytes_and_refuses_pending_or_existing_outputs(tiny_stream_trace_world, tmp_path):
    from shamaos.mchprs_trace import TraceError, TraceReader

    stream, original = tiny_stream_trace_world
    scenario = original | {"backend": "compiled", "steps": original["steps"][:-1]}
    before, after = tmp_path / "legacy-snapshot.jsonl", tmp_path / "streamed-snapshot.jsonl"
    legacy, _, _ = _small_trace_run(stream, scenario, tmp_path / "snapshot-legacy", snapshot=before)
    path = tmp_path / "snapshot-trace.jsonl"
    report, scenario_path, _ = _small_trace_run(stream, scenario, tmp_path / "snapshot-streamed", trace=path, snapshot=after)
    assert before.read_bytes() == after.read_bytes()
    binding = report["trace_jsonl"]
    with TraceReader(path, expected_sha256=binding["sha256"], expected_bytes=binding["bytes"],
            expected_header=_expected_small_trace_header(stream, scenario, scenario_path)) as trace:
        for _ in trace: pass
        assert trace.verified and trace.footer["snapshot_requested"] is True
    existing = tmp_path / "existing-trace.jsonl"
    existing.write_bytes(b"preserve original bytes")
    _small_trace_run(stream, original, tmp_path / "no-overwrite", trace=existing, succeeds=False)
    assert existing.read_bytes() == b"preserve original bytes"
    incomplete = tmp_path / "pending-trace.jsonl"
    refused = tmp_path / "refused-snapshot.jsonl"
    _, scenario_path, _ = _small_trace_run(stream, original | {"backend": "compiled"},
        tmp_path / "pending", trace=incomplete, snapshot=refused, succeeds=False)
    assert incomplete.is_file() and not refused.exists()
    with pytest.raises(TraceError, match="truncated|footer"):
        with TraceReader(incomplete, expected_sha256=digest(incomplete), expected_bytes=incomplete.stat().st_size,
                expected_header=_expected_small_trace_header(stream, original | {"backend": "compiled"}, scenario_path)) as trace:
            for _ in trace: pass
    wrong = copy.deepcopy(original)
    wrong["steps"][0]["expect"]["lever"] = False
    partial = tmp_path / "assertion-trace.jsonl"
    _, scenario_path, _ = _small_trace_run(stream, wrong, tmp_path / "assertion-failure", trace=partial, succeeds=False)
    rows = [json.loads(line) for line in partial.read_text().splitlines()]
    assert len(rows) == 2 and rows[-1]["kind"] == "sample"
    with pytest.raises(TraceError, match="truncated|footer"):
        with TraceReader(partial, expected_sha256=digest(partial), expected_bytes=partial.stat().st_size,
                expected_header=_expected_small_trace_header(stream, wrong, scenario_path)) as trace:
            for _ in trace: pass


@pytest.mark.parametrize("backend", ["unknown", None, "compiled"])
def test_stream_trace_native_preserves_invalid_and_unprepared_backend_refusals(
        tiny_stream_trace_world, tmp_path, monkeypatch, backend):
    stream, original = tiny_stream_trace_world
    if backend == "compiled":
        monkeypatch.setenv("SHAMA_MCHPRS_TRACE_RUNNER", _runner("SHAMA_MCHPRS_TRACE_UNPREPARED_RUNNER"))
    path = tmp_path / "refused-backend.jsonl"
    errors, _, _ = _small_trace_run(stream, original | {"backend": backend}, tmp_path / "backend-refusal",
                                   trace=path, succeeds=False)
    assert ("prepared owned engine" if backend == "compiled" else "scenario JSON") in errors
    assert not path.exists()


@pytest.mark.parametrize("fault", ["disabled", "no-observed-ticks"])
def test_stream_trace_native_requires_explicit_capture_and_observed_ticks(tiny_stream_trace_world, tmp_path, fault):
    stream, original = tiny_stream_trace_world
    scenario = copy.deepcopy(original)
    if fault == "disabled":
        scenario["capture_trace"] = False
        scenario.pop("trace_outputs")
    else:
        for step in scenario["steps"]: step["ticks"] = 0
    path = tmp_path / "refused-empty-trace.jsonl"
    errors, _, _ = _small_trace_run(stream, scenario, tmp_path / "trace-refusal", trace=path, succeeds=False)
    assert ("requires capture_trace=true" if fault == "disabled" else "no observed scenario ticks") in errors
    assert not path.exists()
