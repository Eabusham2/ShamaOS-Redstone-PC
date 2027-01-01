"""Fit the GPU queue and its private leads above the VRAM cells.

The storage bodies, low memory buses and upward connections are checked
separately. Only the horizontal bus planes may pass through the queue
approaches, and only at explicitly cleared crossings.
"""
from __future__ import annotations

from collections import defaultdict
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


def _socket_bands(banks,climbs,high):
    """Keep the queue bodies and rising wires separate from the space under them.

    A flat box around the entire climb reserves the air under its high
    end all the way to the floor. Flash can stand in that space. Include
    every stair tread, its support and the block over its lower step
    before applying the normal two-block electrical clearance.
    """
    rows = {}
    for edge in climbs:
        for p in _points(edge,high):
            band = p.y//8
            if band not in rows:
                rows[band] = [p.x,p.x,p.z,p.z]
            else:
                row = rows[band]
                row[0],row[1] = min(row[0],p.x),max(row[1],p.x)
                row[2],row[3] = min(row[2],p.z),max(row[3],p.z)
    return (*(b.bounds for b in banks),
            *(Box(Vec3(left,8*k-1,back),Vec3(right,8*k+8,front))
              for k,(left,right,back,front) in sorted(rows.items())))


def _check_socket(zones,obstacles,lower,upper,low,high):
    if not isolated(zones,obstacles):
        raise ValueError("the GPU command slot overlaps a memory circuit")
    rows = defaultdict(list)
    for zone in zones:
        shell = padded(zone)
        for y in range(shell.min.y,shell.max.y+1):
            rows[y].append(shell)
    back = min(b.min.z for b in zones)-2
    front = max(b.max.z for b in zones)+2
    for edges,height in ((lower,low),(upper,high)):
        for edge in edges:
            # The last stair section can extend six steps beyond escape_z.
            z = edge.endpoint.z
            if min(z,edge.escape_z)-6>front or max(z,edge.escape_z)+6<back:
                continue
            if any(_inside(p,b) for p in _points(edge,height) for b in rows.get(p.y,())):
                raise ValueError("a memory incline enters the GPU command slot")


def clear_socket(parts,offset,limits,low,high,links,lower,upper):
    """Prove a free volume above the arrays, excluding the checked bus planes."""
    gate = parts["u_gpu"].translated(offset).bounds
    banks = [b.translated(offset) for b in command_stack(parts)]
    if any(b.bounds.max.y>low-5 for b in banks):
        raise ValueError("queue cell enters the low bus planes")
    climbs,folded = placed_exits(banks,gate,high,limits)
    zones = _socket_bands(banks,climbs.values(),high)
    _check_socket(zones,links.obstacle_bounds,lower.values(),upper.values(),low,high)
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
