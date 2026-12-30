"""Exercise the compact generation path using tiny mapped circuits, entirely in memory."""
import json
from pathlib import Path
import shutil
from types import SimpleNamespace
from contextlib import ExitStack

import pytest

from shamaos import cli, generator, machine_build as machine, system_build as system
from shamaos.bounded_system import planned_bounds
from shamaos.hardware.external_router import ExternalNet
from shamaos.hardware.interfaces import RoutingInterfaces
from shamaos.hardware.memory import DUST, SUPPORT
from shamaos.hardware.partition_placement import _literal_states
from shamaos.model import BuildPlan, Placement, Vec3
from shamaos.system_compaction import align_devices

ROOT = Path(__file__).resolve().parents[1]
CHILD = ROOT / "experiments/partition_placement/raised_exports/evidence/pipeline-mapped.json"
SHELL = ROOT / "experiments/system_bounded_integration/fixtures/pipeline-shell-mapped.json"


def _tiny(tmp_path, monkeypatch):
    calls = []
    tool = dict(path=str(CHILD), version="test mapping", sha256=machine.cp.sha(CHILD))
    monkeypatch.setattr(machine, "_tool", lambda path: tool)
    monkeypatch.setattr(system, "PARTITION_SPECS", (("u_pipeline", "pipeline"),))

    def synth(root, top, output, *, yosys):
        calls.append(top)
        output.write_bytes(CHILD.read_bytes())
    def shell(root, output, *, yosys, clock_mapped):
        calls.append("shell")
        data = json.loads(SHELL.read_text())
        data["modules"]["shama_soc"] = data["modules"].pop("pipeline_system")
        output.write_text(json.dumps(data))
    monkeypatch.setattr(system, "synthesize_partition", synth)
    monkeypatch.setattr(system, "synthesize_soc_shell", shell)
    return calls


def _logic(factory, tmp_path):
    return factory(root=ROOT, build=tmp_path, base_origin=Vec3(0, -56, 0), yosys="fixture",
                   minimum_build_y=-60, logic_backend="bounded", bounded_options=None)


def _tiny_devices(logic):
    stations = {name: Vec3(2400 + i*24, -59, 200) for i, name in enumerate(logic.input_ports)}
    nets = tuple(ExternalNet(name, stations[name], pins) for name, pins in logic.input_ports.items())
    keepouts = tuple(p for point in stations.values() for p in (
        Placement(point, DUST, "panel"), Placement(point.offset(dy=-1), SUPPORT, "panel")))
    access = dict.fromkeys(stations.values(), ("south",))
    prepared = system.PreparedSystem(logic, nets, Vec3(0, -60, 0), Vec3(4, -59, 5), {},
                                     RoutingInterfaces(access, keepouts, {}, (), -60))
    return prepared, stations, keepouts


def test_complete_reusable_map_place_connect_and_align(tmp_path, monkeypatch):
    calls = _tiny(tmp_path, monkeypatch)
    directory = tmp_path / "parts"
    events = []
    for iteration in range(2):
        with machine.machine_factory(directory, reserve_bytes=0,
                progress=lambda stage, **kwargs: events.append(stage)) as factory:
            logic = _logic(factory, tmp_path)
            assert calls == ["pipeline", "shell"]
            part = dict(logic.partitions)["u_pipeline"]
            assert part.bounds.min.y == -60
            assert part.input_clock_loads()[("clk", 0)][1] == 2
            assert part._proof.geometry.name.startswith("cluster-")
            assert not (part._proof.index.path.parent / "placements.pickle").exists()
            assert logic.shell.wiring.timing["registers"] >= 2
            wiring = logic.shell.wiring
            assert part.bounds.max.y + 14 <= wiring.tile.branch_y <= 301
            assert max(e.pos.y for e in logic.iter_placements()) == wiring.tile.trunk_y == wiring.tile.branch_y + 4
            if iteration:
                assert events.count("mapped-reuse") == 2
                assert events.count("plan") == 1
                continue
            prepared, stations, keepouts = _tiny_devices(logic)
            aligned = align_devices(prepared)
            before = sum(abs(n.source.x - n.sinks[0].x) for n in prepared.nets)
            after = sum(abs(n.source.x - n.sinks[0].x) for n in aligned.nets)
            assert after < before
            assert planned_bounds(aligned.logic).max.z < 200
            assert aligned.logic.shell.wiring.timing == logic.shell.wiring.timing
            boxes = BuildPlan()
            generator.bind_component_bounds(boxes, aligned.logic)
            actual = dict(aligned.logic.partitions)["u_pipeline"]
            assert boxes.components[0].box == actual.bounds
            assert boxes.components[0].metadata["native_cells"] == 3
            from shamaos.machine_timing import machine_timing, CORE_PERIOD
            timing = machine_timing(aligned)
            assert timing["components"]["u_pipeline"]["registers"] == 2
            assert timing["components"]["u_pipeline"]["period_ticks"] == CORE_PERIOD
            assert timing["components"]["u_pipeline"]["minimum_clock_period_ticks"] >= 24
            assert not timing["complete_machine_timing_verified"]
            assert not timing["runtime_verified"]
            assert json.loads(json.dumps(timing)) == timing
            # A missing timing analysis previously fell through because
            # setup_ok and hold_ok were both None instead of False.
            from copy import deepcopy
            original = actual.register_timing()
            for fault in ("missing", "cycle", "wrong-port", "dropped-register", "unresolved"):
                report = deepcopy(original)
                if fault == "missing":
                    report = None
                elif fault == "cycle":
                    report.update(complete=False, reason="combinational cycle",
                                  setup_ok=None, hold_ok=None, clock_period_ok=None)
                elif fault == "wrong-port":
                    report["domains"][0]["clock"]["port"] = "data_in"
                elif fault == "dropped-register":
                    report["domains"][0]["registers"] -= 1
                else:
                    report["clock_period_ok"] = None
                with monkeypatch.context() as patch:
                    patch.setattr(type(actual), "register_timing", lambda self: report)
                    with pytest.raises(ValueError, match="u_pipeline"):
                        machine_timing(aligned)
            for net in aligned.nets:
                assert net.source == stations[net.name]
                assert net.sinks == aligned.logic.input_ports[net.name]
            literal = _literal_states(iter([*aligned.logic.iter_placements(), *keepouts,
                                            *aligned.fabric_routes.iter_placements()]))
            assert min(p.y for p in literal) == -60
            assert max(p.y for p in literal) == 319
            from shamaos import physical_resources
            from shamaos.system_compaction import machine_footprint
            from shamaos.hardware.interfaces import iter_constant_high
            regular = {(p.pos.x // 16, p.pos.z // 16) for p in keepouts}
            def small_devices(geometry, *, footprints):
                footprints.update(controls=regular, panel=regular)
            monkeypatch.setattr(physical_resources, "regular_fabric_resources", small_devices)
            report = machine_footprint(aligned, object())
            chunks = {(p.x // 16, p.z // 16) for p in literal}
            chunks.update((p.pos.x // 16, p.pos.z // 16) for p in iter_constant_high(aligned.constant_high))
            assert report["computer"]["occupied_horizontal_chunks"] == len(chunks)
            assert sum(v["occupied_horizontal_chunks"] for v in report["components"].values()) > len(chunks)
            from shamaos.system_compaction import _paired_masks
            adjustment = Vec3(-7,0,-11)
            other = align_devices(aligned,adjustment=adjustment)
            both = _paired_masks(aligned.logic,other.logic,adjustment)
            assert machine_footprint(aligned,object(),component_masks=both[0])==report
            assert machine_footprint(other,object(),component_masks=both[1])==machine_footprint(other,object())
            other_states = _literal_states(iter([*other.logic.iter_placements(),*keepouts,
                                               *other.fabric_routes.iter_placements()]))
            other_chunks = {(p.x//16,p.z//16) for p in other_states}
            other_chunks.update((p.pos.x//16,p.pos.z//16) for p in iter_constant_high(other.constant_high))
            assert machine_footprint(other,object())["computer"]["occupied_horizontal_chunks"]==len(other_chunks)
            # A 16-block interval happens to straddle a chunk boundary.
            # Seven blocks can be reclaimed here without sharing a chunk.
            from shamaos.system_compaction import _alignment_masks
            closer = Vec3(0,0,aligned.metadata["device_approach_slack"])
            near = align_devices(aligned,adjustment=closer)
            assert near.metadata["device_clearance_blocks"] == 9
            assert planned_bounds(near.logic).max.z // 16 < 200 // 16
            assert near.metadata["external_wiring"]["emitted_route_placements"] < (
                aligned.metadata["external_wiring"]["emitted_route_placements"])
            with pytest.raises(ValueError, match="clearance"):
                align_devices(aligned,adjustment=closer.offset(dz=1))
            positions = [(other.logic,adjustment), (near.logic,closer)]
            projected = _alignment_masks(aligned.logic,positions)
            for moved, masks in zip((aligned,other,near),projected,strict=True):
                assert machine_footprint(moved,object(),component_masks=masks) == machine_footprint(moved,object())
            states = _literal_states(iter([*near.logic.iter_placements(),*keepouts,
                                           *near.fabric_routes.iter_placements()]))
            assert all(p.y > -61 for p in states)
            assert not list(tmp_path.rglob("level.dat"))
        assert not list(directory.glob(".indexes-*"))
    assert not list(directory.glob(".indexes-*"))


def test_compact_generator_stops_unsafe_runs_before_streaming_the_checked_wires(tmp_path, monkeypatch):
    """Exercise the generation orchestration with a tiny circuit and an in-memory sink."""
    from shamaos import machine_timing, physical_resources
    from shamaos.hardware.interfaces import iter_constant_high
    from shamaos.worldio import WorldWriteError

    _tiny(tmp_path, monkeypatch)
    config = generator.load_config(ROOT / "configs/default.toml")
    cli._use_compact_geometry(config)
    build, target = tmp_path / "reports", tmp_path / "no-world"
    config["generator"]["build_dir"] = str(build)
    received = []
    with machine.machine_factory(tmp_path / "parts", reserve_bytes=0) as factory:
        initial, _, panel = _tiny_devices(_logic(factory, tmp_path))
        connected = align_devices(initial)
        regular = {(p.pos.x // 16, p.pos.z // 16) for p in panel}
        monkeypatch.setattr(physical_resources, "regular_fabric_resources",
                            lambda geometry, *, footprints: footprints.update(panel=regular))
        monkeypatch.setattr(generator, "generation_preflight", lambda *a, **k: dict(
            capacity_contract={"status": "passed"}, storage_minimum_fits_available_disk=True,
            available_disk_bytes=10**10, storage_chunks=len(regular), minimum_storage_region_bytes=4096))
        monkeypatch.setattr(system, "prepare_system", lambda *a, **k: connected)
        monkeypatch.setattr(generator, "physical_sections", lambda c: (
            SimpleNamespace(name="panel", factory=lambda: iter(panel)),))
        monkeypatch.setattr(system, "iter_system_infrastructure",
                            lambda c, p: iter_constant_high(p.constant_high))

        def consume(path, stages, **kwargs):
            assert path == target and not target.exists()
            streams = {name: list(items) for name, items in stages}
            assert list(streams) == ["panel", "system-infrastructure", "synthesized-soc", "system-interconnect",
                                     "component-casings"]
            assert all(streams.values())
            counts = {name: len(items) for name, items in streams.items()}
            states = _literal_states(p for items in streams.values() for p in items)
            assert min(p.y for p in states) == -60 and max(p.y for p in states) == 319
            received.append({(p.x // 16, p.z // 16) for p in states})
            return sum(counts.values()), counts, {"status": "not-run"}

        monkeypatch.setattr(generator, "write_placement_stages", consume)
        with monkeypatch.context() as patch:
            patch.setattr(system, "finalize_prepared_system",
                          lambda *a, **k: pytest.fail("route-only started a block union"))
            no_save = {**config, "generator": {**config["generator"], "route_only": True}}
            result = generator._generate_machine(target, no_save, BuildPlan(), logic_factory=factory)
            assert not result.system_metadata["world_written"]
            assert result.system_metadata["wired_timing"]["static_violations"] == []
            assert result.system_metadata["wired_footprint"]["computer"]["occupied_horizontal_chunks"] > 0
            assert not received and not target.exists() and not result.written_blocks
            assert not result.stage_counts and result.world_validation == {"status": "not-run"}
            assert (build / "wired-footprint.json").is_file() and (build / "wired-timing.json").is_file()
        with monkeypatch.context() as patch:
            timing = machine_timing.machine_timing
            patch.setattr(machine_timing, "machine_timing", lambda *a, **k:
                          dict(timing(*a, **k), static_violations=["u_pipeline"]))
            with pytest.raises(WorldWriteError, match="unsafe routed timing in u_pipeline"):
                generator._generate_machine(target, config, BuildPlan())
            assert not received
        with monkeypatch.context() as patch:
            patch.setattr(generator.shutil, "disk_usage", lambda path: SimpleNamespace(free=1))
            with pytest.raises(WorldWriteError, match="insufficient disk"):
                generator._generate_machine(target, config, BuildPlan())
            assert not received
        result = generator._generate_machine(target, config, BuildPlan())
        assert len(received) == 1
        data = result.system_metadata
        assert data["casings"]["added_blocks"] == data["stage_counts"]["component-casings"] > 0
        assert data["wired_footprint"]["computer"]["occupied_horizontal_chunks"] == len(received[0])
        assert data["mapped_resource_preflight"]["bounded_logic_measurement_status"] == "exact-union-measured"
        assert data["runtime_validation"] == {"status": "not-run"}
        assert data["written_blocks"] == sum(data["stage_counts"].values())
        json.dumps(data, sort_keys=True, allow_nan=False)
        assert not target.exists()


def test_compact_generation_refuses_changed_cached_rtl_map(tmp_path, monkeypatch):
    _tiny(tmp_path, monkeypatch)
    with machine.machine_factory(tmp_path, reserve_bytes=0) as factory:
        _logic(factory, tmp_path)
    path, = tmp_path.glob("maps/*/partition-u_pipeline-pipeline.json")
    path.write_bytes(path.read_bytes() + b" ")
    with machine.machine_factory(tmp_path, reserve_bytes=0) as factory:
        with pytest.raises(ValueError, match="pinned component"):
            _logic(factory, tmp_path)


def test_routing_failure_keeps_all_native_pins_under_ordinary_spacing(tmp_path, monkeypatch):
    place = machine.place_component
    attempts = []
    def reject_compact(*args, **kwargs):
        attempts.append(kwargs["port_budget"])
        if len(attempts) <= 2:
            raise machine.PlacementError("blocked parent")
        return place(*args, **kwargs)
    monkeypatch.setattr(machine, "place_component", reject_compact)
    with ExitStack() as stack:
        p = machine._place_one("u_cpu", "pipeline", CHILD, tmp_path/"work", tmp_path/"scratch",
            stack, surface=-61, roof=287, reserve=0, progress=lambda *a, **kw: None)
        assert attempts == [120, 120, 64]
        assert p.native_cell_counts()["cells"] == 3
        assert p.input_clock_loads()[("clk", 0)][1] == 2


@pytest.mark.parametrize("name,fault", [("u_cpu", "hold"), ("u_ram", "missing"), ("u_ram", "all")])
def test_unsafe_component_timing_cannot_win_compaction(name, fault, tmp_path, monkeypatch):
    seal = machine.cp.seal_placement
    trials = []

    def with_fault(**kwargs):
        candidate = seal(**kwargs)
        trials.append(candidate)
        if fault == "all" or len(trials) == 1:
            report = candidate.register_timing()
            if fault == "missing":
                report.update(complete=False, reason="untimed operator", setup_ok=None, hold_ok=None)
            else:
                report.update(hold_ok=False, status="violation")
            return SimpleNamespace(register_timing=lambda: report, close=candidate.close,
                                   add_footprint=candidate.add_footprint,
                                   circuit_blocks=candidate.circuit_blocks)
        return candidate

    monkeypatch.setattr(machine.cp, "seal_placement", with_fault)
    rejected = []
    def record(stage, **fields):
        if stage == "layout-rejected":
            rejected.append(fields["layout"])
    with ExitStack() as stack:
        def place():
            return machine._place_one(name, "pipeline", CHILD, tmp_path / "work", tmp_path / "scratch",
                                      stack, surface=-61, roof=287, reserve=0, progress=record)
        if fault == "all":
            with pytest.raises(machine.PlacementError, match="u_ram"):
                place()
            assert rejected == ["original", "stack", "dense", "compact"]
        else:
            result = place()
            assert rejected == ["dense" if name == "u_cpu" else "original"]
            assert any(result is candidate for candidate in trials[1:])
            assert all(c._proof.index.connection is None for c in trials if c is not result)
            assert result.input_clock_loads()[("clk", 0)][1] == 2
        assert trials[0]._proof.index.connection is None


@pytest.mark.parametrize("name", ["u_cache", "u_ram", "u_flash", "u_vram"])
def test_controller_keeps_the_smallest_valid_layout_and_reuses_it(name, tmp_path):
    selected = []
    for iteration in range(2):
        with ExitStack() as stack:
            working = tmp_path / "choices"
            part = machine._place_one(name, "pipeline", CHILD, working, tmp_path / str(iteration),
                stack, surface=-61, roof=287, reserve=0,
                progress=lambda stage, **fields: selected.append(fields["layout"]) if stage == "selected" else None)
            record = json.loads((working / name / "selection.json").read_text())
            assert set(record["candidates"]) == {"dense", "compact", "original", "stack"}
            selected_row = record["candidates"][record["selected"]]
            assert selected_row["circuit_blocks"] == part.circuit_blocks
            assert selected_row["occupied_horizontal_chunks"] == min(
                row["occupied_horizontal_chunks"] for row in record["candidates"].values())
            assert part.input_clock_loads()[("clk", 0)][1] == 2
    assert len(selected) == 2 and selected[0] == selected[1]


def test_input_layout_allows_only_mailboxes_with_a_reachable_divider():
    from shamaos.input_schedule import InputSchedule
    from shamaos.machine_timing import component_timing_problem
    slowest = InputSchedule(15)
    required = {"clk": slowest.capture, "queue_clk": slowest.queue}
    detail = dict(controls_ok=True, hold_ok=True, minimum_period_ticks=required)
    provisional = dict(complete=False, setup_ok=False, clock_period_ok=False, mailboxes=detail)
    assert component_timing_problem("u_input_capture", provisional) is None
    for key in required:
        required[key] += 1
        assert component_timing_problem("u_input_capture", provisional)
        required[key] -= 1
    detail["controls_ok"] = False
    assert component_timing_problem("u_input_capture", provisional)
    assert component_timing_problem("u_gpu", provisional)


def test_generate_defaults_to_compact_command_and_keeps_flat_override(monkeypatch, tmp_path):
    observed = []
    def write(path, cfg, plan):
        observed.append(cfg["generator"])
        return SimpleNamespace(world_validation=dict(status="passed"), written_blocks=0,
                               stage_counts={}, system_metadata={})
    monkeypatch.setattr(cli, "build_plan", lambda cfg: object())
    monkeypatch.setattr(cli, "manifest", lambda cfg, plan: {})
    monkeypatch.setattr(cli, "write_available_placements", write)
    args = ["generate", "--world", str(tmp_path / "world"), "--manifest", str(tmp_path / "out.json")]
    assert cli.main(args) == 0
    assert observed[-1]["logic_backend"] == "bounded"
    assert observed[-1]["profile"] == "balanced"
    assert observed[-1]["compact_regular_layout"] and observed[-1]["validate_after_write"]
    assert observed[-1]["checkpoint_dir"] == "build/physical/checkpoints"
    assert cli.main(args + ["--logic-backend", "flat"]) == 0
    assert observed[-1]["logic_backend"] == "flat" and "checkpoint_dir" not in observed[-1]
    assert observed[-1]["profile"] == "reference"
    assert cli.main(args + ["--checkpoint-dir", "other drive", "--yosys", "my yosys"]) == 0
    assert observed[-1]["checkpoint_dir"] == "other drive"
    assert observed[-1]["yosys"] == "my yosys"
    assert not (tmp_path / "world").exists()


def test_component_cache_must_be_outside_the_world(tmp_path):
    config = dict(generator=dict(checkpoint_dir=str(tmp_path / "world" / "data"), logic_backend="bounded"))
    with pytest.raises(generator.WorldWriteError, match="separate directories"):
        generator.write_available_placements(tmp_path / "world", config, None)
    assert not (tmp_path / "world").exists()


def test_route_only_cli_has_its_own_report_and_never_targets_the_save(tmp_path, monkeypatch):
    destination = tmp_path / "save"
    report = tmp_path / "routed.json"
    args = ["generate", "--world", str(destination), "--route-only"]
    with pytest.raises(SystemExit):
        cli.main(args + ["--check-only"])
    with pytest.raises(ValueError, match="compact generator"):
        cli.main(args + ["--logic-backend", "flat"])
    with pytest.raises(ValueError, match="outside"):
        cli.main(args + ["--manifest", str(destination / "manifest.json")])
    def route(path, config, plan):
        assert config["generator"]["route_only"]
        return generator.GenerationResult(0, {"world_written": False}, {}, {"status": "not-run"})
    monkeypatch.setattr(cli, "write_available_placements", route)
    monkeypatch.setattr(cli, "build_plan", lambda cfg: object())
    monkeypatch.setattr(cli, "manifest", lambda cfg, plan: {})
    assert cli.main(args + ["--manifest", str(report)]) == 0
    data = json.loads(report.read_text())
    assert data["physical_generation_status"] == "routed-static-checks-only"
    assert data["world_written"] is False and data["written_placements"] == 0
    assert not destination.exists()


@pytest.mark.parametrize("free,expected", [(8 << 30, 0), ((8 << 30)-1, 1)])
def test_check_only_is_read_only_and_uses_the_real_firmware_contract(tmp_path, monkeypatch, capsys, free, expected):
    monkeypatch.setattr(machine.shutil, "disk_usage", lambda path: SimpleNamespace(free=free))
    monkeypatch.setattr(machine, "_tool", lambda command: {"version": "Yosys 0.33","path":"pinned"})
    monkeypatch.setattr(machine, "_check_rtl", lambda root,command,*,balanced=False:
                        12 if command=="pinned" and balanced else 0)
    def forbidden(*args, **kw):
        pytest.fail("check-only started a build or touched the destination")
    monkeypatch.setattr(cli, "build_plan", forbidden)
    monkeypatch.setattr(cli, "write_available_placements", forbidden)
    monkeypatch.setattr(system, "synthesize_partition", forbidden)
    assert cli.main(["generate", "--check-only", "--world", str(tmp_path / "save"),
                     "--build-dir", str(tmp_path / "intermediate")]) == expected
    report = json.loads(capsys.readouterr().out)
    assert report["checkpoint_reserve_bytes"] == 8 << 30
    assert report["checkpoint_reserve_met"] == (expected == 0)
    assert report["checkpoint_shortfall_bytes"] == (8 << 30)-free
    assert ("checkpoint_advice" in report) == bool(expected)
    assert len(report["direct_components"]) == 9 and report["firmware_apps"] == 9
    assert report["parsed_compact_units"] == 12 and report["private_bytes"] == 6144
    assert report["profile"] == report["architecture"] == "balanced"
    assert report["supervisor_file"] == "os.sys" and 0 < report["supervisor_bytes"] < 65536
    assert report["stack_depth_each"] == report["gpu_commands"] == 256
    assert (report["minimum_block_y"], report["maximum_block_y"]) == (-60, 319)
    assert report["physical_bytes"] == {"ram":131072, "vram":32768, "flash":262144, "cache":8192}
    assert not report["world_written"] and not report["geometry_generated"]
    assert not list(tmp_path.iterdir())


def test_compact_preflight_refuses_a_foreign_level_before_synthesis(tmp_path, monkeypatch):
    from shamaos.worldio import WorldWriteError

    # Issue #1 used a superflat save created by the game. Check the ownership
    # boundary with a sentinel alone, without opening or generating a world.
    target = tmp_path / "Minecraft saves" / "ShamaOS"
    target.mkdir(parents=True)
    level = target / "level.dat"
    level.write_bytes(b"untouched")
    config = generator.load_config("configs/default.toml")
    cli._use_compact_geometry(config)
    config["generator"]["checkpoint_dir"] = str(tmp_path / "checkpoints")
    monkeypatch.setattr(machine, "_tool", lambda *_: pytest.fail("started synthesis tools"))
    with pytest.raises(WorldWriteError, match="empty destination or a closed ShamaOS-generated save"):
        machine.check_inputs(config, target)
    assert list(target.iterdir()) == [level] and level.read_bytes() == b"untouched"
    assert not (tmp_path / "checkpoints").exists()


def test_compact_plan_defers_unmeasured_logic_instead_of_claiming_empty_reservations(tmp_path):
    destination = tmp_path / "plan.json"
    assert cli.main(["plan", "--manifest", str(destination)]) == 0
    report = json.loads(destination.read_text())
    assert report["pending_logic"] == [name for name, _ in system.PARTITION_SPECS]
    from shamaos.flash_os import supervisor_manifest
    from shamaos.os_image import build_default_os_image
    installed = build_default_os_image()
    assert report["boot"]["cache_boot_bytes"] == 0
    assert report["boot"]["supervisor"] == supervisor_manifest(installed)
    inventory = report["pending_logic"] + report["pending_internal_hardware"]
    assert len(inventory) == len(set(inventory)) == 18
    assert not set(inventory) & {"u_fs", "u_services", "u_kernel", "u_asm", "u_asm_hash", "u_asm_value"}
    assert not any(row["kind"] == "synthesized-logic" for row in report["components"])
    assert report["capacity_contract"]["status"] == "passed"
    assert not list(tmp_path.rglob("level.dat"))


def test_direct_venv_command_resolves_matching_local_tool(monkeypatch, tmp_path):
    bin_dir = tmp_path / "Scripts"
    monkeypatch.setattr(machine.sys, "executable", str(bin_dir / "python"))
    monkeypatch.setattr(machine.sys, "prefix", str(tmp_path))
    requested = []
    def which(cmd, path=None):
        requested.append((cmd, path))
        return str(CHILD) if path == str(bin_dir) or cmd == str(CHILD) else None
    monkeypatch.setattr(shutil, "which", which)
    monkeypatch.setattr(machine.subprocess, "run", lambda *a, **kw: SimpleNamespace(stdout="Yosys 0.33 (pinned)"))
    assert machine._tool("yosys")["sha256"] == machine.cp.sha(CHILD)
    assert requested[0] == ("yosys", str(bin_dir))
    with pytest.raises(ValueError, match="Yosys is missing"):
        machine._tool("explicitly-missing")


def test_fixed_footprint_and_final_projection_share_the_real_devices(tmp_path, monkeypatch, capsys):
    from shamaos import physical_resources
    from shamaos.system_compaction import machine_footprint
    from shamaos.hardware.local_router import LocalTile
    from shamaos.synthesis import PhysicalNetlist

    def forbidden(*args,**kwargs):
        pytest.fail("chunk summary ran synthesis, placement or a world writer")
    monkeypatch.setattr(system, "synthesize_partition", forbidden)
    monkeypatch.setattr(cli, "write_available_placements", forbidden)
    target = tmp_path / "summary.json"
    assert cli.main(["plan","--chunks","--manifest",str(target)]) == 0
    printed = capsys.readouterr().out
    assert "Device union" in printed and "Fixed devices only" in printed
    result = json.loads(target.read_bytes())
    if "connected_measurement" in result:
        measured = result["connected_measurement"]
        assert result["pending_logic"] == result["pending_internal_hardware"] == []
        assert all(n in measured["layers"] for n in (*system.PRIVATE_BANKS["u_cpu"],*system.PRIVATE_BANKS["u_gpu"]))
        assert "Connected circuit measurements" in printed and "needs at least" not in printed
    else:
        assert len(result["pending_internal_hardware"]) == 9
    assert not {"u_asm_hash","u_asm_value"}.intersection(result["pending_internal_hardware"])
    floor = result["machine_lower_bound"]
    assert not floor["measured_complete_machine"] and floor["clock_control"]["checked_alignments"] == 256
    assert result["planning_profile"]["profile"]=="balanced" and result["planning_profile"]["staggered"]
    narrow = result.get("connected_measurement",{}).get("narrow_clock",False)
    assert floor["minimum_chunk_width"] == (480 if narrow else 1275) and floor["minimum_chunk_depth"] == 243
    assert floor["minimum_chunk_depth"] == (floor["clock_control"]["minimum_chunk_depth"] +
                                             result["fixed_footprint"]["devices"]["chunk_depth"])
    assert floor["minimum_occupied_chunks"] == (33_882 if narrow else 39_719)
    assert floor["minimum_occupied_chunks"] == (floor["clock_control"]["least_stored_chunks"] +
                                                  result["fixed_footprint"]["devices"]["occupied_horizontal_chunks"])
    report = result["fixed_footprint"]
    assert report["computer"] is None and len(report["components"]) == 8
    cfg = generator.load_config("configs/default.toml")
    cli._planning_geometry(cfg)
    geometry = generator.geometry_from_config(cfg)
    original = {}
    resources = physical_resources.regular_fabric_resources(geometry, footprints=original)
    union = set().union(*original.values())
    assert report["devices"]["occupied_horizontal_chunks"] == len(union) == resources["regular_fabric_union_chunks"]
    assert len(union) < sum(map(len,original.values()))
    for name, points in original.items():
        xs,zs = zip(*points)
        assert report["components"][name]["chunk_width"] == max(xs)-min(xs)+1
        assert report["components"][name]["chunk_depth"] == max(zs)-min(zs)+1
    # A cache hit must still populate a new caller's own dictionary.
    original.clear()
    resources["memory_local_controls"].clear()
    physical = PhysicalNetlist("empty",Vec3(0,-60,0),{},{},{},{},(),())
    shell = SimpleNamespace(wiring=SimpleNamespace(tile=LocalTile(physical,{},{},0,301,305)))
    logic = SimpleNamespace(shell=shell, partitions=())
    noop = SimpleNamespace(add_footprint=lambda fp:None)
    outside = Vec3(-5000,-59,-5000)
    final = machine_footprint(SimpleNamespace(logic=logic,fabric_routes=noop,constant_high=outside),geometry)
    assert final["computer"]["occupied_horizontal_chunks"] == len(union)+1
    assert all(final["components"][k] == v for k,v in report["components"].items())
    assert len(physical_resources.regular_fabric_resources(geometry)["memory_local_controls"]) == 4
    assert not list(tmp_path.rglob("level.dat"))


@pytest.mark.parametrize("section,field,value", [
    ("cpu","general_registers",8), ("cpu","instruction_bits",16), ("cpu","data_stack_depth",128),
    ("memory","bank_words",2048), ("memory","bank_word_bits",16), ("memory","row_decoder","onehot"),
    ("generator","physical_cache",False), ("gpu","command_queue_entries",128),
    ("display","double_buffer",False), ("os","boot_from_flash",False),
    ("os","confirm_destructive_actions",0)])
def test_preflight_catches_incompatible_settings_before_mapping(section,field,value):
    config = generator.load_config("configs/default.toml")
    machine._check_machine_options(config)
    config[section][field] = value
    with pytest.raises(ValueError,match=field):
        machine._check_machine_options(config)


def test_preflight_only_parses_compact_source_without_elaboration(monkeypatch):
    def read(command,**options):
        assert command[:3] == ["yosys-checked","-Qq","-p"]
        read, = command[3].split(";")
        assert read.startswith("read_verilog -sv -defer -I rtl ")
        assert "shama_flash_machine.svh" in read and "shama_compact_display.svh" in read
        assert "shama_flash_memory.svh" in read and "shama_compact_input.svh" in read
        return SimpleNamespace(returncode=1,stderr="bad declaration")
    monkeypatch.setattr(machine.subprocess,"run",read)
    with pytest.raises(ValueError,match="bad declaration"):
        machine._check_rtl(ROOT,"yosys-checked")


def test_mapping_source_keys_ignore_benches_and_include_cell_library(tmp_path):
    for directory in ("rtl","synth"):
        (tmp_path/directory).mkdir()
    files = ("rtl/engine.sv","rtl/header.svh","rtl/tb_engine.sv",
             "synth/redstone.ys","synth/redstone_aig.ys","synth/redstone.lib")
    for path in files:
        (tmp_path/path).write_text("v1")
    inputs = machine._sources(tmp_path)
    assert inputs.keys() == set(files)-{"rtl/tb_engine.sv"}
    (tmp_path/"rtl/tb_engine.sv").write_text("v2")
    assert machine._sources(tmp_path)==inputs
    (tmp_path/"synth/redstone.lib").write_text("v2")
    assert machine._sources(tmp_path)!=inputs


def test_identical_child_geometry_reused_after_shell_source_change(tmp_path,monkeypatch):
    calls = _tiny(tmp_path,monkeypatch)
    directory = tmp_path/"checkpoints"
    steps = []
    sources = machine._sources
    for revision in ("rev1","rev2"):
        monkeypatch.setattr(machine,"_sources",lambda root:dict(sources(root),sibling=revision))
        with machine.machine_factory(directory,reserve_bytes=0,
                progress=lambda stage,**fields:steps.append(stage)) as factory:
            built = _logic(factory,tmp_path)
            assert dict(built.partitions)["u_pipeline"].native_cell_counts()["cells"]==3
    assert calls == ["pipeline","shell"]*2
    assert steps.count("plan")==1
    assert len(list(directory.rglob("component.json")))==1
    assert len(list((directory/"maps").glob("*/maps.json")))==2
