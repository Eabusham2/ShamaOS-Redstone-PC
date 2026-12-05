"""Physical production-input stimulus and chronological FIFO trace oracle.

Preparation and in-memory samples do not certify a native component. The file
review entry point requires the exact production source/map, actual placement
and saved actuators, and a fully verified bounded-memory native trace reader.
No engine, synthesis, geometry, or worker process is started by this module.
"""
from __future__ import annotations

from dataclasses import dataclass
from bisect import bisect_right
import hashlib
import json
import os
from pathlib import Path
import tempfile
from typing import Mapping


INPUT_SOURCE_SHA256 = "c55581cc8c399d5ca5460a70bc807fe54554e7cd7c7cdcdf9233e25f4ff0eba9"
INPUT_MAP_SHA256 = "43137796420f87fc257b674c71d60a20d4c1895902856e98094ddd4eef4591e2"
PRIORITY = (8, 9, 7, 6, 0, 1, 2, 3, 4, 5)
INPUT_WIDTHS = {"clk": 1, "rst": 1, "kb_rows": 8, "kb_cols": 8,
                "controller": 10, "event_ack": 1, "event_ack_data": 26}
OUTPUT_WIDTHS = {"event_valid": 1, "event_code": 8, "key_code": 8,
                 "controller_latched": 10, "input_overflow": 1,
                 "queued_count": 8, "keyboard_shift": 1}
STATE_WIDTHS = {**{f"fifo[{slot}]": 26 for slot in range(16)},
                "capture_epoch": 53, "count_storage": 17, "prev_rows": 8,
                "prev_cols": 8, "prev_controller": 10, "prev_event_ack": 1,
                "keyboard_shift": 1, "input_overflow": 1}
GATES = {"setup_rt": 12, "hold_rt": 12, "half_period_rt": 35,
         "period_rt": 70, "clock_to_Q_rt": 7}


def keyboard_banks():
    """Physical key legends used by the chronological source/mapped oracle."""
    base = [*b"ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789", 0x20, 0x0D, 0x08, 0x09,
            *b".,-_/+=:", *b"[]()!?*;", 0x80, 0x81, 0x82, 0x83, 0x1B, 0x7F, 0x20, 0]
    shifted = list(base)
    shifted[:26] = b"abcdefghijklmnopqrstuvwxyz"
    shifted[40:48] = b"\"'<>\\|@`"
    shifted[48:56] = b"{}#$%&^~"
    return base + shifted


KEYS = keyboard_banks()


def universal(record):
    return 0x16 <= (record & 255) <= 0x19


class InputQueue:
    """The existing chronological oracle, including its one-epoch capture bank.

    ``records`` is the logical incoming epoch, as in the RTL vector producer.
    ``state`` and the returned packed observation are the physical state after
    the current receiving edge. Unoccupied FIFO lanes are always compared.
    The optional stream preserves the existing source/mapped vector format.
    """
    def __init__(self, depth=16, stream=None):
        if type(depth) is not int or not 1 <= depth <= 16:
            raise ValueError("input FIFO depth must be between one and sixteen")
        self.depth, self.stream = depth, stream
        self.records = []
        self.shift = self.overflow = self.prev_ack = False
        self.prev_controller = self.prev_rows = self.prev_cols = 0
        self.edges = 0
        self.state = {}
        self.observed = 0

    @classmethod
    def from_physical_state(cls, state):
        """Reference reconstruction only; no native evidence or host seed API.

        Physical Q is one epoch behind this chronological object's logical
        state. Apply the saved capture exactly once with the saved history,
        using the existing algorithm, while retaining the original visible Q.
        """
        if (not isinstance(state, Mapping) or set(state) != set(STATE_WIDTHS)
                or any(type(state[name]) is not int or not 0 <= state[name] < 1 << width
                       for name, width in STATE_WIDTHS.items())):
            raise ValueError("reconstruction requires every exact bounded physical input state word")
        one_hot = state["count_storage"] ^ 1
        if one_hot == 0 or one_hot.bit_count() != 1:
            raise ValueError("count_storage must contain a complemented empty one-hot occupancy")
        count = one_hot.bit_length() - 1
        if count > 16 or any(state[f"fifo[{i}]"] for i in range(count, 16)):
            raise ValueError("physical occupancy or unused FIFO lanes are invalid")
        records = [state[f"fifo[{i}]"] for i in range(count)]
        if any(not ((record & 255) == 1 and (record >> 8 & 255) in KEYS[0:63] + KEYS[64:127]
                    or 0x10 <= (record & 255) <= 0x19 and (record >> 8 & 255) == 0) for record in records):
            raise ValueError("occupied physical FIFO contains an invalid record")
        model = cls()
        model.records = records
        model.shift, model.overflow = bool(state["keyboard_shift"]), bool(state["input_overflow"])
        model.prev_rows, model.prev_cols = state["prev_rows"], state["prev_cols"]
        model.prev_controller, model.prev_ack = state["prev_controller"], bool(state["prev_event_ack"])
        capture = state["capture_epoch"]
        model.edge(rows=capture & 255, cols=capture >> 8 & 255, controller=capture >> 16 & 1023,
                   ack=bool(capture >> 26 & 1), payload=capture >> 27)
        if model.state != dict(state):
            raise ValueError("physical input reconstruction changed saved Q state")
        model.edges = 0
        return model

    def edge(self, *, reset=False, rows=0, cols=0, controller=0, ack=False, payload=0):
        if (type(reset) is not bool or type(ack) is not bool
                or any(type(value) is not int or not 0 <= value < (1 << width)
                       for value, width in ((rows, 8), (cols, 8), (controller, 10), (payload, 26)))):
            raise ValueError("input epoch must contain exact Boolean controls and bounded integer buses")
        visible_records = list(self.records)
        visible_shift, visible_overflow = self.shift, self.overflow
        previous = (self.prev_rows, self.prev_cols, self.prev_controller, self.prev_ack)
        if reset:
            self.records.clear()
            self.shift = self.overflow = self.prev_ack = False
            self.prev_controller = self.prev_rows = self.prev_cols = 0
            visible_records = []
            visible_shift = visible_overflow = False
            previous = (0, 0, 0, False)
        else:
            if ack and not self.prev_ack and payload in self.records:
                self.records.remove(payload)  # Oldest identical payload only.
            arrivals = [(controller << 16) | (0x10 + i) for i in PRIORITY
                        if (controller & ~self.prev_controller) & (1 << i)]
            if rows.bit_count() == cols.bit_count() == 1 and (rows, cols) != (self.prev_rows, self.prev_cols):
                key = (rows.bit_length() - 1) * 8 + cols.bit_length() - 1
                if key == 63:
                    self.shift = not self.shift
                else:
                    arrivals.append((controller << 16) | (KEYS[64 * self.shift + key] << 8) | 1)
            evicted = False
            for record in arrivals:
                if len(self.records) < self.depth:
                    self.records.append(record)
                else:
                    self.overflow = True
                    if universal(record) and not evicted:
                        for victim in reversed(range(len(self.records))):
                            if not universal(self.records[victim]):
                                self.records.pop(victim)
                                self.records.append(record)
                                evicted = True
                                break
            self.prev_rows, self.prev_cols = rows, cols
            self.prev_ack, self.prev_controller = ack, controller
        head = next((record for record in visible_records if universal(record)),
                    visible_records[0] if visible_records else (0 if reset else controller << 16))
        observed = (int(visible_shift) << 36 | len(visible_records) << 28 | int(visible_overflow) << 27 |
                    head << 1 | bool(visible_records))
        for slot, record in enumerate(visible_records):
            observed |= record << (37 + 26 * slot)
        pins = (int(reset) << 53 | rows << 45 | cols << 37 | controller << 27 | int(ack) << 26 | payload)
        capture = 0 if reset else rows | cols << 8 | controller << 16 | int(ack) << 26 | payload << 27
        self.state = {**{f"fifo[{slot}]": visible_records[slot] if slot < len(visible_records) else 0
                         for slot in range(self.depth)},
                      "capture_epoch": capture, "count_storage": (1 << len(visible_records)) ^ 1,
                      "prev_rows": previous[0], "prev_cols": previous[1],
                      "prev_controller": previous[2], "prev_event_ack": int(previous[3]),
                      "keyboard_shift": int(visible_shift), "input_overflow": int(visible_overflow)}
        if self.stream is not None:
            self.stream.write(f"{pins:x} {observed:x}\n")
        self.edges += 1
        self.observed = observed
        return observed

    def type_key(self, column):
        self.edge(rows=1, cols=1 << (column % 8))
        self.edge()

    def press(self, control):
        self.edge(controller=1 << control)
        self.edge()


@dataclass(frozen=True)
class InputEpoch:
    label: str
    reset: bool
    rows: int
    cols: int
    controller: int
    ack: bool
    payload: int
    observed: int
    state: Mapping[str, int]

    @property
    def raw(self):
        return {"rst": int(self.reset), "kb_rows": self.rows, "kb_cols": self.cols,
                "controller": self.controller, "event_ack": int(self.ack), "event_ack_data": self.payload}


def input_lifecycle_vectors(*, terminal_mode="empty"):
    """Deterministic full-depth directed cases; no internal state is seeded."""
    if terminal_mode not in ("empty", "occupied"):
        raise ValueError("input terminal mode must be empty or occupied")
    queue, vectors = InputQueue(16), []

    def edge(label="release", **pins):
        args = dict(reset=False, rows=0, cols=0, controller=0, ack=False, payload=0) | pins
        observed = queue.edge(**args)
        vectors.append(InputEpoch(label, **args, observed=observed, state=dict(queue.state)))

    def key(index, label="key", controller=0):
        edge(label, rows=1 << (index // 8), cols=1 << (index % 8), controller=controller)
        edge()

    def fill(pattern="ordinary"):
        for index in range(16):
            if pattern == "urgent" or pattern == "mixed" and index % 2:
                edge("fill-urgent", controller=1 << (6 + index % 4))
                edge()
            else:
                key(index, "fill-ordinary")

    edge("reset", reset=True)
    edge("eleven-simultaneous", rows=1, cols=1, controller=0x3ff)
    edge("held-controller", rows=1, cols=1, controller=0x3ff)
    edge()
    edge("reset-occupied", reset=True)
    fill()
    edge("ordinary-overflow", rows=2, cols=1, controller=0x3f)
    edge()
    edge("urgent-eviction", rows=1, cols=2, controller=0x3c0)
    edge()
    # Head/middle/tail payloads participate in ACKs with urgent arrival.
    # Identical urgent payloads still remove only their oldest occurrence.
    for pattern in ("ordinary", "mixed", "urgent"):
        for position in (0, 7, 15):
            edge("reset-occupied", reset=True)
            fill(pattern)
            payload = queue.records[position]
            edge("ack-with-urgent", ack=True, payload=payload, controller=0x3ff, rows=1, cols=1)
            edge("held-ack-changed-payload", ack=True, payload=0x3ffffef)
            edge()
            edge("repeated-ack", ack=True, payload=payload)
            edge()
            edge("malformed-ack", ack=True, payload=0x3ffffef)
            edge()
    edge("reset-occupied", reset=True)
    for _ in range(3):
        key(0, "duplicate-payload")
    edge("exact-ack", ack=True, payload=0x4101)
    edge("held-ack", ack=True, payload=0x4101)
    edge("held-ack-changed-payload", ack=True, payload=0x4201)
    edge()
    for _ in range(2):
        edge("repeated-ack", ack=True, payload=0x4101)
        edge()
    edge("stale-ack", ack=True, payload=0x4101)
    edge()
    # A snapshot includes all ten controller bits, survives physical release,
    # and participates in exact-payload rather than event-code-only ACKs.
    for control in range(10):
        edge("reset", reset=True)
        mask = 1 << control
        key(0, "controller-snapshot", mask)
        record = mask << 16 | 0x4101
        edge("malformed-ack", ack=True, payload=0x4101)
        edge()
        edge("exact-snapshot-ack", ack=True, payload=record)
        edge()
        edge("stale-ack", ack=True, payload=record)
        edge()
    # Invalid multi-row/column intersections must not manufacture a key;
    # valid transitions without an intervening zero still generate edges.
    edge("reset", reset=True)
    for rows, cols in ((3, 1), (1, 3), (3, 3), (0, 1), (1, 0)):
        edge("matrix-chord", rows=rows, cols=cols)
        edge()
    for index in (0, 1, 8, 9):
        edge("adjacent-key", rows=1 << (index // 8), cols=1 << (index % 8))
    edge()
    edge("shift-toggle", rows=128, cols=128)
    edge("shift-held", rows=128, cols=128)
    edge("shift-held", rows=128, cols=128)
    edge()
    for index in (0, 25, 40, 47, 48, 55):
        key(index, "shifted-key")
    edge("reset-occupied", reset=True, rows=128, cols=128, controller=0x3ff,
         ack=True, payload=0x4101)
    edge()
    key(0, "reset-cleared-shift")
    # Both complete key banks exercise every raw/history matrix bit and the
    # high key-code bits. Drain each exact payload so capacity cannot hide a
    # decoder defect behind ordinary overflow.
    edge("reset-occupied", reset=True)
    for bank in range(2):
        if bank:
            edge("shift-toggle", rows=128, cols=128)
            edge()
        for index in range(63):
            key(index, "matrix-bank-key")
            edge("matrix-key-ack", ack=True, payload=queue.records[-1])
            edge()
    # Reuse all slots through complete non-head drains and refills.
    for round_number in range(2):
        edge("reset-occupied", reset=True)
        fill()
        while queue.records:
            payload = queue.records[-1]
            edge("non-head-drain", ack=True, payload=payload)
            edge()
    if terminal_mode == "empty":
        edge("final-reset", reset=True)
        for _ in range(3):
            edge("final-empty")
    else:
        edge("persist-reset", reset=True)
        key(63, "persist-shift")
        for _ in range(16):
            key(0, "persist-duplicate")
        held = dict(controller=0x3ff, rows=1, cols=1)
        edge("persist-urgent-overflow", **held)
        edge("persist-ack-prime", ack=True, payload=0x3ffffef, **held)
        edge("persist-held-valid-ack", ack=True, payload=queue.records[0], **held)
        edge("persist-held-valid-ack", ack=True, payload=queue.records[0], **held)
    if len(vectors) > 2048:
        raise ValueError("directed production input lifecycle exceeds its 2048-epoch bound")
    return tuple(vectors)


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _json_sha(value):
    return hashlib.sha256(_canonical(value)).hexdigest()


def _point(value):
    if isinstance(value, dict) and set(value) == {"x", "y", "z"}:
        value = [value[axis] for axis in "xyz"]
    if (not isinstance(value, (list, tuple)) or len(value) != 3
            or any(type(v) is not int for v in value)
            or not -30_000_000 < value[0] < 30_000_000
            or not -64 <= value[1] < 320 or not -30_000_000 < value[2] < 30_000_000):
        raise ValueError("input evidence requires literal native-height x/y/z coordinates")
    return list(value)


def _bind_input_module(module, register_pins, input_ports, output_ports):
    """Bind semantic bits to actual mapped DFF names and actual placed pins.

    This structural helper is also useful for small synthetic rejection tests.
    Only ``load_input_binding`` establishes production file provenance.
    """
    if not isinstance(register_pins, list) or len(register_pins) != 515:
        raise ValueError("all 515 actual input register pin records are required")
    registers, contacts, q_labels, physical_pins, trace_names = [], {}, {}, set(), set()
    cells = module["cells"]
    dffs = {name: cell for name, cell in cells.items() if cell["type"] == "DFF"}
    if len(dffs) != 515 or {row["name"] for row in register_pins} != set(dffs):
        raise ValueError("placed register inventory must equal every actual mapped DFF")
    for row in register_pins:
        name = row["name"]
        pins = dffs[name]["connections"]
        if (set(pins) != set("DCQ") or any(len(pins[pin]) != 1 for pin in "DCQ")
                or pins["C"] != module["ports"]["clk"]["bits"]
                or any(type(pins[pin][0]) is not int for pin in "DCQ")
                or pins["Q"][0] in q_labels or set(row["trace_names"]) != set("DCQ")):
            raise ValueError("mapped input register clock, scalar pins, or Q identity changed")
        for pin in "DCQ":
            label, point = row["trace_names"][pin], _point(row[pin])
            if (not isinstance(label, str) or not label or len(label) > 256
                    or label in trace_names or tuple(point) in physical_pins):
                raise ValueError("D/C/Q observations must have distinct names and physical pins")
            trace_names.add(label)
            physical_pins.add(tuple(point))
            contacts[label] = point
        q_labels[pins["Q"][0]] = row["trace_names"]["Q"]
        registers.append({"name": name, **row["trace_names"]})
    state, semantic_bits = {}, []
    for name, width in STATE_WIDTHS.items():
        bits = module.get("netnames", {}).get(name, {}).get("bits", [])
        if len(bits) != width or any(type(bit) is not int or bit not in q_labels for bit in bits):
            raise ValueError(f"missing actual registered input-state bits: {name}")
        state[name] = [q_labels[bit] for bit in bits]
        semantic_bits.extend(bits)
    if len(set(semantic_bits)) != 515 or set(semantic_bits) != set(q_labels):
        raise ValueError("all 16 FIFO lanes, 53 capture bits and every remaining DFF must bind exactly once")
    port_labels, actuators = {}, {}
    expected_ports = INPUT_WIDTHS | OUTPUT_WIDTHS
    if set(module["ports"]) != set(expected_ports):
        raise ValueError("input map must retain exactly the 92 original port bits")
    for direction, widths, placed in (("input", INPUT_WIDTHS, input_ports), ("output", OUTPUT_WIDTHS, output_ports)):
        if set(placed) != set(widths):
            raise ValueError("placed input/output bus inventory differs from the original module")
        for name, width in widths.items():
            port = module["ports"][name]
            if port["direction"] != direction or len(port["bits"]) != width or len(placed[name]) != width:
                raise ValueError("placed original-port direction or width changed")
            labels = []
            for bit, coordinate in enumerate(placed[name]):
                label, point = f"input_port_{name}_{bit}", _point(coordinate)
                if label in contacts or tuple(point) in physical_pins:
                    raise ValueError("original facade contacts alias register pins or another original port")
                contacts[label] = point
                physical_pins.add(tuple(point))
                labels.append(label)
                if direction == "input":
                    actor = _point([point[0], point[1], point[2] + 1])
                    if actor[1] == -64:
                        raise ValueError("saved input lever needs an above-bottom support block")
                    actuators[label] = actor
            port_labels[name] = labels
    actor_points = {tuple(point) for point in actuators.values()}
    if len(actor_points) != 55 or actor_points & physical_pins:
        raise ValueError("input levers must be distinct exterior actuators at original inputs")
    for label, point in actuators.items():
        actor_label = label.replace("input_port_", "input_actuator_", 1)
        if actor_label in contacts:
            raise ValueError("input actuator observation collides with a register trace name")
        contacts[actor_label] = point
    return {"registers": registers, "state": state, "port_labels": port_labels,
            "contacts": contacts, "actuators": actuators}


def input_actuator_placements(binding):
    """Emit saved, initially unpowered levers on the South original-I/O face.

    The caller must retain normal scene collision/readback audits. This emits
    only the 55 small exterior fixtures; it never emits or decodes a component.
    """
    from .model import BlockState, Placement, Vec3
    for point in binding["actuators"].values():
        pos = Vec3(*point)
        yield Placement(pos.offset(dy=-1), BlockState.of("minecraft:stone"), "input-lifecycle-actuator")
        yield Placement(pos, BlockState.of("minecraft:lever", face="floor", facing="north", powered="false"),
                        "input-lifecycle-actuator")


def _validate_saved_actuators(world, binding):
    from .model import Vec3
    from .worldio import NativeWorldReader
    reader = NativeWorldReader(Path(world), max_cached_chunks=1)
    for label, point in binding["actuators"].items():
        pos = Vec3(*point)
        lever = reader.get_block(pos)
        port = reader.get_block(Vec3(*binding["contacts"][label]))
        if (lever.name != "minecraft:lever"
                or dict(lever.properties) != {"face": "floor", "facing": "north", "powered": "false"}
                or reader.get_block(pos.offset(dy=-1)).name != "minecraft:stone"
                or port.name != "minecraft:redstone_wire" or dict(port.properties).get("power") != "0"):
            raise ValueError("native input actuation requires a saved off lever and original unpowered facade dust")


def _public_probe_setting(offset):
    if type(offset) is not int or not 7 <= offset < 70:
        raise ValueError("public probe must explicitly select C+7..C+69; delayed epoch alignment remains unqualified")
    return {"offset_after_actual_C_rt": offset, "scope": "requested within-epoch public observation only",
            "measured_or_calibrated_facade_latency": False, "public_transport_qualified": False}


def build_input_scenario(binding, *, public_probe_offset_rt, lead_in_rt=140, tail_rt=2100, backend="compiled", terminal_mode="empty"):
    return _build_input_scene(binding, input_lifecycle_vectors(terminal_mode=terminal_mode),
        public_probe_offset_rt=public_probe_offset_rt, lead_in_rt=lead_in_rt, tail_rt=tail_rt,
        backend=backend, terminal_mode=terminal_mode)


def _build_input_scene(binding, vectors, *, public_probe_offset_rt, lead_in_rt=140, tail_rt=2100,
                        backend="compiled", terminal_mode="empty", initial_levels=None, initial_contacts=None):
    """Toggle saved public-input levers; never use dynamic drives or state seeds.

    Public probe phase and settling are requested budgets, not measured path or
    startup guarantees. Unsupported epoch alignment remains unqualified; no
    trace is silently retimed to fit a public output.
    """
    if (any(type(value) is not int or not 140 <= value <= 1_000_000 for value in (lead_in_rt, tail_rt))
            or backend not in ("compiled", "interpreted")):
        raise ValueError("input scene needs explicit bounded settling budgets and a supported native backend")
    public_probe = _public_probe_setting(public_probe_offset_rt)
    levels = dict.fromkeys(binding["actuators"], False) if initial_levels is None else dict(initial_levels)
    if set(levels) != set(binding["actuators"]) or any(type(value) is not bool for value in levels.values()):
        raise ValueError("scene needs exact saved actuator levels")

    def level_step(raw, clock, ticks):
        wanted = {}
        for port, width in INPUT_WIDTHS.items():
            value = int(clock) if port == "clk" else raw.get(port, 0)
            for bit in range(width):
                wanted[binding["port_labels"][port][bit]] = bool(value & (1 << bit))
        uses = [binding["actuators"][label] for label in sorted(wanted) if wanted[label] != levels[label]]
        levels.update(wanted)
        step = {"ticks": ticks, "expect": {label.replace("input_port_", "input_actuator_", 1): value
                                           for label, value in sorted(levels.items())}}
        if uses:
            step["use_blocks"] = uses
        return step

    held = {port: sum(int(levels[label]) << bit for bit, label in enumerate(binding["port_labels"][port]))
            for port in INPUT_WIDTHS if port != "clk"}
    if levels[binding["port_labels"]["clk"][0]]:
        raise ValueError("continuation requires a quiescent saved low clock")
    steps = [level_step(held, False, lead_in_rt)]
    if initial_contacts is not None:
        steps[0]["expect"].update(initial_contacts)
    for vector in vectors:
        steps.append(level_step(vector.raw, False, 35))
        steps.append(level_step(vector.raw, True, 35))
    tail = level_step({} if terminal_mode == "empty" else vectors[-1].raw, False, tail_rt)
    tail["expect"].update({label: bool(value & (1 << bit)) for port, value in _public_values(vectors[-1].observed).items()
                         for bit, label in enumerate(binding["port_labels"][port])})
    steps.append(tail)
    identity = [{"label": v.label, **v.raw} for v in vectors]
    scenario = {"backend": backend, "inputs": {}, "outputs": dict(binding["contacts"]),
            "trace_outputs": sorted(binding["contacts"]),
            "initial_ticks": 0, "capture_trace": True, "steps": steps,
            "shama_input_lifecycle": {"schema": "shama-input-lifecycle-stimulus-v2",
                "binding_sha256": _json_sha(binding), "vectors_sha256": _json_sha(identity),
                "epochs": len(vectors), "lead_in_rt": lead_in_rt, "tail_rt": tail_rt,
                "strict_gates": GATES, "public_probe": public_probe,
                "settling_scope": "requested lead/tail budgets; not measured startup or transport latency",
                "internal_host_drives": False}}
    if terminal_mode != "empty":
        scenario["shama_input_lifecycle"].update(schema="shama-input-lifecycle-stimulus-v3", terminal_mode=terminal_mode)
    return scenario


def _public_values(observed):
    return {"event_valid": observed & 1, "event_code": observed >> 1 & 255,
            "key_code": observed >> 9 & 255, "controller_latched": observed >> 17 & 1023,
            "input_overflow": observed >> 27 & 1, "queued_count": observed >> 28 & 255,
            "keyboard_shift": observed >> 36 & 1}


def _actuator_timeline(binding, steps, sample_count):
    """Fixed-size stimulus edges, checked against actual saved levers per tick."""
    if not isinstance(steps, (list, tuple)) or not 1 <= len(steps) <= 4098:
        raise ValueError("complete bounded saved-actuator steps are required for facade grading")
    by_point = {tuple(point): label for label, point in binding["actuators"].items()}
    edges, total = {label: [] for label in binding["actuators"]}, 0
    for step in steps:
        if type(step.get("ticks")) is not int or step["ticks"] <= 0 or "drive" in step:
            raise ValueError("facade grading requires positive saved-actuator steps without host drives")
        used = set()
        for point in step.get("use_blocks", ()):
            label = by_point.get(tuple(point))
            if label is None or label in used:
                raise ValueError("facade actuation must use each original-input lever at most once per step")
            used.add(label)
            edges[label].append(total + 1)
        total += step["ticks"]
    if total != sample_count or len(edges) != 55:
        raise ValueError("facade stimulus must cover all 55 original inputs and the exact trace duration")
    return edges, by_point


def _check_input_samples(binding, epochs, contacts, samples, *, sample_count,
                         nominal_first_rise_rt, actuator_steps, public_probe_offset_rt,
                         initial_contacts=None, initial_state=None, initial_levels=None, initial_hold_rt=0):
    """Consume packed rows once, retaining only current state and apertures.

    A successful return is only a sample check. Production review additionally
    requires exact files, a native report, and TraceReader.verified after EOF.
    Never collect the iterator, expand per-contact arrays, or merge executions.
    """
    if (type(sample_count) is not int or not 1 <= sample_count <= 2**32
            or type(nominal_first_rise_rt) is not int or nominal_first_rise_rt < 12
            or not epochs):
        raise ValueError("nonempty bounded chronological input samples are required")
    public_probe = _public_probe_setting(public_probe_offset_rt)
    actor_edges, actuator_by_point = _actuator_timeline(binding, actuator_steps, sample_count)
    clock_label = binding["port_labels"]["clk"][0]
    if not actor_edges[clock_label] or actor_edges[clock_label][0] != nominal_first_rise_rt:
        raise ValueError("nominal clock launch must name the actual first commanded saved-clock edge")
    expected_contacts = {name: tuple(point) for name, point in binding["contacts"].items()}
    actual_contacts = {}
    for index, (name, point) in enumerate(contacts):
        if name in actual_contacts or name not in expected_contacts or tuple(_point(point)) != expected_contacts[name]:
            raise ValueError("trace contact name/coordinate differs from the actual input placement")
        actual_contacts[name] = index
    if set(actual_contacts) != set(expected_contacts):
        raise ValueError("all actual D/C/Q, original ports and saved actuators must be observed")
    resumed = initial_contacts is not None
    if resumed:
        InputQueue.from_physical_state(initial_state)
        if (set(initial_contacts) != set(expected_contacts) or any(type(v) is not bool for v in initial_contacts.values())
                or set(initial_levels or {}) != set(binding["actuators"])
                or any(type(v) is not bool for v in initial_levels.values())
                or type(initial_hold_rt) is not int or not 12 <= initial_hold_rt < sample_count):
            raise ValueError("replay needs a complete verified saved state/contact/lever boundary")
        for name, labels in binding["state"].items():
            if sum(int(initial_contacts[label]) << bit for bit, label in enumerate(labels)) != initial_state[name]:
                raise ValueError("saved initial Q contacts differ from the physical reference state")
    elif initial_state is not None or initial_levels is not None or initial_hold_rt:
        raise ValueError("partial replay initial evidence cannot replace a cold boundary")
    else:
        initial_levels = dict.fromkeys(binding["actuators"], False)
    if any(initial_levels[label] != (initial_contacts[label] if resumed else False) for label in initial_levels):
        raise ValueError("saved facade and actuator levels disagree")
    count = len(actual_contacts)
    byte_count = (count + 7) // 8

    def index_of(label):
        return actual_contacts[label]

    registers = binding["registers"]
    if len(registers) != 515 or len({row["Q"] for row in registers}) != 515:
        raise ValueError("the chronological review needs all 515 distinct physical DFFs")
    triples = [tuple(index_of(row[pin]) for pin in "DCQ") for row in registers]
    q_ordinal = {row["Q"]: index for index, row in enumerate(registers)}
    state_bits = [(name, bit, q_ordinal[label]) for name, labels in binding["state"].items()
                  for bit, label in enumerate(labels)]
    if len(state_bits) != 515 or len({ordinal for _, _, ordinal in state_bits}) != 515:
        raise ValueError("all production state bits must be compared exactly once")
    capture_ordinals = [q_ordinal[label] for label in binding["state"]["capture_epoch"]]
    output_indices = {name: [index_of(label) for label in binding["port_labels"][name]] for name in OUTPUT_WIDTHS}
    d_previous, c_previous, q_previous = [False] * 515, [False] * 515, [False] * 515
    if resumed:
        d_previous = [initial_contacts[row["D"]] for row in registers]
        c_previous = [initial_contacts[row["C"]] for row in registers]
        q_previous = [initial_contacts[row["Q"]] for row in registers]
        if any(c_previous):
            raise ValueError("replay requires a verified low receiving clock boundary")
    last_d_change, last_capture = [0] * 515, [None] * 515
    first_rise = last_clock_edge = q_due = public_due = None
    capture_values = expected_state = expected_public = None
    capture_count = public_count = rows_seen = 0
    minimum_setup, minimum_hold = sample_count, sample_count
    actuator_levels, step_index, step_end = {}, 0, 0
    actor_indices = {label: index_of(label.replace("input_port_", "input_actuator_", 1))
                     for label in binding["actuators"]}
    actuator_levels = dict(initial_levels)
    facade_indices = {label: index_of(label) for label in actor_indices}
    facade_previous = dict(initial_levels)
    facade_phase = dict.fromkeys(actor_indices)
    facade_edges_seen = dict.fromkeys(actor_indices, 0)
    receiving_edges, clock_facade_to_C = 0, None

    for row in samples:
        tick = rows_seen + 1
        if (type(row.sequence) is not int or type(row.tick) is not int
                or row.sequence != rows_seen or row.tick != tick or rows_seen >= sample_count):
            raise ValueError("input trace has a missing, repeated, reordered, or extra native tick")
        packed = row.bits
        if (not isinstance(packed, bytes) or len(packed) != byte_count
                or count % 8 and packed[-1] >> (count % 8)):
            raise ValueError("input trace row is not a complete canonical packed Boolean observation")

        def bit_at(index):
            return bool(packed[index >> 3] & (1 << (index & 7)))
        if resumed and tick <= initial_hold_rt:
            if any(bit_at(actual_contacts[name]) != value for name, value in initial_contacts.items()):
                raise ValueError("reopened initial contact changed before the first new stimulus: " + str(tick))

        if actuator_steps is not None:
            if tick > step_end:
                if step_index >= len(actuator_steps):
                    raise ValueError("input trace continues beyond the exact physical stimulus")
                step = actuator_steps[step_index]
                step_index += 1
                step_end += step["ticks"]
                if step.get("drive"):
                    raise ValueError("internal/dynamic host drives cannot qualify physical input")
                for point in step.get("use_blocks", ()):
                    label = actuator_by_point.get(tuple(point))
                    if label is None:
                        raise ValueError("input scene actuates a block outside its original-input levers")
                    actuator_levels[label] = not actuator_levels[label]
            if any(bit_at(actor_indices[label]) != value for label, value in actuator_levels.items()):
                raise ValueError("recorded saved-lever levels do not match the physical stimulus")

        # Infer one causal phase from each first observed facade edge, then
        # grade EVERY level/edge against the complete checked actuator train.
        # Delayed first edges cannot hide dropped prefixes: exact total edge
        # counts and shifted tail coverage are required after complete EOF.
        for label, source_edges in actor_edges.items():
            value, ordinal = bit_at(facade_indices[label]), facade_edges_seen[label]
            if value != facade_previous[label]:
                if ordinal >= len(source_edges):
                    raise ValueError("extra/glitch original input facade edge: " + label)
                if facade_phase[label] is None:
                    facade_phase[label] = tick - source_edges[0]
                    if facade_phase[label] < 0:
                        raise ValueError("original input facade edge precedes its saved actuator: " + label)
                if tick != source_edges[ordinal] + facade_phase[label]:
                    raise ValueError("original input facade edge/phase differs from saved actuation: " + label)
                facade_edges_seen[label] += 1
            ordinal = facade_edges_seen[label]
            if (facade_phase[label] is not None and ordinal < len(source_edges)
                    and tick >= source_edges[ordinal] + facade_phase[label]):
                raise ValueError("missing original input facade edge: " + label)
            facade_previous[label] = value

        d_values, c_values, q_values = [], [], []
        clock_changes = []
        for index, (d_index, c_index, q_index) in enumerate(triples):
            d, c, q = bit_at(d_index), bit_at(c_index), bit_at(q_index)
            d_values.append(d)
            c_values.append(c)
            q_values.append(q)
            if not resumed and rows_seen == 0 and (c or q):
                raise ValueError("native input must begin with all literal clocks and DFF Qs low")
            if d != d_previous[index]:
                if last_capture[index] is not None:
                    hold = tick - last_capture[index]
                    minimum_hold = min(minimum_hold, hold)
                    if hold < 12:
                        raise ValueError(f"input DFF hold below 12 RT: {registers[index]['name']} at {tick}")
                last_d_change[index] = tick
            if c != c_previous[index]:
                clock_changes.append(index)
            if q != q_previous[index] and tick != q_due:
                raise ValueError(f"input Q changed outside actual C+7: {registers[index]['name']} at {tick}")
        if clock_changes:
            if len(clock_changes) != 515 or len(set(c_values)) != 1:
                raise ValueError("the exact matched raw clock must reach all 515 actual C pins together")
            high = c_values[0]
            source_clock_edges = actor_edges[clock_label]
            if facade_phase[clock_label] is None or receiving_edges >= len(source_clock_edges):
                raise ValueError("receiving clock lacks a causal complete original clock facade")
            facade_tick = source_clock_edges[receiving_edges] + facade_phase[clock_label]
            if clock_facade_to_C is None:
                clock_facade_to_C = tick - facade_tick
            if clock_facade_to_C < 0 or tick != facade_tick + clock_facade_to_C:
                raise ValueError("receiving C edge is not a causal uniform phase of the actual clock facade")
            receiving_edges += 1
            if last_clock_edge is not None and tick - last_clock_edge != 35:
                raise ValueError("actual input clock phase is not exactly 35 RT")
            if last_clock_edge is None and (not high or tick < nominal_first_rise_rt):
                raise ValueError("native input has an uncommanded startup clock edge")
            last_clock_edge = tick
            if high:
                if capture_count >= len(epochs):
                    raise ValueError("extra input receiving edge after the complete declared stimulus")
                if first_rise is None:
                    first_rise = tick
                if tick != first_rise + capture_count * 70:
                    raise ValueError("actual raw input clock period differs from 70 RT")
                epoch = epochs[capture_count]
                source_rise = source_clock_edges[2 * capture_count]
                for port, width in INPUT_WIDTHS.items():
                    if port == "clk":
                        continue
                    for bit, label in enumerate(binding["port_labels"][port]):
                        ordinal = bisect_right(actor_edges[label], source_rise)
                        if (bool(ordinal % 2) ^ initial_levels[label]) != bool(epoch.raw[port] & (1 << bit)):
                            raise ValueError("raw epoch differs from the checked saved-actuator command")
                        if ordinal and (port == "rst" or not epoch.reset):
                            if (facade_phase[label] is None or
                                    actor_edges[label][ordinal-1] + facade_phase[label] > tick - 12):
                                raise ValueError("commanded raw facade has not causally reached the receiving setup aperture: " + label)
                for index in range(515):
                    setup = tick - last_d_change[index]
                    minimum_setup = min(minimum_setup, setup)
                    if setup < 12:
                        raise ValueError(f"input DFF setup below 12 RT: {registers[index]['name']} at {tick}")
                    last_capture[index] = tick
                captured = sum(int(d_values[index]) << bit for bit, index in enumerate(capture_ordinals))
                if captured != epoch.state["capture_epoch"]:
                    raise ValueError(f"physical input/ACK bundle differs from commanded epoch {capture_count} ({epoch.label})")
                expected_state = [False] * 515
                for name, bit, index in state_bits:
                    expected_state[index] = bool(epoch.state[name] & (1 << bit))
                capture_values = d_values[:]
                q_due, public_due = tick + 7, tick + public_probe_offset_rt
                expected_public = _public_values(epoch.observed)
                capture_count += 1
        if tick == q_due:
            if q_values != capture_values:
                raise ValueError("native input Q differs from actual receiving D at C+7 RT")
            if q_values != expected_state:
                index = next(index for index in range(515) if q_values[index] != expected_state[index])
                raise ValueError(f"chronological input state differs at epoch {capture_count-1}: {registers[index]['name']}")
            q_due = None
        if tick == public_due:
            for name, indices in output_indices.items():
                value = sum(int(bit_at(index)) << bit for bit, index in enumerate(indices))
                if value != expected_public[name]:
                    raise ValueError(f"chronological public input output differs at epoch {public_count}: {name}")
            public_count += 1
            public_due = None
        d_previous, c_previous, q_previous = d_values, c_values, q_values
        rows_seen += 1
    if (rows_seen != sample_count or capture_count != len(epochs) or public_count != len(epochs)
            or q_due is not None or public_due is not None or any(c_previous)
            or last_clock_edge is None or rows_seen - last_clock_edge < 12
            or any(t is None or rows_seen - t < 12 for t in last_capture)
            or step_index != len(actuator_steps) or step_end != rows_seen
            or receiving_edges != len(actor_edges[clock_label])):
        raise ValueError("incomplete input recording, missing epochs/public samples, or absent final hold/clock-low coverage")
    if any(facade_edges_seen[label] != len(edges) or edges and
           (facade_phase[label] is None or edges[-1] + facade_phase[label] > rows_seen)
           for label, edges in actor_edges.items()):
        raise ValueError("incomplete original input facade edges or shifted tail coverage")
    minimum_hold = min(minimum_hold, min(rows_seen + 1 - t for t in last_capture))
    return {"status": "input-lifecycle-samples-checked", "native_acceptance": False,
            "samples": rows_seen, "registers": 515, "captures_per_register": capture_count,
            "state_bit_checks": capture_count * 515, "fifo_bit_checks": capture_count * 416,
            "public_bit_checks": public_count * 37, "minimum_setup_rt": minimum_setup,
            "minimum_hold_rt": minimum_hold, "clock_transport_rt": first_rise - nominal_first_rise_rt,
            "facade_channels_checked": 55, "facade_dynamic_channels": sum(bool(edges) for edges in actor_edges.values()),
            "facade_edges_checked": sum(facade_edges_seen.values()), "facade_phase_rt": facade_phase,
            "clock_facade_to_C_phase_rt": clock_facade_to_C,
            "facade_scope": "complete causal uniform waveform transfer over this recorded saved-lever scene only",
            "public_probe": public_probe, "public_transport_qualified": False,
            "saved_initial_state_checked": resumed,
            "strict_gates": dict(GATES)}


def _signature(path):
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def _file_record(path, *, sha256=None, size=None, limit=None, label="input evidence"):
    path = Path(path).resolve(strict=True)
    before = _signature(path)
    if not path.is_file() or before[2] <= 0 or limit is not None and before[2] > limit:
        raise ValueError(f"{label} must be a nonempty bounded regular file")
    with path.open("rb") as stream:
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
    if before != _signature(path) or sha256 is not None and actual != sha256 or size is not None and before[2] != size:
        raise ValueError(f"{label} identity/digest/size changed")
    return {"path": str(path), "sha256": actual, "bytes": before[2]}


def _read_json(record, *, limit=4 * 1024**2):
    def unique(pairs):
        result = {}
        for name, value in pairs:
            if name in result:
                raise ValueError("duplicate JSON evidence member")
            result[name] = value
        return result
    path = Path(record["path"])
    before = _signature(path)
    if before[2] != record["bytes"] or before[2] > limit:
        raise ValueError("JSON input evidence exceeds its exact bounded size")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != record["sha256"] or before != _signature(path):
        raise ValueError("JSON input evidence changed during read")
    def invalid_number(value):
        raise ValueError("non-finite JSON evidence number")
    return json.loads(raw, object_pairs_hook=unique, parse_constant=invalid_number)


def load_input_binding(source_path, mapped_path, placement_result_path):
    """Read actual production files; reject synthetic sources before map access.

    The 16 MiB production map is only decoded when the caller explicitly invokes
    this function after placement. No geometry/checkpoint is deserialized. The
    placement file is streamed through SHA-256 rather than loaded into memory.
    """
    files = {"source": _file_record(source_path, sha256=INPUT_SOURCE_SHA256,
                                     limit=128 * 1024, label="production input source")}
    files["mapped"] = _file_record(mapped_path, sha256=INPUT_MAP_SHA256,
                                    limit=32 * 1024**2, label="production input map")
    files["oracle"] = _file_record(Path(__file__), limit=256 * 1024, label="input lifecycle checker source")
    files["placement_result"] = _file_record(placement_result_path, limit=4 * 1024**2)
    result = _read_json(files["placement_result"])
    manifest, gates = result["manifest"], result["strict_gates"]
    required = {"fifo_depth": 16, "dff_count": 515, "setup_rt": 12, "hold_rt": 12,
                "clock_half_period_rt": 35, "clock_period_rt": 70}
    if (result.get("schema") != "shama-full-production-input-placement-v1"
            or result.get("status") != "geometry-and-planned-clocks-passed-native-pending"
            or result.get("mapped_sha256") != INPUT_MAP_SHA256
            or any(type(gates.get(key)) is not int or gates[key] != value for key, value in required.items())
            or manifest.get("top") != "shama_input" or manifest.get("cell_count") != 15386
            or manifest.get("original_port_bits") != 92
            or manifest.get("strategy") != "complete-bounded-original-io-facade"):
        raise ValueError("full production placement and unchanged 12/12/35/70-RT input contract required")
    for key, producer in (("placement", "placement"), ("register_pins", "register_probes")):
        record = result[producer]
        files[key] = _file_record(record["path"], sha256=record["sha256"], size=record["bytes"],
                                  limit=1024**2 if key == "register_pins" else None)
    module = _read_json(files["mapped"], limit=32 * 1024**2)["modules"]["shama_input"]
    if len(module["cells"]) != 15386:
        raise ValueError("the complete 15386-cell production input map is required")
    binding = _bind_input_module(module, _read_json(files["register_pins"], limit=1024**2),
                                 manifest["input_ports"], manifest["output_ports"])
    return binding, files


def _verify_world_source(stream_path, world):
    """Compare the complete stream with a canonical export of the actual save.

    Source assertions in a supplied header are insufficient authority. Reuse
    export_world's saved section/comparator decoder and stable-source checks,
    compare through complete footer/EOF, and retain source identity until done.
    The temporary canonical stream is always cleaned up and never overwrites
    the supplied stream or any caller destination.
    """
    from . import mchprs_import
    world = Path(world).resolve(strict=True)
    supplied = _file_record(stream_path, label="native world export")
    stream_identity = _signature(Path(supplied["path"]))
    region_paths = sorted((world / "region").glob("*.mca"))
    source_paths = [world / "level.dat", *region_paths]
    identities = {path: _signature(path) for path in source_paths}
    exporter = _file_record(Path(mchprs_import.__file__), limit=256 * 1024)
    with Path(supplied["path"]).open("rb") as stream:
        line = stream.readline(2 * 1024**2 + 1)
    if len(line) > 2 * 1024**2 or not line.endswith(b"\n"):
        raise ValueError("native world stream needs a bounded complete source header")
    header = json.loads(line)
    source = header["source"]
    if (header.get("kind") != "header" or header.get("schema") not in
            ("shama-native-anvil-sections-v1", "shama-native-anvil-sections-v2")
            or source.get("native_world") != str(world) or source.get("data_version") != 3700
            or type(source.get("saved_native_pending_ticks")) is not int or source["saved_native_pending_ticks"] != 0):
        raise ValueError("native world/source identity or saved tick queue differs")
    _file_record(world / "level.dat", sha256=source["level_dat_sha256"], limit=16 * 1024**2)
    regions = source["regions"]
    if not isinstance(regions, list) or not 1 <= len(regions) <= 100_000:
        raise ValueError("native input source requires a nonempty bounded region inventory")
    names = [row["name"] for row in regions]
    if (len(names) != len(set(names)) or any(Path(name).name != name or not name.endswith(".mca") for name in names)
            or set(names) != {path.name for path in (world / "region").glob("*.mca")}):
        raise ValueError("saved native region inventory changed")
    for row in regions:
        _file_record(world / "region" / row["name"], sha256=row["sha256"], size=row["bytes"])
    with tempfile.TemporaryDirectory(prefix="shama-input-canonical-export-") as directory:
        canonical_path = Path(directory) / "canonical-world.jsonl"
        if canonical_path.exists() or canonical_path.with_suffix(".jsonl.partial").exists():
            raise FileExistsError("canonical input export destination must be new")
        verified = mchprs_import.export_world(world, canonical_path,
            compact_sections=header["schema"] == "shama-native-anvil-sections-v2")
        with Path(supplied["path"]).open("rb") as incoming, canonical_path.open("rb") as canonical:
            while True:
                actual, expected = incoming.read(1 << 20), canonical.read(1 << 20)
                if actual != expected:
                    raise ValueError("native world export body/footer differs from the actual saved world")
                if not actual:
                    break
        if (verified["source"] != source or verified["stream_bytes"] != supplied["bytes"]
                or verified["stream_sha256"] != supplied["sha256"]
                or verified["sections"] != 24 * verified["chunks"] or verified["chunks"] < 1):
            raise ValueError("native world export inventory differs from the complete actual save")
    if (sorted((world / "region").glob("*.mca")) != region_paths
            or _signature(Path(supplied["path"])) != stream_identity
            or any(_signature(path) != before for path, before in identities.items())):
        raise ValueError("saved native source changed during complete export verification")
    _file_record(supplied["path"], sha256=supplied["sha256"], size=supplied["bytes"])
    _file_record(exporter["path"], sha256=exporter["sha256"], size=exporter["bytes"])
    return verified | {"exporter_source_sha256": exporter["sha256"]}


def _check_import_inventory(report, verified_export):
    """Bind actual importer totals to the independently decoded complete save."""
    fields = {"loaded_chunks": "chunks", "chunks_after_drives": "chunks",
              "uniform_sections": "uniform_sections", "decoded_nonair_blocks": "nonair",
              "initialized_nonair_blocks": "nonair", "comparator_entities": "comparators"}
    if (verified_export["sections"] != verified_export["chunks"] * 24
            or any(type(report.get(field)) is not int or report[field] != verified_export[source]
                   for field, source in fields.items())):
        raise ValueError("native import counts differ from the independently verified complete world export")


_RUNTIME_KEYS = {"runner_source_sha256", "runner_source_kind", "engine_revision", "engine_registry",
                 "engine_registry_patch_sha256", "owned_compiler_patch_sha256",
                 "owned_sparse_runtime_source_sha256", "requested_backend", "backend"}


def _validate_runtime_pins(pins, backend):
    def hex_string(value, length):
        return isinstance(value, str) and len(value) == length and set(value) <= set("0123456789abcdef")
    if (backend not in ("compiled", "interpreted") or not isinstance(pins, dict) or set(pins) != _RUNTIME_KEYS
            or pins["runner_source_kind"] != "named-sparse-harness-v1"
            or not hex_string(pins["engine_revision"], 40)
            or not isinstance(pins["engine_registry"], str) or not 1 <= len(pins["engine_registry"]) <= 256
            or pins["requested_backend"] != backend
            or pins["backend"] != {"compiled": "compiled_direct", "interpreted": "interpreted"}[backend]):
        raise ValueError("independently pinned engine/source/backend identity is required before execution")
    for key in ("runner_source_sha256", "owned_sparse_runtime_source_sha256",
                "engine_registry_patch_sha256", "owned_compiler_patch_sha256"):
        optional = key == "engine_registry_patch_sha256" or backend == "interpreted" and key in (
            "owned_sparse_runtime_source_sha256", "owned_compiler_patch_sha256")
        if not hex_string(pins[key], 64) and not (pins[key] is None and optional):
            raise ValueError("native input runtime source/patch digest is absent or malformed")


def _expected_trace_header(binding, scenario, *, source, stream_sha256, scenario_sha256, runtime_pins):
    """Derive every header field from pre-run authority, never the result header."""
    _validate_runtime_pins(runtime_pins, scenario["backend"])
    if (scenario["initial_ticks"] != 0 or scenario["trace_outputs"] != sorted(binding["contacts"])
            or set(scenario["trace_outputs"]) != set(scenario["outputs"])):
        raise ValueError("full input recording must retain its complete deterministic observation order")
    return {"kind": "header", "schema": "shama-mchprs-trace-jsonl-v1", "encoding": "lsb0-hex",
            "source": source, "imported_stream_sha256": stream_sha256, "scenario_sha256": scenario_sha256,
            **runtime_pins, "native_to_runtime_translation_y": 64, "trace_mode": "selected",
            "declared_outputs": len(binding["contacts"]), "initial_ticks": 0,
            "sample_count": sum(step["ticks"] for step in scenario["steps"]),
            "contacts": [{"name": name, "pos": binding["contacts"][name]} for name in scenario["trace_outputs"]]}


def prepare_input_lifecycle(*, source_path, mapped_path, placement_result_path, world_path,
                            world_stream_path, runtime_pins, scenario_path, contract_path,
                            public_probe_offset_rt, backend="compiled", lead_in_rt=140, tail_rt=2100, terminal_mode="empty"):
    """Write a concrete hash-bound physical scene/contract before a native run.

    ``runtime_pins`` comes from the independently prepared runner, not from its
    eventual report. This deliberately cannot prepare a scene before actual
    complete placement and a saved original-input lever fixture exist.
    """
    if Path(scenario_path).exists() or Path(contract_path).exists():
        raise FileExistsError("input scenario and contract destinations must be new files")
    _validate_runtime_pins(runtime_pins, backend)
    binding, files = load_input_binding(source_path, mapped_path, placement_result_path)
    _validate_saved_actuators(world_path, binding)
    files["world_stream"] = _file_record(world_stream_path)
    verified_export = _verify_world_source(files["world_stream"]["path"], world_path)
    if (verified_export["stream_sha256"] != files["world_stream"]["sha256"]
            or verified_export["stream_bytes"] != files["world_stream"]["bytes"]):
        raise ValueError("native world export changed before lifecycle preparation")
    source = verified_export["source"]
    scenario = build_input_scenario(binding, public_probe_offset_rt=public_probe_offset_rt,
                                     backend=backend, lead_in_rt=lead_in_rt, tail_rt=tail_rt, terminal_mode=terminal_mode)
    with Path(scenario_path).open("xb") as stream:
        stream.write(_canonical(scenario) + b"\n")
    files["scenario"] = _file_record(scenario_path, limit=8 * 1024**2)
    contract = {"schema": "shama-full-input-native-lifecycle-v2", "files": files,
                "world_path": str(Path(world_path).resolve()), "source": source,
                "verified_world_export": verified_export, "public_probe_offset_rt": public_probe_offset_rt,
                "runtime_pins": runtime_pins, "backend": backend,
                "lead_in_rt": lead_in_rt, "tail_rt": tail_rt, "binding_sha256": _json_sha(binding),
                "input_source_sha256": INPUT_SOURCE_SHA256, "mapped_input_sha256": INPUT_MAP_SHA256,
                "strict_gates": dict(GATES), "native_execution_verified": False}
    if terminal_mode == "occupied":
        contract.update(schema="shama-full-input-native-lifecycle-v3", terminal_mode="occupied")
    with Path(contract_path).open("xb") as stream:
        stream.write(_canonical(contract) + b"\n")
    return {"status": "prepared-native-input-lifecycle-not-executed", "epochs": len(input_lifecycle_vectors(terminal_mode=terminal_mode)),
            "observations_per_tick": len(binding["contacts"]), "scenario": files["scenario"],
            "contract": _file_record(contract_path, limit=4 * 1024**2), "native_acceptance": False}


def _plain(value):
    if isinstance(value, Mapping):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value


def _consume_verified_input_trace(reader, binding, epochs, expected_header, *, nominal_first_rise_rt,
                                  actuator_steps, public_probe_offset_rt, expected_footer=None, **initial):
    if _plain(reader.header) != expected_header or expected_header["initial_ticks"] != 0:
        raise ValueError("native input trace header differs from independent pre-run source/scenario/backend pins")
    result = _check_input_samples(binding, epochs, reader.contacts, iter(reader),
                                 sample_count=expected_header["sample_count"],
                                 nominal_first_rise_rt=nominal_first_rise_rt, actuator_steps=actuator_steps,
                                 public_probe_offset_rt=public_probe_offset_rt, **initial)
    if reader.verified is not True:
        raise ValueError("native input trace requires a fully verified footer, EOF, digest and file identity")
    if expected_footer is not None:
        footer = _plain(reader.footer)
        if any(footer.get(key) != value for key, value in expected_footer.items()):
            raise ValueError("native input trace footer differs from result quiescence/backend state")
    return result | {"trace_verified": True}


@dataclass(frozen=True)
class _PackedInputRow:
    sequence: int
    tick: int
    bits: bytes


def check_legacy_input_samples(binding, epochs, report, *, nominal_first_rise_rt,
                               actuator_steps, public_probe_offset_rt):
    """Small old reports remain useful sample tests; they never qualify native.

    The production file reviewer refuses this format. In particular, passing
    synthetic arrays through this helper cannot become a native epoch receipt.
    """
    traces = report["traces"]
    contacts = tuple((name, tuple(point)) for name, point in binding["contacts"].items())
    if not isinstance(traces, dict) or set(traces) != set(binding["contacts"]):
        raise ValueError("legacy input samples need the full bound observation inventory")
    lengths = {len(values) for values in traces.values() if isinstance(values, list)}
    if (len(lengths) != 1 or any(not isinstance(values, list) for values in traces.values())
            or not 1 <= next(iter(lengths), 0) <= 4096
            or next(iter(lengths)) * len(contacts) > 2_000_000):
        raise ValueError("legacy input arrays must be small, complete and equal length; use streaming for production")
    sample_count = next(iter(lengths))

    def rows():
        for sequence in range(sample_count):
            packed = bytearray((len(contacts) + 7) // 8)
            for index, (name, _) in enumerate(contacts):
                value = traces[name][sequence]
                if type(value) is not bool:
                    raise ValueError("legacy native samples must contain exact Boolean observations")
                if value:
                    packed[index >> 3] |= 1 << (index & 7)
            yield _PackedInputRow(sequence, sequence + 1, bytes(packed))
    return _check_input_samples(binding, epochs, contacts, rows(), sample_count=sample_count,
                                nominal_first_rise_rt=nominal_first_rise_rt, actuator_steps=actuator_steps,
                                public_probe_offset_rt=public_probe_offset_rt) | {"trace_verified": False}


def _read_input_native_result(result_path, *, scenario, binding, header, runtime_pins, verified_export):
    """Shared exact native import/scenario/report boundary for cold and replay runs."""
    source = verified_export["source"]
    result_record = _file_record(result_path, limit=4 * 1024**2)
    report = _read_json(result_record)
    _check_import_inventory(report, verified_export)
    assertions = sum(len(step["expect"]) for step in scenario["steps"])
    if (report.get("kind") != "streamed-native-anvil-sparse-mchprs-runtime"
            or report.get("status") != "passed" or report.get("traces") != {}
            or type(report.get("pending_ticks_after_scenario")) is not int or report["pending_ticks_after_scenario"] != 0
            or report.get("has_pending_ticks_after_scenario") is not False
            or report.get("source") != source or report.get("scenario_sha256") != header["scenario_sha256"]
            or report.get("imported_stream_sha256") != header["imported_stream_sha256"]
            or report.get("complete_machine_runtime_verified") is not False
            or type(report.get("assertions")) is not int or report["assertions"] != assertions
            or report.get("steps") != len(scenario["steps"]) or report.get("ticks") != header["sample_count"]
            or type(report.get("decoded_nonair_blocks")) is not int or report["decoded_nonair_blocks"] <= 0
            or report.get("initialized_nonair_blocks") != report["decoded_nonair_blocks"]):
        raise ValueError("actual native input result lacks full physical actuation, import, execution or quiescence evidence")
    for key, value in runtime_pins.items():
        if key not in ("runner_source_kind", "runner_source_sha256") and report.get(key) != value:
            raise ValueError("native input report engine/source/backend identity differs from the pre-run authority")
    trace = report["trace_jsonl"]
    if (trace.get("schema") != header["schema"] or trace.get("header") != header
            or trace.get("samples") != header["sample_count"] or trace.get("contacts") != len(binding["contacts"])
            or trace.get("observations") != header["sample_count"] * len(binding["contacts"])
            or not Path(trace["path"]).is_absolute()):
        raise ValueError("native input needs a complete independently bound streaming trace")
    return result_record, report


def review_input_lifecycle(contract_path, result_path):
    """Review one actual full-production recording without starting an engine.

    A passing receipt covers this complete component timing/transaction epoch.
    Saved structural readback, cold power/reset, persistence, physical console,
    SoC/MMIO/service snapshots, and whole-machine acceptance stay separate.
    """
    from .mchprs_trace import TraceReader
    contract_record = _file_record(contract_path, limit=4 * 1024**2)
    contract = _read_json(contract_record)
    terminal_mode = contract.get("terminal_mode", "empty")
    if (contract.get("schema") != {"empty": "shama-full-input-native-lifecycle-v2", "occupied": "shama-full-input-native-lifecycle-v3"}.get(terminal_mode)
            or contract.get("input_source_sha256") != INPUT_SOURCE_SHA256
            or contract.get("mapped_input_sha256") != INPUT_MAP_SHA256
            or contract.get("strict_gates") != GATES or contract.get("native_execution_verified") is not False):
        raise ValueError("unsupported or weakened full-input native lifecycle contract")
    files = contract["files"]
    required = {"source", "mapped", "oracle", "placement_result", "placement", "register_pins", "world_stream", "scenario"}
    if set(files) != required:
        raise ValueError("full input native source/placement/inventory/world/scenario bindings are mandatory")
    for record in files.values():
        _file_record(record["path"], sha256=record["sha256"], size=record["bytes"])
    binding, current_files = load_input_binding(files["source"]["path"], files["mapped"]["path"],
                                                files["placement_result"]["path"])
    if any(files[key] != value for key, value in current_files.items()) or _json_sha(binding) != contract["binding_sha256"]:
        raise ValueError("native input placement or actual register/port coordinate binding changed")
    _validate_saved_actuators(contract["world_path"], binding)
    verified_export = _verify_world_source(files["world_stream"]["path"], contract["world_path"])
    source = verified_export["source"]
    if source != contract["source"] or verified_export != contract["verified_world_export"]:
        raise ValueError("saved input world source differs from the pre-run contract")
    scenario = _read_json(files["scenario"], limit=8 * 1024**2)
    expected_scenario = build_input_scenario(binding, public_probe_offset_rt=contract["public_probe_offset_rt"], backend=contract["backend"],
                                             lead_in_rt=contract["lead_in_rt"], tail_rt=contract["tail_rt"], terminal_mode=terminal_mode)
    if scenario != expected_scenario:
        raise ValueError("input scenario was shortened, retimed, substituted or given internal host drives")
    header = _expected_trace_header(binding, scenario, source=source,
                                     stream_sha256=files["world_stream"]["sha256"],
                                     scenario_sha256=files["scenario"]["sha256"], runtime_pins=contract["runtime_pins"])
    result_record, report = _read_input_native_result(result_path, scenario=scenario, binding=binding, header=header,
        runtime_pins=contract["runtime_pins"], verified_export=verified_export)
    trace = report["trace_jsonl"]
    with TraceReader(Path(trace["path"]), expected_sha256=trace["sha256"], expected_bytes=trace["bytes"],
                     expected_header=header) as reader:
        checked = _consume_verified_input_trace(reader, binding, input_lifecycle_vectors(terminal_mode=terminal_mode), header,
                                                nominal_first_rise_rt=contract["lead_in_rt"] + 36,
                                                actuator_steps=scenario["steps"],
                                                public_probe_offset_rt=contract["public_probe_offset_rt"],
                                                expected_footer={key: report[key] for key in
                                                    ("pending_ticks_after_scenario", "has_pending_ticks_after_scenario",
                                                     "scheduled_ticks_total", "peak_pending_ticks", "compiler", "backend")})
        if checked["facade_dynamic_channels"] != 55:
            raise ValueError("production input waveform transfer requires nonvacuous edges on all 55 facade channels")
    # No receipt is returned until the entire stream and all pinned files have
    # survived the review. A changed result/contract cannot borrow this pass.
    for record in (contract_record, result_record, *files.values()):
        _file_record(record["path"], sha256=record["sha256"], size=record["bytes"])
    if _verify_world_source(files["world_stream"]["path"], contract["world_path"]) != verified_export:
        raise ValueError("saved world/export changed before the native input receipt")
    return checked | {"status": "full-input-native-lifecycle-epoch-passed", "native_epoch_verified": True,
        "qualified_input_component": False, "whole_machine_verified": False,
        "contract_sha256": contract_record["sha256"], "result_sha256": result_record["sha256"],
        "trace_sha256": trace["sha256"], "placement_sha256": files["placement"]["sha256"],
        "pin_inventory_sha256": files["register_pins"]["sha256"], "scenario_sha256": files["scenario"]["sha256"],
        "oracle_source_sha256": files["oracle"]["sha256"],
        "world_export_inventory": {key: verified_export[key] for key in
            ("chunks", "sections", "nonair", "comparators", "uniform_sections")},
        "exporter_source_sha256": verified_export["exporter_source_sha256"],
        "input_source_sha256": INPUT_SOURCE_SHA256, "mapped_input_sha256": INPUT_MAP_SHA256,
        "scope": "Production receiving-DFF/FIFO epoch and original-input waveform transfer; public samples only at the requested probe phase, with public transport unqualified. Saved readback, cold reset/power, persistence, console/SoC/service handoff and full machine remain separate gates."}


def _exact_json(left, right):
    """Keep Boolean/integer/float provenance distinct, including nested values."""
    return _canonical(left) == _canonical(right)


def _world_identity_stamps(world):
    """Metadata-only complete inventory pass; performs no later content hashing."""
    world = Path(world).resolve(strict=True)
    return {str(path.relative_to(world)): _signature(path)
            for path in (world, *sorted(world.rglob("*")))}


def _world_inventory_pin(world):
    from .release_io import file_inventory, inventory_digest
    world = Path(world).resolve(strict=True)
    before = _world_identity_stamps(world)
    files = file_inventory(world)
    if before != _world_identity_stamps(world):
        raise ValueError("native world changed while binding its complete file inventory")
    return {"files": files, "sha256": inventory_digest(files)}, before


def _check_world_inventory_pin(world, pin, stamps):
    current, current_stamps = _world_inventory_pin(world)
    if current != pin or current_stamps != stamps:
        raise ValueError("native world inventory or identity changed during input restore")


def _renamed_world_stamps(world, expected_pin, staged_stamps):
    """Keep staged content/inodes; only the renamed root's ctime may change."""
    current, stamps = _world_inventory_pin(world)
    if current != expected_pin or set(stamps) != set(staged_stamps):
        raise ValueError("published input save content differs from verified staging")
    for relative, before in staged_stamps.items():
        after = stamps[relative]
        if before != after and not (relative == "." and before[:4] == after[:4]):
            raise ValueError("published input save identity changed during rename")
    return stamps


def _check_input_reopen_publication(proof):
    """Compare with immutable validated content, never adopt late output bytes."""
    guard = proof["_publication_guard"]
    _check_world_inventory_pin(guard["source_world"], proof["source_world_inventory"], guard["source_stamps"])
    _check_world_inventory_pin(proof["reopened_world"], proof["reopened_world_inventory"], guard["world_stamps"])
    export, stream = proof["reopened_export"], proof["reopened_stream"]
    if Path(stream["path"]).is_symlink():
        raise ValueError("published input stream was replaced with a link")
    files = proof["reopened_world_inventory"]["files"]
    if (stream["sha256"] != export["stream_sha256"] or stream["bytes"] != export["stream_bytes"]
            or export["source"]["native_world"] != proof["reopened_world"]
            or files["level.dat"]["sha256"] != export["source"]["level_dat_sha256"]
            or any(files.get("region/" + row["name"]) != {"bytes": row["bytes"], "sha256": row["sha256"]}
                   for row in export["source"]["regions"])):
        raise ValueError("published input save/stream differs from its verified canonical export")
    _file_record(stream["path"], sha256=export["stream_sha256"], size=export["stream_bytes"])
    if _signature(Path(stream["path"])) != guard["stream_stamp"]:
        raise ValueError("published input stream identity changed after verification")
    for key in ("snapshot", "predecessor_trace"):
        pin = proof[key]
        _file_record(pin["path"], sha256=pin["sha256"], size=pin["bytes"])
        if _signature(Path(pin["path"])) != guard[key + "_stamp"]:
            raise ValueError("input snapshot/trace changed before restore receipt publication")
    _saved_input_contact_states(guard["source_world"], proof["reopened_world"], guard["binding"], guard["terminal"])


def _input_snapshot_trace_terminal(binding, report, expected_header):
    """Retain only the last packed row; provisional samples never authorize save."""
    from .mchprs_trace import TraceReader
    trace = report["trace_jsonl"]
    if not _exact_json(trace["header"], expected_header):
        raise ValueError("input snapshot trace header differs from the predecessor authority")
    expected_contacts = [(row["name"], tuple(row["pos"])) for row in expected_header["contacts"]]
    if dict(expected_contacts) != {name: tuple(point) for name, point in binding["contacts"].items()}:
        raise ValueError("input snapshot trace omits or substitutes saved contacts")
    last = None
    with TraceReader(trace["path"], expected_sha256=trace["sha256"], expected_bytes=trace["bytes"],
                     expected_header=expected_header) as reader:
        for row in reader:
            last = row
        if reader.verified is not True or last is None or last.tick != report["ticks"]:
            raise ValueError("input snapshot needs the complete verified predecessor trace")
        footer = _plain(reader.footer)
        expected_footer = {key: report[key] for key in ("pending_ticks_after_scenario", "has_pending_ticks_after_scenario",
                           "scheduled_ticks_total", "peak_pending_ticks", "compiler", "backend")}
        expected_footer["snapshot_requested"] = True
        if any(not _exact_json(footer.get(key), value) for key, value in expected_footer.items()):
            raise ValueError("input snapshot was not requested at the verified quiescent trace boundary")
        terminal = {name: last.value(name) for name, _ in reader.contacts}
    return terminal


def _input_snapshot_provenance(contract, report):
    from .mchprs_snapshot import _unique_object
    from .worldio import NativeWorldReader
    snap = report.get("snapshot")
    if (not isinstance(snap, dict) or snap.get("status") != "quiescent-snapshot-written"
            or snap.get("complete_machine_runtime_verified") is not False
            or type(snap.get("pending_scheduled_ticks")) is not int or snap["pending_scheduled_ticks"] != 0
            or report.get("pending_ticks_after_scenario") != 0 or report.get("has_pending_ticks_after_scenario") is not False):
        raise ValueError("input persistence requires an actual reported quiescent snapshot")
    if (any(type(report.get(key)) is not int or report[key] < minimum for key, minimum in
            (("ticks", 1), ("scheduled_ticks_total", 0), ("chunks_after_drives", 1), ("pending_ticks_after_scenario", 0)))
            or report["pending_ticks_after_scenario"] != 0):
        raise ValueError("input snapshot predecessor has invalid exact native tick/chunk counts")
    path = Path(snap["path"])
    if not path.is_absolute():
        raise ValueError("input snapshot needs an absolute reported file path")
    pin = _file_record(path, sha256=snap["sha256"], size=snap["bytes"], label="reported input snapshot")
    with path.open("rb") as stream:
        line = stream.readline(1024**2 + 1)
    if len(line) > 1024**2 or not line.endswith(b"\n"):
        raise ValueError("input snapshot needs a complete bounded provenance header")
    header = json.loads(line, object_pairs_hook=_unique_object)
    runtime = contract["runtime_pins"]
    expected = {"kind": "snapshot_header", "schema": "shama-mchprs-quiescent-snapshot-v1",
        "surface_y": NativeWorldReader(Path(contract["world_path"]), max_cached_chunks=1).surface_y,
        "source": contract["source"], "imported_stream_sha256": contract["files"]["world_stream"]["sha256"],
        "scenario_sha256": contract["files"]["scenario"]["sha256"], "engine_revision": runtime["engine_revision"],
        "engine_registry_patch_sha256": runtime["engine_registry_patch_sha256"], "pending_scheduled_ticks": 0,
        "executed_redstone_ticks": report["ticks"], "scheduled_ticks_total": report["scheduled_ticks_total"],
        "backend": runtime["backend"], "owned_compiler_patch_sha256": runtime["owned_compiler_patch_sha256"],
        "owned_sparse_runtime_source_sha256": runtime["owned_sparse_runtime_source_sha256"],
        "complete_machine_runtime_verified": False}
    if (not _exact_json(header, expected) or report["backend"] != runtime["backend"]
            or not _exact_json(report["source"], contract["source"])
            or report["imported_stream_sha256"] != expected["imported_stream_sha256"]
            or report["scenario_sha256"] != expected["scenario_sha256"]):
        raise ValueError("input snapshot source/scenario/backend/pending provenance differs from its predecessor")
    inventory = contract["verified_world_export"]
    for field, wanted in (("chunks", report["chunks_after_drives"]), ("sections", 24 * report["chunks_after_drives"]),
                          ("nonair", inventory["nonair"]), ("comparators", inventory["comparators"])):
        if type(snap.get(field)) is not int or snap[field] != wanted:
            raise ValueError("input snapshot does not preserve the complete predecessor world inventory")
    if type(snap.get("uniform_sections")) is not int or not 0 <= snap["uniform_sections"] <= snap["sections"]:
        raise ValueError("input snapshot has an invalid complete section inventory")
    return pin


def _saved_input_contact_states(source_world, restored_world, binding, terminal):
    """Read explicit saved dust/lever properties, without simulating neighbors."""
    from .model import Vec3
    from .worldio import NativeWorldReader
    if set(terminal) != set(binding["contacts"]) or any(type(value) is not bool for value in terminal.values()):
        raise ValueError("every final input contact needs its verified Boolean trace observation")
    source = NativeWorldReader(Path(source_world), max_cached_chunks=1)
    restored = NativeWorldReader(Path(restored_world), max_cached_chunks=1)
    for name, point in binding["contacts"].items():
        original, saved = source.get_block(Vec3(*point)), restored.get_block(Vec3(*point))
        properties = dict(saved.properties)
        if original.name != saved.name:
            raise ValueError("saved input contact changed its original block identity: " + name)
        if saved.name == "minecraft:redstone_wire" and properties.get("power") in {str(i) for i in range(16)}:
            value = int(properties["power"]) > 0
        elif saved.name == "minecraft:lever" and properties.get("powered") in ("true", "false"):
            if any(properties.get(key) != dict(original.properties).get(key) for key in ("face", "facing")):
                raise ValueError("saved input actuator changed its original orientation: " + name)
            value = properties["powered"] == "true"
        else:
            raise ValueError("input snapshot contact lacks an explicit supported saved power state: " + name)
        if value != terminal[name]:
            raise ValueError("saved input contact differs from final actual trace: " + name)
    # Derive preserved state ONLY from the matched final Q observations. There
    # is no caller seed or reset-to-zero assumption; count_storage can be nonzero.
    return {name: sum(int(terminal[label]) << bit for bit, label in enumerate(labels))
            for name, labels in binding["state"].items()}


def _restore_input_snapshot(binding, contract, report, expected_header, *, destination, world_stream_path):
    """Integrity/restore core; even synthetic unit use cannot certify persistence."""
    from .mchprs_import import export_world
    from .mchprs_snapshot import restore_snapshot, _publish_no_replace
    source_world = Path(contract["world_path"]).resolve(strict=True)
    destination, world_stream_path = Path(destination).absolute(), Path(world_stream_path).absolute()
    if any(os.path.lexists(path) for path in (destination, world_stream_path)):
        raise FileExistsError("input restore requires fresh native-save and stream destinations")
    destination, world_stream_path = destination.resolve(), world_stream_path.resolve()
    if (destination.is_relative_to(source_world) or source_world.is_relative_to(destination)
            or world_stream_path.is_relative_to(source_world) or world_stream_path.is_relative_to(destination)):
        raise ValueError("input restore outputs must be separate from original and restored native worlds")
    source_pin, source_stamps = _world_inventory_pin(source_world)
    if not _exact_json(_verify_world_source(contract["files"]["world_stream"]["path"], source_world), contract["verified_world_export"]):
        raise ValueError("input restore predecessor world/export changed")
    snapshot_pin = _input_snapshot_provenance(contract, report)
    snapshot_identity = _signature(Path(snapshot_pin["path"]))
    trace_pin = _file_record(report["trace_jsonl"]["path"], sha256=report["trace_jsonl"]["sha256"],
                             size=report["trace_jsonl"]["bytes"])
    trace_identity = _signature(Path(trace_pin["path"]))
    terminal = _input_snapshot_trace_terminal(binding, report, expected_header)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="shama-input-restore-", dir=destination.parent) as directory:
        staged = Path(directory) / "native-world"
        restored = restore_snapshot(Path(snapshot_pin["path"]), source_world, staged, expected_sha256=snapshot_pin["sha256"])
        if (restored.get("status") != "quiescent-snapshot-native-readback-passed"
                or restored.get("pending_scheduled_ticks") != 0 or restored.get("original_chunk_inventory_preserved") is not True
                or restored.get("original_source_chunks") != contract["verified_world_export"]["chunks"]
                or restored.get("additional_runtime_chunks") != 0
                or restored.get("parent_imported_stream_sha256") != contract["files"]["world_stream"]["sha256"]
                or restored.get("parent_scenario_sha256") != contract["files"]["scenario"]["sha256"]
                or any(restored.get(key) != report["snapshot"][key] for key in ("chunks", "sections", "nonair", "comparators"))):
            raise ValueError("restored input snapshot differs from complete predecessor inventory/provenance")
        semantic = _saved_input_contact_states(source_world, staged, binding, terminal)
        reopened_pin, staged_stamps = _world_inventory_pin(staged)
        if reopened_pin["files"]["level.dat"]["sha256"] != contract["source"]["level_dat_sha256"]:
            raise ValueError("staged input save level differs from the verified snapshot source")
        _file_record(snapshot_pin["path"], sha256=snapshot_pin["sha256"], size=snapshot_pin["bytes"])
        _file_record(trace_pin["path"], sha256=trace_pin["sha256"], size=trace_pin["bytes"])
        if (_signature(Path(snapshot_pin["path"])) != snapshot_identity
                or _signature(Path(trace_pin["path"])) != trace_identity):
            raise ValueError("input snapshot/trace changed during restore")
        _check_world_inventory_pin(source_world, source_pin, source_stamps)
        _check_world_inventory_pin(staged, reopened_pin, staged_stamps)
        _publish_no_replace(staged, destination)
        reopened_stamps = _renamed_world_stamps(destination, reopened_pin, staged_stamps)
    # The native save has passed snapshot readback/contact checks before it is
    # published. Any later I/O failure leaves that fresh save unqualified and
    # produces no verified bridge receipt; existing outputs are never replaced.
    world_stream_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="shama-input-reexport-", dir=world_stream_path.parent) as directory:
        candidate = Path(directory) / "world.jsonl"
        _check_world_inventory_pin(destination, reopened_pin, reopened_stamps)
        export_world(destination, candidate)
        reopened_export = _verify_world_source(candidate, destination)
        _check_world_inventory_pin(destination, reopened_pin, reopened_stamps)
        if any(reopened_export[key] != report["snapshot"][key] for key in
               ("chunks", "sections", "nonair", "comparators", "uniform_sections")):
            raise ValueError("reopened input save does not match the actual complete snapshot inventory")
        _saved_input_contact_states(source_world, destination, binding, terminal)
        expected_stream = {"path": str(world_stream_path), "sha256": reopened_export["stream_sha256"],
                           "bytes": reopened_export["stream_bytes"]}
        _file_record(candidate, sha256=expected_stream["sha256"], size=expected_stream["bytes"])
        before_link = _signature(candidate)
        os.link(candidate, world_stream_path)
        # link adds a name to the SAME file and may update ctime, but cannot
        # change its content, inode, size or modification time.
        _file_record(world_stream_path, sha256=expected_stream["sha256"], size=expected_stream["bytes"])
        stream_stamp = _signature(world_stream_path)
        if before_link[:4] != stream_stamp[:4] or _signature(candidate) != stream_stamp:
            raise ValueError("published input stream identity changed during hardlink")
    # Removing the private hardlink also legitimately updates ctime. Preserve
    # expected bytes/inode/mtime across that boundary, then freeze the final
    # publication identity; this never establishes a new content baseline.
    _file_record(world_stream_path, sha256=expected_stream["sha256"], size=expected_stream["bytes"])
    after_cleanup = _signature(world_stream_path)
    if stream_stamp[:4] != after_cleanup[:4]:
        raise ValueError("published input stream identity changed during temporary-link cleanup")
    stream_stamp = after_cleanup
    _check_world_inventory_pin(source_world, source_pin, source_stamps)
    _file_record(snapshot_pin["path"], sha256=snapshot_pin["sha256"], size=snapshot_pin["bytes"])
    _file_record(trace_pin["path"], sha256=trace_pin["sha256"], size=trace_pin["bytes"])
    if (_signature(Path(snapshot_pin["path"])) != snapshot_identity
            or _signature(Path(trace_pin["path"])) != trace_identity):
        raise ValueError("input predecessor snapshot/trace identity changed during reopen")
    _check_world_inventory_pin(destination, reopened_pin, reopened_stamps)
    proof = {"status": "input-native-save-reopened-unqualified", "snapshot": snapshot_pin, "predecessor_trace": trace_pin,
        "restore": restored, "contacts_checked": len(terminal), "restored_semantic_state": semantic,
        "source_world_inventory": source_pin, "reopened_world_inventory": reopened_pin,
        "reopened_world": str(destination), "reopened_stream": expected_stream,
        "reopened_export": reopened_export, "native_persistence_verified": False,
        "fresh_process_replay_prepared": False, "qualified_input_component": False,
        "whole_machine_verified": False, "public_transport_qualified": False, "native_acceptance": False,
        "scope": "Snapshot integrity, native-save readback, final-contact equality and canonical re-export only; a genuine second engine trace is still required for persistence."}
    proof["_publication_guard"] = {"source_world": str(source_world), "source_stamps": source_stamps,
        "world_stamps": reopened_stamps, "stream_stamp": stream_stamp, "snapshot_stamp": snapshot_identity,
        "predecessor_trace_stamp": trace_identity, "binding": binding, "terminal": terminal}
    _check_input_reopen_publication(proof)
    return proof


def _write_input_restore_receipt(proof, receipt_path):
    """Publish no receipt unless outputs still equal their validated content."""
    receipt_path = Path(receipt_path)
    if os.path.lexists(receipt_path):
        raise FileExistsError("input restore receipt must be new")
    _check_input_reopen_publication(proof)
    public = {key: value for key, value in proof.items() if key != "_publication_guard"}
    raw = _canonical(public) + b"\n"
    if len(raw) > 8 * 1024**2:
        raise ValueError("input restore receipt exceeds its bounded complete-inventory size")
    receipt_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="shama-input-restore-receipt-", dir=receipt_path.parent) as directory:
        candidate = Path(directory) / "receipt.json"
        candidate.write_bytes(raw)
        identity = _signature(candidate)[:2]
        try:
            _check_input_reopen_publication(proof)
            os.link(candidate, receipt_path)
            _check_input_reopen_publication(proof)
            pin = _file_record(receipt_path, sha256=hashlib.sha256(raw).hexdigest(), size=len(raw))
            info = receipt_path.lstat()
            if receipt_path.is_symlink() or (info.st_dev, info.st_ino) != identity:
                raise ValueError("input restore receipt was replaced during publication")
        except Exception:
            # Remove only our own fresh link, never a concurrently replaced
            # user file. A refused publication cannot leave our receipt behind.
            if os.path.lexists(receipt_path):
                info = receipt_path.lstat()
                if (info.st_dev, info.st_ino) == identity:
                    receipt_path.unlink()
            raise
    return public | {"receipt": pin}


def restore_input_lifecycle(contract_path, result_path, *, destination, world_stream_path, receipt_path):
    """Revalidate a genuine complete predecessor, then restore without execution.

    No external seed/state dictionary is accepted. This prepares a source-bound
    reopened native save; it never launches the required second engine process.
    """
    receipt_path = Path(receipt_path).absolute()
    outputs = (receipt_path, Path(destination).absolute(), Path(world_stream_path).absolute())
    if any(os.path.lexists(path) for path in outputs):
        raise FileExistsError("input restore save, stream and receipt must all be new destinations")
    if len({path.resolve() for path in outputs}) != 3:
        raise ValueError("input restore save, stream and receipt destinations must be distinct")
    contract_pin = _file_record(contract_path, limit=4 * 1024**2)
    result_pin = _file_record(result_path, limit=4 * 1024**2)
    predecessor = review_input_lifecycle(contract_path, result_path)
    if (predecessor.get("native_epoch_verified") is not True
            or predecessor.get("contract_sha256") != contract_pin["sha256"]
            or predecessor.get("result_sha256") != result_pin["sha256"]):
        raise ValueError("input restore requires the revalidated actual predecessor model/trace receipt")
    contract, report = _read_json(contract_pin), _read_json(result_pin)
    if receipt_path.resolve().is_relative_to(Path(contract["world_path"]).resolve()) or receipt_path.resolve().is_relative_to(Path(destination).resolve()):
        raise ValueError("input restore receipt must be outside original and reopened native worlds")
    binding, _ = load_input_binding(contract["files"]["source"]["path"], contract["files"]["mapped"]["path"],
                                     contract["files"]["placement_result"]["path"])
    scenario = _read_json(contract["files"]["scenario"], limit=8 * 1024**2)
    header = _expected_trace_header(binding, scenario, source=contract["source"],
        stream_sha256=contract["files"]["world_stream"]["sha256"], scenario_sha256=contract["files"]["scenario"]["sha256"],
        runtime_pins=contract["runtime_pins"])
    proof = _restore_input_snapshot(binding, contract, report, header, destination=destination, world_stream_path=world_stream_path)
    for pin in (contract_pin, result_pin):
        _file_record(pin["path"], sha256=pin["sha256"], size=pin["bytes"])
    proof.update(predecessor_contract=contract_pin, predecessor_result=result_pin,
                 predecessor_trace_sha256=predecessor["trace_sha256"],
                 predecessor_native_epoch_verified=True, public_probe=predecessor["public_probe"], strict_gates=dict(GATES))
    return _write_input_restore_receipt(proof, receipt_path)
