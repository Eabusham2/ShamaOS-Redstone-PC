"""Stack startup, reset release and STEP over a shared, three-block-high bus.

All gate templates face the same pin grid. The three control rows have
dedicated short buses under the binary counter. Only signals that cross
between rows turn back on the next level. The front exposes the ten
controls and four status pins. The counter publishes all 64 bits directly.
"""

from __future__ import annotations

from copy import deepcopy
from ..model import Vec3
from .binary_counter import counter_ports
from .clock_rails import Board, along, design, diode, move, stretch
from .clock_taps import TIMING
from .clock import PROFILE_42, PROFILE_56
from .logic import template_for
from .memory import DUST


SHELVES = {
    "u_counter_release": (
        15,
        dict(
            raw=100,
            local_reset=106,
            cleared_valid=112,
            cleared_ticket=118,
            request_ticket=124,
            reset=130,
            released=136,
        ),
    ),
    "u_step": (
        1,
        dict(
            divider_high=2,
            core_clk_issued=8,
            pause_switch=14,
            step_button=28,
            power_switch=34,
            delivered_ticket=40,
            rst=46,
            issue_ticket=56,
            core_gate=94,
        ),
    ),
    "u_startup": (
        8,
        dict(
            clk=142,
            power_switch=148,
            reset_button=154,
            shutdown_ready=160,
            divider_high=166,
            core_gate=172,
            clock_hold=178,
            core_clk=184,
            rst=190,
        ),
    ),
}


def child(name, board, offsets, timing):
    y, ports = SHELVES[name]
    header = timing[name]
    xs = set(ports.values())

    def node(n):
        return name + "/" + n

    # Lay out the north edge. Each contact has its own cell-pitch exit.
    x = 0
    for i, kind in enumerate(header["gates"]):
        cell = f"c{i}"
        spec = template_for(kind, packed=True, folded=True)
        while any(x - 1 <= col <= x + spec.width for col in xs):
            x = max(col + 2 for col in xs if x - 1 <= col <= x + spec.width)
        x += board.gate(node(cell), kind, x, y, 16) + 1
    for label, col in ports.items():
        key = ("in." if "in." + label in header["wires"] else "out.") + label
        board.contact(node(key), (col, y, 136))
    for cell, (kind, *_) in board.templates.items():
        if cell.startswith(name + "/"):
            for pin in ("Q", "Y"):
                key = cell + "." + pin
                if key in board.contacts and key.split("/", 1)[1] not in header["wires"]:
                    board.optional.add(key)
    used = []
    for driver, ends in sorted(
        header["wires"].items(), key=lambda item: (min(item[1].values()), -len(item[1]), item[0])
    ):
        names = [node(a) for a in (driver, *ends)]
        points = [[board.contacts[a]] for a in names]
        xs = [a[0][0] for a in points]
        ticks = [
            t - offsets.get(n, 0) - offsets.get(names[0], 0)
            for n, t in zip(names[1:], ends.values(), strict=True)
        ]
        rng = range(23, 130)
        if driver.startswith("in."):
            rng = reversed(rng)
        assignment = design(names, xs, points, ticks, y + 3, rng, used)
        board.route(*assignment)
        board.proof[names[0]] = dict(zip(names[1:], ticks))


Y = 34
PIN = 212
FACE = 242
TOP = 43
PORTS = {"clk": 0, "pause_switch": 6, "step_button": 12, "shutdown_ready": 20, "power_switch": 136}
EXPOSE = {
    "u_startup.clock_hold": "out.clock_hold",
    "u_step.issue_ticket": "out.step_issue_ticket",
    "u_step.delivered_ticket": "in.step_delivered_ticket",
}
WRAP = {
    "counter_reset_qualifier": 78,
    "reset_qualifier": 194,
    "reset_request_join": 210,
    "reset_hold_join": 220,
}
PUBLIC = "u_startup.core_clk"
REGISTER = "u_counter_release.released"


def xyz(p):
    return (p.x, p.y, p.z)


def ramp(start, y, z):
    """Leave a flat refresh landing between consecutive stair flights."""
    x, y0, a = start
    d = 1 if z > a else -1
    direction = 1 if y > y0 else -1
    path = [start, move(start, z=d), move(start, z=2 * d)]
    for i in range(abs(y - y0)):
        if i and i % 9 == 0:
            for _ in range(2):
                path.append(move(path[-1], z=d))
        path.append(move(path[-1], y=direction, z=d))
    if d * (z - path[-1][2]) < 2:
        raise ValueError("short ramp")
    path.extend(along(path[-1], z)[1:])
    return path


def join(board, st, ed, path, delay=None):
    if path[0] != board.contacts[st] or path[-1] != board.contacts[ed]:
        raise ValueError(("invalid endpoints", st, ed))
    leg = stretch(path)
    if delay is None:
        delay = leg.low
    leg.program(board, delay, True)
    board.proof.setdefault(st, {})[ed] = delay
    return delay


def reset(board):
    # The console pulse is at least 94 RT. Every fourth original tap
    # is sufficient. Keep the full 160 four-tick input diodes and the 32
    # one-tick return refreshes. No two copies are more than 17 ticks apart.
    x, y, z = 226, 23, FACE

    def line(a, b, state=DUST):
        board.put((x - a, y, z - b), state)

    for i in range(201):
        if i % 5 == 0:
            line(i, 0)
            line(i, 1, diode("north"))
            line(i, 2)
        else:
            line(i, 0, diode("west", 4))
        line(i, 3, diode("east") if i % 25 in (3, 8, 13, 18) else DUST)
    line(-1, 3, diode("east"))
    line(-2, 3)
    board.contacts["reset.source"] = (x + 2, y, z - 3)
    board.contacts["in.reset_button"] = (x, y, z)
    board.native.update(q for q in board.blocks if q[1] in (22, 23) and q[2] >= z - 3)
    board.optional.add("in.reset_button")


def unit(period=PROFILE_56):
    """Emit all controls, retiming only the affected local branches."""
    if type(period) is not int or period not in (PROFILE_42, PROFILE_56):
        raise ValueError("unsupported controller interval")
    timing = deepcopy(TIMING)
    if period == PROFILE_42:
        # Close the release gate before the next pulse so a held reset
        # issues one ticket. Shift the observation into the hold window.
        timing["u_counter_release"]["wires"]["c9.Q"]["c5.B"] = 15
        timing["u_counter_release"]["wires"]["c12.Q"]["c10.B"] = 38
        # Put request, acknowledgment and the mode transition in their
        # own setup windows. These are measured wire delays, in RT.
        startup = timing["u_startup"]["wires"]
        startup["c19.Y"]["c18.C"] = 18
        startup["in.clk"]["c28.C"] = 302
        startup["c28.Q"]["c20.D"] = 37
    outer = timing["control"]
    wires = outer["wires"]
    b = Board()
    paths = {}
    offsets = {}
    partkeys = {}
    # Move the reset command and its acknowledgment contacts twelve
    # ticks toward their receivers. The core split is four ticks before
    # the public pad. Compensate each shift on both sides of its tap.
    for name, (y, ports) in SHELVES.items():
        header = timing[name]
        for label, x in ports.items():
            title = name + "." + label
            incoming = "in." + label in header["wires"]
            key = name + ("/in." if incoming else "/out.") + label
            if title == REGISTER:
                continue
            series = ramp((x, y, 136), Y, FACE if title in EXPOSE else PIN)
            names = (key, EXPOSE.get(title, title))
            leg = stretch(series)
            offsets[key] = leg.low + {
                "u_startup.rst": 12,
                "u_startup.reset_button": 12,
                "u_startup.core_clk": 4,
            }.get(title, 0)
            partkeys[title] = (*names, series, incoming)
        child(name, b, offsets, timing)
    del wires["in.step_delivered_ticket"]
    for title, (src, dst, series, incoming) in partkeys.items():
        b.contact(dst, series[-1])
        if incoming:
            join(b, dst, src, series[::-1])
        else:
            join(b, src, dst, series)
        if title in EXPOSE:
            continue
        x, y, z = series[-1]
        paths[title] = [(x, y, z), (x + 1, y, z), (x + 2, y, z)]
        if title == PUBLIC:
            b.contact("out.core_clk", (x, y, FACE))
            join(b, title, "out.core_clk", along(series[-1], FACE), 4)
            wires[title] = {"u_step.core_clk_issued": 439}
    for n, x in PORTS.items():
        label = "in." + n
        b.contact(label, (x, Y, FACE))
        paths[label] = [b.contacts[label]]
    for n, x in WRAP.items():
        b.gate(n, outer["gates"][n], x, Y, PIN, True)
    reset(b)
    paths["reset.source"] = ramp(b.contacts["reset.source"], Y, 216)
    wires["reset.source"] = wires.pop("in.reset_button")
    # Equal command timing at the counter and the phase guard.
    # Advance both guard inputs sixteen ticks so the protected bridge
    # to the counter can be sixteen ticks longer.
    for label in ("in.clk", "reset_hold_join.Y"):
        ends = wires[label]
        q = next(q for q in ends if q.startswith("counter_reset_qualifier"))
        ends[q] -= 16
    wires["counter_reset_qualifier.Q"]["u_raw_counter.rst"] += 16
    wires["u_startup.rst"]["reset_request_join.A"] += 12
    wires["reset_qualifier.Q"]["u_startup.reset_button"] += 12
    # Local direct reset: a private tap between two joined ORs.
    t = "reset.request"
    b.contact(t, (217, Y, PIN))
    join(b, "reset_request_join.Y", t, [(x, Y, PIN) for x in range(214, 218)], 2)
    join(b, t, "reset_hold_join.A", [(x, Y, PIN) for x in range(217, 221)], 2)
    wires[t] = {"u_counter_release.local_reset": 317}
    del wires["reset_request_join.Y"]
    # A short roof lead drives the external reset within two ticks.
    origin = b.contacts["reset_hold_join.Y"]
    p = "out.rst"
    b.contact(p, (226, Y, FACE))
    lead = [origin, move(origin, x=1)] + along(move(origin, x=2), FACE)
    for i, pt in enumerate(lead[1:-1], 1):
        b.put(pt, diode("south") if i in (5, 19) else DUST)
    b.proof.setdefault("reset_hold_join.Y", {})[p] = 2
    del wires["reset_hold_join.Y"][p]
    for n in ("counter_reset_qualifier", "reset_qualifier"):
        b.optional.add(n + ".Y")

    # The three user speed contacts have identical one-tick input buffers.
    b.gate("speed/guard", "CLOCK_GUARD", 238, Y, 234, False, True)
    b.gate("speed/inhibit", "NOR", 230, Y, 234)
    for pin in ("in.fast_tap", "in.phase_tap", "in.turbo_switch"):
        (dest,) = wires.pop(pin)
        x, y, z = b.contacts[dest]
        b.contact(pin, (x, y, FACE))
        for i in range(z + 1, FACE):
            b.put((x, y, i), diode("north") if i == z + 1 else DUST)
        b.proof[pin] = {dest: 1}
    sy = "speed/guard.Y"
    paths[sy] = along(b.contacts[sy], 238) + [(237, Y, 238)] + along((236, Y, 238), PIN)
    # The one extra input diode replaces one tick on each output.
    # The raw-to-receiver phases remain exactly the same.
    wires[sy] = {n: t - 1 for n, t in wires[sy].items()}
    k = "speed/inhibit.Y"
    labels = [k, *wires.pop(k)]
    b.route(
        *design(
            labels,
            [b.contacts[l][0] for l in labels],
            [[b.contacts[l]] for l in labels],
            [14],
            Y + 3,
            [242],
            [],
        )
    )
    b.proof[k] = {labels[1]: 14}

    inputs, outputs = counter_ports(Vec3(0, TOP, 0))
    for key, (pt, *_) in (inputs | outputs).items():
        if key == "value":
            continue
        label = "u_raw_counter." + key
        p = xyz(pt)
        b.contact(label, p)
        x, y, z = p
        paths[label] = along(p, 236) + [(x + 1, y, 236)] + ramp((x + 2, y, 236), Y, 214)
    used = []
    for name, ends in sorted(wires.items(), key=lambda p: (min(p[1].values(), default=0), -len(p[1]))):
        if name in EXPOSE:
            continue
        names = [name, *ends]
        leads = [paths.get(k, [b.contacts[k]]) for k in names]
        xs = [q[-1][0] for q in leads]
        plan = design(names, xs, leads, list(ends.values()), Y + 3, range(PIN - 7, 1, -1), used)
        b.route(*plan)
        b.proof.setdefault(name, {}).update(ends)
    return b
