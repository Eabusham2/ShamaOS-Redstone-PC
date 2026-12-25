"""Opt-in compact routing between existing physical components.

Keep the external router's joint escape search and diode geometry. Select the
nearest available northbound track on a common grid using the actual escaped
X spans. Explicit tracks retain their original order and can approach from
either side. Repeater totals are wire delays only, without logic or simulation.
"""
from __future__ import annotations

from bisect import bisect_right
from collections import Counter
from dataclasses import dataclass
import heapq
from itertools import chain
from typing import Iterable, Iterator, Mapping

from .external_router import (
    ExternalNet, _Escape, _endpoint_path, _plan_escapes, _trunk,
)
from .local_router import _axis_ticks, _clock_trunk_delays
from .memory import SUPPORT
from .packed_parent_union import _AxisWire, _endpoint_inventory
from .routing import iter_stair
from ..model import Box, Placement, Vec3
from ..placement_footprint import ChunkFootprint
from ..worldio import validate_position


def _assign(spans, pitch):
    """Sweep X, releasing a row once the previous trunk is four blocks away.

    Active row numbers are stored as disjoint inclusive intervals. A blocked
    candidate can jump over an entire occupied band, regardless of its size.
    """
    occupied, active = [], []
    result = [0] * len(spans)
    phase = min(limit for _, _, limit, _ in spans) % pitch
    for left, right, limit, net_index in sorted(spans):
        while active and active[0][0] + 4 <= left:
            _, row = heapq.heappop(active)
            i = bisect_right(occupied, row, key=lambda interval: interval[0]) - 1
            low, high = occupied[i]
            occupied[i:i+1] = [(a, b) for a, b in ((low, row - 1), (row + 1, high)) if a <= b]

        row = (limit - phase) // pitch
        i = bisect_right(occupied, row, key=lambda interval: interval[0])
        if i and occupied[i-1][1] >= row:
            i -= 1
            row = occupied[i][0] - 1
        low = high = row
        end = i
        if i < len(occupied) and occupied[i][0] == row + 1:
            high = occupied[i][1]
            end += 1
        if i and occupied[i-1][1] == row - 1:
            i -= 1
            low = occupied[i][0]
        occupied[i:end] = [(low, high)]
        heapq.heappush(active, (right, row))
        result[net_index] = phase + pitch * row
    return tuple(result)


@dataclass(frozen=True, slots=True)
class FabricDelay:
    """One source-to-sink path in signal order, including reversed wired OR."""

    name: str
    source: Vec3
    sink: Vec3
    ticks: int


@dataclass(frozen=True, slots=True)
class FabricRoutes:
    nets: tuple[ExternalNet, ...]
    component: str
    branch_y: int
    trunk_y: int
    track_spacing: int
    track_zs: tuple[int, ...]
    escapes: Mapping[Vec3, _Escape]
    bounds: Box | None

    def _legs(self, net, z, path):
        """Use exactly the same path and transition orientation for either inventory."""
        component = f"{self.component}:{net.name}"
        for i, point in enumerate((net.source, *net.sinks)):
            escape = self.escapes[point]
            branch = Vec3(escape.branch_x, self.branch_y, z - 4 * escape.branch_direction)
            trunk = Vec3(escape.branch_x, self.trunk_y, z)
            prefix = path(point, escape.escape_z, branch.x, branch.y, branch.z,
                source=(i == 0) != net.wired_or, component=component,
                escape_x=escape.escape_x, wall_lead_z=escape.wall_lead_z,
                branch_direction=escape.branch_direction)
            start, end = (branch, trunk) if i == 0 else (trunk, branch)
            stair = iter_stair(start, end, axis="z", signal_forward=not net.wired_or,
                               component=component)
            yield trunk, chain(prefix, stair) if i == 0 else chain(stair, prefix)

    def iter_placements(self) -> Iterator[Placement]:
        """Emit this exact plan in original net order, including terminal joins."""
        for net, z in zip(self.nets, self.track_zs, strict=True):
            taps = []
            for trunk, placements in self._legs(net, z, _endpoint_path):
                taps.append(trunk)
                yield from placements
            yield from _trunk(taps[0], tuple(taps[1:]), component=f"{self.component}:{net.name}",
                              toward_source=net.wired_or)

    def _measure(self):
        for net, z in zip(self.nets, self.track_zs, strict=True):
            taps, delays = [], []
            placements = 0
            for trunk, operations in self._legs(net, z, _endpoint_inventory):
                taps.append(trunk)
                ticks = 0
                for op in operations:
                    if isinstance(op, _AxisWire):
                        _, _, length, _, first, last, _ = op.parameters()
                        placements += 2 * max(0, last - first + 1)
                        ticks += _axis_ticks(length, first, last)
                    else:
                        placements += 1
                        if op.block.name == "minecraft:repeater":
                            ticks += int(dict(op.block.properties)["delay"])
                delays.append(ticks)
            placements += 2 * (max(t.x for t in taps) - min(t.x for t in taps) + 1)
            trunk_ticks = _clock_trunk_delays(taps[0], tuple(taps[1:]))
            yield placements, tuple(
                FabricDelay(net.name, sink if net.wired_or else net.source,
                            net.source if net.wired_or else sink,
                            delays[0] + trunk_ticks[tap.x] + delay)
                for sink, tap, delay in zip(net.sinks, taps[1:], delays[1:], strict=True))

    def iter_delays(self) -> Iterator[FabricDelay]:
        """Read each path's repeater ticks without materializing long flat legs."""
        for _, rows in self._measure():
            yield from rows

    def add_footprint(self, footprint: ChunkFootprint) -> None:
        """Project the complete routed X/Z union, including side and wall leads."""
        for net, z in zip(self.nets, self.track_zs, strict=True):
            columns = []
            for point in (net.source, *net.sinks):
                e = self.escapes[point]
                columns.append(e.branch_x)
                if e.wall_lead_z is not None:
                    footprint.vertical(point.x, point.z, e.wall_lead_z)
                    footprint.horizontal(e.wall_lead_z, point.x, e.branch_x)
                    footprint.vertical(e.branch_x, e.wall_lead_z, e.escape_z)
                elif e.escape_x is not None:
                    footprint.horizontal(point.z, point.x, e.escape_x)
                    footprint.vertical(e.escape_x, point.z, e.escape_z)
                    footprint.horizontal(e.escape_z, e.escape_x, e.branch_x)
                else:
                    footprint.vertical(point.x, point.z, e.escape_z)
                    footprint.horizontal(e.escape_z, point.x, e.branch_x)
                footprint.vertical(e.branch_x, e.escape_z, z)
            footprint.horizontal(z, min(columns), max(columns))

    def report(self) -> dict:
        """Exact emitted-operation count and projected chunks for these wires only."""
        placements = 0
        slowest = None
        for count, rows in self._measure():
            placements += count
            for row in rows:
                if slowest is None or row.ticks > slowest.ticks:
                    slowest = row
        footprint = ChunkFootprint()
        self.add_footprint(footprint)
        projection = footprint.report()
        ticks = slowest.ticks if slowest else 0
        rows = Counter(self.track_zs)
        # The two staircase joints are both excluded from each straight leg.
        branches = sum(max(0, abs(z - self.escapes[p].escape_z) - 11)
                       for net, z in zip(self.nets, self.track_zs, strict=True)
                       for p in (net.source, *net.sinks))
        return {
            "router_model": "compact-external-escaped-tracks",
            "nets": len(self.nets), "endpoint_uses": len(self.escapes),
            "unique_endpoints": len(self.escapes),
            "branch_y": self.branch_y, "trunk_y": self.trunk_y,
            "track_spacing": self.track_spacing, "tracks": len(rows),
            "reused_tracks": sum(n > 1 for n in rows.values()),
            "track_z_bounds": [min(rows), max(rows)] if rows else None,
            **{f"route_{axis}_bounds": [getattr(self.bounds.min, axis), getattr(self.bounds.max, axis)]
               if self.bounds else None for axis in "xyz"},
            "guaranteed_unique_branch_wires": branches,
            "emitted_route_placements": placements, "minimum_emitted_route_placements": placements,
            "minimum_route_chunks": projection["occupied_horizontal_chunks"],
            "exact_chunk_count": projection["occupied_horizontal_chunks"],
            "occupied_regions": projection["occupied_regions"],
            "minimum_route_region_bytes": projection["minimum_anvil_bytes"],
            "maximum_single_net_repeater_ticks": ticks,
            "maximum_single_net_delay_lower_bound_redstone_ticks": ticks,
            "delay_lower_bound_net": slowest.name if slowest else None,
            "chunk_bound_method": "union of all projected wire intervals, including stair and trunk joins",
            "excluded": ["other components", "compression growth beyond one sector per chunk"],
            "timing_note": "Wire repeater sums only. Native propagation and setup/hold remain unverified.",
            "route_validity_verified": False, "runtime_verified": False,
        }


def _bounds(escapes, tracks, branch_y, trunk_y):
    if not tracks:
        return None
    xs = [coordinate for p, e in escapes.items() for coordinate in (p.x, e.branch_x, e.escape_x)
          if coordinate is not None]
    zs = [coordinate for p, e in escapes.items() for coordinate in (p.z, e.escape_z, e.wall_lead_z)
          if coordinate is not None]
    zs.extend(tracks)
    corner = Vec3(min(xs), min(branch_y - 4, min(p.y for p in escapes)) - 1, min(zs))
    opposite = Vec3(max(xs), max(trunk_y, max(p.y for p in escapes)), max(zs))
    validate_position(corner)
    validate_position(opposite)
    return Box(corner, opposite)


def _check_upper(plan, obstacles, boxes):
    """Check exterior keepouts above the escape prefixes without expanding long runs.

    Prefixes up to the high turn already passed _plan_escapes. The remaining
    branches are on distinct X columns. Trunks cross them four blocks above.
    """
    if not obstacles and not boxes:
        return

    def check(x0, x1, y, z0, z1, *, climbs=False):
        left, right = sorted((x0, x1))
        low, high = sorted((z0, z1))
        for box in boxes:
            if (box.min.y - 1 <= y <= box.max.y + 2
                    and left <= box.max.x + 1 and right >= box.min.x - 1
                    and low <= box.max.z + 1 and high >= box.min.z - 1):
                raise ValueError(f"upper route enters component keepout {box}")
        for block in obstacles:
            p = block.pos
            distance = max(0, left - p.x, p.x - right) + max(0, low - p.z, p.z - high)
            if (distance == 0 and (p.y == y or (climbs and p.y == y + 1)
                    or (p.y == y - 2 and "up" in dict(block.block.properties).values()))
                    or (distance <= 1 and abs(p.y - y) <= 1 and block.block != SUPPORT)):
                raise ValueError(f"upper route conflicts with obstacle at {p}")

    for net, z in zip(plan.nets, plan.track_zs, strict=True):
        columns = []
        for p in (net.source, *net.sinks):
            e = plan.escapes[p]
            x, step = e.branch_x, e.branch_direction
            columns.append(x)
            check(x, x, plan.branch_y, e.escape_z + 6 * step, z - 4 * step)
            for n in range(4):
                turn = z - (4 - n) * step
                check(x, x, plan.branch_y + n, turn, turn, climbs=True)
        check(min(columns), max(columns), plan.trunk_y, z, z)


def plan_fabric_routes(
    nets: tuple[ExternalNet, ...] | list[ExternalNet],
    *,
    component: str = "system-interconnect",
    branch_y: int = 315,
    trunk_y: int = 319,
    track_spacing: int = 4,
    obstacles: Iterable[Placement] = (),
    access: Mapping[Vec3, tuple[str, ...]] | None = None,
    minimum_y: int = -64,
    maximum_y: int = 319,
    endpoint_bounds: Mapping[Vec3, Box] | None = None,
    obstacle_bounds: Iterable[Box] = (),
    track_base_z: int | None = None,
) -> FabricRoutes:
    """Plan all escapes jointly before choosing any automatic track.

    Automatic pitch rounds up to the next multiple of four, so the track set
    is representable by a LocalTile. An explicit base fixes every track at
    base + index * spacing and participates in the directional escape search.
    """
    if any(type(n) is not int for n in (branch_y, trunk_y, track_spacing, minimum_y, maximum_y)):
        raise ValueError("routing heights and spacing must be integers")
    if trunk_y - branch_y != 4 or track_spacing < 4:
        raise ValueError("routing planes require a four-block rise and at least four-block track spacing")
    if not -64 <= minimum_y <= branch_y - 5 or not trunk_y <= maximum_y <= 319:
        raise ValueError(f"routing planes exceed build height {minimum_y}..{maximum_y}")
    if track_base_z is not None and type(track_base_z) is not int:
        raise ValueError("an explicit route track base must be an integer")
    nets = tuple(nets)
    points = [p for net in nets for p in (net.source, *net.sinks)]
    if len(set(points)) != len(points):
        raise ValueError("repeated endpoint in external tracks; combine its fanout explicitly")
    for p in points:
        validate_position(p)
        if p.y > branch_y - 3:
            raise ValueError(f"terminal {p} lacks clearance below the branch plane")
    targets = None
    if track_base_z is not None:
        tracks = tuple(track_base_z + i * track_spacing for i in range(len(nets)))
        targets = {p: z for net, z in zip(nets, tracks, strict=True) for p in (net.source, *net.sinks)}
    upper = []

    def capture():
        for block in obstacles:
            if block.pos.y >= branch_y - 2:
                upper.append(block)
            yield block

    boxes = tuple(obstacle_bounds)
    # A dense shell can have more than 128 distinct north-facing prefixes.
    # Preserve the original lane order, extending only the search horizon.
    escapes = _plan_escapes(points, branch_y, capture(), access=access, minimum_y=minimum_y,
                            maximum_y=maximum_y, endpoint_bounds=endpoint_bounds,
                            obstacle_bounds=boxes, track_targets=targets, transition_run=4,
                            north_lane_limit=max(128, len(points)))
    if track_base_z is None:
        track_spacing = 4 * ((track_spacing + 3) // 4)
        spans = []
        for i, net in enumerate(nets):
            endpoints = [escapes[p] for p in (net.source, *net.sinks)]
            xs = [e.branch_x for e in endpoints]
            limit = min(e.escape_z for e in endpoints) - 16
            spans.append((min(xs), max(xs), limit, i))
        tracks = _assign(spans, track_spacing) if spans else ()
    result = FabricRoutes(nets, component, branch_y, trunk_y, track_spacing, tracks, escapes,
                          _bounds(escapes, tracks, branch_y, trunk_y))
    _check_upper(result, upper, [box for box in boxes if box.max.y >= branch_y - 2])
    return result


def iter_fabric_routes(
    nets: tuple[ExternalNet, ...] | list[ExternalNet],
    *,
    component: str = "system-interconnect",
    branch_y: int = 315,
    trunk_y: int = 319,
    track_spacing: int = 4,
    obstacles: Iterable[Placement] = (),
    access: Mapping[Vec3, tuple[str, ...]] | None = None,
    minimum_y: int = -64,
    maximum_y: int = 319,
    endpoint_bounds: Mapping[Vec3, Box] | None = None,
    obstacle_bounds: Iterable[Box] = (),
    track_base_z: int | None = None,
) -> Iterator[Placement]:
    """Plan and emit all connections using the compact external router."""
    plan = plan_fabric_routes(nets, component=component, branch_y=branch_y, trunk_y=trunk_y,
        track_spacing=track_spacing, obstacles=obstacles, access=access, minimum_y=minimum_y,
        maximum_y=maximum_y, endpoint_bounds=endpoint_bounds, obstacle_bounds=obstacle_bounds,
        track_base_z=track_base_z)
    yield from plan.iter_placements()
