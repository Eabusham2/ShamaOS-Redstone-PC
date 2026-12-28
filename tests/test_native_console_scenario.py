"""Physical endpoint and scenario tests. The saved fixture has no CPU."""
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess

import pytest

from shamaos.hardware.controls import control_actuators, iter_controls, keyboard_buttons
from shamaos.hardware.debug import debug_ports, iter_debug_panel
from shamaos.mchprs_import import digest, export_world
from shamaos.model import BlockState, Placement, Vec3
from shamaos.machine_spec import CACHE_BYTES
from shamaos.native_console_scenario import build_console_scenario, main
from shamaos.os_image import build_default_os_image
from shamaos.worldio import NativeWorldReader, NativeWorldWriter, WorldWriteError


ORIGIN = Vec3(-96, -42, 50)
BUDGETS = {"initial_ticks": 5, "boot_ticks": 7, "editor_ticks": 11, "home_ticks": 13}
ALL_APP_BUDGETS = {"initial_ticks": 5, "boot_ticks": 300, "app_ticks": 310,
                   "action_ticks": 320, "exit_ticks": 330, "shutdown_ticks": 340}


def _candidate(path, *, replace_at=None, appearance=None):
    world = path / "world"
    panel = ORIGIN.offset(dz=-224)
    pins = debug_ports(panel)
    metadata = {"physical_sections": [{"name": "input", "kind": "keyboard-controller", "origin": vars(ORIGIN)}],
                "system_build": {"debug_panel": {name: list(map(vars, row)) for name, row in pins.items()}}}
    if appearance is not None:
        metadata["system_build"]["appearance"] = appearance.manifest()
    # Save the real actuator, support and lamp placements, with no circuit
    # connecting them. Such a world must fail the first post-power assertion.
    controls = control_actuators(ORIGIN)
    positions = set(controls.values()) | {p for row in keyboard_buttons(ORIGIN) for p in row}
    positions.update([controls["POWER"].offset(dx=1), controls["EDITOR"].offset(dx=1),
                      controls["HOME"].offset(dz=-1)])
    positions.update(controls[name].offset(dz=-1) for name in ("DOWN", "A", "EXIT"))
    with NativeWorldWriter(world, surface_y=-61, spawn_platform=False) as writer:
        items = [p for p in iter_controls(ORIGIN) if p.pos in positions]
        items.extend(p for p in iter_debug_panel(panel) if p.block.name == "minecraft:redstone_lamp")
        if appearance is not None:
            items = appearance.placements(items)
        for p in items:
            if replace_at and p.pos == replace_at[0]:
                p = Placement(p.pos, replace_at[1], p.component)
            writer.set_block(p)
    (path / "generated-manifest.json").write_text(json.dumps(metadata))
    return world, metadata


@pytest.fixture(scope="module")
def endpoints(tmp_path_factory):
    return _candidate(tmp_path_factory.mktemp("saved-console-endpoints"))


def _decode(values, field, start, count):
    return sum(int(values[f"{field}[{bit}]"]) << index for index, bit in enumerate(range(start, start + count)))


def test_boot_editor_and_home_require_executing_apps_on_visible_lamps(endpoints):
    world, metadata = endpoints
    scenario = build_console_scenario(world, metadata, **BUDGETS)
    assert scenario["inputs"] == {} and not scenario["capture_trace"]
    assert scenario["initial_ticks"] == 5
    actions = control_actuators(ORIGIN)
    steps = scenario["steps"]
    assert [s["ticks"] for s in steps] == [0, 7, 11, 13]
    assert "use_blocks" not in steps[0]
    assert [s["use_blocks"] for s in steps[1:]] == [
        [[actions[name].x, actions[name].y, actions[name].z]] for name in ("POWER", "EDITOR", "HOME")]
    assert all("drive" not in s for s in steps)
    reader = NativeWorldReader(world)
    outputs = scenario["outputs"]
    assert len(outputs) == len(set(map(tuple, outputs.values()))) == 111
    for name, coords in outputs.items():
        assert reader.get_block(Vec3(*coords)).name == "minecraft:redstone_lamp"
        field, bit = name[:-1].split("[")
        assert Vec3(**metadata["system_build"]["debug_panel"][field][int(bit)]).offset(dz=-3) == Vec3(*coords)
    image = build_default_os_image()
    # Independently obtain executable lengths from the two serialized flash records.
    lengths = [int.from_bytes(image.image[addr:addr+4], "little") for addr in
               (image.slot_flash_offsets[app] for app in ("desktop", "editor"))]
    expected = [(0, 0, 0), (0, lengths[0], 1), (1, lengths[1], 0), (0, lengths[0], 1)]
    for step, (app_id, cache, r8) in zip(steps, expected, strict=True):
        values = step["expect"]
        assert set(values) == (set(outputs) if cache else set(outputs) - {"debug_pc[16]"})
        if cache:
            assert values["debug_pc[16]"] is False
        assert _decode(values, "debug_app", 0, 4) == app_id
        assert _decode(values, "debug_cache_used", 0, 32) == min(cache, CACHE_BYTES)
        assert _decode(values, "debug_registers", 256, 32) == r8
        assert _decode(values, "debug_registers", 352, 32) == int(app_id == 1)
        assert _decode(values, "debug_fault", 0, 8) == 0
        assert not values["input_overflow[0]"] and not values["halted[0]"]


@pytest.mark.parametrize("mutation", ["short", "missing", "reordered", "fractional", "duplicate-section"])
def test_reject_incomplete_or_mislabelled_manifest(endpoints, mutation):
    world, metadata = endpoints
    metadata = deepcopy(metadata)
    pins = metadata["system_build"]["debug_panel"]
    if mutation == "short":
        pins["debug_cache_used"].pop()
    elif mutation == "missing":
        del pins["debug_fault"]
    elif mutation == "reordered":
        pins["debug_app"].reverse()
    elif mutation == "fractional":
        pins["debug_fault"][0]["y"] = 1.5
    else:
        metadata["physical_sections"] *= 2
    with pytest.raises(WorldWriteError):
        build_console_scenario(world, metadata, **BUDGETS)


@pytest.mark.parametrize("name,state", [
    ("POWER", BlockState.of("minecraft:lever", face="wall", facing="west", powered="true")),
    ("EDITOR", BlockState.of("minecraft:lever", face="wall", facing="west", powered="false")),
    ("debug_cache_used", BlockState.of("minecraft:stone")),
])
def test_reject_wrong_saved_blocks(tmp_path, name, state):
    point = (debug_ports(ORIGIN.offset(dz=-224))[name][0].offset(dz=-3)
             if name == "debug_cache_used" else control_actuators(ORIGIN)[name])
    world, metadata = _candidate(tmp_path, replace_at=(point, state))
    with pytest.raises(WorldWriteError, match=name):
        build_console_scenario(world, metadata, **BUDGETS)


@pytest.mark.parametrize("phase,value", [
    ("initial_ticks", 0), ("boot_ticks", True), ("editor_ticks", -5),
    ("home_ticks", 1.5), ("boot_ticks", 2**64-1),
])
def test_requires_explicit_positive_runnable_tick_counts(endpoints, phase, value):
    with pytest.raises(ValueError, match="phase budgets"):
        build_console_scenario(*endpoints, **(BUDGETS | {phase: value}))


def test_cli_emits_only_the_scenario_and_preserves_an_existing_output(endpoints, tmp_path):
    world, metadata = endpoints
    output = tmp_path / "console.json"
    args = [str(world.parent), str(output), "--initial-ticks", "5", "--boot-ticks", "7",
            "--editor-ticks", "11", "--home-ticks", "13"]
    assert main(args) == 0
    assert json.loads(output.read_text()) == build_console_scenario(world, metadata, **BUDGETS)
    output.write_text("existing")
    with pytest.raises(SystemExit, match="1"):
        main(args)
    assert output.read_text() == "existing"
    assert not (world.parent / "acceptance.json").exists()


def test_actual_sparse_engine_rejects_disconnected_console_at_boot(endpoints, tmp_path):
    runner = os.environ.get("SHAMA_MCHPRS_TERRAIN_RUNNER")
    if not runner or not Path(runner).is_file():
        pytest.skip("pinned terrain-aware sparse redstone runner unavailable")
    world, metadata = endpoints
    stream = tmp_path / "world.jsonl"
    export_world(world, stream)
    scenario = build_console_scenario(world, metadata, **BUDGETS)
    scenario_file = tmp_path / "console.json"
    scenario_file.write_text(json.dumps(scenario))
    run = subprocess.run([runner, str(stream), str(scenario_file), "512"], text=True,
                         capture_output=True, timeout=90)
    assert run.returncode != 0
    assert "step=1 tick=7" in run.stderr, run.stderr
    assert '"status":"passed"' not in run.stdout

    # Calibrate the same world/import/runner through the actual POWER lever.
    # Leaving the CPU expectations in place above is what detects the missing CPU.
    power = scenario["steps"][1]["use_blocks"][0]
    probe = {"inputs": {}, "outputs": {"power": power}, "initial_ticks": 5,
             "steps": [{"ticks": 0, "expect": {"power": False}},
                       {"use_blocks": [power], "ticks": 7, "expect": {"power": True}}]}
    scenario_file.write_text(json.dumps(probe))
    run = subprocess.run([runner, str(stream), str(scenario_file), "512"], text=True,
                         capture_output=True, timeout=90)
    assert run.returncode == 0, run.stderr
    report = json.loads(run.stdout)
    assert report["status"] == "passed" and report["assertions"] == 2
    assert report["imported_stream_sha256"] == digest(stream)
    assert report["scenario_sha256"] == digest(scenario_file)
    assert report["complete_machine_runtime_verified"] is False


def test_program_types_every_byte_through_saved_keys_and_checks_execution(endpoints, monkeypatch, tmp_path):
    from firmware_machine import FirmwareMachine
    from shamaos import native_console_scenario as console
    from shamaos.assembler import assemble
    from shamaos.simulator import CPUReference

    baseline = "a" * 64
    world, metadata = endpoints
    power = control_actuators(ORIGIN)["POWER"]

    def empty_targets(source_world, actual_manifest, power_position):
        assert source_world == world and actual_manifest == metadata and power_position == power
        return baseline

    monkeypatch.setattr(console, "require_new_program_files", empty_targets)
    options = BUDGETS | {"action_ticks": 220, "key_ticks": 240, "run_ticks": 270, "shutdown_ticks": 310}
    scenario = console.build_program_scenario(world, metadata, **options)
    assert scenario["shamaos_initial_flash_sha256"] == baseline
    assert scenario["inputs"] == {} and scenario["capture_trace"] is False
    buttons = keyboard_buttons(ORIGIN)
    chars = [(1,3),(0,3),(1,0),(4,4),(2,1),(3,3),(4,4),(3,6),(3,4),(4,5),(0,7),(1,3),(2,3),(4,5)]
    controls = control_actuators(ORIGIN)
    expected = [controls[n] for n in ("POWER", "EDITOR", "DOWN", "A")]
    expected += [buttons[3][1], buttons[4][5], *(buttons[r][c] for r,c in chars), controls["B"]]
    expected += [controls["DOWN"]] * 5 + [controls[n] for n in ("A", "HOME", "POWER")]
    steps = scenario["steps"]
    assert [step["use_blocks"] for step in steps[1:]] == [[[p.x, p.y, p.z]] for p in expected]
    assert all("drive" not in step for step in steps)
    for length, step in enumerate(steps[7:7+len(chars)], 1):
        assert step["ticks"] == 240
        assert _decode(step["expect"], "debug_registers", 32*7, 32) == length
    for selection, step in enumerate(steps[-8:-3], 1):
        assert _decode(step["expect"], "debug_registers", 32*9, 32) == selection
    run, home, off = (step["expect"] for step in steps[-3:])
    assert _decode(run, "debug_app", 0, 4) == 15 and run["halted[0]"]
    assert _decode(run, "debug_registers", 32, 32) == 42
    assert _decode(run, "debug_cache_used", 0, 32) == 12
    assert _decode(home, "debug_app", 0, 4) == 0 and not home["halted[0]"]
    assert _decode(home, "debug_registers", 8*32, 32) == 1
    assert not off["physical_power"] and not steps[0]["expect"]["physical_power"]
    assert all(step["expect"]["physical_power"] for step in steps[1:-1])
    assert _decode(off, "debug_lifecycle", 0, 32) == _decode(off, "debug_cache_used", 0, 32) == 0
    assert assemble(console.PROGRAM_SOURCE.decode()).to_bytes() == console.PROGRAM_BINARY
    # Independently execute the shipped Editor firmware after launch. Decode
    # the scenario's saved controls rather than injecting the expected source.
    editor = FirmwareMachine("editor")
    editor.settle()
    codes = {controls["A"]: 0x14, controls["B"]: 0x15, controls["DOWN"]: 0x11}
    rows = ("ABCDEFGH", "IJKLMNOP", "QRSTUVWX", "YZ012345", "6789 \r")
    keycodes = {buttons[r][c]: ord(ch) for r, chars in enumerate(rows) for c, ch in enumerate(chars)}
    for step in steps[3:-2]:
        p = Vec3(*step["use_blocks"][0])
        if p in codes:
            editor.event(codes[p])
        else:
            editor.event(1, keycodes[p])
        if step["expect"].get("halted[0]"):
            break  # The host firmware harness records program handoff.
        for reg in (7, 8, 9, 11):
            if f"debug_registers[{reg * 32}]" in step["expect"]:
                assert editor.regs[reg] == _decode(step["expect"], "debug_registers", reg*32, 32)
    assert editor.fs.read_file("Z.ASM") == console.PROGRAM_SOURCE
    assert editor.pending_binary == editor.fs.read_file("Z.BIN") == console.PROGRAM_BINARY
    cpu = CPUReference()
    cpu.load_program([int.from_bytes(editor.pending_binary[i:i+4], "little") for i in range(0, 12, 4)])
    cpu.run(3)
    assert cpu.halted and cpu.regs[1] == 42
    result = tmp_path / "program.json"
    args = [str(world.parent), str(result), "--program"]
    for name, ticks in options.items():
        args += ["--" + name.replace("_", "-"), str(ticks)]
    assert main(args) == 0 and json.loads(result.read_text()) == scenario


def test_program_requires_settling_budget_and_actual_keyboard(endpoints, tmp_path):
    from shamaos.native_console_scenario import build_program_scenario
    opts = BUDGETS | {"action_ticks": 210, "key_ticks": 210, "run_ticks": 1000, "shutdown_ticks": 2000}
    with pytest.raises(ValueError, match="119"):
        build_program_scenario(*endpoints, **(opts | {"key_ticks": 100}))
    world, metadata = _candidate(tmp_path, replace_at=(keyboard_buttons(ORIGIN)[4][5], BlockState.of("minecraft:stone")))
    with pytest.raises(WorldWriteError, match="keyboard key"):
        build_program_scenario(world, metadata, **opts)


def _all_app_candidate(path, *, appearance=None, replace_at=None):
    """Existing console and title endpoint fixtures; no CPU or native pass."""
    from shamaos.generator import build_plan, load_config, manifest
    from shamaos.native_title_crop import title_pixels
    from test_native_title_crop import write_crop
    world, metadata = _candidate(path, appearance=appearance, replace_at=replace_at)
    config = load_config(Path(__file__).resolve().parents[1] / "configs/default.toml")
    section = next(s for s in manifest(config, build_plan(config))["physical_sections"] if s["name"] == "display")
    metadata["physical_sections"].append(section)
    write_crop(world, section, title_pixels(""))
    (path / "generated-manifest.json").write_text(json.dumps(metadata))
    return world, metadata


@pytest.fixture(scope="module")
def all_app_endpoints(tmp_path_factory):
    return _all_app_candidate(tmp_path_factory.mktemp("saved-all-app-endpoints"))


@pytest.fixture(scope="module")
def styled_all_app_endpoints(tmp_path_factory):
    from shamaos.hardware.appearance import AppearancePlan, AppearanceRegion
    from shamaos.hardware.controls import control_bounds
    plan = AppearancePlan((AppearanceRegion("input:0", control_bounds(ORIGIN), "input"),), ORIGIN)
    return _all_app_candidate(tmp_path_factory.mktemp("saved-styled-all-app-endpoints"), appearance=plan)


def test_all_apps_accept_exact_production_appearance_support_markers(all_app_endpoints, styled_all_app_endpoints):
    from shamaos.hardware.appearance import CONCRETE, CONTROL_COLORS, AppearancePlan
    from shamaos.native_console_scenario import build_all_apps_scenario
    world, metadata = styled_all_app_endpoints
    reader = NativeWorldReader(world)
    markers = AppearancePlan(console_origin=ORIGIN)
    for name in ("POWER", "DOWN", "A", "EXIT"):
        button = control_actuators(ORIGIN)[name]
        backing = button.offset(dx=1) if name == "POWER" else button.offset(dz=-1)
        assert reader.get_block(backing) == markers.support_at(backing) == CONCRETE[CONTROL_COLORS[name]]
    assert build_all_apps_scenario(world, metadata, **ALL_APP_BUDGETS) == build_all_apps_scenario(*all_app_endpoints, **ALL_APP_BUDGETS)


def _pure_console_endpoints(monkeypatch, *, styled):
    """Source-generated endpoint states only; no world file or engine access."""
    from shamaos import native_console_scenario as console
    from shamaos.hardware.appearance import AppearancePlan, AppearanceRegion
    from shamaos.hardware.controls import control_bounds, iter_controller_panel
    controls = control_actuators(ORIGIN)
    targets = {point for name in ("POWER", "DOWN", "A", "EXIT")
               for point in (controls[name], controls[name].offset(dx=1) if name == "POWER" else controls[name].offset(dz=-1))}
    plan = AppearancePlan((AppearanceRegion("input:0", control_bounds(ORIGIN), "input"),), ORIGIN)
    states = {}
    for block in iter_controller_panel(ORIGIN):
        if block.pos in targets:
            states[block.pos] = (plan.apply(block) if styled else block).block
        if targets <= states.keys():
            break
    panel = ORIGIN.offset(dz=-224)
    states.update({block.pos: block.block for block in iter_debug_panel(panel) if block.block.name == "minecraft:redstone_lamp"})
    metadata = {"physical_sections": [{"name": "input", "kind": "keyboard-controller", "origin": vars(ORIGIN)}],
                "system_build": {"debug_panel": {name: list(map(vars, row)) for name, row in debug_ports(panel).items()}}}
    if styled:
        metadata["system_build"]["appearance"] = plan.manifest()
    class Reader:
        def __init__(self, path):
            assert path == Path("pure-console-endpoints")
        def get_block(self, point):
            return states.get(point, BlockState.of("minecraft:air"))
    monkeypatch.setattr(console, "NativeWorldReader", Reader)
    return states, metadata


@pytest.mark.parametrize("styled", (False, True))
def test_all_apps_appearance_pure_endpoint_states_match_exact_source_colors(monkeypatch, styled):
    from shamaos import native_console_scenario as console
    from shamaos.hardware.appearance import CONCRETE, CONTROL_COLORS
    states, metadata = _pure_console_endpoints(monkeypatch, styled=styled)
    actions, outputs = console._boot_scenario_endpoints(Path("pure-console-endpoints"), metadata, all_apps=True)
    assert set(actions) == {"POWER", "DOWN", "A", "EXIT"} and len(outputs) == 143 and 'debug_pc[16]' in outputs
    for name in actions:
        button = control_actuators(ORIGIN)[name]
        backing = button.offset(dx=1) if name == "POWER" else button.offset(dz=-1)
        assert states[backing] == (CONCRETE[CONTROL_COLORS[name]] if styled else BlockState.of("minecraft:stone"))


@pytest.mark.parametrize("replacement", ("minecraft:red_concrete", "minecraft:stone", "minecraft:glass", "minecraft:air"))
def test_all_apps_appearance_pure_rejects_wrong_color_nonsolid_or_missing_support(monkeypatch, replacement):
    from shamaos import native_console_scenario as console
    states, metadata = _pure_console_endpoints(monkeypatch, styled=True)
    states[control_actuators(ORIGIN)["POWER"].offset(dx=1)] = BlockState.of(replacement)
    with pytest.raises(WorldWriteError, match="POWER"):
        console._boot_scenario_endpoints(Path("pure-console-endpoints"), metadata, all_apps=True)


@pytest.mark.parametrize("mutation", ("none", "unknown-style", "missing", "extra", "false-flag", "integer-flag", "wrong-color", "wrong-coordinate", "missing-control", "bad-region", "reversed-region"))
def test_all_apps_appearance_pure_rejects_unknown_or_malformed_manifest(monkeypatch, mutation):
    from shamaos import native_console_scenario as console
    _, metadata = _pure_console_endpoints(monkeypatch, styled=True)
    record = metadata["system_build"]["appearance"]
    if mutation == "none": metadata["system_build"]["appearance"] = None
    elif mutation == "unknown-style": record["style"] = "unknown-style"
    elif mutation == "missing": del record["controls"]
    elif mutation == "extra": record["unexpected"] = True
    elif mutation == "false-flag": record["electrical_states_unchanged"] = False
    elif mutation == "integer-flag": record["added_blocks"] = False
    elif mutation == "wrong-color": record["controls"][0]["color"] = "red"
    elif mutation == "wrong-coordinate": record["controls"][0]["button"]["x"] += 1
    elif mutation == "missing-control": record["controls"].pop()
    elif mutation == "bad-region": record["regions"][0]["palette"] = "unknown"
    else: record["regions"][0]["min"]["x"] = record["regions"][0]["max"]["x"] + 1
    with pytest.raises(WorldWriteError, match="appearance"):
        console._boot_scenario_endpoints(Path("must-not-read-world"), metadata, all_apps=True)


def test_all_apps_appearance_pure_unstyled_world_cannot_borrow_colored_support(monkeypatch):
    from shamaos import native_console_scenario as console
    states, metadata = _pure_console_endpoints(monkeypatch, styled=False)
    states[control_actuators(ORIGIN)["POWER"].offset(dx=1)] = BlockState.of("minecraft:lime_concrete")
    with pytest.raises(WorldWriteError, match="POWER"):
        console._boot_scenario_endpoints(Path("pure-console-endpoints"), metadata, all_apps=True)


def test_all_apps_follow_real_desktop_navigation_and_require_rendered_launch_and_exit(all_app_endpoints):
    from hashlib import sha256
    from firmware_machine import FirmwareMachine
    from shamaos import native_console_scenario as console
    from shamaos.native_title_crop import title_pixels
    from shamaos.os_image import APP_IDS
    world, metadata = all_app_endpoints
    scenario = console.build_all_apps_scenario(world, metadata, **ALL_APP_BUDGETS)
    menu = ("editor", "files", "miner", "monitor", "terminal", "calculator", "paint", "settings")
    titles = ("EDITOR > NEW TEXT", "FILE EXPLORER", "BITCOIN MINER", "SYSTEM MONITOR",
              "TERMINAL", "CALCULATOR > FIRST OPERAND", "PAINT", "SETTINGS > CURSOR VISIBILITY")
    controls = control_actuators(ORIGIN)
    assert scenario["inputs"] == {} and scenario["capture_trace"] is False
    assert all("drive" not in step for step in scenario["steps"])
    assert len(scenario["outputs"]) == len(set(map(tuple, scenario["outputs"].values()))) == 1890
    assert scenario["shamaos_app_launch_exit"]["apps"] == ["desktop", *menu]
    image = build_default_os_image()
    assert scenario["shamaos_app_launch_exit"]["os_image_sha256"] == sha256(image.image).hexdigest()
    for app in ("desktop", *menu):
        from shamaos.flashfs import ShamaFS
        entry = ShamaFS.deserialize(image.image).stat(app + ".bin")
        size = len(entry.data)
        assert image.slot_binary_lengths[app] == size
        prefix = entry.data[:CACHE_BYTES]
        assert scenario["shamaos_app_launch_exit"]["cache_prefixes"][app] == {
            "binary_bytes": size, "cache_used_bytes": len(prefix), "cache_prefix_sha256": sha256(prefix).hexdigest()}

    def check_title(step, title):
        if title:
            assert step["expect"]["debug_pc[16]"] is False
        assert {key: value for key, value in step["expect"].items() if key.startswith("title[")} == title_pixels(title)
        assert _decode(step["expect"], "debug_fault", 0, 8) == 0
        assert _decode(step["expect"], "debug_lifecycle", 0, 32) == 0
        assert not step["expect"]["halted[0]"] and not step["expect"]["input_overflow[0]"]

    def control(step, name):
        point = controls[name]
        assert step["use_blocks"] == [[point.x, point.y, point.z]]

    steps = scenario["steps"]
    assert len(steps) == 49 and steps[0]["ticks"] == 0
    check_title(steps[0], "")
    control(steps[1], "POWER")
    check_title(steps[1], "DESKTOP > EDITOR")
    control(steps[2], "DOWN")
    assert _decode(steps[2]["expect"], "debug_registers", 8*32, 32) == 2
    check_title(steps[2], "DESKTOP > FILE EXPLORER")
    control(steps[3], "EXIT")
    assert _decode(steps[3]["expect"], "debug_registers", 8*32, 32) == 1
    check_title(steps[3], "DESKTOP > EDITOR")
    index = 4
    for selection, (app, title) in enumerate(zip(menu, titles, strict=True), 1):
        # Execute the shipped Desktop instructions to obtain selection/launch;
        # APP_IDS alone cannot establish the actual controller/menu behavior.
        desktop = FirmwareMachine("desktop")
        desktop.settle()
        assert desktop.regs[8] == 1
        for current in range(2, selection+1):
            desktop.event(0x11)
            assert desktop.regs[8] == current
            control(steps[index], "DOWN")
            assert _decode(steps[index]["expect"], "debug_registers", 8*32, 32) == current
            index += 1
        desktop.event(0x14)
        assert desktop.pending_app == APP_IDS[app]
        launch = steps[index]
        control(launch, "A")
        assert _decode(launch["expect"], "debug_app", 0, 4) == desktop.pending_app
        assert _decode(launch["expect"], "debug_cache_used", 0, 32) == min(image.slot_binary_lengths[app], CACHE_BYTES)
        check_title(launch, title)
        # Even a correct debug app/cache label with a stale Desktop frame fails.
        assert title_pixels(title) != title_pixels("DESKTOP > EDITOR")
        index += 1
        control(steps[index], "EXIT")
        check_title(steps[index], "DESKTOP > EDITOR")
        assert _decode(steps[index]["expect"], "debug_registers", 8*32, 32) == 1
        assert _decode(steps[index]["expect"], "debug_cache_used", 0, 32) == min(image.slot_binary_lengths["desktop"], CACHE_BYTES)
        index += 1
    assert index == len(steps)-1
    control(steps[index], "POWER")
    assert _decode(steps[index]["expect"], "debug_cache_used", 0, 32) == 0
    assert not steps[0]["expect"]["physical_power"] and not steps[-1]["expect"]["physical_power"]
    assert all(step["expect"]["physical_power"] for step in steps[1:-1])


@pytest.mark.parametrize("phase,value", [("initial_ticks", True), ("boot_ticks", 0), ("boot_ticks", None), ("app_ticks", 119),
                                        ("action_ticks", -1), ("exit_ticks", 1.5), ("shutdown_ticks", 2**64-1)])
def test_all_apps_reject_invalid_phase_budgets_before_saved_world_access(phase, value):
    from shamaos.native_console_scenario import build_all_apps_scenario
    with pytest.raises(ValueError, match="budget|119"):
        build_all_apps_scenario(Path("must-not-open-world"), {}, **(ALL_APP_BUDGETS | {phase: value}))


def test_all_apps_cli_is_explicit_and_refuses_missing_or_mixed_modes(all_app_endpoints, tmp_path):
    from shamaos import native_console_scenario as console
    world, metadata = all_app_endpoints
    output = tmp_path/"all-apps.json"
    args = [str(world.parent), str(output), "--all-apps"]
    for phase, ticks in ALL_APP_BUDGETS.items():
        args.extend(["--"+phase.replace("_", "-"), str(ticks)])
    assert console.main(args) == 0
    assert json.loads(output.read_text()) == console.build_all_apps_scenario(world, metadata, **ALL_APP_BUDGETS)
    assert not (world.parent/"acceptance.json").exists()
    with pytest.raises(SystemExit):
        console.main([str(world.parent), str(tmp_path/"missing.json"), "--all-apps", "--initial-ticks", "5", "--boot-ticks", "300"])
    with pytest.raises(SystemExit):
        console.main([*args[:-2], "--program"])


@pytest.mark.parametrize("name,state", [
    ("POWER", BlockState.of("minecraft:lever", face="wall", facing="east", powered="false")),
    ("A", BlockState.of("minecraft:stone_button", face="floor", facing="north", powered="false")),
    ("EXIT-support", BlockState.of("minecraft:dirt")),
    ("debug_lifecycle", BlockState.of("minecraft:redstone_lamp", lit="true")),
])
def test_all_apps_require_exact_saved_control_support_and_debug_identities(tmp_path, name, state):
    from shamaos.native_console_scenario import build_all_apps_scenario
    if name == "EXIT-support":
        point = control_actuators(ORIGIN)["EXIT"].offset(dz=-1)
    elif name == "debug_lifecycle":
        point = debug_ports(ORIGIN.offset(dz=-224))[name][0].offset(dz=-3)
    else:
        point = control_actuators(ORIGIN)[name]
    world, metadata = _candidate(tmp_path, replace_at=(point, state))
    with pytest.raises(WorldWriteError, match=name.split("-")[0]):
        build_all_apps_scenario(world, metadata, **ALL_APP_BUDGETS)


def test_all_apps_require_the_complete_production_title_crop(endpoints):
    from shamaos.native_console_scenario import build_all_apps_scenario
    with pytest.raises(WorldWriteError, match="display"):
        build_all_apps_scenario(*endpoints, **ALL_APP_BUDGETS)


def test_all_apps_initial_titles_and_register_checks_follow_shipped_sources(all_app_endpoints):
    import re
    from firmware_machine import FirmwareMachine
    from shamaos import native_console_scenario as console
    from shamaos.flashfs import ShamaFS
    from shamaos.isa import SYSCALLS
    from shamaos.os_image import APP_IDS
    from shamaos.native_title_crop import title_pixels
    root = Path(__file__).resolve().parents[1]
    kernel = (root/"rtl/shama_kernel_accel.sv").read_text()
    constants = {name: text.rstrip() for name, text in re.findall(r'localparam \[255:0\] (\w+)\s*=\s*"([^"]+)"', kernel)}
    mapping = re.findall(r"4'd([1-8]):title_for=(DESK_\w+);", kernel)
    assert [constants[name] for _, name in mapping] == [
        "DESKTOP > EDITOR", "DESKTOP > FILE EXPLORER", "DESKTOP > BITCOIN MINER", "DESKTOP > SYSTEM MONITOR",
        "DESKTOP > TERMINAL", "DESKTOP > CALCULATOR", "DESKTOP > PAINT", "DESKTOP > SETTINGS"]
    scenario = console.build_all_apps_scenario(*all_app_endpoints, **ALL_APP_BUDGETS)
    image = build_default_os_image()
    ui = {"editor": "EDITOR", "monitor": "MONITOR", "terminal": "TERMINAL", "calculator": "CALCULATOR",
          "paint": "PAINT", "settings": "SETTINGS"}
    for app, suffix in ui.items():
        machine = FirmwareMachine(app, fs=ShamaFS.deserialize(image.image))
        machine.settle()
        assert any(sid == SYSCALLS["SYS_UI_"+suffix+"_VIEW"] for sid, _ in machine.views)
        launch = next(step for step in scenario["steps"] if "debug_app[0]" in step["expect"]
                      and _decode(step["expect"], "debug_app", 0, 4) == APP_IDS[app])
        for register in (8, 11):
            if f"debug_registers[{register*32}]" in launch["expect"]:
                assert _decode(launch["expect"], "debug_registers", register*32, 32) == machine.regs[register]
    for app, title in (("files", constants["TITLE_FILES"]), ("miner", constants["TITLE_MINER"]),
                       ("monitor", constants["TITLE_MONITOR"]), ("terminal", constants["TITLE_TERMINAL"]),
                       ("paint", constants["TITLE_PAINT"]), ("editor", "EDITOR > NEW TEXT"),
                       ("calculator", "CALCULATOR > FIRST OPERAND"), ("settings", "SETTINGS > CURSOR VISIBILITY")):
        assert title.ljust(32) in kernel
        launch = next(step for step in scenario["steps"] if "debug_app[0]" in step["expect"]
                      and _decode(step["expect"], "debug_app", 0, 4) == APP_IDS[app])
        assert all(launch["expect"][name] == value for name, value in title_pixels(title).items())
