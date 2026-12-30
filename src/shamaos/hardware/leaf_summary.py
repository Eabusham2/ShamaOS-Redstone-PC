"""Summarize one leaf using reusable, translation-independent endpoint geometry."""
from __future__ import annotations

from functools import lru_cache
from itertools import chain

from .local_router import LocalTile
from .packed_parent_union import (
    PackedParentUnion, _AxisWire, _RouteOverrides, _TrunkWire, _endpoint_inventory,
)
from .routing import iter_stair
from ..model import Box, Vec3


@lru_cache(maxsize=256)
def _endpoint_pattern(dx, dy, dz, track_z, trunk_y, source, early_rise=False):
    """Build a normal north escape relative to its terminal, without overrides."""
    origin = Vec3(0, 0, 0)
    branch = Vec3(dx, dy, track_z + 4)
    trunk = Vec3(dx, trunk_y, track_z)
    first, last = (branch, trunk) if source else (trunk, branch)
    path = _endpoint_inventory(origin, dz, dx, dy, branch.z, source=source, component="", early_rise=early_rise)
    transition = iter_stair(first, last, axis="z", signal_forward=True, component="")
    stairs, wires = [], []
    for op in chain(path, transition):
        if isinstance(op, _AxisWire):
            wires.append(op)
        else:
            stairs.append((op.pos.x, op.pos.y, op.pos.z, op.block))
    # A failed mask check always replays the literal emitter in order for its
    # original diagnostic. On success only the union and extrema are needed.
    return tuple(stairs), tuple(wires)


def leaf_summary(tile: LocalTile) -> tuple[Box, int]:
    """Reuse only geometry, checking the leaf's actual states in a fresh inventory."""
    inventory = PackedParentUnion()
    # Long or side-entry stairs belong to the general router. Never retain
    # their variable-length point lists in the bounded normal-escape cache.
    if tile.lower_bits or any(e.branch_direction != -1 or e.escape_x is not None or e.wall_lead_z is not None
           or abs(e.branch_x - p.x) > 64 for p, e in tile.escapes.items()):
        inventory.add_tile(tile)
        summary = inventory.finish(minimum_y=-float("inf"), maximum_y=float("inf"))
        return summary.bounds, summary.unique_blocks

    pages = {}
    add = inventory._add_mask
    extend = inventory._extend
    for placement in tile.physical._iter_local_placements("local-tile"):
        p = placement.pos
        if not isinstance(p.y, int):
            raise TypeError("literal leaf geometry requires integer coordinates")
        inventory._operations += 1
        add(pages, (p.x // 32, p.y, p.z // 32), placement.block, 1 << ((p.z & 31) * 32 + (p.x & 31)))
        extend(p.x, p.y, p.z)

    overrides = _RouteOverrides(tile.overrides) if tile.overrides else None
    for net in tile.physical.nets:
        track_z = tile.track_z(net.bit)
        source_trunk = Vec3(tile.escapes[net.source.pos].branch_x, tile.trunk_y, track_z)
        sinks = []
        for end in (net.source, *net.sinks):
            p = end.pos
            escape = tile.escapes[p]
            if not all(type(v) is int for v in (p.x, p.y, p.z, escape.branch_x, escape.escape_z,
                                                 tile.branch_y, track_z, tile.trunk_y)):
                raise TypeError("literal leaf geometry requires integer coordinates")
            source = end == net.source
            if not source:
                sinks.append(Vec3(escape.branch_x, tile.trunk_y, track_z))
            stairs, wires = _endpoint_pattern(escape.branch_x - p.x, tile.branch_y - p.y,
                escape.escape_z - p.z, track_z - p.z, tile.trunk_y - p.y, source, escape.early_rise)
            inventory._operations += len(stairs)
            for dx, dy, dz, state in stairs:
                x, y, z = p.x + dx, p.y + dy, p.z + dz
                key = x // 32, y, z // 32
                bit = 1 << ((z & 31) * 32 + (x & 31))
                if overrides is None:
                    add(pages, key, state, bit)
                else:
                    inventory._add_mask_overrides(pages, key, state, bit, overrides)
                extend(x, y, z)
            for wire in wires:
                inventory._add_axis(pages, _AxisWire(
                    wire.start.offset(p.x, p.y, p.z), wire.end.offset(p.x, p.y, p.z),
                    wire.axis, wire.signal_forward, "", wire.include_start, wire.include_end, overrides))
        inventory._add_trunk(pages, _TrunkWire(source_trunk, tuple(sinks), "", overrides=overrides))

    inventory._merge_pages(pages)
    summary = inventory.finish(minimum_y=-float("inf"), maximum_y=float("inf"))
    return summary.bounds, summary.unique_blocks
