"""Pull a projecting clock return over a two-row processor.

The horizontal data tracks above the cells are packed in their existing
order. On banks that already have a verified lower data plane, more
northbound runs can use the spare lower slots. The single clock stays in
its own upper slot at the original four-block phase. Neither its graph
contact nor the direction of any data tap changes.
"""
from __future__ import annotations

from dataclasses import replace

from ..model import Vec3
from . import bounded_facade as facade, crossing_channels as channels
from . import interior_rows, io_compaction, leaf_trunks, processor_channels
from .deferred_translation import _move_owned
from .partition_placement import PlacementError
from .processor_array import _preserves_links


def _banks(body):
    """Identify existing lower planes. Leave room for five full pitches."""
    result = {}
    for key, tile in body.modules.items():
        if not tile.lower_bits:
            result[key] = tile
            continue
        info = leaf_trunks._channels(tile)
        if info is None:
            raise PlacementError("expected northbound lower channels")
        limit, _ = info
        extra = {b for b in tile.tracks if b not in tile.clock_delays
                 and b not in tile._balanced_positions and tile.track_z(b) < limit-20}
        result[key] = replace(tile, lower_bits=tile.lower_bits | extra)
    return result


def _rows(body, tiles, rear):
    spans, original, upper, bank = {}, {}, {}, {}
    clocks, lower = [], set()
    for key, tile in tiles.items():
        for net in tile.physical.nets:
            b = net.bit
            if b not in tile.tracks:
                continue
            if b in original:
                raise PlacementError("duplicate processor data rail")
            ends = tuple(tile.escapes[v.pos] for v in (net.source, *net.sinks))
            if any(e.early_rise or e.escape_x is not None or e.wall_lead_z is not None
                   or e.branch_direction not in (-1, 1) for e in ends):
                raise PlacementError("expected a straight processor bank")
            taps = tuple((e.endpoint.z, e.escape_z, e.branch_x, e.branch_direction) for e in ends)
            spans[b] = channels._span(taps)
            original[b] = tile.track_z(b)
            bank[b] = key
            limit = body.bounds.max.z-4
            for e in ends:
                if e.branch_direction < 0:
                    limit = min(limit, e.escape_z-12)
            # A southbound source and receiver both grow when moved
            # farther south. Do not shift such a track at all.
            if ends[0].branch_direction > 0 and any(e.branch_direction > 0 for e in ends[1:]):
                limit = min(limit, original[b])
            if b in tile.lower_bits:
                lower.add(b)
                limit = min(limit, rear-10)
            upper[b] = limit
            if b in tile.clock_delays:
                clocks.append(b)
    if len(clocks) != 1 or clocks[0] in lower:
        raise PlacementError("expected one upper processor clock")

    # Place a single clock first, and constrain each other track by
    # every earlier X interval on the same plane. On two upper tracks
    # already closer than three, preserve at least their certified gap.
    # The literal isolation replay below remains mandatory.
    clock, = clocks
    order = sorted((b for b in original if b != clock), key=original.get)
    preceding = {}
    for i, b in enumerate(order):
        prior = []
        for k in order[:i]:
            if (b in lower) != (k in lower):
                continue
            gap = channels._pitch(spans[k], spans[b])
            if not gap:
                continue
            if b in lower:
                gap = 4
            else:
                if bank[k] == bank[b] and tiles[bank[b]].lower_bits:
                    gap = 3
                gap = min(gap, original[b]-original[k])
            prior.append((k, gap))
        preceding[b] = prior

    first = min(c.bounds.min.z for c in body.children)
    # A pair of four-block pitches leaves the same repeater phase.
    for offset in range(22, 181, 8):
        z = original[clock] + (rear-offset-original[clock])//4*4
        if not max(first, original[clock]) <= z <= upper[clock]:
            continue
        positions = {clock:z}
        for b in order:
            row = max(first, original[b]+int(b in lower))
            for k, gap in preceding[b]:
                row = max(row, positions[k]+gap)
            if b not in lower:
                near = channels._pitch(spans[b], spans[clock])
                far = channels._pitch(spans[clock], spans[b])
                if z-near < row < z+far:
                    row = z+far
            if row > upper[b]:
                break
            positions[b] = row
        else:
            return positions
    raise PlacementError("no phase-preserving processor clock slot")


def rebank(ctx, root):
    """Fit the new rows and replay every shared contact and clock branch."""
    body, = [c for c in root.children if not c.exposed_ports]
    rear, _ = sorted({c.bounds.max.z for c in body.children})
    if len({t.branch_y for t in body.modules.values()}) != 1:
        raise PlacementError("expected a common processor routing plane")
    tiles = _banks(body)
    positions = _rows(body, tiles, rear)
    terms = dict(body.terminals)
    modules = {}
    for key,t in tiles.items():
        moved = channels._route_tile(t, key, rear, 0, positions, terms)
        # A lower rail needs an explicit, positive row offset. Retain
        # its original four-block track index and add the displacement.
        for bit in t.lower_bits:
            moved.tracks[bit] = t.tracks[bit]
            moved.row_offsets[bit] = t.row_offsets.get(bit, 0)+positions[bit]-t.track_z(bit)
        leaf_trunks.verify_lower_rows(moved)
        modules[key] = moved
    trial = replace(body, modules=modules, terminals=terms)
    facade._match_subtree(ctx, trial)
    moved = processor_channels._isolate(ctx, trial)
    if (not _preserves_links(body, moved) or moved.unique_blocks >= body.unique_blocks
            or moved.bounds.max != body.bounds.max or moved.bounds.min.z <= body.bounds.min.z):
        raise PlacementError("processor bank lost a receiver, grew a delay or failed to shorten")
    children = tuple(moved if c is body else c for c in root.children)
    result = interior_rows._refresh(ctx, root, children)
    io_compaction._check_inventories(ctx, result, facade._match_subtree(ctx, result))
    _move_owned(result, Vec3(0, 0, -result.bounds.min.z), {})
    return result
