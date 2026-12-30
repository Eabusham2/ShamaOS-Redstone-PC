"""Shorten data legs after the final whole-processor clock match.

The high-level array pass has already folded the largest groups. Here each
small parent or leaf can shorten its north edge without moving the contacts,
changing the clock plan, or borrowing space in another circuit.
"""
from __future__ import annotations

from dataclasses import replace

from shamaos.hardware import group_wires as large
from shamaos.hardware.leaf_bridges import rewire
from shamaos.hardware.leaf_trunks import lower_leaf
from shamaos.hardware.memory import DUST, SUPPORT
from shamaos.hardware.packed_parent_union import PackedParentUnion
from shamaos.hardware.partition_placement import PlacementError, _leaf_literal_summary


def _fits(old, candidate):
    a,b = old.bounds, candidate.bounds
    return (candidate.unique_blocks < old.unique_blocks and a.max == b.max and a.min.z <= b.min.z
            and a.min.offset(dz=b.min.z-a.min.z)==b.min)


def _leaf(ctx, node):
    key = "leaf", node.cluster_id
    original = node.modules[key]
    cells = original.physical
    if not cells.cell_origins:
        return node
    registers = {k for k in cells.cell_types if cells.cell_template(k).edge_triggered}
    frozen = set(ctx.clock_signals)
    for n in cells.nets:
        if n.source.name in registers or any(p.name in registers for p in n.sinks):
            frozen.add(n.bit)
    short = rewire(original, frozen, fixed=True)
    wires, count = short or (original, 0)
    wires = lower_leaf(wires, frozen)
    if wires is original:
        return node
    bounds, blocks = _leaf_literal_summary(wires)
    candidate = replace(node, bounds=bounds, unique_blocks=blocks, modules={key:wires},
                        packing=dict(node.packing, raised_buses=count, lower_data_trunks=len(wires.lower_bits)))
    return candidate if _fits(node,candidate) else node


def _recount(ctx, node):
    contacts = {v["position"]:DUST for records in (node.shared_contacts,node.facade_contacts)
                for v in records.values() if v["parent_cluster"]==node.cluster_id}
    contacts.update({p.offset(dy=-1):SUPPORT for p in tuple(contacts)})
    volume = PackedParentUnion([c.bounds for c in node.children], contacts)
    for tile in (*node.modules.values(), *node.facade_modules.values()):
        volume.add_tile(tile)
    union = volume.finish(minimum_y=ctx.minimum_y, maximum_y=node.bounds.max.y)
    total = sum(c.unique_blocks for c in node.children)+union.unique_blocks-union.child_duplicates
    return replace(node,bounds=union.bounds,unique_blocks=total)


def shorten_groups(ctx, node):
    """Preserve the exterior, register sources and each individual D input.

    Existing clock branches keep every programmed block. Re-running complete
    timing after this pass also checks the paths through combinational cells.
    """
    if not node.children:
        return _leaf(ctx,node)
    children = tuple(shorten_groups(ctx,c) for c in node.children)
    if any(a is not b for a,b in zip(children,node.children,strict=True)):
        # Every changed child preserves five faces. A retracted north edge
        # can only affect this parent if all defining children pulled back.
        before = min(c.bounds.min.z for c in node.children)
        after = min(c.bounds.min.z for c in children)
        savings = sum(a.unique_blocks-b.unique_blocks for a,b in zip(node.children,children,strict=True))
        trial = replace(node,children=children,unique_blocks=node.unique_blocks-savings)
        if before==node.bounds.min.z and after>before:
            check = _recount(ctx,trial)
            if check.unique_blocks!=trial.unique_blocks:
                raise PlacementError("shorter data bus changed an enclosing contact")
            trial = check
        node = trial
    if node.unique_blocks < 40_000 or node.unique_blocks > 1_000_000 or node.facade_modules:
        return node
    trial = large._fit(ctx,node)
    if trial is None:
        return node
    try:
        child = large._recount(ctx,trial)
    except PlacementError:
        return node
    return child if _fits(node,child) else node


def _frame_spans(tiles):
    """Collect the actual occupied X intervals of ordinary and facade runs."""
    from shamaos.hardware.leaf_trunks import _channels

    spans, rows = {}, {}
    # North of every contact and every crossing stair, including those on
    # straight-through contacts in another routing domain.
    limit = min(min(p.z-9, e.escape_z-14) for t in tiles.values() for p,e in t.escapes.items())
    for k,tile in tiles.items():
        if not tile.tracks:
            continue
        if k[0] != "egress":
            channels = _channels(tile)
            if not channels:
                return None
            limit = min(limit,channels[0])
        for n in tile.physical.nets:
            b = n.bit
            if b not in tile.tracks:
                continue
            taps = [tile.escapes[p.pos] for p in (n.source,*n.sinks)]
            if any(e.branch_direction!=-1 or e.escape_x is not None or
                   e.wall_lead_z is not None for e in taps):
                return None
            xs = [e.branch_x for e in taps]
            spans[k,b] = min(xs),max(xs),min(e.escape_z for e in taps)-12,len(taps)
            rows[k,b] = tile.track_z(b)
    return spans,rows,limit


def _move_single_runs(node, spans, rows, fixed, moved, lower):
    """Release the former north edge after freeing upper wiring tracks.

    A point-to-point facade contact can be the common feed for an entire
    clock. Keep it upstream of every consumer and on the same four-block
    track phase. The programmed branches below it stay fixed.
    """
    for key in sorted(fixed,key=lambda i:(rows[i],i)):
        k,b = key
        if k not in node.facade_modules:
            continue
        tile = node.facade_modules[k]
        if b in tile.clock_delays or b in tile._balanced_positions or spans[key][3]!=2:
            continue
        left,right,cap,_ = spans[key]
        row = rows[key]
        blocked = {moved.get(other,rows[other])+dz for other,s in spans.items()
                   if other!=key and other not in lower and left<=s[1]+2 and s[0]<=right+2
                   for dz in range(-2,3)}
        for z in range(cap-(cap-row)%4,row,-4):
            if z not in blocked:
                moved[key] = z
                break


def fold_frame(ctx, node):
    """Keep the facade's runs on the upper plane and put ordinary data below."""
    from shamaos.hardware.leaf_trunks import verify_lower_rows
    from shamaos.hardware.route_timing import delay_reader

    if not node.modules or not node.facade_modules or not node.children:
        return node
    tiles = {**node.modules,**node.facade_modules}
    heights = {t.branch_y for t in tiles.values()}
    roof = max(c.bounds.max.y for c in node.children)
    if (len(heights)!=1 or min(heights)<roof+6 or any(
            t.lower_bits or t.row_pitch!=4 or t.trunk_y-t.branch_y!=4 for t in tiles.values())):
        return node
    columns = sorted(e.branch_x for t in tiles.values() for e in t.escapes.values() if e.branch_direction)
    if not columns or any(b-a<2 for a,b in zip(columns,columns[1:])):
        return node
    geometry = _frame_spans(tiles)
    if geometry is None:
        return node
    spans, old, limit = geometry
    fixed = {(k,b) for k,b in spans if k in node.facade_modules or b in ctx.clock_signals
             or b in tiles[k].clock_delays or b in tiles[k]._balanced_positions}
    moved, lower = large._place_rows(spans,old,fixed,limit)
    _move_single_runs(node,spans,old,fixed,moved,lower)
    if not moved:
        return node
    modules, exports = {}, {}
    for k,tile in tiles.items():
        if k in node.facade_modules:
            tracks = dict(tile.tracks)
            for b in tile.tracks:
                if (k,b) in moved:
                    tracks[b] += (moved[k,b]-old[k,b])//tile.row_pitch
            candidate = exports[k] = replace(tile,tracks=tracks)
        else:
            shifts = dict(tile.row_offsets)
            for b in tile.tracks:
                if (k,b) in moved:
                    shifts[b] = shifts.get(b,0) + moved[k,b]-old[k,b]
            candidate = modules[k] = replace(tile,row_offsets=shifts,
                        lower_bits=frozenset(b for b in tile.tracks if (k,b) in lower))
            verify_lower_rows(candidate)
        before,after = delay_reader(tile),delay_reader(candidate)
        for n in tile.physical.nets:
            if (k,n.bit) not in moved:
                continue
            for a,b in zip(before(n),after(n),strict=True):
                if (a.source,a.sink)!=(b.source,b.sink):
                    raise PlacementError("data bus changed its electrical contacts")
                if b.ticks>a.ticks:
                    return node
    trial = replace(node,modules=modules,facade_modules=exports,
                    packing=dict(node.packing,frame_lower_rows=len(lower),frame_moves=len(moved)))
    try:
        check = _recount(ctx,trial)
    except PlacementError:
        return node
    return check if _fits(node,check) else node
