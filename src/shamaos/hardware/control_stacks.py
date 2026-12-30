"""Pack the input queue and dual-clock capture from an audited placement.

The ordinary processor fold has four large subtrees, each containing its
own gate array. Here the visible pins sit one level nearer the gates. Pair
the immediate children and route each pair before choosing a common stack.
The original cells and the directed ACK, payload, reset and clock nets are
unchanged. Complete controller timing is checked after port delivery.
"""
from dataclasses import replace
from itertools import permutations

from shamaos.hardware import bounded_facade as facade
from shamaos.hardware import group_wires, middle_stacks
from shamaos.hardware.deferred_translation import finish_parent, trial_children
from shamaos.hardware.leaf_trunks import verify_lower_rows
from shamaos.hardware.local_router import ClockCapacityError
from shamaos.hardware.logic_compaction import _check_clocks, _contacts, _positions, _score
from shamaos.hardware.partition_placement import PlacementError
from shamaos.hardware.track_compaction import clock_row_moves
from shamaos.model import Vec3


def _pair(ctx, node, ceiling):
    """Combine two tiers while retaining any existing short final group."""
    if len(node.children) != 4 or node.exposed_ports:
        return node
    children = trial_children(ctx,node.cluster_id,node.children)
    choices = middle_stacks._choices(ctx,node.cluster_id,children,ceiling,pairs=True)
    seen = set()
    for proposal in choices:
        if proposal.order in seen:
            continue
        seen.add(proposal.order)
        trial = middle_stacks._connect(ctx,node.cluster_id,children,ceiling,proposal,96)
        if trial is not None:
            return group_wires.fold_wires(ctx,finish_parent(trial))
        if len(seen) == 3:
            break
    return node


def _tiers(ctx, cid, parts, ceiling):
    """Center narrower groups within the widest body of each column."""
    children = {c.cluster_id:c for c in parts}
    sizes = {k:c.bounds.size for k,c in children.items()}
    contacts = _contacts(ctx,cid,children)
    if len(children)!=4 or not contacts:
        raise PlacementError("input stack requires four groups with exposed contacts")
    capacity = ceiling-ctx.minimum_y+1-10
    candidates = []
    for order in permutations(children):
        columns = (order[:2],order[2:])
        positions = _positions((columns,),sizes,0,capacity)
        if positions is None:
            continue
        for column in columns:
            width = max(sizes[k].x for k in column)
            for k in column:
                positions[k] = positions[k].offset(dx=(width-sizes[k].x)//2)
        score = _score(positions,sizes,contacts,rise_offset=4)
        candidates.append((score,order,positions))
    if not candidates:
        raise PlacementError("input stack exceeds the available controller height")
    score,order,positions = min(candidates,key=lambda p:p[:2])
    return middle_stacks.Proposal((score[0],0,score[1]),order,positions)


def _rematch(ctx, node):
    """Move upper runs into rows vacated by the new lower data plane.

    The capture clock and queue clock are independent. Preserve each pin,
    move programmed trunks on their own original phase and reprogram every
    receiver from the physical paths. Keep the original on a shortfall.
    """
    moves = clock_row_moves(node.modules,ctx.clock_signals,ctx.clock_port_entities)
    if not moves:
        return node
    trial = node.translated(Vec3(0,0,0))
    changed = set()
    for key,bit,clock,delta in moves:
        tile = trial.modules[key]
        if clock:
            changed.add(key)
            tile.tracks[bit] += delta//tile.row_pitch
            for p in tile._balanced_positions.pop(bit):
                del tile.overrides[p]
            del tile.clock_delays[bit]
        else:
            tile.row_offsets[bit] = tile.row_offsets.get(bit,0)+delta
    try:
        proof = facade._match_subtree(ctx,trial)
        for key in sorted(changed):
            facade._check_clock_data_isolation(trial.modules[key],ctx.clock_signals,
                                               ctx.minimum_y,node.bounds.max.y)
        for tile in trial.modules.values():
            verify_lower_rows(tile)
        trial = group_wires._recount(ctx,trial)
    except (PlacementError,ClockCapacityError):
        return node
    _check_clocks(ctx,node.cluster_id,proof)
    if any(bit not in trial.modules[key].clock_delays or
           trial.modules[key].clock_delays[bit]["balanced_repeater_delay"] > row["balanced_repeater_delay"]
           for key,old in node.modules.items() for bit,row in old.clock_delays.items()):
        return node
    a,b = node.bounds,trial.bounds
    if (b.max!=a.max or b.min.z<a.min.z or a.min.offset(dz=b.min.z-a.min.z)!=b.min
            or trial.unique_blocks>=node.unique_blocks):
        return node
    return replace(trial,packing=dict(trial.packing,rematched_input_tracks=len(moves)))


def fold_controls(ctx,root,ceiling,pattern):
    """Rebuild only internal groups. The outer port shelf reconnects next."""
    candidates = [c for c in root.children if not c.exposed_ports]
    if len(candidates)!=1 or root.cluster_id!=ctx.plan["root_cluster"]:
        raise PlacementError("input stack requires a separate logic subtree")
    core, = candidates
    cid = core.cluster_id
    top = ceiling-ctx.route_height(root.cluster_id)
    limit = top-ctx.route_height(cid)
    paired = tuple(_pair(ctx,c,limit) for c in core.children)
    children = trial_children(ctx,cid,tuple(group_wires.fold_wires(ctx,c) for c in paired))
    proposal = _tiers(ctx,cid,children,top)
    trial = middle_stacks._connect(ctx,cid,children,top,proposal,pattern.landing)
    if trial is None:
        raise PlacementError("input stack has no matched landing")
    compact = group_wires.fold_wires(ctx,finish_parent(trial),recursive=False)
    result = _rematch(ctx,compact)
    return replace(root,children=tuple(result if c is core else c for c in root.children))
