"""Opt-in compact routing between existing physical components.

Keep the external router's joint escape search and diode geometry. Select the
nearest available northbound track on a common grid using the actual escaped
X spans. Explicit tracks retain their original order and can approach from
either side. Repeater totals are wire delays only, without logic or simulation.
"""
from __future__ import annotations

from bisect import bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass, field
import heapq
from itertools import chain
from typing import Iterable, Iterator, Mapping

from .external_router import (
    ExternalNet, _Escape, _PrefixReservations, _climb_headroom, _endpoint_path,
    _escape_points, _plan_escapes, _trunk,
)
from .local_router import _axis_ticks, _clock_trunk_delays
from .memory import DUST, SUPPORT
from .packed_parent_union import _AxisWire, _endpoint_inventory
from .routing import iter_stair
from ..model import Box, Placement, Vec3
from ..placement_footprint import ChunkFootprint
from ..worldio import WorldWriteError, validate_position


def _assign(spans, pitch, *, phase=None):
    """Sweep X, releasing a row once the previous trunk is four blocks away.

    Active row numbers are stored as disjoint inclusive intervals. A blocked
    candidate can jump over an entire occupied band, regardless of its size.
    """
    occupied, active = [], []
    result = [0] * len(spans)
    if phase is None:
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
    extra_ticks: Mapping[Vec3, int] = field(default_factory=dict)
    bus_timing: dict = field(default_factory=dict)
    delay_limits: Mapping[Vec3, int] = field(default_factory=dict)
    direct: frozenset[Vec3] = frozenset()
    lowered: frozenset[str] = frozenset()
    column_pitch: int = 3
    long_lines: frozenset[str] = frozenset()

    def _legs(self, net, z, path):
        """Use exactly the same path and transition orientation for either inventory."""
        from .register_leads import RegisterEscape
        component = f"{self.component}:{net.name}"
        direct = net.source in self.direct
        lower = net.name in self.lowered
        if lower and (direct or net.wired_or or self.extra_ticks or self.bus_timing):
            raise ValueError("a lower shell trunk requires unprogrammed directed data")
        if direct:
            if len(net.sinks) != 1 or net.wired_or:
                raise ValueError("a direct device column needs a single forward sink")
            a,b = self.escapes[net.source],self.escapes[net.sinks[0]]
            if (a.branch_x != b.branch_x or (a.branch_direction,b.branch_direction) != (1,-1)
                    or not a.escape_z+8 <= z <= b.escape_z-8):
                raise ValueError("invalid direct device column")
        for i, point in enumerate((net.source, *net.sinks)):
            escape = self.escapes[point]
            branch = Vec3(escape.branch_x, self.branch_y, z if direct else z - (5 if lower else 4)*escape.branch_direction)
            trunk = Vec3(escape.branch_x, self.branch_y-4 if lower else self.trunk_y, z)
            render = escape.bind(path) if isinstance(escape, RegisterEscape) else path
            prefix = render(point, escape.escape_z, branch.x, branch.y, branch.z,
                source=(i == 0) != net.wired_or, component=component,
                escape_x=escape.escape_x, wall_lead_z=escape.wall_lead_z,
                branch_direction=escape.branch_direction)
            if i and point in self.extra_ticks and path is _endpoint_path:
                from .bus_timing import program_wire
                prefix = program_wire(prefix, x=branch.x, y=branch.y, lo=branch.z, hi=escape.escape_z-6,
                                      reverse=net.wired_or, ticks=self.extra_ticks[point],
                                      maximum_delay=self.delay_limits.get(point,4))
            if direct:
                yield branch, prefix
                continue
            start, end = (branch, trunk) if i == 0 or lower else (trunk, branch)
            stair = iter_stair(start, end, axis="z", signal_forward=i==0 if lower else not net.wired_or,
                               component=component)
            yield trunk, chain(prefix, stair) if i == 0 else chain(stair, prefix)

    def iter_placements(self) -> Iterator[Placement]:
        """Emit this exact plan in original net order, including terminal joins."""
        from . import data_runs
        for net, z in zip(self.nets, self.track_zs, strict=True):
            taps = []
            quick = net.name in self.long_lines
            if quick and (self.direct or net.wired_or or self.extra_ticks or self.bus_timing):
                raise ValueError("extended data runs require directed motherboard wiring")
            for trunk, placements in self._legs(net, z, _endpoint_path):
                if quick:
                    p = net.sinks[len(taps)-1] if taps else net.source
                    placements = data_runs.branch(placements,self.escapes[p],z,
                        net.name in self.lowered,not taps,self.branch_y)
                taps.append(trunk)
                yield from placements
            component = f"{self.component}:{net.name}"
            if net.source in self.direct:
                # Both exclusive runs end one block short of this join.
                yield Placement(taps[0].offset(dy=-1), SUPPORT, component)
                yield Placement(taps[0], DUST, component)
            else:
                sinks = tuple(taps[1:])
                blocks = _trunk(taps[0], sinks, component=component, toward_source=net.wired_or)
                yield from data_runs.trunk(blocks,taps[0],sinks) if quick else blocks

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
            trunk_ticks = ({taps[0].x:0} if net.source in self.direct else
                           _clock_trunk_delays(taps[0], tuple(taps[1:])))
            if net.name in self.long_lines:
                from .data_runs import savings
                arms = [self.escapes[p] for p in (net.source,*net.sinks)]
                branches,across,_ = savings(arms,z,net.name in self.lowered)
                delays = [a-b for a,b in zip(delays,branches,strict=True)]
                trunk_ticks = {x:value-across[x] for x,value in trunk_ticks.items()}
            yield placements, tuple(
                FabricDelay(net.name, sink if net.wired_or else net.source,
                            net.source if net.wired_or else sink,
                            delays[0] + trunk_ticks[tap.x] + delay + self.extra_ticks.get(sink, 0))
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
        rows = Counter((z,net.name in self.lowered) for net,z in zip(self.nets,self.track_zs,strict=True)
                       if net.source not in self.direct)
        # The two staircase joints are both excluded from each straight leg.
        branches = sum(max(0, abs(z - self.escapes[p].escape_z) -
                           (7 if net.source in self.direct else 12 if net.name in self.lowered else 11))
                       for net, z in zip(self.nets, self.track_zs, strict=True)
                       for p in (net.source, *net.sinks))
        return {
            "router_model": "compact-external-escaped-tracks",
            "bus_timing": self.bus_timing,
            "nets": len(self.nets), "endpoint_uses": len(self.escapes),
            "unique_endpoints": len(self.escapes),
            "west_wall_exits": sum(e.wall_lead_z is not None and e.branch_x < p.x
                                   for p, e in self.escapes.items()),
            "branch_y": self.branch_y, "trunk_y": self.trunk_y,
            "track_spacing": self.track_spacing, "tracks": len(rows),
            "direct_device_columns": len(self.direct),
            "reused_tracks": sum(n > 1 for n in rows.values()),
            "track_z_bounds": [min(rows)[0], max(rows)[0]] if rows else None,
            **(dict(lower_data_trunks=len(self.lowered), lower_trunk_y=self.branch_y-4) if self.lowered else {}),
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

    # A crossing incline contributes many occupied blocks at different
    # X coordinates. A Z branch can only touch its own column or one
    # neighbor. Likewise an X trunk can only touch three rows. Restrict
    # the search, then apply the full support, head and signal checks.
    by_x, by_z = defaultdict(list), defaultdict(list)
    for block in obstacles:
        by_x[block.pos.x].append(block)
        by_z[block.pos.z].append(block)

    def check(x0, x1, y, z0, z1, *, climbs=False):
        left, right = sorted((x0, x1))
        low, high = sorted((z0, z1))
        for box in boxes:
            if (box.min.y - 1 <= y <= box.max.y + 2
                    and left <= box.max.x + 1 and right >= box.min.x - 1
                    and low <= box.max.z + 1 and high >= box.min.z - 1):
                raise ValueError(f"upper route enters component keepout {box}")
        if left == right:
            lanes, axis = by_x, left
        elif low == high:
            lanes, axis = by_z, low
        else:
            raise ValueError("upper wire must be axis aligned")
        for block in chain(lanes.get(axis-1,()),lanes.get(axis,()),lanes.get(axis+1,())):
            p = block.pos
            distance = max(0, left - p.x, p.x - right) + max(0, low - p.z, p.z - high)
            if (distance == 0 and (p.y == y or (climbs and p.y == y + 1)
                    or (p.y == y - 2 and "up" in dict(block.block.properties).values()))
                    or (distance <= 1 and abs(p.y - y) <= 1 and block.block != SUPPORT)):
                raise ValueError(f"upper route conflicts with obstacle at {p}")

    for net, z in zip(plan.nets, plan.track_zs, strict=True):
        columns = []
        lower = net.name in plan.lowered
        if net.source in plan.direct:
            a,b = plan.escapes[net.source],plan.escapes[net.sinks[0]]
            check(a.branch_x,a.branch_x,plan.branch_y,a.escape_z+6,b.escape_z-6)
            continue
        for p in (net.source, *net.sinks):
            e = plan.escapes[p]
            x, step = e.branch_x, e.branch_direction
            columns.append(x)
            width = 5 if lower else 4
            check(x, x, plan.branch_y, e.escape_z + 6 * step, z - width * step)
            for n in range(width):
                turn = z - (width - n) * step
                check(x, x, plan.branch_y + (-n if lower else n), turn, turn, climbs=True)
        check(min(columns), max(columns), plan.branch_y-4 if lower else plan.trunk_y, z, z)


def _west_pins(points, access, owners, obstacles):
    """Select only unboxed debug-wall pins, never console backend terminals."""
    from .debug import iter_debug_panel

    walls = defaultdict(list)
    for p in points:
        if access.get(p) == ("wall-south",) and p not in owners:
            walls[p.z].append(p)
    if not walls:
        return set()
    # Derive all six native pin/driver/lamp states from the actual template.
    template = tuple(iter_debug_panel(Vec3(0, -1, 0), fields=(("probe", 1),), columns=1))
    native = {p.offset(b.pos.x, b.pos.y, b.pos.z)
              for wall in walls.values() for p in wall for b in template}
    states = {}
    terminals = {p: DUST for wall in walls.values() for p in wall}
    terminals.update({p.offset(dy=-1): SUPPORT for p in terminals})
    for block in obstacles:
        if block.pos not in native:
            continue
        if block.pos in terminals and terminals[block.pos] != block.block:
            raise ValueError(f"conflicting state at wall terminal {block.pos}")
        if states.setdefault(block.pos, block.block) != block.block:
            raise ValueError(f"conflicting wall obstacles at {block.pos}")
    west = set()
    for wall in walls.values():
        left, right = min(p.x for p in wall), max(p.x for p in wall)
        if left == right or len({p.y for p in wall}) < 2:
            continue
        if any((p.x - left) % 4 or (p.y - wall[0].y) % 4 for p in wall):
            continue
        if any(states.get(p.offset(b.pos.x, b.pos.y, b.pos.z)) != b.block
               for p in wall for b in template):
            continue
        west.update(p for p in wall if 2 * p.x < left + right)
    return west


def _split_escapes(points, west, branch_y, obstacles, boxes, access, owners, minimum_y, maximum_y,
                   *, branch_columns=None, folded=frozenset()):
    """Search west in reflected coordinates so the east-only prefix test sees
    the *entire* horizontal wall leg. The emitter handles either X direction.
    """
    def flip(p):
        return Vec3(-p.x, p.y, p.z)

    mirrored = _PrefixReservations(map(flip, points),
        (Placement(flip(b.pos), b.block, b.component) for b in obstacles))
    reflected = tuple(map(flip, west))
    volumes = (Box(Vec3(-b.max.x, b.min.y, b.min.z), Vec3(-b.min.x, b.max.y, b.max.z))
               for b in boxes)
    exits = _plan_escapes(reflected, branch_y, reservations=mirrored,
        access=dict.fromkeys(reflected, ("wall-south",)), obstacle_bounds=volumes,
        minimum_y=minimum_y, maximum_y=maximum_y)
    del mirrored

    # Replay accepted prefixes one at a time, including their stair headroom.
    # All other terminals were already reserved in the reflected search.
    native = _PrefixReservations(points, obstacles)
    escapes = {}
    for point, e in exits.items():
        path = _escape_points(point, e.escape_z, e.branch_x, branch_y, wall_lead_z=e.wall_lead_z)
        wires = list(map(flip, path))
        native.reserved.update(wires)
        native.blocked_wires.update(wires)
        native.heads.update(_climb_headroom(wires))
        native.branch_x.add(-e.branch_x)
        p = flip(point)
        escapes[p] = _Escape(p, e.escape_z, -e.branch_x, wall_lead_z=e.wall_lead_z)
    escapes.update(_plan_escapes((p for p in points if p not in west), branch_y,
        reservations=native, access=access, endpoint_bounds=owners, obstacle_bounds=boxes,
        minimum_y=minimum_y, maximum_y=maximum_y, north_lane_limit=max(128, len(points)),
        branch_columns=branch_columns, folded=folded))
    return escapes


def _wire_length(plan):
    """Exact horizontal steps across all legs, stairs and trunks.

    Each stair advances one horizontal block per step. Automatic tracks have
    a straight run between their two turns. The constant number of terminal
    and trunk end placements is identical for both versions of a given net.
    """
    length = 0
    for net, z in zip(plan.nets, plan.track_zs, strict=True):
        columns = []
        for p in (net.source, *net.sinks):
            e = plan.escapes[p]
            columns.append(e.branch_x)
            x = p.x if e.escape_x is None else e.escape_x
            lead = p.z if e.wall_lead_z is None else e.wall_lead_z
            length += (abs(p.x - x) + abs(x - e.branch_x) + abs(p.z - lead)
                       + abs(lead - e.escape_z) + abs(e.escape_z - z))
        length += max(columns) - min(columns)
    return length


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
    compact_walls: bool = False,
    short_landings: bool = False,
    folded=frozenset(),
    register_bank=None,
    shell_columns: bool = False,
    clock_pins=(), column_center=None, column_pitch=3, approach=None,
) -> FabricRoutes:
    """Plan all escapes jointly before choosing any automatic track.

    Automatic pitch rounds up to the next multiple of four, so the track set
    is representable by a LocalTile. An explicit base fixes every track at
    base + index * spacing and participates in the directional escape search.
    For automatic tracks, compact_walls also tries a split debug wall. Keep
    the original when the split is blocked or fails to shorten total wiring.
    """
    if type(column_pitch) is not int or column_pitch not in (2,3) or column_pitch==2 and not shell_columns:
        raise ValueError("the two-block option requires dedicated shell columns")
    if type(compact_walls) is not bool:
        raise ValueError("compact_walls must be a boolean")
    if type(short_landings) is not bool:
        raise ValueError("short_landings must be a boolean")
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
    if folded and (not set(folded).issubset(points) or any(
            (access or {}).get(p) not in (("edge-east",), ("edge-west",)) for p in folded)):
        raise ValueError("only connected memory edges can fold beside the banks")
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
    west = set()
    if compact_walls and targets is None:
        obstacles = tuple(obstacles)
        west = _west_pins(points, access or {}, endpoint_bounds or {}, obstacles)
    if targets is None:
        track_spacing = 4 * ((track_spacing + 3) // 4)

    def finish(escapes):
        spans = []
        pairs = {}
        if targets is None:
            for i, net in enumerate(nets):
                endpoints = [escapes[p] for p in (net.source, *net.sinks)]
                xs = [e.branch_x for e in endpoints]
                limit = min(e.escape_z for e in endpoints) - (12 if short_landings else 16)
                spans.append((min(xs), max(xs), limit, i))
            if shell_columns and approach is not None and approach.pairs:
                from . import column_pairs
                pairs = column_pairs.inventory(nets,escapes)
                spans = column_pairs.limits(spans,pairs,track_spacing)
        rows = tracks if targets is not None else (_assign(spans, track_spacing) if spans else ())
        if pairs:
            column_pairs.check(rows,pairs)
        result = FabricRoutes(nets, component, branch_y, trunk_y, track_spacing, rows, escapes,
                              _bounds(escapes, rows, branch_y, trunk_y), column_pitch=column_pitch)
        _check_upper(result, upper, [box for box in boxes if box.max.y >= branch_y - 2])
        return result

    if shell_columns:
        if targets is not None or folded or compact_walls or not short_landings:
            raise ValueError("shell columns require automatic short landings")
        from .shell_columns import shell_prefixes, Approach
        return finish(shell_prefixes(points, capture(), access=access or {}, branch_y=branch_y,
            minimum_y=minimum_y, maximum_y=maximum_y, endpoint_bounds=endpoint_bounds or {},
            boxes=boxes, register_bank=register_bank, clock_pins=clock_pins, center=column_center,
            pitch=column_pitch,approach=approach if approach is not None else Approach()))

    if register_bank is not None:
        # Bottom selects and Q taps use the same face. Reserve their
        # interleaved stair corridors before the movable CPU landings.
        # All other pins and bodies already participate in this pool.
        from .register_bank_boundary import plan_register_prefixes
        if targets is not None or folded or compact_walls:
            raise ValueError("CPU register bank requires automatic shell tracks")
        pool = _PrefixReservations(points, capture())
        # The short raised strip already has one column per external
        # pin. Give it those columns before allocating the longer
        # register fan-out. Otherwise every lead can drift together.
        front = [p for p in points if p.y==branch_y-6 and p not in (endpoint_bounds or {})
                 and (access or {}).get(p)==("north",)]
        exits = _plan_escapes(front, branch_y, reservations=pool, access=access,
            minimum_y=minimum_y, maximum_y=maximum_y, endpoint_bounds=endpoint_bounds,
            obstacle_bounds=boxes, north_lane_limit=max(128,len(points)))
        first = plan_register_prefixes(register_bank, branch_y=branch_y, pool=pool, boxes=boxes)
        if not first.keys() <= set(points) or not first.keys().isdisjoint(exits):
            raise ValueError("CPU register bank has unconnected or repeated pins")
        exits.update(first)
        exits.update(_plan_escapes((p for p in points if p not in exits), branch_y, reservations=pool,
            access=access, minimum_y=minimum_y, maximum_y=maximum_y, endpoint_bounds=endpoint_bounds,
            obstacle_bounds=boxes, north_lane_limit=max(128, len(points))))
        return finish(exits)

    # Preserve the original lane order, extending only the search horizon.
    try:
        original = finish(_plan_escapes(points, branch_y, capture(), access=access, minimum_y=minimum_y,
            maximum_y=maximum_y, endpoint_bounds=endpoint_bounds, obstacle_bounds=boxes,
            track_targets=targets, transition_run=4, north_lane_limit=max(128, len(points)),folded=folded))
    except (ValueError, WorldWriteError):
        if not west:
            raise
        original = None
    if not west:
        return original
    try:
        candidate = finish(_split_escapes(points, west, branch_y, obstacles, boxes, access,
                                          endpoint_bounds, minimum_y, maximum_y,folded=folded))
    except (ValueError, WorldWriteError):
        if original is None:
            raise
        return original
    if original is None or _wire_length(candidate) < _wire_length(original):
        return candidate
    return original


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
    compact_walls: bool = False,
    short_landings: bool = False,
) -> Iterator[Placement]:
    """Plan and emit all connections using the compact external router."""
    plan = plan_fabric_routes(nets, component=component, branch_y=branch_y, trunk_y=trunk_y,
        track_spacing=track_spacing, obstacles=obstacles, access=access, minimum_y=minimum_y,
        maximum_y=maximum_y, endpoint_bounds=endpoint_bounds, obstacle_bounds=obstacle_bounds,
        track_base_z=track_base_z, compact_walls=compact_walls, short_landings=short_landings)
    yield from plan.iter_placements()
