"""Repack matched four-way subtrees inside a processor's physical array.

Each shift is rigid. Shortlisting uses contacting pins only. Redstone routing,
clock capacity, literal union, net inventory and setup/hold still run on the
actual selected bodies. Work on a private, freshly opened placement. Accepted
children are consumed by finish_parent, just as for the ordinary array fold.
"""
from __future__ import annotations

from dataclasses import dataclass
from itertools import permutations

from shamaos.hardware import bounded_facade as facade
from shamaos.hardware.deferred_translation import finish_parent, trial_children
from shamaos.hardware.local_router import ClockCapacityError
from shamaos.hardware.logic_compaction import _check_clocks, _contacts, _positions
from shamaos.hardware.partition_placement import PlacementError
from shamaos.model import Vec3


@dataclass(frozen=True)
class Proposal:
    cost: tuple
    order: tuple[int, ...]
    positions: dict[int, Vec3]


def _choices(ctx, cid, children, limit, *, pairs):
    """Try opposing pairs at the lower tier and compact rows at its parent."""
    if len(children) != 4:
        return []
    parts = {c.cluster_id: c for c in children}
    sizes = {k:c.bounds.size for k,c in parts.items()}
    contacts = _contacts(ctx, cid, parts)
    if not contacts:
        return []
    # A dense level keeps six layers to the shared branch and four to
    # the X runs. No stage can consume the next connector's reserved roof.
    capacity = limit - ctx.minimum_y + 1 - 10
    choices = []
    for order in permutations(parts):
        stacks = (order[:2],order[2:]) if pairs else tuple((k,) for k in order)
        base = _positions((stacks,),sizes,0,capacity)
        if base is None:
            continue
        width = max(base[k].x+sizes[k].x for k in base)
        height = max(base[k].y+sizes[k].y for k in base)
        for pose in (("left","center","outside") if pairs else ("left",)):
            positions = base.copy()
            for index,stack in enumerate(stacks):
                widest = max(sizes[k].x for k in stack)
                for k in stack:
                    spare = widest - sizes[k].x
                    dx = spare if pose=="outside" and index else spare//2 if pose=="center" else 0
                    positions[k] = base[k].offset(dx=dx)
            rise_cost = horizontal = 0
            for ends in contacts:
                if len(ends)<2:
                    # Straight exports remain on their own physical level.
                    continue
                columns = []
                for k,dx,dy in ends:
                    p = positions[k]
                    rise = height + 1 - p.y - dy
                    rise_cost += rise + 2*((rise-1)//10)
                    columns.append(p.x+dx)
                horizontal += max(columns)-min(columns)
            score = (width+height)*(rise_cost+horizontal+1)
            cost = score,rise_cost,horizontal,width,height,pose,order
            choices.append(Proposal(cost,order,positions))
    return sorted(choices,key=lambda item:item.cost)


def _connect(ctx, cid, children, ceiling, proposal, apron):
    by_id = {c.cluster_id:c for c in children}
    moved = []
    for k in proposal.order:
        child = by_id[k]
        base, p = child.bounds.min, proposal.positions[k]
        moved.append(child.translated(Vec3(p.x-base.x, ctx.minimum_y+p.y-base.y, p.z-base.z)))
    front = max(c.bounds.max.z for c in moved)
    for _ in range(3):
        info = dict(horizontal_layout="middle-stack",child_order=list(proposal.order),
                    estimated_trunk_span=proposal.cost[2],export_apron=apron)
        try:
            placed = facade._connect_attempt(ctx,cid,tuple(moved),ceiling,info,apron,dense="levels")
            if placed.bounds.max.z!=front+apron:
                return None
            clocks = facade._match_subtree(ctx,placed)
        except facade._BuriedContacts as error:
            # Keep one six-block landing on both faces beyond the actual
            # reach observed in the failed attempt.
            apron += error.south-error.front+12
            continue
        except (PlacementError,ClockCapacityError):
            return None
        _check_clocks(ctx,cid,clocks)
        return placed
    return None


def _pair(ctx, node, ceiling):
    if len(node.children)!=4 or node.exposed_ports:
        return node
    children = trial_children(ctx,node.cluster_id,node.children)
    proposals = _choices(ctx,node.cluster_id,children,ceiling,pairs=True)
    if not proposals:
        return node
    trial = _connect(ctx,node.cluster_id,children,ceiling,proposals[0],100)
    if trial is None:
        return node
    old,new = node.bounds.size,trial.bounds.size
    # Some width can be recovered later by removing an overhanging riser.
    # A pair must already beat the previous area and actual block count.
    if (trial.unique_blocks >= node.unique_blocks or new.x*new.z >= old.x*old.z
            or 100*new.x > 113*old.x):
        return node
    return finish_parent(trial)


def middle_stacks(ctx, core, height):
    """Return the four fully reconnected array children for fold_array.

    height is the same ceiling passed to _order for the ordinary array.
    This function never changes the outer shell or its contact definitions.
    """
    if len(core.children)!=4:
        raise PlacementError("middle packing requires four array groups")
    limit = height - ctx.route_height(core.cluster_id)
    result = []
    for row in core.children:
        if len(row.children)!=4 or row.exposed_ports:
            result.append(row)
            continue
        ceiling = limit - ctx.route_height(row.cluster_id)
        updated = tuple(_pair(ctx,c,ceiling) for c in row.children)
        if all(a is b for a,b in zip(updated,row.children,strict=True)):
            result.append(row)
            continue
        children = trial_children(ctx,row.cluster_id,updated)
        choices = _choices(ctx,row.cluster_id,children,limit,pairs=False)
        for proposal in choices:
            trial = _connect(ctx,row.cluster_id,children,limit,proposal,
                             max(72,row.packing.get("export_apron",0)))
            if trial is not None:
                result.append(finish_parent(trial))
                break
        else:
            raise PlacementError("no matched landing for repacked four-way group")
    return tuple(result)
