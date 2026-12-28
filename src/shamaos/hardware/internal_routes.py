"""Reclaim unused rows in routed gate groups without changing the clocks."""
from __future__ import annotations

from dataclasses import replace

from .device_rows import _sweep
from ..placement_footprint import ChunkFootprint


def _project(tiles):
    fp = ChunkFootprint()
    for tile in tiles:
        fp.add_tile(tile)
    return sum(mask.bit_count() for mask in fp.regions.values())


def pack_bank(tiles, clock_bits, clock_ports=(), *, maximum_z=None):
    """Slide unprogrammed data wires toward their own contacts.

    Each layer keeps its four-block rise. With at least three between rows,
    the crossing stair still has air above it under its neighbor's support.
    Moving a northbound data trunk south shortens every sink's private
    branch and the driver's together. Leave every other turn untouched.
    """
    intervals, rows, limits, signals = [], [], [], []
    columns = []
    for i,tile in enumerate(tiles):
        if tile.trunk_y-tile.branch_y != 4 or tile.row_offsets:
            return tiles
        clocks = clock_ports if tile.physical.top.startswith("original-io-") else clock_bits
        for net in tile.physical.nets:
            if net.bit not in tile.tracks:
                continue
            ends = [tile.escapes[p.pos] for p in (net.source,*net.sinks)]
            xs = [e.branch_x for e in ends]
            columns.extend(xs)
            z = tile.track_z(net.bit)
            fixed = (net.bit in clocks or net.bit in tile._balanced_positions
                     or net.bit in tile.clock_delays or any(e.branch_direction!=-1 for e in ends))
            limit = z if fixed else min(e.escape_z for e in ends)-12
            if maximum_z is not None:
                limit = min(limit,maximum_z)
            if limit < z:
                return tiles
            intervals.append((min(xs),max(xs)))
            rows.append(z)
            limits.append(limit)
            signals.append((i,net.bit))
    if rows == limits:
        return tiles
    columns.sort()
    # The landing columns only carry parallel Z runs or a Z stair.
    # Their one-block X gap is independent of the three-block pitch
    # between perpendicular X trunks. Keep rejecting shared columns.
    if any(b-a<2 for a,b in zip(columns,columns[1:])):
        return tiles

    def ceiling(i, end):
        return limits[i] if end is None else min(end,limits[i])

    shifted = _sweep(intervals,rows,ceiling,pitch=3,separation=3)
    if shifted == tuple(rows):
        return tiles
    adjustments = [{} for tile in tiles]
    for (i,bit),old,new in zip(signals,rows,shifted,strict=True):
        if new != old:
            adjustments[i][bit] = new-old
    packed = tuple(replace(tile,row_offsets=changes) if changes else tile
                   for tile,changes in zip(tiles,adjustments,strict=True))
    return packed if _project(packed) <= _project(tiles) else tiles
