"""Fit a second data plane across sibling domains of a large circuit.

The graph's original domain and prefix-bank boundaries are retained. All
domains share the same collision test, including wires from different banks.
Clocks and direct connections keep their positions and repeater settings.
"""
from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from dataclasses import replace

from .device_rows import _sweep
from .leaf_trunks import _channels, verify_lower_rows
from .memory import DUST, SUPPORT
from .packed_parent_union import PackedParentUnion
from .partition_placement import PlacementError
from .route_timing import delay_reader


def _place_rows(spans, original, fixed, limit):
    """Move longest branches down, then shorten the remaining upper runs."""
    if not spans:
        return {}, set()
    lefts = sorted({span[0] for span in spans.values()})
    indices = {x:i for i,x in enumerate(lefts)}
    # Two expanded spans overlap if both include the greater left endpoint.
    # A bit per such endpoint avoids a full X by Z occupancy array.
    masks = {k:(1 << bisect_right(lefts, span[1]+2)) - (1 << indices[span[0]])
             for k,span in spans.items()}
    lower = defaultdict(int)
    moved = {}
    for key in sorted(spans, key=lambda k:(original[k], -spans[k][3])):
        if key in fixed:
            continue
        for z in range(limit, original[key], -4):
            if not masks[key] & lower[z]:
                lower[z] |= masks[key]
                moved[key] = z
                break
    lowered = set(moved)
    if lowered:
        upper = [k for k in spans if k not in moved]

        def ceiling(i, end):
            key = upper[i]
            maximum = original[key] if key in fixed else spans[key][2]
            return maximum if end is None else min(maximum,end)

        zs = _sweep([spans[k][:2] for k in upper], [original[k] for k in upper],
                    ceiling, pitch=3, separation=3)
        moved.update((k,z) for k,z in zip(upper,zs,strict=True) if z>original[k])
    return moved, lowered


def _fit(context, node):
    """Treat every X interval in the parent as part of one placement problem."""
    tiles = node.modules
    if not node.children or not tiles or node.facade_modules or any(t.lower_bits for t in tiles.values()):
        return None
    heights = {t.branch_y for t in tiles.values()}
    if len(heights)!=1 or min(heights)<max(c.bounds.max.y for c in node.children)+6:
        return None
    info = {k:_channels(t) for k,t in tiles.items()}
    if not all(info.values()):
        return None
    # All turns must be north of the original stair approaches, including
    # short direct wires in the other partitions of this same parent.
    limit = min(min(z for z,_ in info.values()),
                min(e.escape_z for t in tiles.values() for e in t.escapes.values())-14)
    columns = sorted(e.branch_x for t in tiles.values() for e in t.escapes.values() if e.branch_direction)
    if any(b-a<2 for a,b in zip(columns,columns[1:])):
        return None
    spans = {(k,b):span for k,(_,rows) in info.items() for b,span in rows.items()}
    fixed = {(k,b) for k,b in spans if b in context.clock_signals
             or b in tiles[k]._balanced_positions or b in tiles[k].clock_delays}
    old = {(k,b):tiles[k].track_z(b) for k,b in spans}
    moved, lowered = _place_rows(spans,old,fixed,limit)
    if not lowered:
        return None
    result = {}
    for key,tile in tiles.items():
        changes = dict(tile.row_offsets)
        for bit in tile.tracks:
            if (key,bit) in moved:
                changes[bit] = changes.get(bit,0) + moved[key,bit] - old[key,bit]
        trial = replace(tile, row_offsets=changes,
                        lower_bits=frozenset(b for b in tile.tracks if (key,b) in lowered))
        verify_lower_rows(trial)
        before, after = delay_reader(tile), delay_reader(trial)
        for net in tile.physical.nets:
            if (key,net.bit) not in moved:
                continue
            for a,b in zip(before(net),after(net),strict=True):
                if (a.source,a.sink)!=(b.source,b.sink):
                    raise ValueError("folded row changed its physical endpoints")
                if b.ticks>a.ticks:
                    return None
        result[key] = trial
    return replace(node, modules=result, packing=dict(node.packing,
                   folded_data_trunks=len(lowered), shortened_data_trunks=len(moved)))


def _recount(context, node):
    """Check all physical neighbors together, including supports and shared pins."""
    contacts = {v["position"]:DUST for group in (node.shared_contacts,node.facade_contacts)
                for v in group.values() if v["parent_cluster"]==node.cluster_id}
    contacts.update({p.offset(dy=-1):SUPPORT for p in tuple(contacts)})
    volume = PackedParentUnion([c.bounds for c in node.children],contacts)
    for tile in node.modules.values():
        volume.add_tile(tile)
    union = volume.finish(minimum_y=context.minimum_y, maximum_y=node.bounds.max.y)
    total = sum(c.unique_blocks for c in node.children) + union.unique_blocks - union.child_duplicates
    return replace(node, bounds=union.bounds, unique_blocks=total)


def fold_wires(context, node, *, minimum_blocks=1_000_000, recursive=True):
    """Only change the north edge. Parent terminals stay in their old frames."""
    if not node.children or node.unique_blocks<minimum_blocks:
        return node
    if recursive:
        children = tuple(fold_wires(context,c,minimum_blocks=minimum_blocks) for c in node.children)
        if any(a is not b for a,b in zip(children,node.children,strict=True)):
            delta = sum(a.unique_blocks-b.unique_blocks for a,b in zip(children,node.children,strict=True))
            node = replace(node, children=children, unique_blocks=node.unique_blocks+delta)
    try:
        trial = _fit(context,node)
        if trial is None:
            return node
        check = _recount(context,trial)
    except PlacementError:
        return node
    if (check.bounds.min != node.bounds.min.offset(dz=check.bounds.min.z-node.bounds.min.z)
            or check.bounds.min.z < node.bounds.min.z or check.bounds.max!=node.bounds.max
            or check.unique_blocks>=node.unique_blocks):
        return node
    return check
