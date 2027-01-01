"""Close unused Z clearance between a logic leaf and its fixed output face."""
from __future__ import annotations

from dataclasses import replace

from ..model import Vec3
from . import bounded_facade as facade, io_compaction
from .interior_rows import _refresh
from .leaf_bridges import is_bridge
from .leaf_trunks import verify_lower_rows
from .local_router import _direct_escapes
from .partition_placement import _leaf_literal_summary, translate_tile
from .processor_array import _preserves_links


def _clearance(tile, pins, face):
    """Separate all native bodies and turns from the last exterior approach.

    The moving half includes every cell, gate turn, lifted bus and trunk.
    Leave the six-step upper turn and a further six flat steps. Only
    straight Z legs may cross the common cut.
    """
    phy = tile.physical
    inside = phy.origin.z+2
    outside = face-1
    for net in phy.nets:
        ends = [q.pos for q in (net.source, *net.sinks)]
        exterior = [p for p in ends if p in pins]
        if net.bit in tile.tracks:
            for p in ends:
                e = tile.escapes[p]
                if e.branch_direction != -1 or e.escape_x is not None or e.wall_lead_z is not None:
                    return 0
                if p in pins:
                    outside = min(outside, e.escape_z)
                else:
                    inside = max(inside, e.escape_z)
            if tile.track_z(net.bit)+4 > inside:
                return 0
        elif is_bridge(tile, net):
            inside = max(inside, tile.escapes[ends[0]].escape_z)
        elif exterior:
            if (len(exterior) != 1 or len(ends) != 2 or
                    any(p.x != ends[0].x or p.y != ends[0].y for p in ends)):
                return 0
        elif tile.escapes[ends[0]].escape_z != ends[0].z:
            inside = max(inside, tile.escapes[ends[0]].escape_z)
    if outside-inside < 20:
        return 0
    stubs = pins | {p.offset(dy=-1) for p in pins}
    inside = max(inside, max(op.pos.z for op in phy._iter_local_placements("leaf-clearance")
                             if op.pos not in stubs))
    return outside-inside-12


def _close(tile, pins, distance):
    """Translate the native assembly and shorten only through-going links."""
    moved = translate_tile(tile, Vec3(0, 0, distance))
    escapes, nets = {}, []
    for old, new in zip(tile.physical.nets, moved.physical.nets, strict=True):
        ends = [a if a.pos in pins else b for a,b in
                zip((old.source, *old.sinks), (new.source, *new.sinks), strict=True)]
        net = replace(new, source=ends[0], sinks=tuple(ends[1:]))
        nets.append(net)
        if net.bit in tile.tracks:
            for p in ends:
                escapes[p.pos] = (tile if p.pos in pins else moved).escapes[p.pos]
        elif is_bridge(tile, old):
            for p in ends:
                if p.pos in pins:
                    e = tile.escapes[p.pos]
                    escapes[p.pos] = replace(e, escape_z=e.escape_z+distance)
                else:
                    escapes[p.pos] = moved.escapes[p.pos]
        elif any(p.pos in pins for p in ends):
            escapes.update(_direct_escapes(ends[0].pos, ends[1].pos))
        else:
            escapes.update({p.pos:moved.escapes[p.pos] for p in ends})
    phy = replace(moved.physical, nets=tuple(nets), input_ports=tile.physical.input_ports,
                  output_ports=tile.physical.output_ports)
    revised = replace(moved, physical=phy, escapes=escapes)
    verify_lower_rows(revised)
    revised.balance_clock_routes()
    return revised


def shorten_leaf(node):
    """Accept a leaf only after its exact body, supports and delays agree."""
    if node.children or node.exposed_ports:
        return node
    key = "leaf", node.cluster_id
    tile = node.modules[key]
    phy = tile.physical
    face = node.bounds.max.z
    pins = {p for bank in (phy.input_ports, phy.output_ports) for values in bank.values() for p in values}
    if (not pins or not phy.cell_origins or any(p.z != face for p in pins)
            or pins.intersection(phy.constant_high)):
        return node
    distance = _clearance(tile, pins, face)
    if distance < 8:
        return node
    revised = _close(tile, pins, distance)
    bounds, blocks = _leaf_literal_summary(revised)
    if (bounds.max != node.bounds.max or bounds.min != node.bounds.min.offset(dz=distance)
            or node.unique_blocks-blocks != 2*distance*len(pins)):
        return node
    packing = dict(node.packing, trimmed_leaf=distance, contact_clearance=face-revised.physical.origin.z)
    trial = replace(node, bounds=bounds, unique_blocks=blocks, modules={key:revised}, packing=packing)
    return trial if _preserves_links(node, trial) else node


def shorten(ctx, root):
    """Update inherited contact tables and match the complete real clock."""
    def visit(node):
        if node.exposed_ports:
            return node
        if not node.children:
            return shorten_leaf(node)
        return _refresh(ctx, node, tuple(map(visit, node.children)))

    result = _refresh(ctx, root, tuple(map(visit, root.children)))
    io_compaction._check_inventories(ctx, result, facade._match_subtree(ctx, result))
    return result
