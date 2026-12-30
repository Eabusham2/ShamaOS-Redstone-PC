"""Fold the four subcircuits with the shortest total span of contacting pins.

This pass operates on a private, freshly reopened placement. Its parent
connectors are replaced later. Finish only after routing and clock-matching
all graph domains, including banks with more than one prefix allocation.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from itertools import permutations

from ..model import Vec3
from . import bounded_facade as facade
from .deferred_translation import finish_parent, trial_children
from .group_wires import fold_wires
from .logic_compaction import _contacts, _positions, _score
from .partition_placement import PlacementError


@dataclass(frozen=True)
class Pattern:
    columns: int
    gap: int
    landing: int
    front: int
    apron: int


# These dimensions are approach clearances, in blocks, for the candidate
# circuits. The actual rank uses current widths, heights and pin positions.
# No candidate can replace any previous layout on these numbers alone.
PATTERNS = {
    "u_cpu": Pattern(2, 70, 104, 40, 64),
    "u_gpu": Pattern(2, 72, 104, 32, 36),
    "u_input": Pattern(4, 0, 88, 36, 56),
    "u_input_capture": Pattern(4, 0, 60, 22, 28),
}


def _order(ctx, cid, parts, ceiling, pattern):
    shapes = {key:c.bounds.size for key,c in parts.items()}
    links = _contacts(ctx,cid,parts)
    if not links or len(parts)!=4:
        raise PlacementError("array packing requires four groups with front terminals")
    capacity = ceiling - ctx.minimum_y - ctx.route_height(cid) + 1
    choices = []
    for order in permutations(parts):
        rows = tuple(tuple((k,) for k in order[i:i+pattern.columns])
                     for i in range(0,len(order),pattern.columns))
        positions = _positions(rows,shapes,pattern.gap,capacity)
        if positions is not None:
            score = _score(positions,shapes,links,rise_offset=4)
            choices.append((score,positions))
    if not choices:
        raise PlacementError("no legal height for folded circuit")
    score,positions = min(choices,key=lambda entry:entry[0])
    moves = []
    for k,p in positions.items():
        child = parts[k]
        base = child.bounds.min
        moves.append(child.translated(Vec3(p.x-base.x,ctx.minimum_y+p.y-base.y,p.z-base.z)))
    return tuple(moves),score


def fold_array(ctx,root,ceiling,pattern):
    """Fold the logic body before repositioning the unchanged port groups."""
    children = [c for c in root.children if not c.exposed_ports]
    if len(children)!=1 or root.cluster_id!=ctx.plan["root_cluster"]:
        raise PlacementError("array needs one internal logic group")
    core, = children
    cid = core.cluster_id
    height = ceiling - ctx.route_height(root.cluster_id)
    circuits = tuple(fold_wires(ctx,c) for c in core.children)
    group = {c.cluster_id:c for c in trial_children(ctx,cid,circuits)}
    packed,score = _order(ctx,cid,group,height,pattern)
    info = dict(horizontal_layout="folded-array", row_gap=pattern.gap,
                horizontal_columns=pattern.columns, estimated_trunk_span=score[1],
                child_order=[c.cluster_id for c in packed], export_apron=pattern.landing)
    trial = facade._connect_attempt(ctx,cid,packed,height,info,pattern.landing,dense="levels")
    if trial.bounds.max.z != max(c.bounds.max.z for c in packed)+pattern.landing:
        raise PlacementError("folded array has a buried landing")
    facade._match_subtree(ctx,trial)
    result = fold_wires(ctx,finish_parent(trial),recursive=False)
    return replace(root,children=tuple(result if c is core else c for c in root.children))
