"""Optional ordering of already placed components before mapped shell routing.

The score sums the X spans of actual inter-component nets. Stair escapes,
repeaters, routing detours and timing require separate verification.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

from .model import Box, Vec3
from .placement_footprint import ChunkFootprint
from .synthesis import PhysicalNetlist


@dataclass(frozen=True)
class ShellPlacement:
    partitions: dict
    shell_origin: Vec3
    order: tuple[str | None, ...]  # East to west. None denotes the native shell.
    baseline_span: int
    span: int

    @property
    def improved(self):
        return self.span < self.baseline_span


def _connections(provisional, names, right, widths, ports):
    """Reduce each physical bit to the two extreme pins on each owner."""
    indices = {name: i for i, name in enumerate(names)}
    pins = {}
    for name, vectors in ports.items():
        for source, buses in zip((False, True), vectors, strict=True):
            for pin, points in buses.items():
                for index, point in enumerate(points):
                    if point in pins:
                        raise ValueError("shell partition contacts overlap")
                    pins[point] = name, f"{name}[{index}]", pin, source
    nets = []
    for net in provisional.nets:
        extremes = {}
        for end in (net.source, *net.sinks):
            if end.name.startswith("macro:"):
                record = pins.get(end.pos)
                alias = end.name.removeprefix("macro:").lstrip("\\")
                if record is None or record[1:] != (alias, end.pin, end.is_source):
                    raise ValueError("provisional shell differs from the complete partition port vectors")
                i = indices[record[0]]
                distance = right[i] - end.pos.x
            else:
                i = indices[None]
                distance = widths[i] - (end.pos.x - provisional.origin.x)
            if not 0 <= distance <= widths[i]:
                raise ValueError("shell terminal lies outside its owner")
            lo, hi = extremes.get(i, (distance, distance))
            extremes[i] = min(lo, distance), max(hi, distance)
        if len(extremes) > 1:
            nets.append(tuple((i, lo, hi) for i, (lo, hi) in extremes.items()))
    return nets


def _span(nets, right):
    return sum(max(right[i] - lo for i, lo, _ in net) - min(right[i] - hi for i, _, hi in net)
               for net in nets)


def _minimum_order(nets, widths, gap):
    """Exact variable-width row ordering, one state per subset of owners."""
    # Only the first and last owner of a net determine its span. Nets
    # touching the same set of owners can share these terminal sums.
    groups = [{} for _ in widths]
    for net in nets:
        mask = sum(1 << i for i, _, _ in net)
        for i, lo, hi in net:
            others = mask ^ (1 << i)
            count, first, last = groups[i].get(others, (0, 0, 0))
            groups[i][others] = count + 1, first + lo, last + hi

    best = [None] * (1 << len(widths))
    best[0] = (0, ())
    for prefix in range(len(best) - 1):
        score, order = best[prefix]
        # Distance west from the fixed right edge depends only on membership.
        offset = sum(widths[i] + gap for i in order)
        for i, incident in enumerate(groups):
            if prefix & (1 << i):
                continue
            value = score
            for others, (count, first, last) in incident.items():
                seen = prefix & others
                if not seen:
                    value -= count * offset + first
                elif seen == others:
                    value += count * offset + last
            next_set = prefix | (1 << i)
            trial = value, order + (i,)
            if best[next_set] is None or trial < best[next_set]:
                best[next_set] = trial
    return best[-1]


def _translate(part, ports, dx):
    if not dx:
        return part
    moved = part.translated(Vec3(dx, 0, 0))
    box = part.bounds
    if (type(moved) is not type(part) or moved.top != part.top
            or moved.bounds != Box(box.min.offset(dx), box.max.offset(dx))
            or moved.surface_y != part.surface_y or moved.maximum_y != part.maximum_y):
        raise ValueError("shell translation changed a component or its envelope")
    for before, after in zip(ports, (moved.input_ports, moved.output_ports), strict=True):
        if {name: tuple(p.offset(dx) for p in pins) for name, pins in before.items()} != after:
            raise ValueError("shell translation changed the partition port vectors")
    return moved


def plan_shell_placement(partitions: Mapping, *, provisional: PhysicalNetlist,
                         shell_origin: Vec3, component_gap: int = 128) -> ShellPlacement:
    """Try a shorter row using the fixed layout and its provisional shell.

    The provisional netlist already binds the fixed partition pins. Its
    native gates and top ports are relative to provisional.origin. Translate
    only the winning components, preserving all Y/Z coordinates and access
    faces. The caller must bind and audit the returned layout before routing.
    """
    if type(component_gap) is not int or component_gap < 16:
        raise ValueError("shell component gap must be an integer of at least 16 blocks")
    parts = dict(partitions)
    if not parts or any(not isinstance(name, str) or not name or name.startswith("\\") for name in parts):
        raise ValueError("canonical complete shell partition names are required")
    surfaces = {part.surface_y for part in parts.values()}
    if len(surfaces) != 1 or not -64 <= next(iter(surfaces)) < shell_origin.y <= 319:
        raise ValueError("the shell must share one protected grass surface")
    edges = {}
    for name, part in parts.items():
        box = part.bounds
        if (box.max.z != shell_origin.z
                or not part.surface_y < box.min.y <= box.max.y <= part.maximum_y <= 319):
            raise ValueError("shell components must share a front and remain above grass")
        edges[name] = box.min.x, box.max.x
    # The native shell moves as one interval, including its exterior strip.
    native_max = max(provisional.manifest()["max_x"], max(
        (p.x for vector in provisional.input_ports.values() for p in vector), default=provisional.origin.x))
    edges[None] = shell_origin.x, shell_origin.x + native_max - provisional.origin.x
    names = tuple(sorted(edges, key=lambda name: -edges[name][1]))
    if any(edges[a][0] - edges[b][1] < component_gap for a, b in zip(names, names[1:])):
        raise ValueError("fixed shell layout violates component separation")
    right = [edges[name][1] for name in names]
    widths = [edges[name][1] - edges[name][0] for name in names]
    ports = {name: (part.input_ports, part.output_ports) for name, part in parts.items()}
    nets = _connections(provisional, names, right, widths, ports)
    original = _span(nets, right)
    baseline = ShellPlacement(parts, shell_origin, names, original, original)
    # The mapped SoC has 13 macros plus its native shell. Bound the exponential
    # search for larger designs and retain their original audited layout.
    if not original or len(names) > 16:
        return baseline
    score, order = _minimum_order(nets, widths, component_gap)
    if score >= original:
        return baseline
    targets = [0] * len(names)
    cursor = right[0]
    for i in order:
        targets[i] = cursor
        cursor -= widths[i] + component_gap
    if _span(nets, targets) != score:
        raise ValueError("shell ordering disagrees with the terminal span replay")
    offsets = {name: targets[i] - right[i] for i, name in enumerate(names)}
    moved = {name: _translate(part, ports[name], offsets[name]) for name, part in parts.items()}
    return ShellPlacement(moved, shell_origin.offset(offsets[None]),
                          tuple(names[i] for i in order), original, score)


def _tiers(names, parts, edge, direction, minimum_y, roof):
    """Minimize the row length over legal adjacent stacks on one side of the shell."""
    # Each solution includes the current occupied edge. Rounding to an existing
    # X chunk phase is monotone, so a shorter prefix always dominates.
    best = [(direction * edge, [])] + [None] * len(names)
    for start, _ in enumerate(names):
        used, prefix = best[start]
        height = minimum_y
        group = []
        end = used
        for i in range(start, len(names)):
            name = names[i]
            part = parts[name]
            # The clock controller's counter has side-facing and recessed
            # pins. It needs its own clear column, even when it is short.
            if group and part.top == "shama_clock_control":
                break
            box = part.bounds
            if height + box.size.y - 1 > min(roof, part.maximum_y):
                break
            near = box.min.x if direction > 0 else -box.max.x
            # Leave four clear blocks. Preserve each component's chunk phase
            # so both layout projections can use its one exact inventory.
            dx = ((used + 5 - near + 15) // 16) * 16
            end = max(end, near + dx + box.size.x - 1)
            group.append((name, Vec3(direction * dx, height - box.min.y, 0)))
            height += box.size.y + 2
            if best[i+1] is None or end < best[i+1][0]:
                best[i+1] = end, prefix + group
            if part.top == "shama_clock_control":
                break
    return best[-1][1]


def layer_components(parts, *, shell_origin, native_width, minimum_y, roof):
    """Stack complete components while keeping their south faces accessible."""
    left, right = shell_origin.x, shell_origin.x + native_width
    west, east = [], []
    for name, part in parts.items():
        if (part.bounds.min.y != minimum_y or part.bounds.max.y > min(part.maximum_y, roof)
                or part.bounds.max.z != shell_origin.z):
            raise ValueError("components must start on a common grounded row")
        if part.bounds.max.x < left:
            west.append(name)
        elif part.bounds.min.x > right:
            east.append(name)
        else:
            raise ValueError("component overlaps native shell")
    west.sort(key=lambda n: -parts[n].bounds.max.x)
    east.sort(key=lambda n: parts[n].bounds.min.x)
    shifts = dict(_tiers(west, parts, left, -1, minimum_y, roof) +
                  _tiers(east, parts, right, 1, minimum_y, roof))
    if all(delta == Vec3(0, 0, 0) for delta in shifts.values()):
        return None
    result = {}
    for name, part in parts.items():
        delta = shifts[name]
        moved = part.translated(delta) if delta != Vec3(0, 0, 0) else part
        if (moved.bounds != Box(part.bounds.min.offset(delta.x, delta.y),
                                 part.bounds.max.offset(delta.x, delta.y))
                or moved.surface_y != part.surface_y or moved.top != part.top):
            raise ValueError("stacking changed a component's physical envelope")
        for before, after in ((part.input_ports, moved.input_ports), (part.output_ports, moved.output_ports)):
            if {k: tuple(p.offset(delta.x, delta.y) for p in v) for k, v in before.items()} != after:
                raise ValueError("stacking moved a bus independently of its component")
        result[name] = moved
    return result


def compare_layouts(baseline, candidate):
    """Compare actual occupied XZ columns and routed operations after clock matching."""
    original, compact = ChunkFootprint(), ChunkFootprint()
    alternatives = dict(candidate.partitions)
    for name, part in baseline.partitions:
        moved = alternatives[name]
        if moved.bounds.min.z != part.bounds.min.z or moved.bounds.size != part.bounds.size:
            raise ValueError("component projection needs the same original Z footprint")
        local = ChunkFootprint()
        if hasattr(part, "add_footprint"):
            part.add_footprint(local)
        else:
            for block in part.iter_placements():
                if block.block.name != "minecraft:air":
                    local.point(block.pos.x, block.pos.z)
        original.merge_x(local)
        compact.merge_x(local, moved.bounds.min.x - part.bounds.min.x)
    def score(footprint, logic):
        wiring = logic.shell.wiring
        footprint.add_tile(wiring.tile)
        report = footprint.report()
        return (report["occupied_horizontal_chunks"], wiring.resources["emitted_route_placements"],
                report["chunk_width"] * report["chunk_depth"])
    before, after = score(original, baseline), score(compact, candidate)
    return candidate if after < before and after[1] <= before[1] else baseline
