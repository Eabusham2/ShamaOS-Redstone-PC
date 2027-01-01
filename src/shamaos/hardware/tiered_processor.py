"""Rebuild compact, staggered processor groups on an existing mapped plan.

This pass consumes a private copy of an already verified circuit. It places
whole logic groups and reroutes their physical interfaces. No gate operation
or graph endpoint may be dropped. Interface pins can move, so a result must
be qualified in its complete system before replacing a delivered layout.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace
from itertools import combinations

from ..model import Vec3
from . import bounded_facade as facade, group_wires, interior_rows, io_rows, pin_array
from . import processor_array, processor_channels
from .deferred_translation import _move_owned, finish_parent, trial_children
from .logic_compaction import _check_clocks
from .memory import SUPPORT
from .partition_placement import PlacementError, _check_domain_isolation, _literal_states
from .tiered_columns import landings


@dataclass(frozen=True)
class Band:
    """Rows from back to front, columns left to right, circuits bottom up."""
    rows: tuple
    ceiling: int
    apron: int
    gap: int = 0
    stagger: tuple[tuple[int, int], ...] | None = None
    top_align: bool = False
    close: bool = False
    columns: str = "balanced"
    nest: bool = False


def _positions(sizes, band, minimum):
    shifts = dict(band.stagger or ())
    if not shifts.keys() <= sizes.keys() or any(d < 0 for d in shifts.values()):
        raise PlacementError("unexpected processor tier offset")
    cap = band.ceiling-minimum-9
    height = z = 0
    origins = {}
    for row in band.rows:
        z += max(sizes[k].z for stack in row for k in stack)
        x = 0
        for stack in row:
            width = max(sizes[k].x+shifts.get(k, 0) for k in stack)
            y = 0
            for k in stack:
                size = sizes[k]
                if y+size.y > cap or k in origins:
                    raise PlacementError("processor group too tall or duplicated")
                dx = (width-size.x)//2 if band.stagger is None else shifts.get(k, 0)
                origins[k] = Vec3(x+dx, y, z-size.z)
                height = max(height, y+size.y)
                y += size.y + (1 if band.close else 2)
            x += width+4
        z += band.gap
    if origins.keys() != sizes.keys():
        raise PlacementError("processor plan omits a logic group")
    if band.top_align:
        for row in band.rows:
            for stack in row:
                high = max(origins[k].y+sizes[k].y for k in stack)
                for k in stack:
                    origins[k] = origins[k].offset(dy=height-high)
    return origins


def _layer(node, y):
    def bands(part):
        if part.bounds.min.y <= y <= part.bounds.max.y:
            for c in part.children:
                yield from bands(c)
            for tile in part.modules.values():
                yield from (op for op in tile.iter_placements() if op.pos.y == y)
    return _literal_states(bands(node))


def check_interfaces(root):
    """Verify the literal roof and inert floor on either side of each short gap."""
    stats = Counter()

    def visit(node):
        for c in node.children:
            visit(c)
        if node.exposed_ports:
            return
        for a, b in combinations(node.children, 2):
            low, high = sorted((a, b), key=lambda c:c.bounds.min.y)
            lower, upper = low.bounds, high.bounds
            if (max(lower.min.x, upper.min.x) > min(lower.max.x, upper.max.x)
                    or max(lower.min.z, upper.min.z) > min(lower.max.z, upper.max.z)):
                continue
            gap = upper.min.y-lower.max.y-1
            if gap < 1:
                raise PlacementError("missing air gap between stacked logic groups")
            if gap > 1:
                continue
            roof = _layer(low, lower.max.y)
            floor = _layer(high, upper.min.y)
            if not roof or not floor:
                raise PlacementError("missing processor seam layer")
            if any(v != SUPPORT for v in floor.values()):
                raise PlacementError("live upper floor on processor seam")
            if any(v.name not in ("minecraft:redstone_wire", "minecraft:repeater") and v != SUPPORT
                   for v in roof.values()):
                raise PlacementError("unsupported uppermost processor device")
            _check_domain_isolation(roof, floor)
            stats.update(seams=1, roof_blocks=len(roof), floor_supports=len(floor))

    visit(root)
    return stats


def _trim(ctx, body):
    """Tighten both child stair banks while all branches still point north."""
    rear, front = sorted({c.bounds.max.z for c in body.children})
    outer = body.bounds.max.z
    trial = interior_rows._ramps(ctx, body, rear)
    trial = interior_rows._ramps(ctx, trial, front)
    reach = {rear:0, front:0, outer:0}
    d = outer-front-6
    for tile in trial.modules.values():
        for net in tile.physical.nets:
            if net.bit not in tile.tracks:
                continue
            for end in (net.source, *net.sinks):
                e = tile.escapes[end.pos]
                z = end.pos.z
                reach[z] = max(reach[z], abs(e.escape_z-z))
                if z == outer:
                    room = 14 if net.bit in tile.lower_bits else 12
                    d = min(d, e.escape_z-tile.track_z(net.bit)-room)
    d = max(0, min(d, outer-front-reach[front]-reach[outer]-5))
    modules = {k:interior_rows._slide(t, outer, d) for k,t in trial.modules.items()}
    terms = {k:(p.offset(dz=-d) if p.z == outer else p) for k,p in trial.terminals.items()}
    info = dict(trial.packing, export_apron=outer-front-d, row_gap=max(reach[rear]+4, 6))
    trial = replace(trial, modules=modules, terminals=terms, packing=info)
    if not processor_array._preserves_links(body, trial):
        return body
    result = processor_channels._isolate(ctx, trial)
    _check_clocks(ctx, body.cluster_id, facade._match_subtree(ctx, result))
    return result


def fit(ctx, body, band):
    """Place and clock-match all children before accepting any translation."""
    cid = body.cluster_id
    choices = {c.cluster_id:c for c in trial_children(ctx, cid, body.children)}
    points = _positions({i:c.bounds.size for i,c in choices.items()}, band, ctx.minimum_y)
    moved = []
    for k,p in points.items():
        child = choices[k]
        q = child.bounds.min
        moved.append(child.translated(Vec3(p.x-q.x, p.y+ctx.minimum_y-q.y, p.z-q.z)))
    if any(a.bounds.intersects(b.bounds) for a,b in combinations(moved, 2)):
        raise PlacementError("processor child overlap")

    apron = band.apron
    for _ in range(3):
        info = dict(horizontal_layout="tier-pair", child_order=list(points), export_apron=apron,
                    row_gap=band.gap, inward_stairs=True)
        try:
            with landings(band.columns):
                trial = facade._connect_attempt(ctx, cid, tuple(moved), band.ceiling,
                                                info, apron, dense="levels")
            _check_clocks(ctx, cid, facade._match_subtree(ctx, trial))
            break
        except facade._BuriedContacts as error:
            apron += error.south-error.front+10
    else:
        raise PlacementError("processor exports remain buried")

    result = group_wires.fold_wires(ctx, finish_parent(trial), minimum_blocks=1, recursive=False)
    result = processor_array.shorten_clock(ctx, result)
    if len(band.rows) == 1:
        result = interior_rows._shorten(ctx, result)
    elif len(band.rows) == 2:
        result = processor_channels.cross_rows(ctx, _trim(ctx, result))
    else:
        raise PlacementError("expected one or two processor rows")
    _check_clocks(ctx, cid, facade._match_subtree(ctx, result))
    if band.nest:
        from .nested_tracks import _fit
        result = _fit(ctx, result, 1000)
    return result


def _normalize(body):
    _move_owned(body, Vec3(-body.bounds.min.x, 0, -body.bounds.min.z), {})
    return body


def _anchors(ctx, root, previous, body, height):
    # Reuse the proven side of each projected contact unless the new chip
    # edge intervenes. Validate the old bank against every terminal ID.
    before = pin_array._anchors(ctx, root, previous, height)
    updated = {}
    for link in ctx.links_by_cluster[root.cluster_id]:
        for end in (link["source"], link["sink"]):
            if end["cluster"] != body.cluster_id:
                continue
            bit = link["bit"]
            if bit in updated or bit not in before:
                raise PlacementError("duplicate or unknown processor crossing")
            p = body.terminals[end["terminal_id"]]
            sign = before[bit][1]
            reach = pin_array._reach(height-p.y)
            if p.x-reach < body.bounds.min.x+8:
                sign = 1
            elif p.x+reach > body.bounds.max.x-8:
                sign = -1
            updated[bit] = p.x, sign, reach
    if updated.keys() != before.keys():
        raise PlacementError("processor array lost a crossing")
    return updated


def attach(ctx, root, previous, body, ceiling, pattern):
    height = ceiling-ctx.route_height(root.cluster_id)+2
    anchors = _anchors(ctx, root, previous, body, height)
    with landings("sides"):
        trial = pin_array._connect(ctx, root, ceiling, pattern, replacement=body, anchors=anchors)
    return _normalize(io_rows.connect(ctx, trial))


def assemble(ctx, root, ceiling, plan, pattern, *, fold=True):
    """Consume an audited private tree. Return a candidate for full qualification."""
    from . import crossing_channels

    if (not ctx.low_profile or not ctx.compact_routes or len(plan) < 1
            or root.cluster_id != ctx.plan["root_cluster"]):
        raise PlacementError("expected a complete compact processor")
    previous, = [c for c in root.children if not c.exposed_ports]
    if previous.cluster_id not in plan:
        raise PlacementError("processor placement lacks a core")
    pending = dict(plan)

    def descend(node):
        band = pending.pop(node.cluster_id, None)
        if band is None:
            return node
        children = tuple(descend(c) for c in node.children)
        return fit(ctx, replace(node, children=children), band)

    body = _normalize(descend(previous))
    if pending:
        raise PlacementError("processor tier plan contains unreachable groups")
    trial = attach(ctx, root, previous, body, ceiling, pattern)
    result = crossing_channels.compact(ctx, trial) if fold else trial
    check_interfaces(result)
    return result
