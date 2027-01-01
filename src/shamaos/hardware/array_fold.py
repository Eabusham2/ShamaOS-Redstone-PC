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


# These placements reuse the existing interface height. Their middle
# connections and rematched clock tree require a separate route comparison.
MIDDLE_PATTERNS = {
    "u_cpu": replace(PATTERNS["u_cpu"], gap=96, landing=160),
    "u_gpu": replace(PATTERNS["u_gpu"], landing=156),
    "u_input": replace(PATTERNS["u_input"], columns=2, landing=258),
    "u_input_capture": replace(PATTERNS["u_input_capture"], columns=2, landing=132),
}

# The display and registered connecting logic each require their own
# bank and contact layout. A generic four-way array cannot drive them.
MIDDLE_ONLY = frozenset({"u_display_bridge","u_shell_logic"})
FOLDABLE = frozenset(PATTERNS) | MIDDLE_ONLY
REFITTABLE = frozenset(MIDDLE_PATTERNS) | MIDDLE_ONLY


def valid_folds(folded, middle, pin_arrays=(), processor_rows=(), interior_rows=()):
    folded, middle, pins = set(folded), set(middle), set(pin_arrays)
    return (folded <= FOLDABLE and middle <= folded and middle <= REFITTABLE
            and set(interior_rows) <= set(processor_rows) <= pins <= middle and pins <= {"u_cpu", "u_gpu"}
            and not (folded - middle) & MIDDLE_ONLY)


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


def fold_array(ctx,root,ceiling,pattern, *, middle=False, align_top=False):
    """Fold the logic body before repositioning the unchanged port groups."""
    children = [c for c in root.children if not c.exposed_ports]
    if len(children)!=1 or root.cluster_id!=ctx.plan["root_cluster"]:
        raise PlacementError("array needs one internal logic group")
    core, = children
    cid = core.cluster_id
    height = ceiling - ctx.route_height(root.cluster_id)
    if middle:
        from .middle_stacks import middle_stacks
        bodies = middle_stacks(ctx,core,height)
    else:
        bodies = core.children
    circuits = tuple(fold_wires(ctx,c) for c in bodies)
    group = {c.cluster_id:c for c in trial_children(ctx,cid,circuits)}
    packed,score = _order(ctx,cid,group,height,pattern)
    if align_top:
        # Keep the fitted X/Z order. Shorter circuits use the space above
        # their own stack and reach the same ceiling as the tallest child.
        high = max(c.bounds.max.y for c in packed)
        packed = tuple(c.translated(Vec3(0,high-c.bounds.max.y,0)) for c in packed)
    info = dict(horizontal_layout="folded-array", row_gap=pattern.gap,
                horizontal_columns=pattern.columns, estimated_trunk_span=score[1],
                child_order=[c.cluster_id for c in packed], export_apron=pattern.landing)
    trial = facade._connect_attempt(ctx,cid,packed,height,info,pattern.landing,dense="levels")
    if trial.bounds.max.z != max(c.bounds.max.z for c in packed)+pattern.landing:
        raise PlacementError("folded array has a buried landing")
    facade._match_subtree(ctx,trial)
    result = fold_wires(ctx,finish_parent(trial),recursive=False)
    return replace(root,children=tuple(result if c is core else c for c in root.children))
