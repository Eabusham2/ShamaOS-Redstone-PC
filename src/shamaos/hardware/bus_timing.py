"""Match parallel device wires through the shell without padding unrelated nets."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
import re

from .local_router import _axis_ticks
from .memory import DUST, repeater
from .route_timing import delay_reader


def _room(length, n):
    return 4 * n - _axis_ticks(length, 1, n)


def program_wire(placements, *, x, y, lo, hi, reverse, ticks, maximum_delay=4):
    """Emit added ticks only on one tap's private Z run, between the two stairs."""
    length = hi - lo
    if (not 1 <= maximum_delay <= 4 or ticks <= 0 or length < 2
            or maximum_delay*(length-1) - _axis_ticks(length,1,length-1) < ticks):
        raise ValueError("insufficient private bus wire for the requested delay")
    direction = "north" if reverse else "south"
    spent = 0
    for p in placements:
        if spent < ticks and p.pos.x == x and p.pos.y == y and lo < p.pos.z < hi:
            n = hi - p.pos.z if reverse else p.pos.z - lo
            current = _axis_ticks(length, n, n)
            if p.block != (repeater(direction) if current else DUST):
                raise ValueError("bus delay would overwrite an unexpected block or reverse a diode")
            add = min(ticks - spent, maximum_delay - current)
            p = replace(p, block=repeater(direction, delay=current + add))
            spent += add
        yield p
    if spent != ticks:
        raise ValueError("programmed bus delay differs from the actual branch length")


def _family(name):
    field = name.partition("[")[0]
    if field in ("kb_rows", "kb_cols", "controller"):
        return "input_capture"
    if field in ("display_row_data", "display_row_select"):
        return field
    memory = re.fullmatch(r"(cache|ram|vram|flash)_(bank_select|row_address|row_select|write_data|"
                          r"selected_word|read_enable|write_commit)", field)
    if memory:
        kind = memory[2]
        # The controller intentionally advances address, enables and write
        # data in different states. Match bits within each phase separately.
        if kind in ("row_select", "bank_select", "row_address"):
            kind = "address"
        return f"{memory[1]}_{kind}"
    return None


def _capture_pins(partitions):
    if not partitions or "u_input" not in partitions:
        return {}
    from .shell_clock import _port_paths
    child = partitions.get("u_panel_sample", partitions["u_input"])
    ports = child.input_ports
    timings = _port_paths(child, "input_to_register")
    receivers = {}
    for name, width in (("kb_rows", 8), ("kb_cols", 8), ("controller", 10)):
        if len(ports.get(name, ())) != width:
            raise ValueError(f"input capture changed the {name} width")
        for i, point in enumerate(ports[name]):
            row = timings.get((name, i))
            if (not row or row["clock"] != {"port": "clk", "index": 0}
                    or row["min_ticks"] != row["max_ticks"] or point in receivers):
                raise ValueError(f"ambiguous register timing for {name}[{i}]")
            receivers[point] = name, i, row["max_ticks"]
    return receivers


def shell_offsets(tile, partitions=None):
    """Read directed device wires, including the final raw capture gate for each key."""
    receivers = _capture_pins(partitions)
    pending = set(receivers)
    offsets = {}
    read = delay_reader(tile)
    for net in tile.physical.nets:
        if not any(e.name.startswith("port:") and _family(e.pin)
                   for e in (net.source, *net.sinks)):
            continue
        for row in read(net):
            for terminal, other in ((row.source, row.sink), (row.sink, row.source)):
                if not terminal.name.startswith("port:") or not _family(terminal.pin):
                    continue
                if not other.name.startswith("macro:"):
                    # A native decode gate is a separate stage. Do not
                    # invent a through-path where none has been measured.
                    continue
                ticks = row.ticks
                if other.pos in receivers:
                    name, i, tail = receivers[other.pos]
                    if (terminal.pin != name or tile.physical.input_ports[name][i] != terminal.pos
                            or other.pin != name or not terminal.is_source or other.pos not in pending):
                        raise ValueError("input shell swapped or duplicated a capture bit")
                    ticks += tail
                    pending.remove(other.pos)
                if terminal.pos in offsets and offsets[terminal.pos] != ticks:
                    raise ValueError(f"ambiguous device handoff at {terminal.pos}")
                offsets[terminal.pos] = ticks
    if pending:
        raise ValueError("missing controller or keyboard capture contacts")
    return offsets


def match_bus_routes(routes, offsets, *, obstacles=(), obstacle_bounds=(),
                     align_commands=(), row_blocked=None):
    """Adjust automatic tracks, then match all bits with physical repeaters.

    Each row includes the actual shell segment when there is a direct
    controller contact. Wired-OR branches run from tile to central receiver.
    Native device circuits beyond their exposed pins are outside this model.
    In a split bank the command contacts can sit much closer to the
    controller than the far address and data risers. Optionally give all
    four outgoing groups the same physical wire latency. The controller's
    launch edges remain separate. Never delay the independent read return.
    """
    from .fabric_routes import _bounds, _check_upper
    if routes.extra_ticks or routes.bus_timing or routes.delay_limits:
        raise ValueError("device wires already programmed")
    groups = defaultdict(list)
    edges = []
    for i, net in enumerate(routes.nets):
        pins = (net.source, *net.sinks)
        xs = [routes.escapes[p].branch_x for p in pins]
        edges.append((min(xs), max(xs)))
        family = _family(net.name)
        if family and net.sinks:
            if net.source not in routes.direct and any(routes.escapes[p].branch_direction != -1 for p in pins):
                raise ValueError("device bus matching requires automatic northbound tracks")
            groups[family].append(i)
    tracks = list(routes.track_zs)
    added, reports = {}, {}
    bundles = {name:(name,) for name in groups}
    for device in align_commands:
        fields = tuple(f"{device}_{key}" for key in ("address","read_enable","write_data","write_commit"))
        if any(key not in bundles for key in fields):
            raise ValueError("incomplete or repeated memory command bus")
        for key in fields:
            del bundles[key]
        bundles[device] = fields

    def extend(i, missing):
        if routes.nets[i].source in routes.direct:
            raise ValueError("direct device column lacks room for delay matching")
        left, right = edges[i]
        blocked = {tracks[j] for j, (a, b) in enumerate(edges)
                   if j != i and routes.nets[j].source not in routes.direct
                   and a <= right + 3 and left <= b + 3}
        pitch = routes.track_spacing
        z = tracks[i] - pitch * max(1, (missing + 3*pitch-1) // (3*pitch))
        while z in blocked or row_blocked is not None and row_blocked(i,z):
            z -= pitch
        tracks[i] = z

    def arrivals(i):
        net, z = routes.nets[i], tracks[i]
        partial = replace(routes, nets=(net,), track_zs=(z,))
        results = []
        for p, row in zip(net.sinks, partial.iter_delays(), strict=True):
            length = routes.escapes[p].escape_z - 6 - (z if net.source in routes.direct else z + 4)
            if length < 2:
                raise ValueError("private bus run is too short")
            results.append((p, row.ticks + offsets.get(net.source, 0) + offsets.get(p, 0),
                            _room(length, length-1), net.source in offsets or p in offsets))
        return results

    for names in bundles.values():
        indices = [i for name in names for i in groups[name]]
        paths = {i: arrivals(i) for i in indices}
        original = {name:[r[1] for i in groups[name] for r in paths[i]] for name in names}
        while True:
            target = max(t for rows in paths.values() for _, t, _, _ in rows)
            short = {i: max(target - t - room for _, t, room, _ in rows)
                     for i, rows in paths.items()}
            missing = [(i, n) for i, n in short.items() if n > 0]
            if not missing:
                break
            for i, n in missing:
                extend(i, n)
                paths[i] = arrivals(i)
            _bounds(routes.escapes, tracks, routes.branch_y, routes.trunk_y)
        for rows in paths.values():
            for point, ticks, _, _ in rows:
                if ticks < target:
                    added[point] = target - ticks
        for name, times in original.items():
            reports[name] = dict(paths=len(times), before_skew_ticks=max(times)-min(times),
                                 matched_ticks=target, direct_shell_paths=sum(
                                     r[3] for i in groups[name] for r in paths[i]))
    result = replace(routes, track_zs=tuple(tracks), extra_ticks=added, bus_timing=reports,
                     bounds=_bounds(routes.escapes, tracks, routes.branch_y, routes.trunk_y))
    if result.track_zs != routes.track_zs:
        _check_upper(result, [p for p in obstacles if p.pos.y >= routes.branch_y - 2],
                     [box for box in obstacle_bounds if box.max.y >= routes.branch_y - 2])
    return result
