"""Tighten single-face wiring inside the four matched processor groups.

Move the approach stairs toward their original child contacts. Keep the
climbing shapes, branch columns, register bodies and exterior pin lanes.
Only complete parent domains with a checked literal union are eligible.
"""
from __future__ import annotations

from dataclasses import replace
from itertools import groupby
from operator import itemgetter

from ..model import Vec3
from . import bounded_facade as facade, io_compaction
from .deferred_translation import _move_owned
from .external_router import _climb_headroom
from .leaf_trunks import _channels, verify_lower_rows
from .local_router import _direct_escapes
from .middle_wires import _recount
from .partition_placement import PlacementError
from .processor_array import _preserves_links
from .processor_channels import _isolate
from .routing import _build_stair_points


def _profile(pin, escape, y):
    """Return the moving X stair, its north turn and the required headroom."""
    end = Vec3(escape.branch_x, y-4, 0)
    ramp = _build_stair_points(Vec3(pin.x, pin.y, 0), end, axis="x")
    ramp.extend((end.offset(dz=-1), end.offset(dz=-2)))
    ramp.extend(_build_stair_points(end.offset(dz=-2), end.offset(dy=4, dz=-6), axis="z"))
    return ramp, _climb_headroom(ramp)


def _components(slots):
    """Keep an original row together wherever its X projections could touch."""
    right = None
    for slot in sorted(slots, key=lambda s: min(s[2].x, s[3].branch_x)):
        _, _, pin, e, _, _ = slot
        if right is None or min(pin.x, e.branch_x) > right+1:
            if right is not None:
                yield group
            right = max(pin.x, e.branch_x)
            group = []
        else:
            right = max(right, pin.x, e.branch_x)
        group.append(slot)
    if right is not None:
        yield group


def _ramps(ctx, node, rear, *, mixed=False):
    """Pack earlier rows first, respecting the approach and lower-plane limits."""
    heights = {t.branch_y for t in node.modules.values()}
    if len(heights) != 1:
        return node
    y = heights.pop()
    floor = rear+(3 if mixed else 6)
    arms = []
    for k,t in node.modules.items():
        egress = mixed and k[0] == "egress"
        if egress:
            if t.lower_bits or any(e.early_rise or e.escape_x is not None or e.wall_lead_z is not None
                                   for e in t.escapes.values()):
                return node
        elif not _channels(t):
            return node
        clocks = ctx.clock_port_entities if egress else ctx.clock_signals
        for net in t.physical.nets:
            if net.bit not in t.tracks:
                continue
            z = t.track_z(net.bit)
            if net.bit in t.lower_bits:
                floor = max(floor, z+14)
            clock = net.bit in clocks or net.bit in t.clock_delays
            for end in (net.source, *net.sinks):
                if end.pos.z != rear:
                    continue
                e = t.escapes[end.pos]
                if e.early_rise or (e.branch_direction != -1 if mixed else e.escape_z < floor):
                    return node
                arms.append((e.escape_z, end.pos, e, k, z+12, clock))
    active, heads, nearby = {}, {}, {}
    unused = rear-100
    result = {k:dict(t.escapes) for k,t in node.modules.items()}
    saved = 0
    for z, items in groupby(sorted(arms, key=itemgetter(0)), itemgetter(0)):
        row = []
        for _,pin,e,key,cap,clock in items:
            path, air = _profile(pin, e, y)
            start = max(floor, cap)
            # A wire at the same X needs an empty intervening Z. The
            # neighboring columns may pass diagonally but never edge-on.
            for p in path:
                start = max(start, nearby.get((p.x, p.y), unused)+2-p.z,
                            nearby.get((p.x-1, p.y), unused)+1-p.z,
                            nearby.get((p.x+1, p.y), unused)+1-p.z,
                            heads.get((p.x, p.y), unused)+1-p.z)
            for p in air:
                start = max(start, active.get((p.x, p.y), unused)+1-p.z)
            # Mixed rows can already be tighter than the conservative
            # profile. Leave the existing turn and check the literal union.
            if mixed:
                start = min(z, start)
            elif start > z:
                return node
            row.append((z if clock else start, key, pin, e, path, air))
        for group in _components(row):
            target = max(item[0] for item in group)
            for _,key,pin,e,path,air in group:
                if target < z:
                    result[key][pin] = replace(e, escape_z=target)
                    saved += z-target
                for p in path:
                    active[p.x,p.y] = max(active.get((p.x,p.y), unused), target+p.z)
                    for height in range(p.y-1, p.y+2):
                        nearby[p.x,height] = max(nearby.get((p.x,height), unused), target+p.z)
                for p in air:
                    heads[p.x,p.y] = max(heads.get((p.x,p.y), unused), target+p.z)
    if not saved:
        return node
    modules = {k:replace(t, escapes=result[k]) for k,t in node.modules.items()}
    for tile in modules.values():
        verify_lower_rows(tile)
    return replace(node, modules=modules, packing=dict(node.packing, shorter_stairs=saved))


def _clearance(node, rear):
    """Keep both real stair banks, the final turns and flat terminal refresh."""
    front = node.bounds.max.z
    limit, north, south = front-rear-6, 0, 0
    for tile in node.modules.values():
        if not _channels(tile):
            return 0
        for net in tile.physical.nets:
            for end in (net.source, *net.sinks):
                p = end.pos
                if p.z not in (rear, front):
                    return 0
                if net.bit not in tile.tracks:
                    if p.x != net.source.pos.x or p.y != net.source.pos.y:
                        return 0
                    continue
                e = tile.escapes[p]
                if p.z == front:
                    south = max(south, front-e.escape_z)
                    space = 14 if net.bit in tile.lower_bits else 12
                    limit = min(limit, e.escape_z-tile.track_z(net.bit)-space)
                else:
                    north = max(north, e.escape_z-rear)
    # At five blocks, the last bend still within one vertical step of a
    # crossing is separated from the other bank by two horizontal blocks.
    return max(0, min(limit, front-rear-north-south-5))


def _slide(tile, front, distance, *, cut=None, advance=False):
    """Cut a uniform strip from the flat legs of every exported signal."""
    if not distance and cut is None:
        return tile
    def shift(p):
        moving = p.z == front if cut is None else p.z > cut
        return p.offset(dz=-distance) if moving else p

    def move(pin):
        return replace(pin, pos=shift(pin.pos))

    def bank(ports):
        return {k:tuple(map(shift, pins)) for k,pins in ports.items()}

    phy = tile.physical
    nets, escapes = [], {}
    for net in phy.nets:
        revised = replace(net, source=move(net.source), sinks=tuple(map(move, net.sinks)))
        nets.append(revised)
        if net.bit not in tile.tracks:
            sink, = revised.sinks
            escapes.update(_direct_escapes(revised.source.pos, sink.pos))
        else:
            for end in (net.source, *net.sinks):
                e, q = tile.escapes[end.pos], shift(end.pos)
                z = e.escape_z-distance
                if cut is not None and q != end.pos and end.pos.z == front:
                    # Trade up to three blocks of flat approach for room
                    # between the opposing stair banks. Keep both landings.
                    if advance:
                        z = min(q.z-3, z+min(3, distance))
                    z = max(z, tile.track_z(net.bit)+(14 if net.bit in tile.lower_bits else 12))
                escapes[q] = e if q == end.pos else replace(e, endpoint=q, escape_z=z)
    physical = replace(phy, nets=tuple(nets), input_ports=bank(phy.input_ports),
                       output_ports=bank(phy.output_ports), origin=shift(phy.origin))
    revised = replace(tile, physical=physical, escapes=escapes)
    verify_lower_rows(revised)
    return revised


def _shorten(ctx, node):
    faces = {c.bounds.max.z for c in node.children}
    if (len(faces) != 1 or node.exposed_ports or node.facade_modules
            or not node.modules or any(t.physical.cell_types or t.physical.constant_high
                                       for t in node.modules.values())):
        return node
    rear, front = faces.pop(), node.bounds.max.z
    try:
        ramps = _ramps(ctx, node, rear)
        d = _clearance(ramps, rear)
        if not d and ramps is node:
            return node
        modules = {k:_slide(t, front, d) for k,t in ramps.modules.items()}
        terminals = {k:(p.offset(dz=-d) if p.z == front else p) for k,p in node.terminals.items()}
        info = dict(ramps.packing, trimmed_apron=d, export_apron=front-rear-d)
        candidate = replace(node, modules=modules, terminals=terminals,
                            shared_contacts=dict(node.shared_contacts), packing=info)
        if not _preserves_links(node, candidate):
            return node
        trial = _isolate(ctx, candidate)
    except ValueError:
        return node
    if trial.unique_blocks >= node.unique_blocks or trial.bounds.max != node.bounds.max.offset(dz=-d):
        return node
    # Restore the original absolute front face before the parent sees it.
    _move_owned(trial, Vec3(0, 0, d), {})
    return trial


def _refresh(ctx, node, children, *, recount=True):
    """Update all ancestor inventories while retaining direct shared contacts."""
    if all(a is b for a,b in zip(node.children, children, strict=True)):
        return node
    tables = {}
    for name in ("shared_contacts", "terminals", "ports", "facade_contacts"):
        inherited = dict(getattr(node, name))
        for c in children:
            inherited.update(getattr(c, name))
        tables[name] = inherited
    total = node.unique_blocks + sum(b.unique_blocks-a.unique_blocks
                                     for a,b in zip(node.children, children, strict=True))
    revised = replace(node, children=children, unique_blocks=total, **tables)
    if recount and min(c.bounds.min.z for c in children) > node.bounds.min.z:
        actual = _recount(ctx, revised)
        if actual.unique_blocks != total:
            raise PlacementError("interior routing changed a shared contact")
        return actual
    return revised


def _fold(ctx, node):
    if not node.children or node.exposed_ports:
        return node
    children = tuple(_fold(ctx,c) for c in node.children)
    current = _refresh(ctx, node, children, recount=False)
    trial = _shorten(ctx, current)
    return _refresh(ctx, node, children) if trial is current else trial


def connect(ctx, root, ceiling, name):
    """Consume the worker's private processor and re-match all actual clocks."""
    if (name not in ("u_cpu", "u_gpu") or root.cluster_id != ctx.plan["root_cluster"]
            or not ctx.compact_routes or not ctx.low_profile or not root.packing.get("processor_rows")):
        raise PlacementError("interior wiring requires a matched processor-row tree")
    circuits = [c for c in root.children if not c.exposed_ports]
    if len(circuits) != 1 or len(circuits[0].children) != 4:
        raise PlacementError("expected one four-group processor")
    core = circuits[0]
    pins, origin = dict(root.exposed_ports), root.bounds.min
    updated = _refresh(ctx, core, tuple(_fold(ctx,c) for c in core.children))
    if updated is core:
        raise PlacementError("no removable processor clearance")
    children = tuple(updated if c is core else c for c in root.children)
    result = _refresh(ctx, root, children)
    io_compaction._check_inventories(ctx, result, facade._match_subtree(ctx, result))
    dz = origin.z-result.bounds.min.z
    _move_owned(result, Vec3(0, 0, dz), {})
    if (result.bounds.max.y > ceiling or result.exposed_ports != {k:p.offset(dz=dz) for k,p in pins.items()}):
        raise PlacementError("interior wiring changed the external pin lanes")
    return replace(result, packing=dict(root.packing, interior_rows=True))
