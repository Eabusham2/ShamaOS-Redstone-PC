"""Bind the timed control rows to the complete mapped pin graph."""

from __future__ import annotations

from .clock_taps import TIMING
from .clock import PROFILE_42, PROFILE_56
from .clock_shelves import SHELVES
from .logic import template_for

ADMITTED_TICKS = 877


def _pins(kind):
    return {key: "output" if key in ("Q", "Y") else "input" for key in template_for(kind).pins}


def _bit(bus):
    if not isinstance(bus, list) or len(bus) != 1 or type(bus[0]) is not int or bus[0] < 0:
        raise ValueError("expected exactly one connected clock-controller bit")
    return bus[0]


def bind_row(name, module):
    """Walk backward from every public result. Bind each gate only once.

    Yosys can change the names of its private cells. What matters is the
    kind, polarity and direction of every pin, the exact driver of each
    input, and whether every fan-out still uses the same wire.
    """
    row = TIMING[name]
    incoming = {sink: source for source, targets in row["wires"].items() for sink in targets}
    if len(incoming) != sum(len(d) for d in row["wires"].values()):
        raise ValueError("duplicate control receiver")
    ports = module["ports"]
    cells = module["cells"]
    expected = {key: "input" if "in." + key in row["wires"] else "output" for key in SHELVES[name][1]}
    if (
        {key: p["direction"] for key, p in ports.items()} != expected
        or len(cells) != len(row["gates"])
        or module.get("parameter_default_values")
    ):
        raise ValueError("the control row interface or gate count changed")
    drivers = {}

    def drive(bit, cell, pin):
        if bit in drivers:
            raise ValueError("multiple clock control drivers")
        drivers[bit] = (cell, pin)

    for p, record in ports.items():
        bit = _bit(record["bits"])
        if expected[p] == "input":
            drive(bit, "in", p)
    for cell, record in cells.items():
        if record["type"] not in row["gates"]:
            raise ValueError("unknown control row gate")
        pins = _pins(record["type"])
        if (
            record.get("parameters")
            or set(record["connections"]) != pins.keys()
            or record.get("port_directions", pins) != pins
        ):
            raise ValueError("control pin interface changed")
        for pin, kind in pins.items():
            bit = _bit(record["connections"][pin])
            if kind == "output":
                drive(bit, cell, pin)

    bound = {}
    todo = [(incoming["out." + p], _bit(ports[p]["bits"])) for p in ports if expected[p] == "output"]
    while todo:
        role, wire = todo.pop()
        index, pin = role.split(".")
        cell, actual = drivers.get(wire, (None, None))
        if cell is None or pin != actual or (index == "in") != (cell == "in"):
            raise ValueError(f"incorrect control signal at {name}/{role}")
        if index == "in":
            continue
        if index in bound:
            if bound[index] != cell:
                raise ValueError("unshared control gate")
            continue
        record = cells[cell]
        kind = row["gates"][int(index[1:])]
        if record["type"] != kind or cell in bound.values():
            raise ValueError(f"control logic does not match {name}/{role}")
        bound[index] = cell
        for key, direction in _pins(kind).items():
            if direction == "input":
                todo.append((incoming[index + "." + key], _bit(record["connections"][key])))
    if len(bound) != len(cells):
        raise ValueError("unbound controller gates")
    return bound


def _reference():
    """Connect the previous controller timing table through its logical taps."""
    graph = {key: dict(row) for key, row in TIMING["control"]["wires"].items()}
    graph["reset.source"] = graph.pop("in.reset_button")
    for name, (_, pins) in SHELVES.items():
        row = TIMING[name]["wires"]
        for key, ends in row.items():
            graph[name + "/" + key] = {name + "/" + k: t for k, t in ends.items()}
        for key in pins:
            local = name + "." + key
            if "in." + key in row:
                graph[local] = {name + "/in." + key: 0}
            else:
                graph[name + "/out." + key] = {local: 0}
    return graph


def _walk_taps(graph, drivers, receivers):
    result = {}
    for key in drivers:
        if key not in graph:
            continue
        stack = [(key, 0)]
        seen = set()
        while stack:
            start, length = stack.pop()
            if start in seen:
                raise ValueError("reconverging clock-controller wires")
            seen.add(start)
            for end, delay in graph.get(start, {}).items():
                if end in receivers:
                    if end in result.setdefault(key, {}):
                        raise ValueError("duplicate clock delivery")
                    result[key][end] = length + delay
                else:
                    stack.append((end, length + delay))
    return result


def verify_phases(board, period=PROFILE_56):
    """Compare gate-to-gate arrivals, independent of which tap moved."""
    drivers = {"reset.source", "u_raw_counter.cleared_ticket", "u_raw_counter.cleared_valid"}
    drivers.update(k for k in board.contacts if k.startswith("in.") and k != "in.reset_button")
    receivers = {"u_raw_counter.clk", "u_raw_counter.rst", "u_raw_counter.request_ticket"}
    receivers.update(k for k in board.contacts if k.startswith("out."))
    for name, (kind, *_) in board.templates.items():
        for pin, direction in _pins(kind).items():
            (drivers if direction == "output" else receivers).add(name + "." + pin)
    old = _walk_taps(_reference(), drivers, receivers)
    actual = _walk_taps(board.proof, drivers, receivers)
    # Buffer all three speed inputs identically. Move both inputs to
    # the local reset qualifier earlier, extending its Q lead to match.
    shifts = {"speed/guard": 1, "speed/inhibit": 1, "counter_reset_qualifier": -16}

    def phase(key):
        return shifts.get(key.rsplit(".", 1)[0], 0)

    expected = {a: {b: t + phase(b) - phase(a) for b, t in sinks.items()} for a, sinks in old.items()}
    if type(period) is not int or period not in (PROFILE_42, PROFILE_56):
        raise ValueError("unsupported clock qualification")
    if period == PROFILE_42:
        # Independent deltas on the complete physical transfers. The
        # request C lead includes both the wrapper and the local arm.
        expected["u_counter_release/c9.Q"]["u_counter_release/c5.B"] -= 15
        expected["u_counter_release/c12.Q"]["u_counter_release/c10.B"] += 20
        expected["u_startup/c19.Y"]["u_startup/c18.C"] -= 4
        expected["in.clk"]["u_startup/c28.C"] += 32
        expected["u_startup/c28.Q"]["u_startup/c20.D"] -= 12
    if actual != expected:
        bad = next(k for k in set(expected) | set(actual) if actual.get(k) != expected.get(k))
        raise ValueError(f"clock phase changed on {bad}")
    tag = actual["u_step/c14.Y"]
    core = actual["u_startup/c21.Y"]
    if (
        tag["out.step_issue_ticket"] - tag["u_step/c16.D"] != 146
        or core["u_step/c16.C"] - core["out.core_clk"] != 609
    ):
        raise ValueError("STEP issue or receipt phase changed")
    # The two phase guards each contain a three-tick input diode,
    # two-tick write guard and one-tick output diode. The two-diode
    # OR has no feedback. Bound the admitted divider pulse without
    # charging it for separate reset, power and receipt branches.
    chain = (
        actual["in.fast_tap"]["speed/guard.A"],
        6,
        actual["speed/guard.Y"]["u_startup/c24.A"],
        6,
        actual["u_startup/c24.Y"]["u_startup/c21.B"],
        2,
        actual["u_startup/c21.Y"]["out.core_clk"],
    )
    if chain != (1, 6, 657, 6, 25, 2, 180) or sum(chain) != ADMITTED_TICKS:
        raise ValueError("changed admitted core clock delay")
    return sum(map(len, actual.values()))
