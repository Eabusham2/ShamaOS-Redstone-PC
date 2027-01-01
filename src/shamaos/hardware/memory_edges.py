"""Route staggered two-block side exits for the five-column storage row."""
from __future__ import annotations

from copy import copy

from .external_router import _plan_escapes
from .shell_columns import _reach


def side_exits(leaves, level, fold_limit, *, access, reservations, endpoint_bounds, **kwargs):
    """Reserve actual contacts and keep the 90-degree bends of folded leads.

    On the side wall the X stair lanes are parallel and the Z columns
    need a single intervening air column. First fit all ordinary read
    controls with their usual wider margin. A folded side lead needs
    three additional blocks at its turn before the final branch.
    """
    side = {p for p in leaves if access[p] in (("edge-east",),("edge-west",))}
    if not side or not side <= endpoint_bounds.keys():
        raise ValueError("expected physical memory edges")
    paths = _plan_escapes(leaves-side,level,access=access,reservations=reservations,
                          endpoint_bounds=endpoint_bounds,**kwargs)
    folded = {p for p in side if p.z+_reach(p,level)<fold_limit}
    faces,columns,runs = {},{},{}
    for sign,heading in ((1,"east"),(-1,"west")):
        pins = [p for p in side if access[p]==("edge-"+heading,)]
        if not pins:
            continue
        edge = max((endpoint_bounds[p].max.x if sign>0 else -endpoint_bounds[p].min.x) for p in pins)
        for p in sorted(pins,key=lambda point:(-point.y,point.z,point.x)):
            bend = 3 if p in folded else 0
            edge = max(edge+2,sign*p.x+6+bend)
            while any(sign*edge+i in reservations.branch_x for i in range(-2,3)):
                edge += 2
            columns[p] = sign*edge
            runs[p] = abs(columns[p]-p.x)-bend
            faces[p] = (heading,)
    # An exclusive, preassigned column is checked separately from the
    # router's ordinary three-block allocator. All actual block, dust,
    # incline, endpoint and headroom indices remain shared across pins.
    used = reservations.branch_x
    view = copy(reservations)
    for p in sorted(side,key=lambda q:(-q.y,q.x,q.z)):
        x = columns[p]
        if any(x+i in used for i in range(-1,2)):
            raise ValueError("storage side columns touch")
        view.branch_x = set()
        route = _plan_escapes((p,),level,access=faces,endpoint_bounds=endpoint_bounds,
                              reservations=view,branch_columns=columns,delivery_runs=runs,
                              folded=folded,**kwargs)
        if view.branch_x!={x} or route[p].branch_x!=x:
            raise ValueError("memory edge moved to an unreserved column")
        paths.update(route)
        used.add(x)
    return paths
