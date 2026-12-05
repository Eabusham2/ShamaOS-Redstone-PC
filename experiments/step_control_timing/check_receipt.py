"""Qualify the source-bound controller ticket fixture at a finite divider boundary."""
import argparse
from bisect import bisect_right
import gzip
import hashlib
import json
from pathlib import Path
import shutil
import subprocess

from shamaos.hardware.logic import template_for
from shamaos.hardware.memory import SUPPORT, repeater
from shamaos.hardware.routing import _wire_for_point
from shamaos.mchprs_import import export_world
from shamaos.model import Placement, Vec3
from shamaos.worldio import (AIR, NativeWorldReader, NativeWorldWriter, _Region,
                             _chunk_nbt, _decode_chunk)

ROOT = Path(__file__).resolve().parents[2]
RUNNER_SHA256 = "4d35567f88ba2609ef995619a06d70d87e28af02b343f6335128fb83270f6d8c"


def digest(path):
    value = hashlib.sha256()
    with Path(path).open("rb") as source:
        for chunk in iter(lambda: source.read(1 << 20), b""):
            value.update(chunk)
    return value.hexdigest()


def approach(start, level, dz, crossing):
    points = [start]
    while points[-1].z != crossing:
        # Leave isolated horizontal repeater sites along each rising approach.
        i = len(points)
        rise = points[-1].y < level and i > 4 and i % 8 in (1, 2, 3, 4)
        points.append(points[-1].offset(dy=int(rise), dz=dz))
    assert points[-1].y == level
    return points


def connect(points):
    straight = {i for i in range(1, len(points) - 1)
                if points[i - 1].y == points[i].y == points[i + 1].y and
                (points[i - 1].x == points[i].x == points[i + 1].x or
                 points[i - 1].z == points[i].z == points[i + 1].z)}
    refresh = [1]
    assert 1 in straight and len(points) - 2 in straight
    while len(points) - 1 - refresh[-1] > 12:
        refresh.append(max(i for i in straight if refresh[-1] < i <= refresh[-1] + 12))
    repeaters = {*refresh, len(points) - 2}
    for i, p in enumerate(points[1:-1], 1):
        if i in repeaters:
            q = points[i + 1]
            direction = {(1, 0): "east", (-1, 0): "west", (0, 1): "south", (0, -1): "north"}
            state = repeater(direction[q.x - p.x, q.z - p.z])
        else:
            state = _wire_for_point(points, i)
        yield Placement(p.offset(dy=-1), SUPPORT, "step-link")
        yield Placement(p, state, "step-link")


def build(directory):
    """Build the full promoted controller, retaining all 64 counter bits."""
    from itertools import chain
    import sqlite3
    from shamaos.hardware import clock_control
    from shamaos.hardware.clock_control import CHILD_TOPS, place_clock_control
    from shamaos.hardware.pulse import rotate_point
    from shamaos.system_build import clock_control_artifacts, synthesize_partition, synthesize_soc_shell

    if clock_control.TEMPLATE_SHA != "900b82062f7d9675fd7f42891372c386205007c3289f258a610a7bbef7831149":
        raise ValueError("the checked-in clock asset must first pass the ticket promotion gates")
    directory = Path(directory)
    mapped = directory / "control.json"
    synthesize_partition(ROOT, "shama_clock_control", mapped)
    artifacts = clock_control_artifacts(mapped)
    shell_path = directory / "shell.json"
    synthesize_soc_shell(ROOT, shell_path, clock_mapped=mapped)
    shell = json.loads(shell_path.read_bytes())["modules"]["shama_soc"]
    cells, nets = shell["cells"], shell["netnames"]
    macro = cells["u_clock_control"]["connections"]
    owner = cells["bus_owner_receipt"]
    pins = owner["connections"]
    tags = [cell for cell in cells.values() if cell["type"] == "DFF"
            and cell["connections"].get("Q") == macro["step_delivered_ticket"]]
    if (owner["type"] != "DFF_CLOCK_RECEIPT" or owner.get("parameters")
            or pins["C"] != macro["core_clk"] or pins["C"] != cells["u_cpu"]["connections"]["clk"]
            or pins["D"] != nets["bus_owner_next"]["bits"][:1]
            or pins["Q"] != nets["bus_owner"]["bits"][:1]
            or pins["Y"] != nets["core_clk_received"]["bits"]
            or len(tags) != 1 or tags[0].get("parameters")
            or tags[0]["connections"] != {"C": pins["Y"], "D": macro["step_issue_ticket"],
                                          "Q": macro["step_delivered_ticket"]}
            or nets["step_delivered_ticket"]["attributes"].get("init") != "0"):
        raise ValueError("the fixture requires the actual source-bound bus-owner C/D/Q/Y and zero tag")
    controller = place_clock_control(mapped, artifacts, surface_y=-61, maximum_y=285)
    children = dict(controller.children)
    step = children["u_step"]
    if step.graph.cell_count != 25 or step.native_geometry_fingerprint() != "8473f19ef769772302a1b1e6cd96e35524715104eb4ea4151ada2285a86b7e31":
        raise ValueError("the fixture requires the qualified 25-cell source STEP geometry")
    states = {}
    def add(placement):
        previous = states.setdefault(placement.pos, placement.block)
        if previous != placement.block:
            raise ValueError("conflicting literal clock fixture blocks")
    for placement in controller._additional_placements("control-interface"):
        add(placement)
    for name, child in children.items():
        if name != "u_raw_counter":
            for placement in child.iter_placements():
                add(placement)
    inputs = {name: vector[0] for name, vector in controller.input_ports.items()
              if name != "step_delivered_ticket"}
    inputs["reset_button"] = inputs["reset_button"].offset(dx=-1, dz=-1)
    outputs = {name: vector[0] for name, vector in controller.output_ports.items()
               if name != "time_counter"}
    outputs.update({"input_" + name: vector[0] for name, vector in controller.input_ports.items()})
    raw = children["u_raw_counter"]
    cut = raw.output_ports["value"][17].offset(dz=-1)
    inputs["divider_test_boundary"] = cut.offset(dz=-1)
    outputs["divider_test_contact"] = cut.offset(dz=1)
    registers = []
    preferred = ("request_ticket", "issued_ticket", "clock_hold", "divided_clock_active",
                 "reset_pulse_request", "reset_pulse_received", "issue", "released")
    for name, child in children.items():
        if name == "u_raw_counter":
            selected = [(role, child.role_to_cell[role]) for role in ("cleared_valid", "cleared_ticket")]
        else:
            for port, vector in (child.input_ports | child.output_ports).items():
                if len(vector) == 1:
                    outputs[name + "." + port] = vector[0]
            module = json.loads(artifacts[name].read_bytes())["modules"][CHILD_TOPS[name]]
            selected = []
            for cell, details in module["cells"].items():
                if details["type"] in ("CLOCK_GUARD", "CLOCK_GUARD_ACK"):
                    for pin, offset in template_for(details["type"]).pins.items():
                        outputs[name + "." + cell + "_" + pin] = child.cell_origins[cell].offset(offset.x, offset.y, offset.z)
                if details["type"] != "DFF":
                    continue
                aliases = [alias for alias, net in module["netnames"].items()
                           if net["bits"] == details["connections"]["Q"]]
                role = next((role for role in preferred if role in aliases), None)
                if role is None:
                    raise ValueError("unrecognized native controller register")
                selected.append((role, cell))
        for role, cell in selected:
            label = name + "." + role
            registers.append(label)
            for pin, offset in template_for("DFF").pins.items():
                outputs[label + "_" + pin] = child.cell_origins[cell].offset(offset.x, offset.y, offset.z)
    for index, point in enumerate(raw.output_ports["value"]):
        outputs[f"time_counter_{index}"] = point
    for name, cell in controller.metadata["wrapper_cells"].items():
        origin = controller.point(cell["origin"])
        for pin, offset in template_for(cell["type"]).pins.items():
            offset = rotate_point(offset, cell["rotation"])
            outputs[name + "_" + pin] = origin.offset(offset.x, offset.y, offset.z)
    remote = {}
    for role, kind, origin in (("owner", owner["type"], Vec3(7000, -60, 7100)),
                               ("tag", tags[0]["type"], Vec3(7120, -60, 7100))):
        for placement in template_for(kind).emitter(origin, role):
            add(placement)
        remote[role] = {pin: origin.offset(offset.x, offset.y, offset.z)
                        for pin, offset in template_for(kind).pins.items()}
        outputs.update({role + "_" + pin: point for pin, point in remote[role].items()})
        registers.append(role)
    inputs["owner_data"] = remote["owner"]["D"]
    routes = {}
    def route(name, source, sink, level, crossing):
        left, right = approach(source, level, 1, crossing), approach(sink, level, 1, crossing)
        dx = 1 if left[-1].x < right[-1].x else -1
        points = left + [Vec3(x, level, crossing) for x in range(left[-1].x + dx, right[-1].x, dx)] + right[::-1]
        placed = {placement.pos: placement.block for placement in connect(points)}
        for index in range(1, len(points) - 2):
            if placed[points[index]].name == placed[points[index + 1]].name == "minecraft:repeater":
                replace = index if index + 1 == len(points) - 2 else index + 1
                if replace in (1, len(points) - 2):
                    raise ValueError("cannot preserve isolated endpoint repeater")
                placed[points[replace]] = _wire_for_point(points, replace)
        if any(dict(state.properties)["delay"] != "1" for state in placed.values() if state.name == "minecraft:repeater"):
            raise ValueError("external ticket routes require spaced delay-1 repeaters")
        if any(placed[a].name == placed[b].name == "minecraft:repeater"
               for a, b in zip(points[1:-2], points[2:-1])):
            raise ValueError("external ticket repeaters must be separated by dust")
        for point, state in placed.items():
            add(Placement(point, state, "external-test-" + name))
        routes[name] = {"source": list(vars(source).values()), "sink": list(vars(sink).values()),
                        "level": level, "crossing": crossing}
    route("forward", outputs["core_clk"], remote["owner"]["C"], 200, 12000)
    route("data", outputs["step_issue_ticket"], remote["tag"]["D"], 208, 15250)
    route("tag_clock", remote["owner"]["Y"], remote["tag"]["C"], 216, 14000)
    route("return", remote["tag"]["Q"], controller.input_ports["step_delivered_ticket"][0], 224, 15000)
    if len(registers) != 13 or sum(len(p) for p in controller.input_ports.values()) + sum(len(p) for p in controller.output_ports.values()) != 75:
        raise ValueError("the controller fixture lost a monitored register or public terminal")
    database = sqlite3.connect(directory / "staging.sqlite3")
    database.executescript("PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF; CREATE TABLE blocks(x INTEGER,y INTEGER,z INTEGER,pid INTEGER,cx INTEGER,cz INTEGER,PRIMARY KEY(x,y,z)) WITHOUT ROWID; CREATE TRIGGER collision BEFORE INSERT ON blocks WHEN EXISTS(SELECT 1 FROM blocks WHERE x=NEW.x AND y=NEW.y AND z=NEW.z AND pid!=NEW.pid) BEGIN SELECT RAISE(ABORT,'different block overlap'); END;")
    palette, ids, batch, cut_count = [], {}, [], 0
    for placement in chain(raw.iter_placements(), (Placement(p, s, "fixture") for p, s in states.items())):
        if placement.pos == cut:
            if placement.block.name != "minecraft:redstone_wire":
                raise ValueError("finite divider boundary is not its original output dust")
            cut_count += 1
            continue
        state = placement.block
        if state not in ids:
            ids[state] = len(palette)
            palette.append(state)
        p = placement.pos
        batch.append((p.x, p.y, p.z, ids[state], p.x // 16, p.z // 16))
        if len(batch) == 8192:
            database.executemany("INSERT OR IGNORE INTO blocks VALUES(?,?,?,?,?,?)", batch)
            batch.clear()
    if batch:
        database.executemany("INSERT OR IGNORE INTO blocks VALUES(?,?,?,?,?,?)", batch)
    if cut_count != 1:
        raise ValueError("the finite test must remove exactly one declared divider dust block")
    database.execute("CREATE INDEX chunk_order ON blocks(cx,cz,y,z,x)")
    database.commit()
    with NativeWorldWriter(directory / "world", surface_y=-61, spawn_platform=False, max_cached_chunks=8) as writer:
        cursor = database.execute("SELECT x,y,z,pid FROM blocks INDEXED BY chunk_order ORDER BY cx,cz,y,z,x")
        while rows := cursor.fetchmany(8192):
            for x, y, z, pid in rows:
                writer.set_block(Placement(Vec3(x, y, z), palette[pid], "fixture"))
        geometry = writer.validate()
    database.close()
    if geometry["status"] != "passed" or geometry["assigned_blocks"] != 2537635:
        raise ValueError("the saved native fixture differs from its measured complete inventory")
    exported = export_world(directory / "world", directory / "world.jsonl")
    def coordinates(points):
        return {name: [point.x, point.y, point.z] for name, point in points.items()}
    receipt = {"native_geometry": geometry, "step_cells": 25, "public_terminals": 75,
               "registers": registers, "declared_divider_cut": [cut.x, cut.y, cut.z],
               "full_64_bit_counter_retained": True, "default_core_div_bit": 17,
               "production_wrapper_sha256": clock_control.TEMPLATE_SHA,
               "raw_counter_asset_sha256": hashlib.sha256(raw.layout).hexdigest(),
               "step_geometry_sha256": step.native_geometry_fingerprint(),
               "world_sha256": exported["stream_sha256"], "routes": routes,
               "mapped_children_sha256": {name: digest(path) for name, path in artifacts.items()},
               "external_tag_transport_verified": False, "complete_machine_runtime_verified": False}
    (directory / "fixture.json").write_text(json.dumps(receipt, indent=2) + "\n")
    return coordinates(inputs), coordinates(outputs), receipt


def make_scenario(inputs, outputs):
    expected_inputs = {"clk", "divider_test_boundary", "owner_data", "pause_switch",
                       "power_switch", "reset_button", "shutdown_ready", "step_button"}
    if set(inputs) != expected_inputs:
        raise ValueError("the controller scenario requires its actual ticket interface without a host acknowledgment")
    events = {}
    def at(tick, **values):
        events.setdefault(tick, {}).update(values)
    at(0, power_switch=True, pause_switch=True, owner_data=True)
    for start, stop in ((4000, 35000), (99000, 135000)):
        for tick in range(start, stop, 70):
            at(tick, clk=True)
            at(tick + 35, clk=False)
    for tick in (60000, 64000, 68000, 76000, 80000, 84000, 88000, 156000, 160000, 164000, 168000):
        at(tick, divider_test_boundary=True)
        at(tick + 2100, divider_test_boundary=False)
    for tick in (148000, 149700):
        at(tick, divider_test_boundary=True)
        at(tick + 700, divider_test_boundary=False)
    for tick, width in ((55000, 119), (61000, 119), (75000, 16000), (100000, 119),
                        (102000, 119), (149000, 119), (151000, 17000)):
        at(tick, step_button=True)
        at(tick + width, step_button=False)
    at(101000, reset_button=True)
    at(106000, reset_button=False)
    at(140000, pause_switch=False)
    at(148500, pause_switch=True)
    at(147000, owner_data=False)
    times = sorted(events)
    steps = [{"ticks": b - a, "drive": events[a]} for a, b in zip(times, times[1:] + [200000])]
    steps[-1]["expect"] = {"core_clk": False, "rst": False, "clock_hold": True,
        "u_step.request_ticket_Q": False, "u_step.issued_ticket_Q": False,
        "u_step.delivered_ticket": False, "tag_Q": False, "owner_Q": False}
    return {"inputs": inputs, "outputs": outputs, "initial_ticks": 0, "capture_trace": True,
            "trace_outputs": sorted(outputs), "steps": steps}


def edges(samples):
    return [i for i in range(1, len(samples)) if samples[i] != samples[i - 1]]


def qualify_ticket_transport(*, source_clock, source_data, source_q,
                             remote_clock, remote_data, remote_q):
    """Check complete C/D transport and each native DFF's pre-edge ticket.

    This does not qualify setup/hold, the return route, or unrelated storage.
    Both clocks and both data polarities must actually be exercised before
    pairing edges, so missing or empty traces cannot qualify by truncation.
    """
    traces = (source_clock, source_data, source_q, remote_clock, remote_data, remote_q)
    if (not source_clock or any(len(values) != len(source_clock) for values in traces)
            or any(type(value) is not bool for values in traces for value in values)):
        raise ValueError("ticket transport requires complete equally sized boolean traces")
    if source_clock[0] or remote_clock[0]:
        raise ValueError("ticket transport requires an observed initial low clock phase")
    delays, counts = [], []
    for name, source, receiver in (("C", source_clock, remote_clock),
                                   ("D", source_data, remote_data)):
        issued, received = edges(source), edges(receiver)
        if len(issued) < 4 or len(issued) != len(received):
            raise ValueError(f"ticket transport {name} needs matching non-vacuous edge counts")
        if ({source[t] for t in issued} != {False, True}
                or any(source[a] != receiver[b] for a, b in zip(issued, received))):
            raise ValueError(f"ticket transport {name} changed edge polarity")
        measured = {b - a for a, b in zip(issued, received)}
        if len(measured) != 1 or min(measured) <= 0:
            raise ValueError(f"ticket transport {name} needs one positive delay for every edge")
        delay = min(measured)
        if source[:-delay] != receiver[delay:]:
            raise ValueError(f"ticket transport {name} changed the complete source waveform")
        delays.append(delay)
        counts.append(len(issued))
    if delays[0] != delays[1]:
        raise ValueError("ticket transport C and D delays differ")

    issued = [t for t in edges(source_clock) if source_clock[t]]
    received = [t for t in edges(remote_clock) if remote_clock[t]]
    if not issued or len(issued) != len(received):
        raise ValueError("ticket transport needs every issued rising edge at the receiver")
    tickets = []
    for a, b in zip(issued, received):
        ticket = source_data[a]
        if (a + 7 >= len(source_q) or b + 7 >= len(remote_q)
                or source_q[a + 7] != ticket or remote_data[b] != ticket
                or remote_q[b + 7] != ticket):
            raise ValueError(f"ticket transport changed issued edge identity at {a}/{b}")
        tickets.append(ticket)
    return {"delay_rt": delays[0], "clock_edges": counts[0], "data_edges": counts[1],
            "issued_edges": len(issued), "tickets": tickets}


def make_reopen_scenario(reference, *, start_tick, end_tick, traced_signals,
                         initial_expected, final_expected):
    """Replay a pending-ticket interval while retaining saved powered pads.

    Only the released STEP and finite-divider pads remain host inputs. Power,
    PAUSE and owner data stay in the actual restored native world; a delivered
    ticket is never supplied by the host.
    """
    moving = {"step_button", "divider_test_boundary"}
    saved_drives = {"clk": False, "divider_test_boundary": False, "owner_data": True,
                    "pause_switch": True, "power_switch": True, "reset_button": False,
                    "shutdown_ready": False, "step_button": False}
    if (set(reference["inputs"]) != set(saved_drives) or reference.get("initial_ticks", 0) != 0
            or type(start_tick) is not int or type(end_tick) is not int
            or not 0 < start_tick < end_tick):
        raise ValueError("reopen needs the original finite-divider interface and interval")
    if (len(set(traced_signals)) != len(traced_signals)
            or not set(traced_signals) <= set(reference["outputs"])
            or any(not set(values) <= set(traced_signals)
                   or any(type(value) is not bool for value in values.values())
                   for values in (initial_expected, final_expected))):
        raise ValueError("reopen expectations must use declared traced contacts")
    events = []
    tick = 0
    for step in reference["steps"]:
        drive = step.get("drive", {})
        if (type(step["ticks"]) is not int or step["ticks"] <= 0
                or not set(drive) <= set(saved_drives)
                or any(type(value) is not bool for value in drive.values())):
            raise ValueError("reopen source has an invalid event")
        events.append((tick, drive))
        tick += step["ticks"]
    if end_tick > tick:
        raise ValueError("reopen interval extends beyond the original trajectory")
    state = {name: False for name in saved_drives}
    for tick, drive in events:
        if tick >= start_tick:
            break
        state.update(drive)
    if state != saved_drives:
        raise ValueError("reopen requires released STEP/divider and saved static power/PAUSE/data")
    replay = {start_tick: {}}
    for tick, drive in events:
        if not start_tick <= tick < end_tick:
            continue
        if any(name not in moving and value != state[name] for name, value in drive.items()):
            raise ValueError("reopen interval changes a saved static control")
        selected = {name: value for name, value in drive.items() if name in moving}
        if selected:
            replay.setdefault(tick, {}).update(selected)
        state.update(drive)
    if state != saved_drives or not any(drive.get("divider_test_boundary") is True for drive in replay.values()):
        raise ValueError("reopen needs a complete divider phase ending with released input pads")
    times = sorted(replay)
    steps = [{"ticks": b - a, "drive": replay[a]}
             for a, b in zip(times, times[1:] + [end_tick])]
    steps[0].update(expect=dict(initial_expected), continuous=True)
    steps[-1]["expect"] = dict(final_expected)
    return {"inputs": {name: list(reference["inputs"][name]) for name in sorted(moving)},
            "outputs": {name: list(reference["outputs"][name]) for name in traced_signals},
            "initial_ticks": 0, "capture_trace": True, "trace_outputs": list(traced_signals),
            "steps": steps}


def cut_saved_route(source_world, destination, position, *, expected_name):
    """Remove one signal block from a disposable copied native test world.

    All other chunk records and comparator entities remain exact. The source
    save is immutable, and the normal writer's collision rules stay intact.
    """
    source_world, destination = Path(source_world), Path(destination)
    if (destination.exists() or destination.is_symlink()
            or destination.resolve().is_relative_to(source_world.resolve())
            or expected_name not in {"minecraft:redstone_wire", "minecraft:repeater"}):
        raise ValueError("route cut requires a fresh external disposable destination and signal block")
    before = NativeWorldReader(source_world).get_block(position)
    if before.name != expected_name:
        raise ValueError("route cut does not point at its expected genuine signal block")
    originals = {path.name: digest(path) for path in (source_world / "region").glob("*.mca")}
    cx, cz = position.x // 16, position.z // 16
    name = f"r.{cx // 32}.{cz // 32}.mca"
    index = (cx & 31) + (cz & 31) * 32
    source_region = _Region(source_world / "region" / name)
    records = {slot: hashlib.sha256(source_region.record(slot)).hexdigest()
               for slot in source_region.locations() if slot != index}
    root = source_region.read(index)
    entities = root["block_entities"].snbt()
    chunk = _decode_chunk(root, cx, cz)
    section = chunk.sections[position.y // 16]
    cell = ((position.y & 15) << 8) | ((position.z & 15) << 4) | (position.x & 15)
    if AIR not in section.lookup:
        section.lookup[AIR] = len(section.palette)
        section.palette.append(AIR)
    section.indices[cell] = section.lookup[AIR]
    encoded = next(entry for entry in _chunk_nbt(chunk)["sections"] if int(entry["Y"]) == position.y // 16)
    target = next(entry for entry in root["sections"] if int(entry["Y"]) == position.y // 16)
    target["block_states"] = encoded["block_states"]
    expected = chunk.fingerprint()
    shutil.copytree(source_world, destination)
    region = _Region(destination / "region" / name)
    region.write(index, root)
    region.compact()
    reopened = _Region(destination / "region" / name)
    saved = reopened.read(index)
    if (_decode_chunk(saved, cx, cz).fingerprint() != expected
            or saved["block_entities"].snbt() != entities
            or {slot: hashlib.sha256(reopened.record(slot)).hexdigest()
                for slot in reopened.locations() if slot != index} != records):
        raise ValueError("route cut changed an unrelated native block, chunk or comparator")
    after = {path.name: digest(path) for path in (destination / "region").glob("*.mca")}
    source_after = {path.name: digest(path) for path in (source_world / "region").glob("*.mca")}
    if (source_after != originals or set(after) != set(originals)
            or {key for key in originals if originals[key] != after[key]} != {name}
            or NativeWorldReader(destination).get_block(position) != AIR):
        raise ValueError("route cut failed its immutable-source and one-region readback checks")
    return {"removed_position": [position.x, position.y, position.z],
            "removed_before": {"name": before.name, "properties": dict(before.properties)},
            "changed_region": name, "changed_region_sha256": after[name],
            "source_unchanged": True, "other_chunk_records_unchanged": True,
            "comparator_entities_unchanged": True}


def check(trace, receipt):
    """Qualify the finite full-controller fixture, not the complete machine."""
    assert trace["status"] == "passed" and trace["ticks"] == 200000
    assert trace["pending_ticks_after_scenario"] == 0
    assert trace["decoded_nonair_blocks"] == trace["initialized_nonair_blocks"]
    signals = trace["traces"]
    assert all(len(values) == 200000 and all(type(value) is bool for value in values)
               for values in signals.values())
    transport = qualify_ticket_transport(source_clock=signals["u_step.issued_ticket_C"],
        source_data=signals["u_step.issued_ticket_D"], source_q=signals["u_step.issued_ticket_Q"],
        remote_clock=signals["tag_C"], remote_data=signals["tag_D"], remote_q=signals["tag_Q"])
    assert transport["delay_rt"] == 1856
    apertures = {}
    assert len(receipt["registers"]) == 13
    for role in receipt["registers"]:
        data, clock, q = (signals[role + "_" + pin] for pin in "DCQ")
        clocks = [tick for tick in edges(clock) if clock[tick]]
        changes, expected, previous, setup, hold = edges(data), [], q[0], [], []
        assert clocks, (role, "unexercised register")
        for tick in clocks:
            index = bisect_right(changes, tick)
            setup.append(tick - (changes[index - 1] if index else 0))
            hold.append((changes[index] if index < len(changes) else len(data)) - tick)
            assert tick + 7 < len(q) and q[tick + 7] == data[tick], (role, tick)
            if data[tick] != previous:
                expected.append(tick + 7)
                previous = data[tick]
        assert min(setup) >= 8 and min(hold) >= 2, (role, min(setup), min(hold))
        assert edges(q) == expected, (role, "unexpected Q transition")
        phases = [b - a for a, b in zip(edges(clock), edges(clock)[1:])]
        assert not phases or min(phases) >= 12, (role, phases)
        apertures[role] = {"rising_edges": len(clocks), "minimum_setup_rt": min(setup),
                           "minimum_hold_rt": min(hold), "minimum_complete_phase_rt": min(phases, default=None)}
    core, issued, owner, remote = (edges(signals[name]) for name in
                                   ("core_clk", "u_step.issued_ticket_C", "owner_C", "tag_C"))
    assert len(core) == len(issued) == len(owner) == len(remote) > 0
    assert len({b - a for a, b in zip(core, issued)}) == 1 and issued[0] > core[0]
    assert edges(signals["owner_Y"]) == [tick + 1 for tick in owner]
    assert not signals["core_clk"][0] and not signals["core_clk"][-1] and len(core) % 2 == 0
    pulses = list(zip(core[::2], core[1::2]))
    normal = [(a, b) for a, b in pulses if b - a in (2100, 700)]
    raw = [(a, b) for a, b in pulses if b - a == 35]
    assert len(pulses) == len(normal) + len(raw) and raw and len(normal) == 4
    windows = {"first_step": (55000, 75000, 1), "held_step": (75000, 100000, 1),
               "reset_cancelled": (100000, 148000, 0), "run_before_pause": (148000, 149700, 1),
               "step_after_run": (149700, 200000, 1)}
    controls = {}
    for name, (start, stop, count) in windows.items():
        observed = [(a, b) for a, b in normal if start <= a < stop]
        assert len(observed) == count, (name, observed)
        controls[name] = observed
    requests = edges(signals["u_step.request_ticket_Q"])
    request_clocks = [tick for tick in edges(signals["u_step.request_ticket_C"])
                      if signals["u_step.request_ticket_C"][tick]]
    assert len(requests) == len(request_clocks) == 4
    for start, stop in ((55000, 61000), (75000, 100000), (100000, 102000), (149000, 154000)):
        assert len([tick for tick in requests if start < tick < stop]) == 1
        assert len([tick for tick in request_clocks if start < tick < stop]) == 1
    assert all(signals[name][139000] for name in
               ("u_step.request_ticket_Q", "u_step.issued_ticket_Q", "u_step.delivered_ticket", "tag_Q"))
    assert not signals["rst"][139000] and signals["clock_hold"][139000]
    rises = [tick for tick in core if signals["core_clk"][tick]]
    local = [tick for tick in issued if signals["u_step.issued_ticket_C"][tick]]
    receiving = [tick for tick in remote if signals["tag_C"][tick]]
    assert len(rises) == len(local) == len(receiving) == transport["issued_edges"]
    run, = [index for index, tick in enumerate(rises) if 148000 <= tick < 149700]
    step, = [index for index, tick in enumerate(rises) if 149700 <= tick < 156000]
    assert step == run + 1
    data_changes = [tick for tick in edges(signals["u_step.issued_ticket_D"]) if local[run] < tick < local[step]]
    assert data_changes and data_changes[-1] < local[step] < receiving[run] < receiving[step]
    assert signals["tag_D"][receiving[run]] != signals["u_step.issued_ticket_D"][local[step]]
    assert not signals["owner_Q"][receiving[run] + 7] and signals["tag_Q"][receiving[run] + 7]
    tag, returned = edges(signals["tag_Q"]), edges(signals["u_step.delivered_ticket"])
    assert len(tag) == len(returned) >= 4 and {signals["tag_Q"][tick] for tick in tag} == {False, True}
    delays = {b - a for a, b in zip(tag, returned)}
    assert len(delays) == 1 and min(delays) == 1674
    delay = min(delays)
    assert signals["tag_Q"][:-delay] == signals["u_step.delivered_ticket"][delay:]
    publications = []
    for tick in (tick for tick in edges(signals["rst"]) if not signals["rst"][tick]):
        value = sum(int(signals[f"time_counter_{index}"][tick]) << index for index in range(64))
        assert value == 0, (tick, value)
        publications.append(tick)
    assert len([tick for tick in publications if 106000 < tick < 139000]) == 1
    return {"status": "qualified native controller ticket fixture at declared finite divider boundary",
            "coverage": "13 named FFs and64 published counter bits; not all raw-counter storage timing",
            "ticket_transport": transport, "return_transport_rt": delay, "apertures": apertures,
            "normal_pulses": normal, "raw_reset_pulses": len(raw), "controls": controls,
            "accepted_requests": requests, "zero_counter_publications_rt": publications,
            "pending_ticks_at_end": 0, "external_tag_transport_verified": False,
            "complete_machine_runtime_verified": False,
            "remaining_gates": ["global shell transport", "natural default divider", "cold/full-world runtime"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--runner", type=Path, required=True)
    parser.add_argument("--prepare-only", action="store_true")
    args = parser.parse_args()
    if digest(args.runner) != RUNNER_SHA256:
        raise ValueError("unexpected terrain runner")
    yosys = shutil.which("yosys")
    version = subprocess.run([yosys, "-V"], capture_output=True, text=True, check=True).stdout if yosys else ""
    if not version.startswith("Yosys 0.33 "):
        raise ValueError("the measured clock fixture requires Yosys 0.33")
    sources = sorted([*ROOT.glob("rtl/*.sv"), *ROOT.glob("rtl/*.svh"), *ROOT.glob("src/shamaos/**/*.py"),
                      *ROOT.glob("synth/*"), Path(__file__).resolve()])
    source_hashes = {str(path.relative_to(ROOT)): digest(path) for path in sources}
    args.output.mkdir(parents=True, exist_ok=False)
    inputs, outputs, receipt = build(args.output)
    scenario = args.output / "scenario.json"
    scenario.write_text(json.dumps(make_scenario(inputs, outputs)))
    receipt.update(source_root=str(ROOT), source_sha256=source_hashes,
                   scenario_sha256=digest(scenario), runner_sha256=RUNNER_SHA256,
                   yosys_version=version.strip(), yosys_sha256=digest(Path(yosys)))
    if args.prepare_only:
        receipt["status"] = "saved fixture prepared; native execution not performed"
    else:
        raw = args.output / "trace.json.gz"
        with gzip.open(raw, "wb", compresslevel=1) as dest, subprocess.Popen(
            [str(args.runner.resolve()), str(args.output / "world.jsonl"), str(scenario), "100000"],
            stdout=subprocess.PIPE,
        ) as proc:
            shutil.copyfileobj(proc.stdout, dest)
            if proc.wait():
                raise RuntimeError(f"terrain runner failed ({proc.returncode})")
        with gzip.open(raw, "rb") as source:
            trace = json.load(source)
        assert receipt["scenario_sha256"] == trace["scenario_sha256"]
        assert receipt["world_sha256"] == trace["imported_stream_sha256"]
        receipt.update(check(trace, receipt))
    assert {str(path.relative_to(ROOT)): digest(path) for path in sources} == source_hashes, "source changed during verification"
    receipt["source_tree_verified_unchanged"] = True
    (args.output / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
    print(json.dumps(receipt, indent=2))


if __name__ == "__main__":
    main()
