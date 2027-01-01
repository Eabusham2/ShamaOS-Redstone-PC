"""Derive a stepped external keepout for an elevated south connector."""
from ..model import Box, Vec3


def forward_level(routes,front,pin_y):
    """Bound the low parts of X leads and their complete rising Z stairs."""
    if not routes.bounds or max(routes.track_zs)+5>front:
        raise ValueError("a trunk turn reached the front of the connector")
    height=None
    for p,e in routes.escapes.items():
        if e.endpoint!=p or p.z>front or e.escape_z+max(0,6*e.branch_direction)>front:
            raise ValueError("a high motherboard branch crosses the front connector")
        if e.wall_lead_z is None or e.wall_lead_z<=front:
            continue
        if e.escape_x is not None or e.early_rise or e.branch_direction!=-1:
            raise ValueError("unexpected return across the front connector")
        # Northbound stairs gain at most one Y level for each Z step.
        # Include an extra block over each lower tread for dust headroom.
        limit = p.y + (e.wall_lead_z-front) + 1
        height=limit if height is None else max(height,limit)
    if height is None or height+4>=pin_y:
        raise ValueError("front wire lacks enough clearance below the connector")
    return height


def volumes(logic,bounds,front,pin_y):
    shell = logic.shell
    if (any(part.bounds.max.z>front for _,part in logic.partitions)
            or any(p.pos.z>front for p in shell.physical._iter_local_placements("south-deck"))):
        raise ValueError("a component projects beyond the connector")
    level = forward_level(shell.wiring.routes,front,pin_y)
    if not bounds.min.z<front<bounds.max.z or not bounds.min.y<=level<bounds.max.y:
        raise ValueError("mismatched connector envelope")
    a,b = bounds.min,bounds.max
    return Box(a,Vec3(b.x,b.y,front)),Box(Vec3(a.x,a.y,front+1),Vec3(b.x,level,b.z))
