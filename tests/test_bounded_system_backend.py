"""Opt-in bounded production seam, using a complete small mapped test system."""
from dataclasses import replace
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from shamaos import system_build
from shamaos.bounded_system import BoundedPartition, BoundedSystemLogic, MeasuredBoundedLogic
from shamaos.hardware.external_router import ExternalNet
from shamaos.hardware.interfaces import RoutingInterfaces
from shamaos.hardware.logic import template_for
from shamaos.hardware.memory import DUST, SUPPORT
from shamaos.hardware.partition_placement import _literal_states
from shamaos.mchprs_import import export_world
from shamaos.model import Placement, Vec3
from shamaos.resource_accounting import prepared_system_resource_preflight, router_resource_lower_bound
from shamaos.worldio import NativeWorldReader, NativeWorldWriter
from test_mchprs_sparse_runtime import _run_sparse, _runner
from test_mchprs_runtime import west_driver
from test_partition_placement import analyze_pipeline_trace

ROOT = Path(__file__).resolve().parents[1]
CHILD = ROOT / "experiments/partition_placement/raised_exports/evidence/pipeline-mapped.json"
SHELL = ROOT / "experiments/system_bounded_integration/fixtures/pipeline-shell-mapped.json"


def storage_report(available=1 << 40):
    return {"storage_chunks": 3, "minimum_storage_region_bytes": 20_480,
            "available_disk_bytes": available,
            "regular_fabrics": {"regular_fabric_union_chunks": 7, "minimum_regular_fabric_region_bytes": 36_864}}


@pytest.fixture(scope="module")
def bounded_prepared(tmp_path_factory):
    build = tmp_path_factory.mktemp("production-bounded-small-top")
    calls = []
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(system_build, "PARTITION_SPECS", (("u_pipeline", "pipeline"),))
        def mapped_fixture(files, *, top, output_json, **kwargs):
            calls.append((tuple(files), top, kwargs))
            raw = json.loads((CHILD if top == "pipeline" else SHELL).read_text())
            if top == "shama_soc": raw["modules"][top] = raw["modules"].pop("pipeline_system")
            Path(output_json).write_text(json.dumps(raw))
            return output_json
        patch.setattr(system_build, "synthesize_json", mapped_fixture)
        logic = system_build._prepare_partitioned_logic(root=ROOT, build=build,
            base_origin=Vec3(0, -60, 0), yosys="fixture-mapping-only", minimum_build_y=-60,
            logic_backend="bounded", bounded_options={"cell_budget": 1, "boundary_budget": 8,
                "domain_budget": 5, "shell_branch_y": 183, "shell_trunk_y": 187,
                "shell_track_base_z": -1500})
    assert isinstance(logic, BoundedSystemLogic)
    assert [call[1] for call in calls] == ["pipeline", "shama_soc"]
    assert calls[0][2]["mapping_mode"] == "abc"
    assert calls[1][2]["blackbox_modules"] == ("pipeline",)
    assert all(call[0] == tuple(ROOT / name for name in system_build.SOC_RTL_FILES) for call in calls)
    stations = {name: pins[0].offset(dz=80) for name, pins in logic.input_ports.items()}
    obstacles = tuple(block for pin in stations.values() for block in (
        Placement(pin.offset(dy=-1), SUPPORT, "test-station"), Placement(pin, DUST, "test-station")))
    access = {pin: ("south",) for ports in (logic.input_ports, logic.output_ports) for pins in ports.values() for pin in pins}
    access.update(dict.fromkeys(stations.values(), ("south",)))
    routing = RoutingInterfaces(access, obstacles, {}, (), -60)
    nets = tuple(ExternalNet(name, stations[name], pins) for name, pins in logic.input_ports.items())
    prepared = system_build.PreparedSystem(logic, nets, Vec3(-32, -60, -32), Vec3(-48, -59, -32),
                                          {"logic": logic.manifest(), "small_complete_test_system": True}, routing)
    return prepared, stations, build


def test_opt_in_retains_complete_shell_macro_bus_and_constants(bounded_prepared):
    prepared, _, _ = bounded_prepared
    logic = prepared.logic
    assert logic.manifest()["cell_count"] == 4
    child = dict(logic.partitions)["u_pipeline"]
    assert child.graph.cell_count == 3
    assert len(child.graph.constants) == 3
    nets = {net.bit: net for net in logic.shell.physical.nets}
    assert nets[7].source.pos == child.output_ports["q"][0]
    assert nets[6].source.pos == child.output_ports["q"][1]
    assert nets[7].sinks[0].pos == logic.output_ports["q"][1]
    assert nets[6].sinks[0].pos == logic.output_ports["q"][0]
    assert not hasattr(child, "nets")
    assert list(system_build.iter_logic(prepared)) == list(logic.iter_placements())


def test_compact_shell_and_final_external_wires_share_one_checked_envelope(bounded_prepared, tmp_path):
    from shamaos.bounded_system import prepare_bounded_logic, planned_bounds
    from shamaos.hardware.partition_placement import _literal_states
    prepared = bounded_prepared[0]
    old_shell = prepared.logic.shell
    connected = prepare_bounded_logic(old_shell.source["path"], shell_top="shama_soc",
        partitions=dict(prepared.logic.partitions), shell_origin=old_shell.physical.origin,
        branch_y=183, trunk_y=187, compact_routes=True)
    assert prepared.logic.input_ports == connected.input_ports
    assert planned_bounds(connected).min.y == -60
    result, report = system_build.finalize_prepared_system(
        replace(prepared, logic=connected), storage_report(), temporary_parent=tmp_path)
    assert result.logic.routing.obstacle_bounds == (planned_bounds(connected),)
    assert result.fabric_routes.nets == prepared.nets
    assert report["global_routing"] == result.fabric_routes.report()
    assert report["mapped_partitions"]["shell"]["routing"] == connected.shell.wiring.resources
    blocks = _literal_states(system_build.iter_interconnect(result))
    assert max(p.y for p in blocks) == 319
    assert min(p.y for p in blocks) >= -60
    with pytest.raises(ValueError, match="device nets"):
        next(system_build.iter_interconnect(replace(result, nets=())))


@pytest.mark.parametrize("fault", ["matching-not-run", "matching-repeater-removed", "facade-override"])
def test_reused_placed_partition_requires_real_clock_matching_without_mutation(bounded_prepared, fault):
    part = dict(bounded_prepared[0].logic.partitions)["u_pipeline"]
    placed = deepcopy(part.placed)
    modules = placed.all_modules()
    if fault == "matching-not-run":
        for tile in modules.values():
            tile.overrides.clear(); tile.clock_delays.clear(); tile._balanced_positions.clear()
    elif fault == "matching-repeater-removed":
        tile = next(tile for tile in modules.values() if tile.overrides)
        tile.overrides.pop(next(iter(tile.overrides)))
    else:
        tile = next(iter(placed.all_facade_modules().values()))
        tile.overrides[next(iter(tile.escapes))] = DUST
    before = deepcopy(placed)
    with pytest.raises(ValueError, match="clock matching|unsupported route or clock overrides"):
        BoundedPartition.from_placed(Path(part.graph.source["path"]), part.top, part.plan, placed,
                                     surface_y=part.surface_y, maximum_y=part.maximum_y)
    assert placed == before


def test_full_union_is_not_started_after_conservative_disk_rejection(bounded_prepared, monkeypatch, tmp_path):
    from shamaos import bounded_system
    prepared, _, _ = bounded_prepared
    def forbidden(*args, **kwargs): raise AssertionError("expensive exact union ran after a proven resource rejection")
    monkeypatch.setattr(bounded_system, "measure_logic", forbidden)
    unchanged, report = system_build.finalize_prepared_system(prepared, storage_report(1), temporary_parent=tmp_path)
    assert unchanged is prepared
    assert report["generation_gate"] == "blocked-by-proven-disk-lower-bound"
    assert report["bounded_logic_geometry"] is None
    assert report["regular_fabric_union_chunks"] == 7
    assert report["global_routing"] == router_resource_lower_bound(prepared.nets, access=prepared.routing.access, endpoint_bounds=prepared.routing.endpoint_bounds)
    assert (tmp_path / "bounded-resource-preflight-before-union.json").is_file()


def test_unmeasured_bounded_global_emission_is_blocked(bounded_prepared):
    with pytest.raises(ValueError, match="measured whole-component keepout"):
        list(system_build.iter_interconnect(bounded_prepared[0]))


@pytest.fixture(scope="module")
def finalized(bounded_prepared):
    prepared, stations, build = bounded_prepared
    bound, report = system_build.finalize_prepared_system(prepared, storage_report(), temporary_parent=build)
    return bound, report, stations, build


def test_exact_union_and_all_lower_bounds_survive_finalization(finalized, bounded_prepared):
    prepared, report, _, _ = finalized
    before = prepared_system_resource_preflight(bounded_prepared[0], storage_report())
    assert isinstance(prepared.logic, MeasuredBoundedLogic)
    assert report["bounded_logic_measurement_status"] == "exact-union-measured"
    states = _literal_states(system_build.iter_logic(prepared))
    assert report["bounded_logic_geometry"]["literal_unique_blocks"] == len(states)
    assert report["bounded_logic_occupied_chunks"] == len({(p.x // 16, p.z // 16) for p in states})
    assert report["global_routing"] == before["global_routing"]
    assert report["regular_fabrics"] == before["regular_fabrics"]
    assert report["minimum_whole_machine_region_bytes"] >= before["minimum_whole_machine_region_bytes"]
    assert report["whole_machine_exact_chunks"] is None
    assert report["complete_world_runtime_verified"] is False
    assert report["literal_logic_cell_placements"] > 0
    assert prepared.logic.routing.obstacle_bounds[0] in prepared.routing.obstacle_bounds
    for ports in (prepared.logic.input_ports, prepared.logic.output_ports):
        for pins in ports.values():
            for pin in pins: assert prepared.routing.endpoint_bounds[pin] == prepared.logic.routing.obstacle_bounds[0]


def test_exact_union_can_strengthen_disk_rejection(finalized):
    prepared, full, _, _ = finalized
    logic_minimum = full["minimum_bounded_logic_region_bytes"]
    report = prepared_system_resource_preflight(replace(prepared, nets=()), storage_report(logic_minimum))
    assert report["generation_gate"] == "blocked-by-proven-disk-lower-bound"
    assert report["bounded_logic_occupied_chunks"] == full["bounded_logic_occupied_chunks"]


def test_production_global_router_uses_complete_logic_volume(finalized):
    prepared, _, _, _ = finalized
    bounds = prepared.logic.routing.obstacle_bounds[0]
    allowed = {point for ports in (prepared.logic.input_ports, prepared.logic.output_ports)
               for pins in ports.values() for pin in pins for point in (pin, pin.offset(dy=-1))}
    routes = list(system_build.iter_interconnect(prepared))
    _literal_states(iter([*system_build.iter_logic(prepared), *prepared.routing.obstacles, *routes]))
    for block in routes:
        inside = all(getattr(bounds.min, axis) <= getattr(block.pos, axis) <= getattr(bounds.max, axis) for axis in "xyz")
        assert not inside or block.pos in allowed
        assert -60 <= block.pos.y <= 318


def test_default_backend_stays_flat_and_unknown_choice_fails_before_synthesis(tmp_path, monkeypatch):
    import inspect
    assert inspect.signature(system_build._prepare_partitioned_logic).parameters["logic_backend"].default == "flat"
    def forbidden(*args, **kwargs): raise AssertionError("invalid backend started synthesis")
    monkeypatch.setattr(system_build, "synthesize_json", forbidden)
    with pytest.raises(ValueError, match="unknown physical logic backend"):
        system_build._prepare_partitioned_logic(root=ROOT, build=tmp_path, base_origin=Vec3(0, -60, 0),
                                               yosys="unused", logic_backend="invented")


@pytest.fixture(scope="module")
def complete_interface_shell(tmp_path_factory):
    from shamaos.generator import load_config
    from shamaos.hardware.debug import DEBUG_FIELDS

    config = load_config(ROOT / "configs/default.toml")
    raw = json.loads(SHELL.read_text())
    module = raw["modules"].pop("pipeline_system")
    raw["modules"]["shama_soc"] = module
    inputs = {"power_switch": 1, "reset_button": 1, "pause_switch": 1,
              "step_button": 1, "controller": 10, "kb_rows": 8, "kb_cols": 8,
              "display_row_ready": 1}
    outputs = {**dict(DEBUG_FIELDS), "clock_hold": 1, "display_row_data": 320,
               "display_row_select": 180, "display_row_index": 8, "display_row_commit": 1}
    for name, banks in (("cache", 1), ("ram", 24), ("flash", 50), ("vram", 4)):
        inputs[f"{name}_selected_word"] = 32
        for field, width in (("bank_select", banks), ("row_address", 10),
                             ("read_enable", 1), ("write_commit", 1), ("write_data", 32)):
            outputs[f"{name}_{field}"] = width
    next_bit = 100
    for name, width in inputs.items():
        module["ports"][name] = {"direction": "input", "bits": list(range(next_bit, next_bit + width))}
        next_bit += width
    for name, width in outputs.items():
        module["ports"][name] = {"direction": "output", "bits": ["0"] * width}
    path = tmp_path_factory.mktemp("complete-interface-shell") / "shell.json"
    path.write_text(json.dumps(raw))
    return config, path


def test_prepare_system_default_still_synthesizes_the_complete_flat_interface(complete_interface_shell, tmp_path, monkeypatch):
    config, shell = complete_interface_shell
    calls = []
    monkeypatch.setattr(system_build, "PARTITION_SPECS", (("u_pipeline", "pipeline"),))
    def mapped_fixture(files, *, top, output_json, **kwargs):
        calls.append(top)
        Path(output_json).write_bytes((CHILD if top == "pipeline" else shell).read_bytes())
        return output_json
    monkeypatch.setattr(system_build, "synthesize_json", mapped_fixture)
    prepared = system_build.prepare_system(config, build_dir=tmp_path, yosys="fixture-mapping-only")
    assert calls == ["pipeline", "shama_soc"]
    assert isinstance(prepared.logic, system_build.PartitionedLogic)
    assert prepared.metadata["logic_backend"] == "flat"
    assert prepared.metadata["memory_backbones"] == {
        "cache": {"banks": 1, "rows": 1024}, "ram": {"banks": 24, "rows": 1024},
        "flash": {"banks": 50, "rows": 1024}, "vram": {"banks": 4, "rows": 1024}}
    assert prepared.metadata["display"] == {"width": 320, "height": 180}


def test_every_external_bus_bit_has_a_real_device_contact(complete_interface_shell, tmp_path):
    from types import SimpleNamespace
    config, shell = complete_interface_shell
    config = deepcopy(config)
    config["generator"]["compact_regular_layout"] = True
    ports = json.loads(shell.read_bytes())["modules"]["shama_soc"]["ports"]
    # Remove the extra fixture-only pipeline ports. Keep the actual clock.
    fixture_ports = set(json.loads(SHELL.read_bytes())["modules"]["pipeline_system"]["ports"]) - {"clk"}
    positions = iter(range(-40000, -10000, 4))
    def vector(direction):
        return {k: tuple(Vec3(next(positions), -59, -30000) for _ in p["bits"])
                for k, p in ports.items() if k not in fixture_ports and p["direction"] == direction}
    model = SimpleNamespace(input_ports=vector("input"), output_ports=vector("output"),
                            manifest=lambda: {}, shell=None)
    p = system_build.prepare_system(config, build_dir=tmp_path, logic_factory=lambda **kw: model)
    assert system_build.check_device_connections(p) == dict(shell_bits=1918, device_contacts=1995,
                                                           external_nets=1918, unwired_shell_bits=0)
    with pytest.raises(ValueError, match="unwired shell bit"):
        system_build.check_device_connections(replace(p, nets=p.nets[:-1]))
    i = next(i for i, net in enumerate(p.nets) if net.wired_or)
    reversed_net = replace(p.nets[i], wired_or=False)
    with pytest.raises(ValueError, match="reversed external"):
        system_build.check_device_connections(replace(p, nets=(*p.nets[:i], reversed_net, *p.nets[i+1:])))


def test_prepare_system_factory_failure_stops_without_synthesis(complete_interface_shell, tmp_path, monkeypatch):
    config, _ = complete_interface_shell
    def forbidden(**kwargs):
        pytest.fail("failed checkpoint factory fell back to synthesis")
    def failed(**kwargs):
        raise ValueError("checkpoint pin mismatch")
    monkeypatch.setattr(system_build, "_prepare_partitioned_logic", forbidden)
    with pytest.raises(ValueError, match="checkpoint pin mismatch"):
        system_build.prepare_system(config, build_dir=tmp_path, logic_factory=failed)


def test_prepare_system_factory_preserves_sealed_pipeline_and_all_external_nets(
        checkpoint_component, bounded_prepared, complete_interface_shell, tmp_path, monkeypatch):
    config, shell = complete_interface_shell
    config = deepcopy(config)
    config["generator"].update(logic_backend="bounded", bounded_logic={"shell_branch_y": 183})
    component, original, _ = checkpoint_component
    calls = []
    expected_logic = _bind_checkpoint_component(bounded_prepared[0], original,
        shell_mapped=shell, shell_top="shama_soc").logic
    def factory(**kwargs):
        calls.append(kwargs)
        return _bind_checkpoint_component(bounded_prepared[0], component,
            shell_mapped=shell, shell_top="shama_soc").logic
    def forbidden(**kwargs):
        pytest.fail("checkpoint preparation started synthesis")
    monkeypatch.setattr(system_build, "_prepare_partitioned_logic", forbidden)
    prepared = system_build.prepare_system(config, build_dir=tmp_path, yosys="unused-checkpoint-yosys",
                                          logic_factory=factory)
    assert calls == [{"root": ROOT, "build": tmp_path, "base_origin": Vec3(0, -56, 0),
                      "yosys": "unused-checkpoint-yosys", "minimum_build_y": -60,
                      "logic_backend": "bounded", "bounded_options": {"shell_branch_y": 183}}]
    assert prepared.logic.manifest() == expected_logic.manifest()
    assert dict(prepared.logic.partitions)["u_pipeline"] is component
    assert component._proof.graph_ref() is None
    assert list(component.iter_placements()) == list(original.iter_placements())
    assert prepared.metadata["logic"] == expected_logic.manifest()
    assert prepared.metadata["external_net_count"] == len(prepared.nets)
    nets = {net.name: net for net in prepared.nets}
    assert len(nets) == len(prepared.nets)
    assert nets["clock"].sinks == expected_logic.input_ports["clk"]
    assert nets["display_row_data[319]"].source == expected_logic.output_ports["display_row_data"][319]
    for name, banks in (("cache", 1), ("ram", 24), ("flash", 50), ("vram", 4)):
        assert {f"{name}_bank_select[{bit}]" for bit in range(banks)} <= nets.keys()
        assert nets[f"{name}_selected_word[31]"].wired_or
        assert nets[f"{name}_selected_word[31]"].source == expected_logic.input_ports[f"{name}_selected_word"][31]
    assert prepared.routing.obstacles and prepared.routing.obstacle_bounds
    assert prepared.metadata["display"] == {"width": 320, "height": 180}
    assert prepared.logic.manifest()["complete_machine_release_eligible"] is False


@pytest.mark.parametrize("fault", ["missing-macro", "missing-port", "width", "direction", "module-type"])
def test_prepare_system_checkpoint_factory_keeps_strict_shell_rejection(
        checkpoint_component, bounded_prepared, complete_interface_shell, tmp_path, fault):
    config, shell = complete_interface_shell
    raw = json.loads(shell.read_text())
    cells = raw["modules"]["shama_soc"]["cells"]
    if fault == "missing-macro":
        del cells["u_pipeline"]
    elif fault == "missing-port":
        del cells["u_pipeline"]["connections"]["q"]
    elif fault == "width":
        cells["u_pipeline"]["connections"]["q"].pop()
    elif fault == "direction":
        cells["u_pipeline"]["port_directions"]["q"] = "input"
    else:
        cells["u_pipeline"]["type"] = "different_pipeline"
    broken = tmp_path / "broken-shell.json"
    broken.write_text(json.dumps(raw))
    def factory(**kwargs):
        return _bind_checkpoint_component(bounded_prepared[0], checkpoint_component[0],
            shell_mapped=broken, shell_top="shama_soc").logic
    with pytest.raises(ValueError, match="every shell macro|physical cell/macro port|width or direction|module type"):
        system_build.prepare_system(config, build_dir=tmp_path / "build", logic_factory=factory)


def test_prepare_system_checkpoint_factory_rejects_disk_before_union_and_world(
        checkpoint_component, bounded_prepared, complete_interface_shell, tmp_path, monkeypatch):
    from shamaos import bounded_system

    config, shell = complete_interface_shell
    def factory(**kwargs):
        return _bind_checkpoint_component(bounded_prepared[0], checkpoint_component[0],
            shell_mapped=shell, shell_top="shama_soc").logic
    prepared = system_build.prepare_system(config, build_dir=tmp_path, logic_factory=factory)
    monkeypatch.setattr(bounded_system, "measure_logic",
        lambda *args, **kwargs: pytest.fail("checkpoint union started after disk rejection"))
    unchanged, report = system_build.finalize_prepared_system(prepared, storage_report(1), temporary_parent=tmp_path)
    assert unchanged is prepared
    assert report["generation_gate"] == "blocked-by-proven-disk-lower-bound"
    assert report["bounded_logic_geometry"] is None
    assert report["regular_fabric_union_chunks"] == 7
    with pytest.raises(ValueError, match="measured whole-component keepout"):
        next(system_build.iter_interconnect(prepared))
    assert not list(tmp_path.rglob("level.dat"))


def test_core_backend_imports_without_repository_experiments(tmp_path):
    import os
    environment = dict(os.environ, PYTHONPATH=str(ROOT / "src"))
    result = subprocess.run([sys.executable, "-c", "from shamaos.bounded_system import prepare_from_artifacts; from shamaos.hardware.bounded_facade import place_with_egress; print('installed-core-imports')"],
                            cwd=tmp_path, env=environment, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "installed-core-imports"


@pytest.mark.parametrize("configured,requested,expected", [
    (None, None, "flat"), ("bounded", None, "bounded"),
    (None, "bounded", "bounded"), ("bounded", "flat", "flat"),
])
def test_generate_cli_preserves_config_and_explicit_backend_selection(tmp_path, monkeypatch, configured, requested, expected):
    from shamaos import cli
    config = {"generator": {} if configured is None else {"logic_backend": configured}}
    monkeypatch.setattr(cli, "load_config", lambda _: config)
    monkeypatch.setattr(cli, "resolve_world_surface", lambda given, _: given)
    observed = []
    def plan(given):
        observed.append(given["generator"].get("logic_backend", "flat"))
        return object()
    def write(world, given, prepared):
        assert given["generator"].get("logic_backend", "flat") == expected
        return SimpleNamespace(world_validation={"status": "passed"}, written_blocks=0,
                               system_metadata={"logic_backend": expected}, stage_counts={})
    monkeypatch.setattr(cli, "build_plan", plan)
    monkeypatch.setattr(cli, "write_available_placements", write)
    monkeypatch.setattr(cli, "manifest", lambda *_: {})
    destination = tmp_path / "manifest.json"
    args = ["generate", "--world", str(tmp_path / "world"), "--manifest", str(destination)]
    if requested is not None: args += ["--logic-backend", requested]
    assert cli.main(args) == 0
    assert observed == [expected]
    report = json.loads(destination.read_text())
    assert report["system_build"]["logic_backend"] == expected
    assert report["runtime_validation"] == {"status": "not-run"}


@pytest.fixture(scope="module")
def saved_bounded_system(finalized):
    prepared, _, stations, build = finalized
    world = build / "world"
    blocks = [*system_build.iter_logic(prepared), *prepared.routing.obstacles, *system_build.iter_interconnect(prepared)]
    states = _literal_states(iter(blocks))
    with NativeWorldWriter(world, surface_y=-61, spawn=Vec3(-16, -59, -16), spawn_platform=False) as writer:
        for block in blocks: writer.set_block(block)
        assert writer.validate()["status"] == "passed"
    reader = NativeWorldReader(world)
    for point, state in states.items(): assert reader.get_block(point) == state
    stream = build / "world.jsonl"
    native = export_world(world, stream)
    return prepared, stations, stream, native


@pytest.mark.parametrize("half_period, succeeds", [(512, True), (20, False)])
def test_opt_in_complete_top_and_global_inputs_run_after_native_reopen(saved_bounded_system, tmp_path, half_period, succeeds):
    prepared, stations, stream, native = saved_bounded_system
    part = dict(prepared.logic.partitions)["u_pipeline"]
    outputs = {}
    for name, pins in prepared.logic.output_ports.items():
        for index, point in enumerate(pins): outputs[name+str(index) if len(pins)>1 else name] = point
    for name, point in part.cell_origins.items():
        if template_for(part.cell_types[name]).cell_type == "DFF":
            for pin, offset in template_for("DFF").pins.items(): outputs[f"{name}:{pin}"] = point.offset(offset.x, offset.y, offset.z)
    constants = {"one": True, "zero": False, "tied_one": True, "tied_zero": False}
    steps, expected, state = [], [], [False, False]
    for data in (False, True, False, True):
        steps.append({"drive": {"clk": False, "d": data}, "ticks": 4096, "expect": constants, "continuous": True})
        for _ in range(3):
            state = [data, state[0]]; expected.append(tuple(state))
            steps.extend([{"drive": {"clk": True}, "ticks": half_period, "expect": constants, "continuous": True},
                          {"drive": {"clk": False}, "ticks": half_period, "expect": constants, "continuous": True}])
        final = dict(constants)
        if succeeds: final.update(q0=state[1], q1=state[0])
        steps.append({"ticks": 4096, "expect": final})
    encode = lambda p: [p.x, p.y, p.z]
    scenario = {"inputs": {name: encode(west_driver(pin)) for name, pin in stations.items()},
                "outputs": {name: encode(pin) for name, pin in outputs.items()},
                "initial_ticks": 4096, "steps": steps, "capture_trace": True}
    runner = _runner("SHAMA_MCHPRS_TERRAIN_RUNNER")
    result = _run_sparse(runner, stream, scenario, tmp_path, limit=4000)
    report = analyze_pipeline_trace(result, expected, half_period)
    assert bool(report["pipeline_failures"]) != succeeds
    report.update(status="opt-in-bounded-complete-top-with-global-inputs", loaded_chunks=result["loaded_chunks"],
                  native_sections=native["sections"], mapped_cell_count=prepared.logic.manifest()["cell_count"],
                  imported_stream_sha256=result["imported_stream_sha256"], scenario_sha256=result["scenario_sha256"],
                  runner_sha256=hashlib.sha256(Path(runner).read_bytes()).hexdigest(),
                  complete_machine_runtime_verified=False)
    (tmp_path / "bounded-backend-runtime.json").write_text(json.dumps(report, indent=2)+"\n")


@pytest.fixture
def checkpoint_component(bounded_prepared, tmp_path):
    import pickle
    from shamaos import bounded_checkpoint as checkpoint

    original = dict(bounded_prepared[0].logic.partitions)["u_pipeline"]
    artifact = tmp_path / "complete.pickle"
    artifact.write_bytes(pickle.dumps(original, protocol=5))
    component = checkpoint.seal_partition(artifact,
        expected_sha256=checkpoint.sha(artifact), mapped=original.graph.source["path"],
        mapped_sha256=original.graph.source["container_sha256"],
        emitter_source_sha256=checkpoint.emitter_source_pins(), cache=tmp_path / "sealed")
    return component, original, artifact


def test_checkpoint_component_preserves_geometry_interfaces_and_resource_counts(checkpoint_component):
    from shamaos.hardware.appearance import _logic_region
    from shamaos.resource_accounting import _cell_counts

    component, original, _ = checkpoint_component
    assert not any(hasattr(component, key) for key in ("graph", "plan", "placed"))
    assert component._proof.graph_ref() is None
    assert component.manifest() == original.manifest()
    assert component.routing_interfaces() == original.routing_interfaces()
    assert dict(component.cell_types) == original.cell_types
    assert dict(component.cell_origins) == original.cell_origins
    assert _logic_region("u_pipeline", component) == _logic_region("u_pipeline", original)
    assert list(component.iter_placements()) == list(original.iter_placements())
    counts = component.native_cell_counts()
    assert counts["cells"] == original.graph.cell_count
    assert counts["literal_cell_placements"] == sum(_cell_counts(kind)[0] for kind in original.cell_types.values())
    offset = Vec3(4096, 0, 8192)
    shifted = component.translated(offset)
    expected = original.translated(offset)
    assert shifted.manifest() == expected.manifest()
    assert shifted.routing_interfaces() == expected.routing_interfaces()
    assert dict(shifted.cell_origins) == expected.cell_origins
    assert list(shifted.iter_placements()) == list(expected.iter_placements())


@pytest.mark.parametrize("fault", ["partial-hierarchy", "missing-clock-matching", "acceptance-wrapper"])
def test_checkpoint_component_requires_real_complete_graph_audit(bounded_prepared, tmp_path, fault):
    import pickle
    from shamaos import bounded_checkpoint as checkpoint

    original = dict(bounded_prepared[0].logic.partitions)["u_pipeline"]
    broken = deepcopy(original)
    if fault == "partial-hierarchy":
        broken.placed.children = broken.placed.children[:-1]
    elif fault == "missing-clock-matching":
        for tile in broken.placed.all_modules().values():
            tile.overrides.clear()
            tile.clock_delays.clear()
            tile._balanced_positions.clear()
    else:
        broken = {"accepted": True, "partition": broken}
    artifact = tmp_path / "broken.pickle"
    artifact.write_bytes(pickle.dumps(broken, protocol=5))
    with pytest.raises(ValueError, match="complete child group|clock matching|ordinary BoundedPartition"):
        checkpoint.seal_partition(artifact, expected_sha256=checkpoint.sha(artifact),
            mapped=original.graph.source["path"], mapped_sha256=original.graph.source["container_sha256"],
            emitter_source_sha256=checkpoint.emitter_source_pins(), cache=tmp_path / "sealed")


@pytest.mark.parametrize("fault", ["artifact", "geometry", "index", "runtime-source"])
def test_checkpoint_component_rejects_changed_operational_files(checkpoint_component, monkeypatch, tmp_path, fault):
    from shamaos import bounded_checkpoint as checkpoint

    component, _, artifact = checkpoint_component
    if fault == "artifact":
        path = artifact
    elif fault == "geometry":
        path = component._proof.geometry
    elif fault == "index":
        path = component._proof.index.path
    else:
        path = tmp_path / "runtime-source.py"
        path.write_text("before")
        component._proof.pins[str(path)] = checkpoint.sha(path)
    with path.open("ab") as stream:
        stream.write(b"changed")
    with pytest.raises(ValueError, match="pinned component file/source changed"):
        component.audit()


def test_rigid_layout_queries_do_not_rehash_the_entire_archive(checkpoint_component, monkeypatch):
    from shamaos import bounded_checkpoint as checkpoint
    component, _, _ = checkpoint_component
    checked = []
    original = checkpoint.sha
    def trace(path):
        checked.append(Path(path))
        return original(path)
    monkeypatch.setattr(checkpoint, "sha", trace)
    p = component.translated(Vec3(16,0,0))
    p.manifest()
    p.register_timing()
    p.input_clock_loads()
    p.native_cell_counts()
    p.routing_interfaces()
    assert not checked
    p.audit()
    assert component._proof.geometry in checked
    with component._proof.geometry.open("ab") as stream:
        stream.write(b"damaged")
    with pytest.raises(ValueError, match="pinned component file/source changed"):
        p.register_timing()


def test_checkpoint_component_serializes_stream_lifetimes(checkpoint_component):
    from shamaos import bounded_checkpoint as checkpoint

    component, _, _ = checkpoint_component
    first = component.iter_placements()
    second = component.translated(Vec3(32, 0, 0)).iter_placements()
    try:
        next(first)
        with pytest.raises(ValueError, match="already active"):
            next(second)
    finally:
        first.close()
        second.close()
    assert checkpoint.COUNTERS["active"] == 0
    assert checkpoint.COUNTERS["geometry_loads"] == checkpoint.COUNTERS["geometry_released"]
    assert list(component.iter_placements())
    with pytest.raises(ValueError, match="fresh whole-component audit"):
        checkpoint.FileBackedPartition(None).audit()


def test_checkpoint_emitter_contract_distinguishes_planner_and_emitter_changes(tmp_path):
    from shamaos import bounded_checkpoint as checkpoint

    producer = tmp_path / "producer"
    for name in (*checkpoint._EMITTER_FILES, "hardware/partition_placement.py"):
        target = producer / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((checkpoint.PACKAGE / name).read_bytes())
    expected = checkpoint.emitter_source_pins()
    assert checkpoint.emitter_source_pins(producer) == expected
    with (producer / "hardware/partition_placement.py").open("a") as stream:
        stream.write("\ndef unrelated_planning_helper():\n    return 1\n")
    assert checkpoint.emitter_source_pins(producer) == expected
    with (producer / "hardware/memory.py").open("a") as stream:
        stream.write('\nSUPPORT = BlockState.of("minecraft:glass")\n')
    assert checkpoint.emitter_source_pins(producer) != expected
    actual = checkpoint.emitter_source_pins(producer)
    with pytest.raises(ValueError, match="recorded source"):
        checkpoint.verify_producer(expected, producer)
    with pytest.raises(ValueError, match="unreviewed"):
        checkpoint.verify_producer(actual, producer)
    with pytest.raises(ValueError, match="current emission"):
        checkpoint.verify_producer(actual)


def test_frozen_producer_and_reader_both_remain_pinned(separate_checkpoint_inputs, tmp_path, monkeypatch):
    from shamaos import bounded_checkpoint as checkpoint

    original, inputs = separate_checkpoint_inputs
    producer = tmp_path / "frozen"
    for name in (*checkpoint._EMITTER_FILES, "hardware/partition_placement.py"):
        target = producer / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((checkpoint.PACKAGE / name).read_bytes())
    model = producer / "model.py"
    model.write_text(model.read_text() + "\n# frozen fixture\n")
    expected = checkpoint.emitter_source_pins(producer)
    current = checkpoint.emitter_source_pins()
    monkeypatch.setattr(checkpoint, "_REVIEWED_PRODUCERS", {checkpoint._emitter_digest(expected)})
    monkeypatch.setattr(checkpoint, "_REVIEWED_READER", checkpoint._emitter_digest(current))
    with monkeypatch.context() as edited:
        edited.setattr(checkpoint, "_REVIEWED_READER", "0"*64)
        with pytest.raises(ValueError, match="unreviewed"):
            checkpoint.verify_producer(expected, producer)
    # A reviewed file set cannot authorize changes in the placement classes.
    path = producer / "hardware/partition_placement.py"
    saved = path.read_bytes()
    path.write_bytes(saved + b"\nclass PlacementError(Exception): pass\n")
    with pytest.raises(ValueError, match="unreviewed"):
        checkpoint.verify_producer(checkpoint.emitter_source_pins(producer), producer)
    path.write_bytes(saved)
    monkeypatch.setattr(checkpoint, "_LARGE_GEOMETRY_BYTES", 1)
    inputs.update(emitter_source_sha256=expected, producer_package=producer)
    component = checkpoint.seal_placement(**inputs)
    assert list(component.iter_placements()) == list(original.iter_placements())
    model.write_text(model.read_text() + "\n# modified\n")
    with pytest.raises(ValueError, match="pinned component"):
        component.audit()


def test_checkpoint_components_keep_preflight_and_global_emission_gates(checkpoint_component, bounded_prepared, monkeypatch, tmp_path):
    from shamaos import bounded_system

    component, _, _ = checkpoint_component
    original = bounded_prepared[0]
    prepared = _bind_checkpoint_component(original, component)
    monkeypatch.setattr(bounded_system, "measure_logic",
        lambda *args, **kwargs: pytest.fail("union started after a proven disk rejection"))
    same, report = system_build.finalize_prepared_system(prepared, storage_report(1), temporary_parent=tmp_path)
    assert same is prepared
    assert report["generation_gate"] == "blocked-by-proven-disk-lower-bound"
    with pytest.raises(ValueError, match="measured whole-component keepout"):
        list(system_build.iter_interconnect(prepared))
    assert not list(tmp_path.rglob("level.dat"))


@pytest.mark.parametrize("half_period,should_pass", [(512, True), (20, False)])
def test_checkpoint_components_run_the_complete_saved_pipeline(checkpoint_component, bounded_prepared, tmp_path, half_period, should_pass):
    component, _, _ = checkpoint_component
    original, stations, _ = bounded_prepared
    prepared = _bind_checkpoint_component(original, component)
    measured, report = system_build.finalize_prepared_system(prepared, storage_report(), temporary_parent=tmp_path)
    assert report["bounded_logic_measurement_status"] == "exact-union-measured"
    assert report["whole_machine_exact_chunks"] is None
    assert report["complete_world_runtime_verified"] is False
    assert _literal_states(system_build.iter_logic(measured)) == _literal_states(system_build.iter_logic(original))
    saved = saved_bounded_system.__wrapped__((measured, report, stations, tmp_path))
    native = tmp_path / "native"
    native.mkdir()
    test_opt_in_complete_top_and_global_inputs_run_after_native_reopen(saved, native, half_period, should_pass)


def _bind_checkpoint_component(prepared, component, *, shell_mapped=None, shell_top=None):
    from shamaos.bounded_system import prepare_bounded_logic

    shell = prepared.logic.shell
    logic = prepare_bounded_logic(shell_mapped or shell.source["path"], shell_top=shell_top or shell.source["top"],
        partitions={"u_pipeline": component}, shell_origin=shell.physical.origin,
        branch_y=shell.physical.routing_branch_y, trunk_y=shell.physical.routing_trunk_y,
        maximum_y=shell.maximum_y, track_base_z=shell.track_base_z)
    return replace(prepared, logic=logic)


@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_checkpoint_publication_syncs_file_before_replace_without_unsupported_directory_handle(tmp_path, monkeypatch, platform):
    import os
    import pickle
    from types import SimpleNamespace
    from shamaos import bounded_checkpoint as checkpoint

    target = tmp_path / "component.pickle"
    target.write_bytes(b"previous cache")
    events, directory_handle = [], object()
    def open_directory(path, flags):
        assert path == target.parent and flags == os.O_RDONLY
        if platform == "win32":
            raise PermissionError("Windows does not expose this directory handle through os.open")
        # Exercise the POSIX branch without requiring a POSIX host kernel.
        return directory_handle
    def sync(descriptor):
        events.append("directory sync" if descriptor is directory_handle else "file sync")
        if descriptor is not directory_handle:
            os.fsync(descriptor)
    def close_directory(descriptor):
        assert descriptor is directory_handle
        events.append("directory close")
    def publish(source, destination):
        events.append("replace")
        os.replace(source, destination)
    monkeypatch.setattr(checkpoint, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(checkpoint, "os", SimpleNamespace(
        fsync=sync, replace=publish, open=open_directory, close=close_directory, O_RDONLY=os.O_RDONLY))
    checkpoint.publish_pickle(target, {"payload": [1, 2, 3]})
    assert pickle.loads(target.read_bytes()) == {"payload": [1, 2, 3]}
    assert events[:2] == ["file sync", "replace"]
    assert ("directory sync" in events) == (platform != "win32")
    assert ("directory close" in events) == (platform != "win32")
    assert not target.with_suffix(".pickle.partial").exists()


@pytest.fixture
def separate_checkpoint_inputs(bounded_prepared, tmp_path):
    import pickle
    from shamaos import bounded_checkpoint as checkpoint

    original = dict(bounded_prepared[0].logic.partitions)["u_pipeline"]
    mapped = tmp_path / "relocated-mapped.json"
    mapped.write_bytes(Path(original.graph.source["path"]).read_bytes())
    graph, plan = deepcopy((original.graph, original.plan))
    # The retained producer directory need not survive. Content is the pin.
    graph.source["path"] = plan["source"]["path"] = str(tmp_path / "absent-producer/mapped.json")
    bundle = tmp_path / "graph-plan.pickle"
    bundle.write_bytes(pickle.dumps((graph, plan), protocol=5))
    artifact = tmp_path / "placement.pickle"
    artifact.write_bytes(pickle.dumps(original.placed, protocol=5))
    return original, dict(artifact=artifact, expected_sha256=checkpoint.sha(artifact),
        mapped=mapped, mapped_sha256=checkpoint.sha(mapped), graph_plan=bundle,
        graph_plan_sha256=checkpoint.sha(bundle), top="pipeline", surface_y=original.surface_y,
        maximum_y=original.maximum_y, emitter_source_sha256=checkpoint.emitter_source_pins(),
        cache=tmp_path / "separate-sealed")


def test_separate_checkpoint_preserves_relocated_map_geometry_and_original_ports(separate_checkpoint_inputs):
    from shamaos import bounded_checkpoint as checkpoint

    original, inputs = separate_checkpoint_inputs
    component = checkpoint.seal_placement(**inputs)
    assert component.top == "pipeline"
    assert component.input_ports == original.input_ports
    assert component.output_ports == original.output_ports
    assert len(component.output_ports["q"]) == 2
    assert dict(component.cell_types) == original.cell_types
    assert component.native_cell_counts()["cells"] == 3
    assert component.input_clock_loads() == original.input_clock_loads()
    assert component.routing_interfaces() == original.routing_interfaces()
    assert list(component.iter_placements()) == list(original.iter_placements())
    assert component.manifest()["original_mapped_source"]["path"] == str(inputs["mapped"])
    assert component.manifest()["complete_machine_runtime_verified"] is False
    assert not any(hasattr(component, name) for name in ("graph", "plan", "placed"))
    assert component._proof.graph_ref() is None


def test_separate_checkpoint_releases_cached_graph_before_actual_map_and_placement(
        separate_checkpoint_inputs, monkeypatch):
    import weakref
    from shamaos import bounded_checkpoint as checkpoint, placement_restart

    _, inputs = separate_checkpoint_inputs
    cached, fresh, loaded = [], [], []
    load, read = placement_restart._read, checkpoint.Graph.read
    def observe_load(path, digest, reader):
        value = load(path, digest, reader)
        loaded.append(Path(path))
        if Path(path) == inputs["graph_plan"]:
            assert reader is placement_restart._PlanReader
            cached.append(weakref.ref(value[0]))
        else:
            assert reader is checkpoint.GeometryReader
            assert cached[0]() is None
            assert len(fresh) == 1 and fresh[0]() is not None
        return value
    def observe_read(cls, path, top):
        assert cached[0]() is None
        graph = read(path, top)
        fresh.append(weakref.ref(graph))
        return graph
    monkeypatch.setattr(placement_restart, "_read", observe_load)
    monkeypatch.setattr(checkpoint.Graph, "read", classmethod(observe_read))
    component = checkpoint.seal_placement(**inputs)
    assert loaded == [inputs["graph_plan"], inputs["artifact"]]
    assert cached[0]() is None and fresh[0]() is None
    assert component._proof.graph_ref() is None


@pytest.mark.parametrize("pin", ["expected_sha256", "mapped_sha256", "graph_plan_sha256"])
def test_separate_checkpoint_checks_every_input_pin_before_pickle_decode(
        separate_checkpoint_inputs, monkeypatch, pin):
    from shamaos import bounded_checkpoint as checkpoint

    _, inputs = separate_checkpoint_inputs
    inputs[pin] = "0" * 64
    monkeypatch.setattr(checkpoint.pickle, "load", lambda stream: pytest.fail("unchecked pickle decoded"))
    with pytest.raises(ValueError, match="pinned component file/source changed"):
        checkpoint.seal_placement(**inputs)


@pytest.mark.parametrize("missing", ["graph_plan", "graph_plan_sha256"])
def test_separate_checkpoint_requires_paired_bundle_pins(separate_checkpoint_inputs, monkeypatch, missing):
    from shamaos import bounded_checkpoint as checkpoint

    _, inputs = separate_checkpoint_inputs
    inputs[missing] = None
    monkeypatch.setattr(checkpoint.pickle, "load", lambda stream: pytest.fail("unpinned bundle decoded"))
    with pytest.raises(ValueError, match="graph.plan.*pin|pinned graph.plan"):
        checkpoint.seal_placement(**inputs)


@pytest.mark.parametrize("fault", ["wrong-top", "missing-top", "height", "surface", "boolean-envelope",
                                   "wrong-bundle", "wrong-placement", "summary-plan", "incomplete-plan",
                                   "wrong-plan-map-hash"])
def test_separate_checkpoint_rejects_wrong_identity_payload_plan_and_envelope(separate_checkpoint_inputs, fault):
    import pickle
    from shamaos import bounded_checkpoint as checkpoint

    original, inputs = separate_checkpoint_inputs
    if fault == "wrong-top":
        inputs["top"] = "another_top"
    elif fault == "missing-top":
        inputs["top"] = ""
    elif fault == "height":
        inputs["maximum_y"] = 320
    elif fault == "surface":
        inputs["surface_y"] = original.bounds.min.y
    elif fault == "boolean-envelope":
        inputs["surface_y"] = False
    elif fault == "wrong-placement":
        inputs["artifact"].write_bytes(pickle.dumps({"accepted": True, "placed": original.placed}, protocol=5))
        inputs["expected_sha256"] = checkpoint.sha(inputs["artifact"])
    else:
        graph, plan = deepcopy((original.graph, original.plan))
        if fault == "wrong-bundle":
            value = original
        elif fault == "summary-plan":
            value = (graph, {"summary": plan["summary"]})
        elif fault == "wrong-plan-map-hash":
            plan["source"]["container_sha256"] = "0" * 64
            value = (graph, plan)
        else:
            plan["signals"].pop()
            value = (graph, plan)
        inputs["graph_plan"].write_bytes(pickle.dumps(value, protocol=5))
        inputs["graph_plan_sha256"] = checkpoint.sha(inputs["graph_plan"])
    with pytest.raises(ValueError):
        checkpoint.seal_placement(**inputs)


@pytest.mark.parametrize("fault", ["missing-cell", "missing-port", "missing-clock-matching"])
def test_separate_checkpoint_freshly_audits_complete_placement(separate_checkpoint_inputs, fault):
    import pickle
    from shamaos import bounded_checkpoint as checkpoint

    original, inputs = separate_checkpoint_inputs
    placed = deepcopy(original.placed)
    if fault == "missing-cell":
        tile = next(tile for tile in placed.all_modules().values() if tile.physical.cell_types)
        name = next(iter(tile.physical.cell_types))
        del tile.physical.cell_types[name]
        del tile.physical.cell_origins[name]
    elif fault == "missing-port":
        placed.ports.pop(next(iter(placed.ports)))
    else:
        for tile in placed.all_modules().values():
            tile.overrides.clear(); tile.clock_delays.clear(); tile._balanced_positions.clear()
    inputs["artifact"].write_bytes(pickle.dumps(placed, protocol=5))
    inputs["expected_sha256"] = checkpoint.sha(inputs["artifact"])
    with pytest.raises(ValueError):
        checkpoint.seal_placement(**inputs)
    assert checkpoint.sha(inputs["artifact"]) == inputs["expected_sha256"]


def test_separate_checkpoint_does_not_trust_partial_cached_graph_claiming_full_map(
        separate_checkpoint_inputs, tmp_path):
    import pickle
    from shamaos import bounded_checkpoint as checkpoint
    from shamaos.hardware.partition_planner import Graph, build_plan
    from shamaos.hardware.bounded_facade import place_with_egress

    original, inputs = separate_checkpoint_inputs
    raw = json.loads(inputs["mapped"].read_text())
    del raw["modules"]["pipeline"]["ports"]["zero"]
    partial = tmp_path / "partial-map.json"
    partial.write_text(json.dumps(raw))
    graph = Graph.read(partial, "pipeline")
    plan = build_plan(graph, cell_budget=1, boundary_budget=8, domain_budget=5,
                      ports_at_root=True, facade=True)
    placed = place_with_egress(graph, plan, surface_y=original.surface_y,
        maximum_y=original.maximum_y, compact_routes=True)
    # This is a valid partial component. Forged source metadata alone must not
    # make it a complete implementation of the actual pinned original map.
    BoundedPartition(graph, plan, placed, original.surface_y, original.maximum_y).audit()
    graph.source = deepcopy(original.graph.source)
    plan["source"] = deepcopy(original.plan["source"])
    inputs["graph_plan"].write_bytes(pickle.dumps((graph, plan), protocol=5))
    inputs["graph_plan_sha256"] = checkpoint.sha(inputs["graph_plan"])
    inputs["artifact"].write_bytes(pickle.dumps(placed, protocol=5))
    inputs["expected_sha256"] = checkpoint.sha(inputs["artifact"])
    with pytest.raises(ValueError, match="original entity|original cell, port or constant"):
        checkpoint.seal_placement(**inputs)


def test_separate_checkpoint_keeps_serial_lease_and_geometry_projection(separate_checkpoint_inputs):
    from shamaos import bounded_checkpoint as checkpoint

    original, inputs = separate_checkpoint_inputs
    with checkpoint.serial_lease():
        with pytest.raises(ValueError, match="already active"):
            checkpoint.seal_placement(**inputs)
    component = checkpoint.seal_placement(**inputs)
    with component._proof.geometry.open("rb") as stream:
        tree = checkpoint.GeometryReader(stream).load()
    assert type(tree) is checkpoint.EgressCluster
    with pytest.raises(ValueError, match="non-geometry"):
        checkpoint.publish_pickle(inputs["cache"] / "forbidden-graph.pickle", original.graph,
                                  pickler=checkpoint.GeometryWriter)
    assert checkpoint.COUNTERS["active"] == 0


def test_separate_checkpoint_rejects_source_change_during_sealing(separate_checkpoint_inputs, tmp_path, monkeypatch):
    from shamaos import bounded_checkpoint as checkpoint

    _, inputs = separate_checkpoint_inputs
    source = tmp_path / "pinned-runtime-source.py"
    source.write_text("before")
    monkeypatch.setattr(checkpoint, "BOOT_SOURCES", {**checkpoint.BOOT_SOURCES, str(source): checkpoint.sha(source)})
    publish = checkpoint.publish_pickle
    def changed_source(*args, **kwargs):
        publish(*args, **kwargs)
        source.write_text("changed during projection")
    monkeypatch.setattr(checkpoint, "publish_pickle", changed_source)
    with pytest.raises(ValueError, match="pinned component file/source changed"):
        checkpoint.seal_placement(**inputs)
