"""Motherboard-only approaches using the real height of every register bit."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from functools import partial
from .local_router import LocalTile

from ..model import Vec3
from .external_router import _Escape, _VolumeIndex, _escape_points, _climb_headroom, _wire_x, _wire_z
from .shell_columns import _reach
from .memory import SUPPORT


@dataclass(frozen=True)
class RegisterEscape(_Escape):
    """Run flat in X at terminal height before starting the X climb."""

    def foot(self, level):
        p = self.endpoint
        sign = 1 if self.branch_x > p.x else -1
        x = self.branch_x - sign * _reach(p, level)
        if (sign * (x - p.x) < 6 or self.escape_x is not None or self.wall_lead_z is not None
                or self.branch_direction != -1 or self.early_rise):
            raise ValueError("invalid register approach")
        return Vec3(x, p.y, self.escape_z)


    def bind(self, path):
        return partial(self._path, path)

    def _path(self, path, endpoint, escape_z, branch_x, branch_y, track_z, *, source, component,
              escape_x=None, wall_lead_z=None, branch_direction=-1, early_rise=False):
        """Preserve the ordinary upper turn and both repeater directions."""
        from .packed_parent_union import _axis_inventory, _endpoint_inventory
        if (endpoint != self.endpoint or escape_z != self.escape_z or branch_x != self.branch_x
                or escape_x is not None or wall_lead_z is not None or branch_direction != -1 or early_rise):
            raise ValueError("changed register route binding")
        foot = self.foot(branch_y)
        corner = Vec3(endpoint.x, endpoint.y, escape_z)
        if path is _endpoint_inventory:
            if corner != endpoint:
                yield from _axis_inventory(endpoint, corner, "z", source, component, include_end=False)
            yield from _axis_inventory(corner, foot, "x", source, component, include_end=False)
        else:
            if corner != endpoint:
                yield from _wire_z(endpoint, corner, signal_forward=source, component=component, include_end=False)
            yield from _wire_x(corner, foot, signal_forward=source, component=component, include_end=False)
        yield from path(foot, escape_z, branch_x, branch_y, track_z, source=source, component=component)


@dataclass
class RegisterShellTile(LocalTile):
    """Only the motherboard can have the additional flat pre-stair run."""

    long_bits: frozenset[int] = frozenset()

    def _endpoint_operations(self, net, endpoint, path):
        arm = self.escapes[endpoint.pos]
        if isinstance(arm, RegisterEscape):
            path = arm.bind(path)
        return super()._endpoint_operations(net, endpoint, path)

    def iter_routes(self):
        if not self.long_bits:
            yield from super().iter_routes()
            return
        from . import data_runs
        from .external_router import _trunk
        for net in self.physical.nets:
            taps = []
            quick = net.bit in self.long_bits
            for p in (net.source,*net.sinks):
                trunk,blocks = self._iter_endpoint_route(net,p)
                if quick:
                    blocks = data_runs.branch(blocks,self.escapes[p.pos],trunk.z,
                        net.bit in self.lower_bits,p==net.source,self.branch_y)
                taps.append(trunk)
                yield from blocks
            sinks = tuple(taps[1:])
            blocks = _trunk(taps[0],sinks,component=f"local-tile:net-{net.bit}")
            yield from data_runs.trunk(blocks,taps[0],sinks) if quick else blocks


class _BlockedStair(ValueError):
    """Only the final incline is obstructed. The two flat leads are clear."""


def _reserve(escape, level, pool, volumes, own):
    """Use the common electrical, solid, headroom and component reservations."""
    p, x, z = escape.endpoint, escape.branch_x, escape.escape_z
    foot = escape.foot(level)
    corner = Vec3(p.x,p.y,z)
    direction = 1 if x>p.x else -1
    guard = pool.blocked_wires
    # The first flat axis is the only stretch allowed within the owner.
    if z!=p.z:
        first,last = sorted((p.z + (1 if z>p.z else -1),z))
        if (pool.heads.intersects_z(p, first,last) or pool.placed.blocking_z(p,first,last)
                or volumes.blocking_z(p,first,last,own=own) or guard.nearby_z(p,first,last)):
            raise ValueError(f"register Z lead obstructed at {p}, target {z}")
    lo,hi = sorted((p.x if z!=p.z else p.x+direction,foot.x))
    if (pool.heads.intersects_x(corner,lo,hi) or pool.placed.blocking_x(corner,lo,hi)
            or volumes.blocking_x(corner,lo,hi,own=None if z!=p.z else own) or guard.nearby_x(corner,lo,hi)):
        raise ValueError(f"register X lead obstructed at {p} {corner} {foot}")
    path = _escape_points(foot,z,x,level)
    heads = _climb_headroom(path)
    if any(q in pool.reserved or q in pool.terminals for q in heads):
        raise _BlockedStair(f"register stair obstruction above {p} at {next(q for q in heads if q in pool.reserved or q in pool.terminals)} going to {x},{z}")
    for q in path:
        if (q in pool.heads or q in pool.placed or guard.nearby(q)
                or volumes.blocking(q,own=None,endpoint=p)
                or pool.placed.get(q.offset(dy=-1)) not in (None, SUPPORT)
                or (q.offset(dy=2) in heads and q.offset(dy=1) in pool.placed)):
            raise _BlockedStair(f"register stair obstruction at {q} from {p} to {x}, {z}")
    for index in (guard,pool.reserved):
        index.update_z(p, *sorted((p.z,z)))
        index.update_x(corner,lo,hi)
        index.update(path)
    pool.heads.update(heads)
    pool.branch_x.add(x)


def compact_register_prefixes(bank, level, pool, boxes, *, reuse=False):
    routed = bank.access_faces()
    access = routed
    if hasattr(bank, "lead_layout"):
        access = bank.lead_layout()
        if not reuse:
            pool.branch_x.update(bank.front_turn_gaps(pool, level))
    pins = set(access)
    center = bank.origin.x + 60
    volumes = _VolumeIndex(boxes)
    result = {}
    counts = Counter()
    for sign in (-1,1):
        side = [p for p in pins if (p.x<center)==(sign<0)]
        last = None
        for p in sorted(side,key=lambda p:(-p.y,-sign*p.x,p.z)):
            face, = access[p]
            if face == "east":
                z = p.z
            elif p.y == bank.origin.y-5:
                order = counts[sign,face,p.y]
                counts[sign,face,p.y]+=1
                z = (bank.bounds.max.z+40+2*order if face=="south" else bank.bounds.min.z-28-2*order)
            else:
                order = counts[sign,face,p.y]
                counts[sign,face,p.y]+=1
                z = (bank.bounds.max.z+8+3*order if face=="south" else bank.bounds.min.z-8-3*order-8*((p.y-bank.origin.y)%8==3)-16*((p.y-bank.origin.y)%8==5))
            if reuse and p not in routed:
                # Retain the pin order and inspection lane in Z. A tap
                # ending at its own lamp needs no private landing in X.
                continue
            x = p.x + sign*(_reach(p,level)+8)
            if last is not None:
                x=sign*max(sign*x,sign*last+2)
            while any(x+d in pool.branch_x for d in (-1,0,1)):
                x+=2*sign
            last = x
            if p not in routed:
                # Keep the register stair spacing without emitting a
                # wire for a contact served by its own readout.
                pool.branch_x.add(x)
                continue
            route = RegisterEscape(p,z,x)
            pool.blocked_wires.discard(p)
            try:
                # Reusing columns changes the space between stacked
                # stairs. A failed incline commits no reservations, so
                # slide its foot out to the next isolated landing.
                for attempt in range(128):
                    try:
                        _reserve(route,level,pool,volumes,bank.bounds)
                        break
                    except _BlockedStair:
                        if not reuse or attempt==127:
                            raise
                        x += 2*sign
                        while any(x+d in pool.branch_x for d in (-1,0,1)):
                            x += 2*sign
                        last = x
                        route = RegisterEscape(p,z,x)
            finally:
                pool.blocked_wires.add(p)
            result[p]=route
    return result
