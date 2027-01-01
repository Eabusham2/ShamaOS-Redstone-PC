"""Exact parent-route isolation using sparse horizontal pages of block-state masks.

One bit represents one literal coordinate in a 32-by-32 page at a single Y.
All domains are checked against the preceding union before their pages merge.
The physical emitter and its block states are independent of this inventory.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from functools import lru_cache
from types import MappingProxyType
from typing import Iterable, Iterator, Mapping, NamedTuple

from shamaos.hardware.local_router import LocalTile, _trunk_gaps
from shamaos.hardware.memory import DUST, SUPPORT, repeater
from shamaos.hardware.routing import iter_stair
from shamaos.hardware.partition_placement import PlacementError
from shamaos.model import BlockState, Box, Placement, Vec3

_XZ_OFFSET = 1 << 25
_XZ_MASK = (1 << 26) - 1
def coordinate_key(x: int, y: int, z: int):
    """Pack integer coordinates injectively; do not clip or alias large values."""
    if not isinstance(x, int) or not isinstance(y, int) or not isinstance(z, int):
        raise TypeError("literal parent geometry requires integer coordinates")
    if -_XZ_OFFSET <= x < _XZ_OFFSET and -_XZ_OFFSET <= z < _XZ_OFFSET and -64 <= y < 448:
        return ((x + _XZ_OFFSET) << 35) | ((z + _XZ_OFFSET) << 9) | (y + 64)
    return x, y, z


def coordinate_from_key(key) -> Vec3:
    if isinstance(key, int):
        return Vec3((key >> 35) - _XZ_OFFSET, (key & 511) - 64,
                    ((key >> 9) & _XZ_MASK) - _XZ_OFFSET)
    return Vec3(*key)



_WIDTH = 32
_LAST = _WIDTH - 1
_BITS = tuple(1 << index for index in range(_WIDTH * _WIDTH))
_ROW = (1 << _WIDTH) - 1
_LEFT = sum(_BITS[row * _WIDTH] for row in range(_WIDTH))
_RIGHT = _LEFT << _LAST
_BOTTOM_SHIFT = _LAST * _WIDTH
_FULL = (1 << (_WIDTH * _WIDTH)) - 1


@dataclass(slots=True)
class _Page:
    states: dict[BlockState, int] = field(default_factory=dict)
    occupied: int = 0


@dataclass(frozen=True, slots=True)
class _StoredPage:
    states: Mapping[BlockState, int]
    occupied: int
    active: int
    climbing: int


def _store_page(items):
    # The tuple also keys the interner. Retaining its insertion order preserves
    # the inventory iterator's state order and literal collision witnesses.
    states = dict(items)
    occupied = climbing = 0
    for state, mask in items:
        occupied |= mask
        if state.name == "minecraft:redstone_wire" and "up" in dict(state.properties).values():
            climbing |= mask
    return _StoredPage(MappingProxyType(states), occupied, occupied & ~states.get(SUPPORT, 0), climbing)


def _position(key, mask) -> Vec3:
    """Return a literal witness from a nonempty mask, including negative pages."""
    page_x, y, page_z = key
    index = (mask & -mask).bit_length() - 1
    return Vec3(page_x * _WIDTH + index % _WIDTH, y, page_z * _WIDTH + index // _WIDTH)


def _neighbor_masks(x, z, active):
    """Generate same-height X/Z masks, carrying each edge into its actual neighbor."""
    yield x, z, (active | (active & ~_RIGHT) << 1 | (active & ~_LEFT) >> 1 |
                 (active << _WIDTH) & _FULL | active >> _WIDTH)
    if active & _LEFT:
        yield x - 1, z, (active & _LEFT) << _LAST
    if active & _RIGHT:
        yield x + 1, z, (active & _RIGHT) >> _LAST
    if active & _ROW:
        yield x, z - 1, (active & _ROW) << _BOTTOM_SHIFT
    if active >> _BOTTOM_SHIFT:
        yield x, z + 1, active >> _BOTTOM_SHIFT


def _check_previous(key, page, previous):
    x, y, z = key
    # Within the height field, adjacent Y keys differ by exactly one. At all
    # codec boundaries use the ordinary three-coordinate lookup independently.
    interior = -_XZ_OFFSET < x < _XZ_OFFSET - 1 and -_XZ_OFFSET < z < _XZ_OFFSET - 1 and -64 < y < 447
    if interior:
        center = coordinate_key(x, y, z)
        below = previous.get(center - 1)
        above = previous.get(center + 1)
    else:
        below = previous.get(coordinate_key(x, y - 1, z))
        above = previous.get(coordinate_key(x, y + 1, z))
    if (below and below.climbing & page.occupied) or (above and above.occupied & page.climbing):
        raise PlacementError("a bounded domain obstructs another domain's climbing headroom")
    if page.active:
        for nx, nz, mask in _neighbor_masks(x, z, page.active):
            if interior:
                neighbor = center + ((nx - x) << 35) + ((nz - z) << 9)
                keys = neighbor - 1, neighbor, neighbor + 1
            else:
                keys = tuple(coordinate_key(nx, height, nz) for height in (y - 1, y, y + 1))
            for near_key in keys:
                other = previous.get(near_key)
                if other and (adjacent := other.active & mask):
                    point = coordinate_from_key(near_key)
                    raise PlacementError(f"different bounded domains have adjacent active wires at {_position((point.x, point.y, point.z), adjacent)}")


def _child_mask(key, boxes):
    x, y, z = key
    x, z = x * _WIDTH, z * _WIDTH
    mask = 0
    for box in boxes:
        if (box.min.y <= y <= box.max.y and box.min.x <= x + _LAST and x <= box.max.x and
                box.min.z <= z + _LAST and z <= box.max.z):
            first, last = max(0, box.min.x - x), min(_LAST, box.max.x - x)
            row = ((1 << (last - first + 1)) - 1) << first
            for i in range(max(0, box.min.z - z), min(_LAST, box.max.z - z) + 1):
                mask |= row << (i * _WIDTH)
    return mask


_REPEATERS = {direction: repeater(direction) for direction in ('east', 'west', 'north', 'south')}
_PERIOD_X = tuple(sum(1 << i for i in range(phase, 32, 10)) for phase in range(10))
_PERIOD_Z = tuple(sum(1 << (i * 32) for i in range(phase, 32, 10)) for phase in range(10))
_Z_BITS = tuple(((1 << (count * 32)) - 1) // ((1 << 32) - 1) for count in range(33))


class _RouteOverrides:
    def __init__(self, points):
        self.points, self.pages = points, {}
        for point, state in points.items():
            if state is None:
                continue
            key = point.x // 32, point.y, point.z // 32
            states = self.pages.setdefault(key, {})
            states[state] = states.get(state, 0) | (1 << ((point.z & 31) * 32 + (point.x & 31)))


@dataclass
class _AxisWire:
    start: Vec3
    end: Vec3
    axis: str
    signal_forward: bool
    component: str
    include_start: bool = True
    include_end: bool = True
    overrides: _RouteOverrides | None = None

    def parameters(self):
        if self.axis not in ('x', 'z'):
            raise ValueError('axis must be x or z')
        if not isinstance(self.start.y, int):
            raise TypeError('literal parent geometry requires integer coordinates')
        a, b = getattr(self.start, self.axis), getattr(self.end, self.axis)
        if self.start.y != self.end.y or (self.start.z != self.end.z if self.axis == 'x' else self.start.x != self.end.x):
            raise ValueError('axis wire coordinates do not share a plane')
        length, step = abs(b - a), 1 if b >= a else -1
        first, last = (0 if self.include_start else 1), length - (not self.include_end)
        positive = (step > 0) == self.signal_forward
        direction = ('east' if positive else 'west') if self.axis == 'x' else ('south' if positive else 'north')
        return a, b, length, step, first, last, _REPEATERS[direction]


class _RepeatingLanding(_AxisWire):
    """Interior of a flat stair landing, starting one step past a diode.

    Two virtual 10-block margins keep the ordinary corner refreshers
    outside [first,last]. Only the regular ten-block pattern contributes.
    These descriptors are local to the inventory and never serialized.
    """
    def parameters(self):
        a,b,n,step,_,_,state = super().parameters()
        if self.axis!="x" or n<30 or n%10:
            raise ValueError("invalid recurring stair landing")
        return a,b,n,step,11,n-10,state


def _stair_inventory(start, end, *, signal_forward, component, early=False):
    """Keep the exact slope and both transitions. Compress only flat X steps.

    On a flat segment the next diode is ten steps from the last. Removing
    a whole number of periods from the middle preserves both the rising
    and falling thresholds in the emitter's forward and reverse searches.
    """
    from .external_router import _corner_stair, _gate_turn
    rise = abs(end.y-start.y)
    run = rise + 2*max(0,(rise-1)//10)
    n = abs(end.x-start.x)
    extra = max(0,(n-run-48)//10)*10

    def literal(target):
        if early:
            return _gate_turn(_corner_stair(start,target),signal_forward,component)
        return iter_stair(start,target,axis="x",signal_forward=signal_forward,component=component)

    if n <= 96 or not extra:
        yield from literal(end)
        return
    sign = 1 if end.x>=start.x else -1
    stop = end.offset(dx=-sign*extra)
    expanded = False
    for block in literal(stop):
        point = block.pos
        if expanded:
            yield Placement(point.offset(dx=sign*extra),block.block,component)
        else:
            yield block
            if (point.y==end.y and block.block.name=="minecraft:repeater"
                    and 14<=abs(stop.x-point.x)<=31):
                # Keep this repeater, then insert complete periods ending
                # on an identical repeater just before the remaining tail.
                yield _RepeatingLanding(point.offset(dx=-10*sign),point.offset(dx=sign*(extra+10)),
                                        "x",signal_forward,component)
                expanded = True
    if not expanded:
        raise ValueError("a long stair has no stable periodic landing")


class _RepeaterRun(NamedTuple):
    """One tap gap with ten-block spacing and a final sink refresh."""
    low: int
    high: int
    phase: int
    refresh: int


@dataclass
class _TrunkWire:
    source: Vec3
    sinks: tuple[Vec3, ...]
    component: str
    toward_source: bool = False
    overrides: _RouteOverrides | None = None

    def parameters(self):
        if not isinstance(self.source.y, int):
            raise TypeError('literal parent geometry requires integer coordinates')
        lo = hi = self.source.x
        runs = []
        for previous, tap, step, first, count, extra in _trunk_gaps(self.source, self.sinks):
            lo, hi = min(lo, tap), max(hi, tap)
            if count or extra:
                # Clip the phase to the open gap so every tap stays dust. The
                # refresh may coincide with the last regular repeater.
                runs.append(_RepeaterRun(min(previous, tap) + 1, max(previous, tap) - 1,
                                         first % 10, tap - step))
        runs.sort()  # Sweep pages in increasing X, including the west leg.
        return lo, hi, runs


def _axis_inventory(start, end, axis, signal_forward, component, include_start=True, include_end=True):
    yield _AxisWire(start, end, axis, signal_forward, component, include_start, include_end)


def _endpoint_inventory(endpoint, escape_z, branch_x, branch_y, track_z, *, source,
                        component, escape_x=None, wall_lead_z=None, branch_direction=-1, early_rise=False):
    landing = Vec3(branch_x, branch_y - 4, escape_z)
    plateau = Vec3(branch_x, branch_y - 4, escape_z + branch_direction * 2)
    high = Vec3(branch_x, branch_y, escape_z + branch_direction * 6)
    track = Vec3(branch_x, branch_y, track_z)

    def lower(forward):
        if early_rise:
            direction = 1 if escape_z > endpoint.z else -1
            foot = Vec3(endpoint.x,endpoint.y,escape_z-2*direction)
            yield from _axis_inventory(endpoint, foot, "z", forward, component, include_end=False)
            yield from _stair_inventory(endpoint, landing, signal_forward=forward, component=component, early=True)
        elif wall_lead_z is not None:
            local = Vec3(endpoint.x, endpoint.y, wall_lead_z)
            corner = Vec3(branch_x, endpoint.y, wall_lead_z)
            yield from _axis_inventory(endpoint, local, 'z', forward, component, include_end=False)
            yield from _axis_inventory(local, corner, 'x', forward, component, include_end=False)
            yield from iter_stair(corner, landing, axis='z', signal_forward=forward, component=component)
        elif escape_x is None:
            local = Vec3(endpoint.x, endpoint.y, escape_z)
            yield from _axis_inventory(endpoint, local, 'z', forward, component, include_end=False)
            yield from _stair_inventory(local, landing, signal_forward=forward, component=component)
        else:
            local = Vec3(escape_x, endpoint.y, endpoint.z)
            corner = Vec3(escape_x, branch_y - 4, escape_z)
            yield from _axis_inventory(endpoint, local, 'x', forward, component, include_end=False)
            yield from iter_stair(local, corner, axis='z', signal_forward=forward, component=component)
            yield from _axis_inventory(corner, landing, 'x', forward, component, include_start=False)

    if source:
        yield from lower(True)
        yield from _axis_inventory(landing, plateau, 'z', True, component, False, False)
        yield from iter_stair(plateau, high, axis='z', signal_forward=True, component=component)
        yield from _axis_inventory(high, track, 'z', True, component, False, False)
    else:
        yield from _axis_inventory(track, high, 'z', True, component, False, False)
        yield from iter_stair(high, plateau, axis='z', signal_forward=True, component=component)
        yield from _axis_inventory(plateau, landing, 'z', True, component, False, False)
        yield from lower(False)


def _tile_inventory(tile: LocalTile):
    from .register_leads import RegisterEscape
    yield from tile.physical._iter_local_placements('local-tile')
    overrides = _RouteOverrides(tile.overrides)
    for net in tile.physical.nets:
        if net.bit not in tile.tracks:
            wire = tile.long_direct_axis(net)
            if wire is not None:
                wire.overrides = overrides
                yield wire
                continue
            for operation in tile.direct_run(net):
                state = tile.overrides.get(operation.pos)
                yield operation if state is None else replace(operation, block=state)
            continue
        track_z = tile.track_z(net.bit)
        component = f'local-tile:net-{net.bit}'
        lowered = net.bit in tile.lower_bits
        level = tile.track_y(net.bit)
        source_trunk = Vec3(tile.escapes[net.source.pos].branch_x, level, track_z)
        sinks = []
        for endpoint in (net.source, *net.sinks):
            source = endpoint == net.source
            escape = tile.escapes[endpoint.pos]
            branch = Vec3(escape.branch_x, tile.branch_y, track_z - tile.turn_length(net.bit)*escape.branch_direction)
            trunk = Vec3(escape.branch_x, level, track_z)
            emit = escape.bind(_endpoint_inventory) if isinstance(escape, RegisterEscape) else _endpoint_inventory
            for operation in emit(endpoint.pos, escape.escape_z, escape.branch_x,
                    tile.branch_y, branch.z, source=source, component=component,
                    escape_x=escape.escape_x, wall_lead_z=escape.wall_lead_z,
                    branch_direction=escape.branch_direction, early_rise=escape.early_rise):
                if isinstance(operation, _AxisWire):
                    operation.overrides = overrides
                    yield operation
                else:
                    state = tile.overrides.get(operation.pos)
                    yield operation if state is None else replace(operation, block=state)
            transitions = (iter_stair(branch, trunk, axis='z', signal_forward=source, component=component)
                           if source or lowered else
                           iter_stair(trunk, branch, axis='z', signal_forward=True, component=component))
            for operation in transitions:
                state = tile.overrides.get(operation.pos)
                yield operation if state is None else replace(operation, block=state)
            if not source:
                sinks.append(trunk)
        yield _TrunkWire(source_trunk, tuple(sinks), component, overrides=overrides)


@dataclass(frozen=True)
class ParentUnionSummary:
    unique_blocks: int
    child_duplicates: int
    bounds: Box
    domains: int
    emitted_operations: int


class PackedParentUnion:
    """Check complete domain streams, then merge their exact state inventories."""

    def __init__(self, child_boxes: Iterable[Box] = (),
                 expected_shared: Mapping[Vec3, BlockState] | None = None):
        self._pages = {}
        # Long flat runs repeat the same few masks over thousands of pages.
        # Limit cache-only entries when irregular geometry creates new patterns.
        self._store = lru_cache(maxsize=1024)(_store_page)
        self._boxes = tuple(child_boxes)
        self._shared = {}
        for point, state in (expected_shared or {}).items():
            key = point.x // _WIDTH, point.y, point.z // _WIDTH
            states = self._shared.setdefault(key, {})
            states[state] = states.get(state, 0) | _BITS[(point.z & _LAST) * _WIDTH + (point.x & _LAST)]
        self._extrema = None
        for box in self._boxes:
            self._extend(box.min.x, box.min.y, box.min.z)
            self._extend(box.max.x, box.max.y, box.max.z)
        self._unique = self._duplicates = self._domains = self._operations = 0
        self._failed = self._finished = False

    def _extend(self, x, y, z):
        values = self._extrema
        if values is None:
            self._extrema = [x, y, z, x, y, z]
            return
        if x < values[0]: values[0] = x
        if y < values[1]: values[1] = y
        if z < values[2]: values[2] = z
        if x > values[3]: values[3] = x
        if y > values[4]: values[4] = y
        if z > values[5]: values[5] = z

    def _require_usable(self, *, writing=False):
        if self._failed:
            raise PlacementError("a rejected parent union cannot be reused")
        if writing and self._finished:
            raise PlacementError("a finished parent union cannot accept another domain")

    def add_domain(self, placements: Iterable[Placement]) -> None:
        self._require_usable(writing=True)
        try:
            self._add_domain(placements)
        except BaseException:
            self._failed = True
            raise

    def add_tile(self, tile: LocalTile) -> None:
        """Check a tile using exact flat-wire masks and ordinary stair literals."""
        self._require_usable(writing=True)
        try:
            self._add_tile(tile)
        except BaseException:
            self._failed = True
            raise

    def _add_mask(self, pages, key, state, mask):
        if not mask:
            return
        page = pages.get(key)
        if page is None:
            pages[key] = page = _Page()
        elif isinstance(page, _StoredPage):
            # A later operation in this domain touches a shared trunk page.
            pages[key] = page = _Page(dict(page.states), page.occupied)
        same = page.states.get(state, 0)
        conflict = mask & page.occupied & ~same
        if conflict:
            raise PlacementError(f'incompatible parent blocks at {_position(key, conflict)}')
        page.states[state] = same | mask
        page.occupied |= mask

    def _add_mask_overrides(self, pages, key, state, mask, overrides):
        overlay = overrides.pages.get(key, {}) if overrides is not None else {}
        covered = 0
        for replacement, positions in overlay.items():
            selected = positions & mask
            if selected:
                self._add_mask(pages, key, replacement, selected)
                covered |= selected
        self._add_mask(pages, key, state, mask & ~covered)

    def _add_axis(self, pages, operation):
        a, b, length, step, first, last, diode = operation.parameters()
        if first > last:
            return
        lo, hi = sorted((a + step * first, a + step * last))
        point, axis = operation.start, operation.axis
        self._operations += 2 * (last - first + 1)
        self._extend(lo if axis == 'x' else point.x, point.y - 1, lo if axis == 'z' else point.z)
        self._extend(hi if axis == 'x' else point.x, point.y, hi if axis == 'z' else point.z)
        for page_coordinate in range(lo // 32, hi // 32 + 1):
            base = page_coordinate * 32
            low, high = max(lo - base, 0), min(hi - base, 31)
            if axis == 'x':
                full = ((1 << (high - low + 1)) - 1) << (low + (point.z & 31) * 32)
                repeaters = _PERIOD_X[(a - base) % 10] << ((point.z & 31) * 32)
                bit_at = lambda coordinate: 1 << (coordinate - base + (point.z & 31) * 32)
                key = page_coordinate, point.y, point.z // 32
            else:
                full = _Z_BITS[high - low + 1] << (low * 32 + (point.x & 31))
                repeaters = _PERIOD_Z[(a - base) % 10] << (point.x & 31)
                bit_at = lambda coordinate: 1 << ((coordinate - base) * 32 + (point.x & 31))
                key = point.x // 32, point.y, page_coordinate
            repeaters &= full
            for endpoint in (a, b):
                if base + low <= endpoint <= base + high:
                    repeaters &= ~bit_at(endpoint)
            if length >= 2:
                for coordinate in (a + step, b - step):
                    if base + low <= coordinate <= base + high:
                        repeaters |= bit_at(coordinate)
            self._add_mask_overrides(pages, (key[0], point.y - 1, key[2]), SUPPORT, full, operation.overrides)
            self._add_mask_overrides(pages, key, DUST, full & ~repeaters, operation.overrides)
            self._add_mask_overrides(pages, key, diode, repeaters, operation.overrides)

    def _add_trunk(self, pages, operation):
        lo, hi, runs = operation.parameters()
        point = operation.source
        self._operations += 2 * (hi - lo + 1)
        self._extend(lo, point.y - 1, point.z)
        self._extend(hi, point.y, point.z)
        right, left = _REPEATERS['east'], _REPEATERS['west']
        if operation.toward_source:
            right, left = left, right
        page_z, shift = point.z // _WIDTH, (point.z & _LAST) * _WIDTH
        row = _ROW << shift
        overlays = operation.overrides.pages if operation.overrides is not None else None
        templates = {}
        pending = iter(runs)
        run = next(pending, None)
        for page_x in range(lo // _WIDTH, hi // _WIDTH + 1):
            base = page_x * _WIDTH
            end = base + _LAST
            key = page_x, point.y, page_z
            support_key = page_x, point.y - 1, page_z
            # Strictly interior pages contain no taps or refresh corrections.
            # Empty or immutable inputs can share the result of adding a row.
            if (run is not None and run.low < base and end < run.high
                    and not (overlays and (key in overlays or support_key in overlays))):
                below, wire = pages.get(support_key), pages.get(key)
                if not isinstance(below, _Page) and not isinstance(wire, _Page):
                    phase = (run.phase - base) % 10
                    on_right = run.low > point.x
                    signature = phase, on_right, id(below), id(wire)
                    pair = templates.get(signature)
                    if pair is None:
                        mask = _PERIOD_X[phase] << shift
                        self._add_mask(pages, support_key, SUPPORT, row)
                        self._add_mask(pages, key, right if on_right else left, mask)
                        self._add_mask(pages, key, DUST, row ^ mask)
                        # Retain both inputs to keep their ids valid, even if
                        # they are evicted from the page interner mid-sweep.
                        pair = (below, wire, self._store(tuple(pages[support_key].states.items())),
                                self._store(tuple(pages[key].states.items())))
                        if len(templates) < 1024:
                            templates[signature] = pair
                    pages[support_key], pages[key] = pair[2], pair[3]
                    continue

            east = west = 0
            while run is not None and run.low <= end:
                low, high = max(run.low - base, 0), min(run.high - base, _LAST)
                window = ((1 << (high - low + 1)) - 1) << low
                mask = _PERIOD_X[(run.phase - base) % 10] & window
                if base <= run.refresh <= end:
                    mask |= _BITS[run.refresh - base]
                if run.low > point.x:
                    east |= mask
                else:
                    west |= mask
                if run.high > end:
                    break
                run = next(pending, None)
            low, high = max(lo - base, 0), min(hi - base, _LAST)
            full = ((1 << (high - low + 1)) - 1) << (low + shift)
            east, west = east << shift, west << shift
            self._add_mask_overrides(pages, support_key, SUPPORT, full, operation.overrides)
            if east:
                self._add_mask_overrides(pages, key, right, east, operation.overrides)
            if west:
                self._add_mask_overrides(pages, key, left, west, operation.overrides)
            self._add_mask_overrides(pages, key, DUST, full & ~(east | west), operation.overrides)

    def _add_tile(self, tile):
        current = {}
        for operation in _tile_inventory(tile):
            if isinstance(operation, _AxisWire):
                self._add_axis(current, operation)
            elif isinstance(operation, _TrunkWire):
                self._add_trunk(current, operation)
            else:
                self._operations += 1
                point, state = operation.pos, operation.block
                x, y, z = point.x, point.y, point.z
                if not isinstance(y, int):
                    raise TypeError('literal parent geometry requires integer coordinates')
                self._add_mask(current, (x // 32, y, z // 32), state, 1 << ((z & 31) * 32 + (x & 31)))
                self._extend(x, y, z)
        self._merge_pages(current)

    def _add_domain(self, placements):
        current = {}
        for placement in placements:
            self._operations += 1
            point, state = placement.pos, placement.block
            x, y, z = point.x, point.y, point.z
            if not isinstance(y, int):
                raise TypeError("literal parent geometry requires integer coordinates")
            key = x // _WIDTH, y, z // _WIDTH
            bit = _BITS[(z & _LAST) * _WIDTH + (x & _LAST)]
            page = current.get(key)
            if page is None:
                current[key] = page = _Page()
            same = page.states.get(state, 0)
            if bit & page.occupied:
                if not bit & same:
                    raise PlacementError(f"incompatible parent blocks at {point}")
                continue
            page.states[state] = same | bit
            page.occupied |= bit
            self._extend(x, y, z)
        self._merge_pages(current)

    def _merge_pages(self, current):
        for key, page in current.items():
            if isinstance(page, _Page):
                current[key] = page = self._store(tuple(page.states.items()))
            if self._pages:
                _check_previous(key, page, self._pages)
            old = self._pages.get(coordinate_key(*key))
            overlap = page.occupied & old.occupied if old else 0
            if overlap:
                for state, mask in page.states.items():
                    conflict = mask & overlap & ~old.states.get(state, 0)
                    if conflict:
                        raise PlacementError(f"incompatible parent blocks at {_position(key, conflict)}")
            new = page.occupied & ~overlap
            self._unique += new.bit_count()
            inside = new & _child_mask(key, self._boxes)
            if inside:
                shared = self._shared.get(key, {})
                for state, mask in page.states.items():
                    intrusion = mask & inside & ~shared.get(state, 0)
                    if intrusion:
                        raise PlacementError(f"graph/facade route intrudes into a child envelope at {_position(key, intrusion)}")
                self._duplicates += inside.bit_count()

        # Adjacent wires inside the same domain are intentional. Expose none
        # of its pages to the isolation check until the whole domain passes.
        merged_pages = {}
        for key, page in current.items():
            packed_key = coordinate_key(*key)
            old = self._pages.get(packed_key)
            if old is None:
                self._pages[packed_key] = page
            elif page.occupied & ~old.occupied:
                # Each overlapping state was checked above. Only this key gets
                # the merged masks; other locations can still share either page.
                pair = id(old), id(page)
                stored = merged_pages.get(pair)
                if stored is None:
                    states = dict(old.states)
                    for state, mask in page.states.items():
                        states[state] = states.get(state, 0) | mask
                    stored = old, page, self._store(tuple(states.items()))
                    # Retain both inputs with the result so their ids cannot
                    # be reused. This memo exists for only this merge pass.
                    if len(merged_pages) < 1024:
                        merged_pages[pair] = stored
                self._pages[packed_key] = stored[2]
        self._domains += 1

    def finish(self, *, minimum_y: int, maximum_y: int) -> ParentUnionSummary:
        self._require_usable()
        try:
            if self._extrema is None:
                raise PlacementError("an empty physical module has no placeable envelope")
            minimum = Vec3(*self._extrema[:3])
            maximum = Vec3(*self._extrema[3:])
            if minimum.y < minimum_y or maximum.y > maximum_y:
                raise PlacementError("facade hierarchy exceeds its above-grass height envelope")
            self._finished = True
            return ParentUnionSummary(self._unique, self._duplicates, Box(minimum, maximum),
                                      self._domains, self._operations)
        except BaseException:
            self._failed = True
            raise

    def iter_states(self) -> Iterator[tuple[Vec3, BlockState]]:
        self._require_usable()
        for packed_key, page in self._pages.items():
            point = coordinate_from_key(packed_key)
            key = point.x, point.y, point.z
            for state, mask in page.states.items():
                while mask:
                    bit = mask & -mask
                    yield _position(key, bit), state
                    mask ^= bit
