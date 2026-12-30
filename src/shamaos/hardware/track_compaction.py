"""Opt-in tightening of data trunks after the local router has assigned columns."""
from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from typing import Sequence

from .local_router import LocalTile


@dataclass(slots=True)
class _Span:
    tile: LocalTile
    bit: int
    left: int
    right: int
    z: int
    limit: int
    terminals: int
    clock: bool
    mask: int = 0


class _Rows:
    """Exact interval conflicts, independent of the magnitudes of X and Z.

    Two inclusive [left, right + 2] intervals overlap iff both contain the
    larger left endpoint. One bit per distinct left endpoint is sufficient.
    Row masks on a given Z never overlap, so removing a moved trunk cannot
    erase another trunk. The higher levels AND neighboring rows in pairs,
    allowing a run of densely blocked rows to be skipped in one step.
    """

    def __init__(self, spans):
        lefts = sorted({s.left for s in spans})
        indices = {x: i for i, x in enumerate(lefts)}
        # A tile's pitch is four, but different tiles can have different
        # residues. A trunk at z excludes overlapping spans from z-3..z+3.
        self.levels = {phase: [{} for _ in range(len(spans).bit_length())]
                       for phase in sorted({s.z % 4 for s in spans})}
        for s in spans:
            s.mask = (1 << bisect_right(lefts, s.right + 2)) - (1 << indices[s.left])
            if self.blocked_rows(s.z, s.mask):
                raise ValueError("initial data and clock tracks lack physical separation")
            self.update(s.z, s.mask)

    def update(self, z, mask, *, remove=False):
        row, phase = divmod(z, 4)
        levels = self.levels[phase]
        old = levels[0].get(row, 0)
        bits = old & ~mask if remove else old | mask
        for level in levels:
            if bits == level.get(row, 0):
                break
            if bits:
                level[row] = bits
            else:
                del level[row]
            bits &= level.get(row ^ 1, 0)
            row >>= 1

    def blocked_rows(self, z, mask):
        """Number of four-block steps north required by a known obstruction."""
        for phase, levels in self.levels.items():
            # At most two rows per phase can be within three blocks of Z.
            row = (z + 3 - phase) // 4
            while 4 * row + phase >= z - 3:
                if levels[0].get(row, 0) & mask:
                    size = 1
                    for level in range(1, len(levels)):
                        if not levels[level].get(row // (2 * size), 0) & mask:
                            break
                        size *= 2
                    return row % size + 1
                row -= 1
        return 0

    def shorten(self, span):
        candidate = span.z + 4 * ((span.limit - span.z) // 4)
        while candidate > span.z:
            blocked = self.blocked_rows(candidate, span.mask)
            if not blocked:
                self.update(span.z, span.mask, remove=True)
                self.update(candidate, span.mask)
                span.z = candidate
                return True
            candidate -= 4 * blocked
        return False


def compact_data_branches(tiles: Sequence[LocalTile], clock_bits, clock_port_entities, *,
                          maximum_z=None, short_landings=False):
    """Shorten parent data branches in place before clock matching.

    First reproduce shorten_data_branches with an indexed search. Its chosen
    Z is a hard lower bound for each net. Only parent data may then move
    farther south. The actual clock positions, four-block pitch, bank limit,
    escape geometry and normal sixteen-block landing clearance are preserved.
    For short landings, six blocks for the first turn, two for a private
    repeater run and four for the trunk stair give a twelve-block minimum.
    """
    if type(short_landings) is not bool:
        raise ValueError("short_landings must be a boolean")
    spans = []
    for tile in tiles:
        if tile.row_offsets or tile.row_pitch != 4:
            raise ValueError("the four-block routing pass must precede final track packing")
        if tile.overrides or tile.clock_delays or tile._balanced_positions:
            raise ValueError("data branches must be shortened before clock matching")
        clocks = clock_port_entities if tile.physical.top.startswith("original-io-") else clock_bits
        for net in tile.physical.nets:
            if net.bit not in tile.tracks:
                if net.bit in clocks:
                    raise ValueError("a clock requires a dedicated routing track")
                continue
            endpoints = [tile.escapes[e.pos] for e in (net.source, *net.sinks)]
            left = min(e.branch_x for e in endpoints)
            right = max(e.branch_x for e in endpoints)
            z = tile.track_base_z + 4 * tile.tracks[net.bit]
            limit = min(e.escape_z for e in endpoints) - (12 if short_landings else 16)
            if maximum_z is not None:
                limit = min(maximum_z, limit)
            if z > limit:
                raise ValueError("initial track exceeds the bank or landing limit")
            spans.append(_Span(tile, net.bit, left, right, z, limit, len(endpoints), net.bit in clocks))
    if not spans:
        return

    rows = _Rows(spans)
    north = min(spans, key=lambda s: (s.z, not s.clock, s.terminals))
    for s in sorted(spans, key=lambda s: -s.terminals * (s.limit - s.z)):
        if not s.clock and s is not north:
            rows.shorten(s)

    # Previously a real data trunk pinned the northern edge of the whole
    # bank, even if it was far from its own endpoints. Moving southmost
    # trunks first also exposes their vacated rows to the trunks behind them.
    improved = False
    if short_landings or all(not tile.physical.top.startswith("leaf-") for tile in tiles):
        for s in sorted(spans, key=lambda s: -s.z):
            if not s.clock and rows.shorten(s):
                improved = True

    for s in spans:
        s.tile.tracks[s.bit] = (s.z - s.tile.track_base_z) // 4
    if improved:
        # The next bank uses the minimum tile base minus eight. Report the
        # true northern edge without moving any wire, including clock wires.
        north_z = min(s.z for s in spans)
        for tile in tiles:
            shift = (north_z - tile.track_base_z + 3) // 4
            if shift > 0:
                tile.track_base_z += 4 * shift
                for bit in tile.tracks:
                    tile.tracks[bit] -= shift


def clock_row_moves(tiles, clock_bits, clock_ports):
    """Find spare rows behind matched clocks on one bank of a gate group.

    A clock stays on its original four-block phase. A data trunk may follow
    it on the finer grid. Keep the order of every overlapping pair of spans,
    with the same minimum approach and isolation used by pack_bank. The
    caller must rematch the actual clock tree before accepting any moves.
    """
    from .device_rows import _sweep

    if not any(tile.clock_delays for tile in tiles.values()):
        return ()
    intervals, rows, limits, signals = [], [], [], []
    columns = []
    for key, tile in tiles.items():
        if (tile.row_pitch != 4 or tile.trunk_y - tile.branch_y != 4
                or tile.clock_delays.keys() != tile._balanced_positions.keys()
                or tile.overrides.keys() != set().union(*tile._balanced_positions.values())):
            return ()
        io = key[0] == "egress"
        for net in tile.physical.nets:
            # The lower X plane is independent. A trunk beneath a clock
            # does not occupy a row on the upper plane.
            if net.bit not in tile.tracks or net.bit in tile.lower_bits:
                continue
            endpoints = [tile.escapes[p.pos] for p in (net.source, *net.sinks)]
            xs = [e.branch_x for e in endpoints]
            columns.extend(xs)
            z = tile.track_z(net.bit)
            clock = net.bit in (clock_ports if io else clock_bits)
            matched = net.bit in tile.clock_delays
            if matched and (io or not clock or net.bit in tile.row_offsets):
                return ()
            movable = (not clock or matched) and all(e.branch_direction == -1 for e in endpoints)
            limit = min(e.escape_z for e in endpoints) - 12 if movable else z
            if limit < z:
                return ()
            intervals.append((min(xs), max(xs)))
            rows.append(z)
            limits.append(limit)
            signals.append((key, net.bit, clock))

    # Never reallocate an unresolved lane, an exterior port clock, or two
    # terminals sharing a branch column at different heights.
    if not any(clock and hi - lo >= 4 for (_, _, clock), lo, hi in zip(signals, rows, limits, strict=True)):
        return ()
    columns.sort()
    if any(b - a < 2 for a, b in zip(columns, columns[1:])):
        return ()

    def ceiling(i, end):
        limit = limits[i] if end is None else min(limits[i], end)
        if signals[i][2]:
            limit -= (limit - rows[i]) % 4
        return limit

    revised = _sweep(intervals, rows, ceiling, pitch=3, separation=3)
    return tuple((key, bit, clock, new-old)
                 for (key, bit, clock), old, new in zip(signals, rows, revised, strict=True) if new > old)
