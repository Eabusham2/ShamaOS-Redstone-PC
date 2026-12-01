"""Exact parent-route isolation using sparse horizontal pages of block-state masks.

One bit represents one literal coordinate in a 32-by-32 page at a single Y.
All domains are checked against the preceding union before their pages merge.
The physical emitter and its block states are independent of this inventory.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable, Iterator, Mapping

from shamaos.hardware.memory import SUPPORT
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
    active: int = 0
    climbing: int = 0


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
    below = previous.get((x, y - 1, z))
    above = previous.get((x, y + 1, z))
    if (below and below.climbing & page.occupied) or (above and above.occupied & page.climbing):
        raise PlacementError("a bounded domain obstructs another domain's climbing headroom")
    if page.active:
        for nx, nz, mask in _neighbor_masks(x, z, page.active):
            for height in (y - 1, y, y + 1):
                near_key = (nx, height, nz)
                other = previous.get(near_key)
                if other and (adjacent := other.active & mask):
                    raise PlacementError(f"different bounded domains have adjacent active wires at {_position(near_key, adjacent)}")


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

        for key, page in current.items():
            page.active = page.occupied & ~page.states.get(SUPPORT, 0)
            for state, mask in page.states.items():
                if state.name == "minecraft:redstone_wire" and "up" in dict(state.properties).values():
                    page.climbing |= mask
            if self._pages:
                _check_previous(key, page, self._pages)
            old = self._pages.get(key)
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
        for key, page in current.items():
            old = self._pages.get(key)
            if old is None:
                self._pages[key] = page
                continue
            old.occupied |= page.occupied
            old.active |= page.active
            old.climbing |= page.climbing
            for state, mask in page.states.items():
                old.states[state] = old.states.get(state, 0) | mask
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
        for key, page in self._pages.items():
            for state, mask in page.states.items():
                while mask:
                    bit = mask & -mask
                    yield _position(key, bit), state
                    mask ^= bit
