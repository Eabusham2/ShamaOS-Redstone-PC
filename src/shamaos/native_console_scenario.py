"""Prepare a sparse-MCHPRS console scenario from a saved machine's physical I/O.

Creating this scenario observes saved block identities only. Running the
scenario checks console-driven state transitions. Neither operation certifies
the complete machine or its Java client and chunk-loading behavior.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys

from .hardware.controls import BUTTON_FLOOR, control_actuators, keyboard_buttons
from .hardware.debug import debug_ports
from .machine_spec import CACHE_BYTES
from .native_program_flash import PROGRAM_BINARY, PROGRAM_SOURCE, inspect_saved_program, require_new_program_files
from .native_title_crop import _saved_title_lamps, add_boot_title_observations, title_pixels
from .model import BlockState, Box, Vec3
from .os_image import APP_IDS, build_default_os_image
from .worldio import NativeWorldReader, WorldWriteError


# shama_cpu exposes registers little-endian at [register_index*32 +: 32].
_FIELD_BITS = {
    "debug_app": range(4), "debug_cache_used": range(32),
    "debug_registers": (*range(8 * 32, 9 * 32), *range(11 * 32, 12 * 32)),
    "debug_fault": range(8), "halted": range(1), "input_overflow": range(1),
}
_KEYS = {key: (row, col) for row, keys in enumerate(("ABCDEFGH", "IJKLMNOP", "QRSTUVWX", "YZ012345", "6789 \n"))
         for col, key in enumerate(keys)}
# desktop.asm starts at selection 1, increments DOWN through 8, and launches
# that selection. The flash GUI formats these titles from softgui.py.
_APP_MENU = (
    ("editor", "DESKTOP > EDITOR", "EDITOR > NEW TEXT"),
    ("files", "DESKTOP > FILE EXPLORER", "FILE EXPLORER"),
    ("miner", "DESKTOP > BITCOIN MINER", "BITCOIN MINER"),
    ("monitor", "DESKTOP > SYSTEM MONITOR", "SYSTEM MONITOR"),
    ("terminal", "DESKTOP > TERMINAL", "TERMINAL"),
    ("calculator", "DESKTOP > CALCULATOR", "CALCULATOR > FIRST OPERAND"),
    ("paint", "DESKTOP > PAINT", "PAINT"),
    ("settings", "DESKTOP > SETTINGS", "SETTINGS > CURSOR VISIBILITY"),
)


def _point(record: dict) -> Vec3:
    if (not isinstance(record, dict) or set(record) != {"x", "y", "z"}
            or any(type(value) is not int for value in record.values())):
        raise WorldWriteError(f"Invalid native console coordinate: {record!r}")
    return Vec3(**record)


def _console_origin(manifest):
    sections = [section for section in manifest["physical_sections"] if section["name"] == "input"]
    if len(sections) != 1 or sections[0]["kind"] != "keyboard-controller":
        raise WorldWriteError("The generation manifest needs one physical input section.")
    return _point(sections[0]["origin"])


def _debug_origin(manifest, origin):
    """Restore the exact panel elevation, including older floor-level layouts."""
    from .layout import diagnostic_origin
    packing = manifest.get("memory_packing", {})
    if type(packing) is not dict or type(packing.get("raised_debug_panel", False)) is not bool:
        raise WorldWriteError("Invalid saved diagnostic wall layout")
    return diagnostic_origin(origin, raised=packing.get("raised_debug_panel", False))


def _diagnostics(manifest,origin):
    """Derive lamp positions from the circuit geometry, including all 512 Qs."""
    system = manifest["system_build"]
    local = "register_panel" in system
    pins = debug_ports(_debug_origin(manifest,origin),register_panel=local)
    lamps = {field:tuple(p.offset(dz=-3) for p in points) for field,points in pins.items()}
    if local:
        from .hardware.register_partition import place_register_bank
        from .hardware.register_panel import with_register_panel
        try:
            data = system["logic"]["partitions"]["u_registers"]
            bounds = Box(_point(data["bounds"]["min"]),_point(data["bounds"]["max"]))
            source = with_register_panel(place_register_bank())
            start = source.bounds.min
            bank = source.translated(bounds.min.offset(-start.x,-start.y,-start.z))
            if (bank.bounds!=bounds or data["register_panel"]!=bank.panel_manifest()
                    or system["register_panel"]!=bank.panel_manifest()
                    or tuple(map(_point,system["debug_panel"]["debug_registers"]))!=bank.panel_ports):
                raise ValueError("register panel geometry changed")
        except (AttributeError,KeyError,TypeError,ValueError) as exc:
            raise WorldWriteError("Missing or inconsistent local register readout.") from exc
        pins["debug_registers"] = bank.panel_ports
        lamps["debug_registers"] = bank.panel_lamps
    return pins,lamps


def _console_appearance(manifest, origin):
    """Reconstruct only the declared supported color pass, never guess a color."""
    from .hardware.appearance import AppearancePlan, AppearanceRegion
    system = manifest["system_build"]
    if "appearance" not in system:
        return None
    record = system["appearance"]
    try:
        if type(record) is not dict or type(record.get("regions")) is not list:
            raise ValueError("appearance must contain its complete region list")
        regions = []
        for item in record["regions"]:
            if (type(item) is not dict or set(item) != {"name", "palette", "min", "max"}
                    or type(item["name"]) is not str or not item["name"] or type(item["palette"]) is not str):
                raise ValueError("invalid appearance region")
            low, high = _point(item["min"]), _point(item["max"])
            if any(getattr(low, axis) > getattr(high, axis) for axis in "xyz"):
                raise ValueError("reversed appearance region")
            regions.append(AppearanceRegion(item["name"], Box(low, high), item["palette"]))
        plan = AppearancePlan(tuple(regions), origin)
        # Canonical JSON preserves booleans vs integers and rejects unknown or
        # omitted style fields, controls, coordinates, colors and safety claims.
        if json.dumps(record, sort_keys=True, allow_nan=False) != json.dumps(plan.manifest(), sort_keys=True, allow_nan=False):
            raise ValueError("appearance differs from the current supported source contract")
    except (KeyError, TypeError, ValueError, WorldWriteError) as exc:
        raise WorldWriteError("Unsupported or malformed console appearance metadata.") from exc
    return plan


def _boot_scenario_endpoints(world: Path, manifest: dict, *, program=False, all_apps=False) -> tuple[dict, dict]:
    origin = _console_origin(manifest)
    appearance = _console_appearance(manifest, origin) if all_apps else None
    reader = NativeWorldReader(world)
    actuators = control_actuators(origin)
    actions = {}
    names = (("POWER", "DOWN", "A", "EXIT") if all_apps else
             ("POWER", "EDITOR", "HOME", "DOWN", "A", "B") if program else ("POWER", "EDITOR", "HOME"))
    for name in names:
        position = actuators[name]
        block = reader.get_block(position)
        expected = "minecraft:lever" if name == "POWER" else "minecraft:stone_button"
        if block.name != expected or dict(block.properties).get("powered") != "false":
            raise WorldWriteError(f"{name} requires an initially unpowered saved {expected} at {position}.")
        if all_apps:
            state = BlockState.of(expected, face="wall", facing="west" if name == "POWER" else "south", powered="false")
            support = position.offset(dx=1) if name == "POWER" else position.offset(dz=-1)
            expected_support = appearance.support_at(support) if appearance is not None else BlockState.of("minecraft:stone")
            if block != state or reader.get_block(support) != expected_support:
                raise WorldWriteError(f"Incorrect saved {name} actuator orientation or support at {position}.")
        actions[name] = [position.x, position.y, position.z]

    # App code runs below word 0x800. Bit 16 is high for the complete
    # flash supervisor window. A trap may temporarily reuse app registers.
    fields = {**_FIELD_BITS, "debug_pc": (16,)}
    if all_apps:
        fields = {**fields, "debug_lifecycle": range(32)}
    if program:
        buttons = keyboard_buttons(origin)
        for key in sorted(set("Z" + PROGRAM_SOURCE.decode("ascii"))):
            row, col = _KEYS[key]
            position = buttons[row][col]
            if reader.get_block(position) != BUTTON_FLOOR:
                raise WorldWriteError(f"Missing unpressed saved keyboard key {key!r} at {position}.")
            actions["key:" + key] = [position.x, position.y, position.z]
        fields = {**fields, "debug_lifecycle": range(32),
                  "debug_registers": tuple(reg * 32 + bit for reg in (1, 7, 8, 9, 11) for bit in range(32))}
    pins,lamps = _diagnostics(manifest,origin)
    reported = manifest["system_build"]["debug_panel"]
    outputs = {}
    for field, bits in fields.items():
        if (field not in reported or not isinstance(reported[field], list)
                or len(reported[field]) != len(pins[field])):
            raise WorldWriteError(f"Missing or incomplete debug panel field {field}.")
        for bit in bits:
            pin = _point(reported[field][bit])
            if pin != pins[field][bit]:
                raise WorldWriteError(f"Incorrect native debug pin for {field}[{bit}].")
            lamp = lamps[field][bit]
            if reader.get_block(lamp).name != "minecraft:redstone_lamp":
                raise WorldWriteError(f"Missing saved debug lamp for {field}[{bit}] at {lamp}.")
            if all_apps and reader.get_block(lamp) != BlockState.of("minecraft:redstone_lamp", lit="false"):
                raise WorldWriteError(f"Expected an initially dark saved debug lamp for {field}[{bit}].")
            outputs[f"{field}[{bit}]"] = [lamp.x, lamp.y, lamp.z]
    return actions, outputs


def build_console_scenario(world: Path, manifest: dict, *, initial_ticks: int,
                           boot_ticks: int, editor_ticks: int, home_ticks: int) -> dict:
    """Use actual POWER/EDITOR/HOME actuators and sample visible debug lamps."""
    durations = (initial_ticks, boot_ticks, editor_ticks, home_ticks)
    if any(type(ticks) is not int or ticks <= 0 for ticks in durations) or sum(durations) >= 2**64:
        raise ValueError("Provide positive integer phase budgets with total ticks fitting a 64-bit runner.")
    actions, outputs = _boot_scenario_endpoints(world, manifest)
    image = build_default_os_image()
    steps = []
    for action, app, r8, ticks in ((None, None, 0, 0), ("POWER", "desktop", 1, boot_ticks),
                                  ("EDITOR", "editor", 0, editor_ticks), ("HOME", "desktop", 1, home_ticks)):
        # An external app jump clears all registers. Desktop must execute its
        # initial selection (r8 = 1), and fresh Editor must execute its initial
        # file type (r11 = 1), before either can satisfy these observations.
        r11 = int(app == "editor")
        values = {"debug_app": APP_IDS[app] if app else 0,
                  "debug_cache_used": min(image.slot_binary_lengths[app], CACHE_BYTES) if app else 0,
                  "debug_registers": (r8 << (8 * 32)) | (r11 << (11 * 32)),
                  "debug_fault": 0, "halted": 0, "input_overflow": 0}
        expected = {f"{field}[{bit}]": bool(values[field] & (1 << bit))
                    for field, bits in _FIELD_BITS.items() for bit in bits}
        if app:
            expected["debug_pc[16]"] = False
        step = {"ticks": ticks, "expect": expected}
        if action:
            step["use_blocks"] = [actions[action]]
        steps.append(step)
    return {"inputs": {}, "outputs": outputs, "initial_ticks": initial_ticks,
            "capture_trace": False, "steps": steps}


def _word_expect(field, value, *, first=0, width=32):
    return {f"{field}[{first + bit}]": bool(value & (1 << bit)) for bit in range(width)}


def build_all_apps_scenario(world: Path, manifest: dict, *, initial_ticks: int, boot_ticks: int,
                            app_ticks: int, action_ticks: int, exit_ticks: int, shutdown_ticks: int) -> dict:
    """Prepare real Desktop navigation, rendered launches and EXITs for all apps.

    This is a saved-world scenario, not a native run or an application usability,
    resource/persistence or complete-machine acceptance receipt.
    """
    budgets = (initial_ticks, boot_ticks, app_ticks, action_ticks, exit_ticks, shutdown_ticks)
    if any(type(ticks) is not int or ticks <= 0 for ticks in budgets):
        raise ValueError("Provide positive integer phase budgets.")
    # 28 DOWN presses select all eight apps; a separate DOWN/EXIT probe checks
    # Desktop replacement itself. Every EXIT starts a fresh selection-1 Desktop.
    total = initial_ticks + boot_ticks + 29 * action_ticks + 8 * app_ticks + 9 * exit_ticks + shutdown_ticks
    if min(app_ticks, action_ticks, exit_ticks) <= 119 or total >= 2**64:
        raise ValueError("Provide positive integer phase budgets, app/action/exit intervals exceeding 119 ticks, and a 64-bit total.")
    actions, outputs = _boot_scenario_endpoints(world, manifest, all_apps=True)
    outputs["physical_power"] = actions["POWER"]
    lamps = _saved_title_lamps(world, manifest)
    if set(map(tuple, outputs.values())) & set(map(tuple, lamps.values())):
        raise WorldWriteError("The visible all-app title crop overlaps another declared output.")
    outputs.update(lamps)
    image = build_default_os_image()
    from .flashfs import ShamaFS
    installed = ShamaFS.deserialize(image.image)
    prefixes = {}
    for app in ("desktop", *(entry[0] for entry in _APP_MENU)):
        code = installed.read_file(app + ".bin")
        length = len(code)
        if length != image.slot_binary_lengths[app] or length <= 0:
            raise ValueError("Installed executable differs from its assembled binary.")
        prefix = code[:CACHE_BYTES]
        prefixes[app] = {"binary_bytes": length, "cache_used_bytes": len(prefix),
                         "cache_prefix_sha256": hashlib.sha256(prefix).hexdigest()}
    health = (_word_expect("debug_fault", 0, width=8) | _word_expect("debug_lifecycle", 0)
              | {"input_overflow[0]": False, "halted[0]": False})
    steps = []

    def sample(action, ticks, app, title, registers=None, *, power=True):
        expected = (health | _word_expect("debug_app", APP_IDS[app] if app else 0, width=4)
                    | _word_expect("debug_cache_used", prefixes[app]["cache_used_bytes"] if app else 0)
                    | {"physical_power": power} | title_pixels(title))
        if app:
            expected["debug_pc[16]"] = False
        for register, value in (registers or {}).items():
            expected.update(_word_expect("debug_registers", value, first=register*32))
        step = {"ticks": ticks, "expect": expected}
        if action is not None:
            step["use_blocks"] = [actions[action]]
        steps.append(step)

    sample(None, 0, None, "", {8: 0, 11: 0}, power=False)
    sample("POWER", boot_ticks, "desktop", _APP_MENU[0][1], {8: 1, 11: 0})
    sample("DOWN", action_ticks, "desktop", _APP_MENU[1][1], {8: 2, 11: 0})
    sample("EXIT", exit_ticks, "desktop", _APP_MENU[0][1], {8: 1, 11: 0})
    # These are only deterministic initial state bits from the actual firmware.
    # Settings/Paint persistent flags and Explorer file selection are not guessed.
    initial_state = {"editor": {8: 0, 11: 1}, "monitor": {8: 0, 11: 0},
                     "terminal": {8: 0, 11: 0}, "calculator": {8: 0, 11: 0},
                     "paint": {8: 160}, "settings": {8: 0}}
    for selection, (app, _, title) in enumerate(_APP_MENU, 1):
        for current in range(2, selection+1):
            sample("DOWN", action_ticks, "desktop", _APP_MENU[current-1][1], {8: current, 11: 0})
        sample("A", app_ticks, app, title, initial_state.get(app))
        sample("EXIT", exit_ticks, "desktop", _APP_MENU[0][1], {8: 1, 11: 0})
    # The display can retain its last latched frame after power-off; require
    # physical off and cache/lifecycle state rather than inventing a blank title.
    steps.append({"use_blocks": [actions["POWER"]], "ticks": shutdown_ticks,
                  "expect": _word_expect("debug_cache_used", 0) | _word_expect("debug_lifecycle", 0)
                  | _word_expect("debug_fault", 0, width=8) | {"input_overflow[0]": False, "physical_power": False}})
    return {"inputs": {}, "outputs": outputs, "initial_ticks": initial_ticks, "capture_trace": False,
            "steps": steps, "shamaos_app_launch_exit": {"schema": "shama-app-launch-exit-scenario-v1",
                "apps": ["desktop", *(entry[0] for entry in _APP_MENU)],
                "os_image_sha256": hashlib.sha256(image.image).hexdigest(), "cache_prefixes": prefixes}}


def build_program_scenario(world: Path, manifest: dict, *, initial_ticks: int, boot_ticks: int,
                           editor_ticks: int, home_ticks: int, key_ticks: int, action_ticks: int,
                           run_ticks: int, shutdown_ticks: int) -> dict:
    """Create, type, assemble and run the RTL bench's Z.ASM through physical keys."""
    # The local stretched row/column signal lasts up to 119 redstone ticks.
    # A release interval must also reach the raw-clock sampler before another
    # press. Settling through the complete routed machine remains a measured input.
    if (any(type(n) is not int or n < 1 for n in (key_ticks, action_ticks, run_ticks, shutdown_ticks))
            or min(key_ticks, action_ticks) <= 119):
        raise ValueError("Provide positive phase budgets and physical key/action intervals exceeding 119 ticks.")
    scenario = build_console_scenario(world, manifest, initial_ticks=initial_ticks, boot_ticks=boot_ticks,
                                      editor_ticks=editor_ticks, home_ticks=home_ticks)
    actions, scenario["outputs"] = _boot_scenario_endpoints(world, manifest, program=True)
    scenario["outputs"]["physical_power"] = actions["POWER"]
    steps = scenario["steps"]
    home = steps.pop()
    healthy = _word_expect("debug_fault", 0, width=8) | {"input_overflow[0]": False}
    def register(index, value):
        return {"debug_pc[16]": False} | _word_expect("debug_registers", value, first=index * 32)

    def press(action, ticks, expect=None):
        steps.append({"use_blocks": [actions[action]], "ticks": ticks, "expect": healthy | (expect or {})})

    press("DOWN", action_ticks, register(9, 1))
    press("A", action_ticks, register(8, 2) | register(11, 2))
    press("key:Z", key_ticks)
    press("key:\n", action_ticks, register(8, 3) | register(7, 0))
    for length, char in enumerate(PROGRAM_SOURCE.decode("ascii"), 1):
        # A settled observation on *every* character checks consumption and
        # prevents an unserviced FIFO from masquerading as successful typing.
        press("key:" + char, key_ticks, register(7, length) | register(8, 3))
    press("B", action_ticks, register(8, 4) | register(9, 0))
    for selection in range(1, 6):
        press("DOWN", action_ticks, register(9, selection))
    press("A", run_ticks, _word_expect("debug_app", 15, width=4) | {"halted[0]": True}
          | register(1, 42) | _word_expect("debug_cache_used", len(PROGRAM_BINARY)))
    home["expect"].update(_word_expect("debug_lifecycle", 0))
    steps.append(home)
    press("POWER", shutdown_ticks, _word_expect("debug_cache_used", 0) | _word_expect("debug_lifecycle", 0))
    for index, step in enumerate(steps):
        step["expect"]["physical_power"] = 0 < index < len(steps) - 1
    if initial_ticks + sum(step["ticks"] for step in steps) >= 2**64:
        raise ValueError("Program scenario exceeds a 64-bit runner's tick counter.")
    scenario["shamaos_initial_flash_sha256"] = require_new_program_files(world, manifest, control_actuators(_console_origin(manifest))["POWER"])
    return scenario


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    inspect = argv[:1] == ["--inspect-saved-program"]
    if inspect:
        argv.pop(0)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidate", type=Path, help="Directory containing world/ and generated-manifest.json")
    if inspect:
        parser.add_argument("saved_world", type=Path, help="Separate closed-world save after the program and shutdown")
    parser.add_argument("output", type=Path, help="New JSON output file")
    if not inspect:
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument("--program", action="store_true", help="Type Z.ASM, assemble, run, return Home and power off")
        mode.add_argument("--all-apps", action="store_true", help="Navigate Desktop, launch/render/exit all nine apps and power off")
        parser.add_argument("--titles", action="store_true", help="Check the initial, Desktop, Editor and Home title lamps")
        for phase in ("initial", "boot", "editor", "home", "key", "action", "run", "shutdown", "app", "exit"):
            parser.add_argument(f"--{phase}-ticks", type=int, required=phase in ("initial", "boot"),
                                help=f"Redstone ticks to allow in the {phase} phase")
    args = parser.parse_args(argv)
    try:
        if args.output.exists():
            raise FileExistsError(f"Output already exists: {args.output}")
        manifest = json.loads((args.candidate / "generated-manifest.json").read_text(encoding="utf-8"))
        world = args.candidate / "world"
        if inspect:
            document = inspect_saved_program(world, args.saved_world, manifest, control_actuators(_console_origin(manifest))["POWER"])
        else:
            phases = {key: value for key, value in vars(args).items() if key.endswith("_ticks") and value is not None}
            if args.all_apps:
                required = {"initial_ticks", "boot_ticks", "app_ticks", "action_ticks", "exit_ticks", "shutdown_ticks"}
                if set(phases) != required:
                    parser.error("--all-apps requires exactly initial, boot, app, action, exit and shutdown tick budgets")
                build = build_all_apps_scenario
            elif args.program:
                if set(phases) != {name+"_ticks" for name in ("initial", "boot", "editor", "home", "key", "action", "run", "shutdown")}:
                    parser.error("--program requires explicit initial, boot, editor, home, key, action, run and shutdown tick budgets")
                build = build_program_scenario
            else:
                if set(phases) != {name+"_ticks" for name in ("initial", "boot", "editor", "home")}:
                    parser.error("console mode requires exactly initial, boot, editor and home tick budgets")
                build = build_console_scenario
            document = build(world, manifest, **phases)
            if args.titles and not args.all_apps:
                add_boot_title_observations(world, manifest, document, home_step=-2 if args.program else -1)
        with args.output.open("x", encoding="utf-8") as stream:
            json.dump(document, stream, indent=2)
            stream.write("\n")
    except (KeyError, OSError, TypeError, ValueError, WorldWriteError) as exc:
        parser.exit(1, f"Native console check failed: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
