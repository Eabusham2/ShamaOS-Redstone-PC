"""Fit the GPU queue and its private leads above the VRAM cells.

The storage bodies, low memory buses and upward connections are checked
separately. Only the horizontal bus planes may pass through the queue
approaches, and only at explicitly cleared crossings.
"""
from __future__ import annotations

from dataclasses import replace

from ..model import Box,Vec3
from .command_banks import command_stack
from .contours import isolated,padded
from .external_router import _escape_points, _plan_escapes
from .shell_columns import _reach


def _points(edge,level):
    return _escape_points(edge.endpoint,edge.escape_z,edge.branch_x,level,edge.escape_x)


def _inside(p,box):
    return (box.min.x<=p.x<=box.max.x and box.min.y<=p.y<=box.max.y
            and box.min.z<=p.z<=box.max.z)


def placed_exits(banks,gate,level,limits):
    from ..bounded_system import merge_interfaces
    face = merge_interfaces(*(b.routing_interfaces() for b in banks))
    # Near the GPU, climb towards the memory and turn back to the
    # processor above it. A deeper bank can use ordinary north stairs.
    narrow = min(b.bounds.min.z for b in banks)-gate.max.z <= 180
    folded = frozenset(p for p in face.access if narrow or p.z-_reach(p,level)<=gate.max.z+4)
    routes = _plan_escapes(face.access,level,face.obstacles,access=face.access,
                           endpoint_bounds=face.endpoint_bounds,minimum_y=face.minimum_y,
                           obstacle_bounds=(*face.obstacle_bounds,gate),
                           reserved_branch_x=range(limits[0],limits[1]+1),folded=folded)
    if len(routes)!=292 or any(edge.escape_x is None for edge in routes.values()):
        raise ValueError("incomplete graphics stack connector")
    return routes,folded


def clear_socket(parts,offset,limits,low,high,links,lower,upper):
    """Prove a free volume above the arrays, excluding the checked bus planes."""
    gate = parts["u_gpu"].translated(offset).bounds
    banks = [b.translated(offset) for b in command_stack(parts)]
    if any(b.bounds.max.y>low-5 for b in banks):
        raise ValueError("queue cell enters the low bus planes")
    climbs,folded = placed_exits(banks,gate,high,limits)
    points = [p for b in banks for p in (b.bounds.min,b.bounds.max)]
    for edge in climbs.values():
        points.extend(_points(edge,high))
    zone = Box(Vec3(*(min(getattr(p,k) for p in points) for k in "xyz")),
               Vec3(*(max(getattr(p,k) for p in points) for k in "xyz")))
    if not isolated((zone,),links.obstacle_bounds):
        raise ValueError("the GPU command slot overlaps a memory circuit")
    shell = padded(zone)
    for edges,height in ((lower,low),(upper,high)):
        for edge in edges.values():
            # A prefix travels only along these two horizontal axes.
            p = edge.endpoint
            if (min(p.z,edge.escape_z)-6>shell.max.z or max(p.z,edge.escape_z)+6<shell.min.z):
                continue
            if any(_inside(q,shell) for q in _points(edge,height)):
                raise ValueError("a memory incline enters the GPU command slot")
    return climbs,folded


def move_exit(edge,delta):
    return replace(edge,endpoint=edge.endpoint.offset(delta.x,0,delta.z),
                   branch_x=edge.branch_x+delta.x,escape_z=edge.escape_z+delta.z,
                   escape_x=edge.escape_x+delta.x if edge.escape_x is not None else None)


def reserve_socket(links,folded,pool,high,owners,volumes):
    """Repeat the exact bank rises against every motherboard obstacle."""
    expected = {e.endpoint:e for e in links}
    faces = {p:("edge-east" if e.escape_x>p.x else "edge-west",) for p,e in expected.items()}
    replay = _plan_escapes(faces,high,access=faces,reservations=pool,endpoint_bounds=owners,
                           obstacle_bounds=volumes,folded=folded,minimum_y=-60)
    if replay!=expected:
        raise ValueError("graphics wires changed after lower plane matching")
    return replay
