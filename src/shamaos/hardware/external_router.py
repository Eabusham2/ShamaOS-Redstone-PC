from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Iterator, Mapping

from ..model import Box, Placement, Vec3
from .memory import DUST, SUPPORT, repeater
from .routing import _build_stair_points, iter_stair


@dataclass(frozen=True)
class ExternalNet:
    name: str
    source: Vec3
    sinks: tuple[Vec3, ...]
    # In wired-OR mode `source` is the central receiving terminal and `sinks`
    # are independently isolated leaf drivers. All route flow is reversed.
    wired_or: bool = False


@dataclass(frozen=True)
class _Escape:
    endpoint: Vec3
    escape_z: int
    branch_x: int
    escape_x: int | None = None
    wall_lead_z: int | None = None
    branch_direction: int = -1
    # Keep the recorded shape of ordinary external and macro routes.
    early_rise = False


@dataclass(frozen=True)
class _GateEscape(_Escape):
    """A local gate turn with two of its rising steps on the Z approach."""
    early_rise: bool = True


def _corner_stair(endpoint, landing):
    """Climb twice on Z before turning toward the branch column.

    The first wire beside a parallel gate pin is now two blocks higher.
    The two inclines and the corner share a single strength budget.
    """
    if (abs(landing.z-endpoint.z) < 6 or landing.y-endpoint.y < 2
            or abs(landing.x-endpoint.x) < 2):
        raise ValueError("insufficient approach for a rising gate turn")
    dz = 1 if landing.z > endpoint.z else -1
    bottom = Vec3(endpoint.x, endpoint.y, landing.z-2*dz)
    turn = bottom.offset(dy=2, dz=2*dz)
    return [bottom, bottom.offset(dy=1, dz=dz), *_build_stair_points(turn, landing, axis="x")]


def _gate_turn(points, forward, component):
    """Emit exactly the same geometry for a direct render and a packed tile."""
    from .routing import _repeater_indices, _wire_for_point

    # The first two steps climb, so only the straight X segment
    # can hold a repeater. Either end has a diode one position away.
    refresh = _repeater_indices(points, signal_forward=forward)
    facing = "east" if (points[-1].x > points[0].x) == forward else "west"
    for j, p in enumerate(points):
        yield Placement(p.offset(dy=-1), SUPPORT, component)
        yield Placement(p, repeater(facing) if j in refresh else _wire_for_point(points,j), component)


def _escape_points(endpoint: Vec3, escape_z: int, branch_x: int, branch_y: int, escape_x: int | None = None, wall_lead_z: int | None = None, branch_direction: int = -1, *, omit_middle=False, early_rise=False) -> list[Vec3]:
    """Geometry shared by input/output routes; only diode flow differs."""
    landing=Vec3(branch_x,branch_y-4,escape_z)
    plateau=landing.offset(dz=branch_direction*2)
    high=Vec3(branch_x,branch_y,escape_z+branch_direction*6)
    if early_rise:
        turn = _corner_stair(endpoint, landing)
        step = 1 if escape_z > endpoint.z else -1
        prefix = [endpoint.offset(dz=i) for i in range(0, turn[0].z-endpoint.z, step)] + turn
    elif wall_lead_z is not None:
        corner=Vec3(branch_x,endpoint.y,wall_lead_z)
        direction=1 if wall_lead_z >= endpoint.z else -1
        across = 1 if branch_x >= endpoint.x else -1
        xs = range(endpoint.x+across,branch_x+across,across)
        if omit_middle:
            xs = (*xs[:6],*xs[-7:])
        prefix=([endpoint.offset(dz=z) for z in range(0,wall_lead_z-endpoint.z+direction,direction)]
                + [Vec3(x,endpoint.y,wall_lead_z) for x in xs]
                + _build_stair_points(corner,landing,axis="z")[1:])
    elif escape_x is None:
        local=Vec3(endpoint.x,endpoint.y,escape_z)
        direction=1 if escape_z >= endpoint.z else -1
        ramp = landing
        tail = []
        if omit_middle:
            # _plan_escapes has checked and reserved the flat top interval
            # using occupancy masks. Keep both turns and the entire climb.
            steps = abs(landing.y-endpoint.y)
            run = steps + 2*max(0,(steps-1)//10)
            sign = 1 if landing.x >= endpoint.x else -1
            ramp = Vec3(endpoint.x+sign*(run+6), landing.y, escape_z)
            tail = [landing.offset(dx=-sign*i) for i in range(6,-1,-1)]
        prefix=([endpoint.offset(dz=z) for z in range(0,escape_z-endpoint.z+direction,direction)]
                + _build_stair_points(local,ramp,axis="x") + tail)
    else:
        local=Vec3(escape_x,endpoint.y,endpoint.z)
        corner=Vec3(escape_x,branch_y-4,escape_z)
        outward=1 if escape_x >= endpoint.x else -1
        across=1 if branch_x >= escape_x else -1
        prefix=([Vec3(x,endpoint.y,endpoint.z) for x in range(endpoint.x,escape_x+outward,outward)]
                + _build_stair_points(local,corner,axis="z")
                + [Vec3(x,corner.y,corner.z) for x in range(escape_x,branch_x+across,across)])
    return (
        prefix
        + [landing.offset(dz=branch_direction),plateau]
        + _build_stair_points(plateau,high,axis="z")
    )


def _nearby_wire_points(p: Vec3):
    for dx,dz in ((0,0),(-1,0),(1,0),(0,-1),(0,1)):
        for dy in range(-1,2):
            yield p.offset(dx,dy,dz)


def _climb_headroom(points: list[Vec3]) -> set[Vec3]:
    # These positions must not become another wire: its support would cover
    # the lower stair point and prevent dust from climbing. Flat wires can
    # share X/Z at two-block vertical pitch when their climbs are separated.
    heads=set()
    for a,b in zip(points,points[1:]):
        if abs(a.y-b.y) == 1 and abs(a.x-b.x)+abs(a.z-b.z) == 1:
            heads.add((a if a.y < b.y else b).offset(dy=2))
    return heads


_LONG_FLAT_RUN = 256
_Z_COLUMN = sum(1 << (z * 32) for z in range(32))


def _z_masks(point: Vec3, lo: int, hi: int):
    """Yield exact _PointMask entries for an inclusive Z interval at fixed X/Y."""
    cx, y = point.x >> 5, point.y
    column = _Z_COLUMN << (point.x & 31)
    first, last = lo >> 5, hi >> 5
    for cz in range(first, last + 1):
        mask = column
        if cz == first:
            mask &= -1 << ((lo & 31) * 32)
        if cz == last:
            mask &= (1 << (((hi & 31) + 1) * 32)) - 1
        yield (cx, cz, y), mask


def _x_masks(point: Vec3, lo: int, hi: int):
    """Yield the same sparse occupancy entries along X, including negative X."""
    cz, shift = point.z >> 5, (point.z & 31)*32
    first, last = lo >> 5, hi >> 5
    for cx in range(first,last+1):
        a = (lo & 31) if cx == first else 0
        b = (hi & 31) if cx == last else 31
        yield (cx,cz,point.y), ((1 << (b-a+1))-1) << (shift+a)


class _PointMask:
    """Exact sparse 32 by 32 occupancy planes, including negative coordinates."""

    def __init__(self, points=()):
        self.planes = {}
        for point in points:
            self.add(point)

    @staticmethod
    def _entry(point):
        return (point.x >> 5, point.z >> 5, point.y), 1 << (((point.z & 31) << 5) | (point.x & 31))

    def __contains__(self, point):
        key, mask = self._entry(point)
        return bool(self.planes.get(key, 0) & mask)

    def add(self, point):
        key, mask = self._entry(point)
        self.planes[key] = self.planes.get(key, 0) | mask

    def update(self, points):
        for point in points:
            self.add(point)

    def update_z(self, point, lo, hi):
        for key, mask in _z_masks(point, lo, hi):
            self.planes[key] = self.planes.get(key, 0) | mask

    def intersects_z(self, point, lo, hi):
        return any(self.planes.get(key, 0) & mask for key, mask in _z_masks(point, lo, hi))

    def update_x(self, point, lo, hi):
        for key, mask in _x_masks(point,lo,hi):
            self.planes[key] = self.planes.get(key,0) | mask

    def intersects_x(self, point, lo, hi):
        return any(self.planes.get(key,0) & mask for key,mask in _x_masks(point,lo,hi))

    def discard(self, point):
        key, mask = self._entry(point)
        self.planes[key] = self.planes.get(key, 0) & ~mask


class _WireColumns(_PointMask):
    """Query the same exact electrical halo without a Python object per wire."""

    def nearby_x(self, point, lo, hi):
        for dz in (0,-1,1):
            extra = int(dz==0)
            for (cx,cz,y),mask in _x_masks(point.offset(dz=dz),lo-extra,hi+extra):
                if (self.planes.get((cx,cz,y-1),0) | self.planes.get((cx,cz,y),0)
                        | self.planes.get((cx,cz,y+1),0)) & mask:
                    return True
        return False

    def nearby_z(self, point, lo, hi):
        # Z neighbors extend the center column only. Including the diagonals
        # at either end would incorrectly block independent wires.
        for dx in (0, -1, 1):
            extra = 1 if dx == 0 else 0
            for (cx, cz, y), mask in _z_masks(point.offset(dx=dx), lo-extra, hi+extra):
                if (self.planes.get((cx, cz, y-1), 0) | self.planes.get((cx, cz, y), 0)
                        | self.planes.get((cx, cz, y+1), 0)) & mask:
                    return True
        return False

    def nearby(self, point):
        x, z, y = point.x, point.z, point.y
        cx, cz, ix, iz = x >> 5, z >> 5, x & 31, z & 31
        point_mask = 1 << ((iz << 5) | ix)
        mask = point_mask
        if ix: mask |= point_mask >> 1
        if ix < 31: mask |= point_mask << 1
        if iz: mask |= point_mask >> 32
        if iz < 31: mask |= point_mask << 32
        for cy in (y-1, y, y+1):
            if self.planes.get((cx, cz, cy), 0) & mask:
                return True
            if ix == 0 and self.planes.get((cx-1, cz, cy), 0) & (point_mask << 31):
                return True
            if ix == 31 and self.planes.get((cx+1, cz, cy), 0) & (point_mask >> 31):
                return True
            if iz == 0 and self.planes.get((cx, cz-1, cy), 0) & (point_mask << 992):
                return True
            if iz == 31 and self.planes.get((cx, cz+1, cy), 0) & (point_mask >> 992):
                return True
        return False


class _StateIndex:
    """Preserve literal obstacle block states in sparse occupancy masks."""

    def __init__(self, placements=()):
        self.states = {}
        for placement in placements:
            self.add(placement.pos, placement.block)

    def add(self, point, state):
        key, mask = _PointMask._entry(point)
        states = self.states.setdefault(key, {})
        for previous in states:
            states[previous] &= ~mask
        states[state] = states.get(state, 0) | mask

    def get(self, point):
        key, mask = _PointMask._entry(point)
        return next((state for state, occupied in self.states.get(key, {}).items() if occupied & mask), None)

    def __contains__(self, point):
        return self.get(point) is not None

    def blocking_z(self, point, lo, hi):
        return self._blocked(_z_masks(point,lo,hi))

    def blocking_x(self, point, lo, hi):
        return self._blocked(_x_masks(point,lo,hi))

    def _blocked(self, masks):
        for key, mask in masks:
            same = self.states.get(key)
            if same and any(bits & mask and state is not None for state, bits in same.items()):
                return True
            cx, cz, y = key
            below = self.states.get((cx, cz, y-1))
            if below and any(bits & mask and state is not None and state != SUPPORT
                             for state, bits in below.items()):
                return True
        return False


class _PrefixReservations:
    def __init__(self, points, obstacles):
        self.terminals = set(points)
        self.placed = _StateIndex()
        self.blocked_wires = _WireColumns(self.terminals)
        for placement in obstacles:
            self.placed.add(placement.pos, placement.block)
            if placement.block != SUPPORT:
                self.blocked_wires.add(placement.pos)
        self.reserved = _PointMask()
        self.heads = _PointMask()
        self.branch_x = set()


class _VolumeIndex:
    """Index keepouts with at most four X/Z bucket entries per physical envelope."""

    def __init__(self, boxes: Iterable[Box]):
        self.levels = {}
        for box in boxes:
            # Include the electrical halo. Even the longest component covers
            # at most two buckets along either axis at its chosen scale.
            span = max(box.max.x - box.min.x, box.max.z - box.min.z) + 3
            shift = max(7, (span - 1).bit_length())
            buckets = self.levels.setdefault(shift, {})
            for x in range((box.min.x - 1) >> shift, ((box.max.x + 1) >> shift) + 1):
                for z in range((box.min.z - 1) >> shift, ((box.max.z + 1) >> shift) + 1):
                    buckets.setdefault((x, z), []).append(box)

    def blocking_x(self, point: Vec3, lo: int, hi: int, *, own: Box | None) -> bool:
        for shift,buckets in self.levels.items():
            cz = point.z >> shift
            for cx in range(lo >> shift,(hi >> shift)+1):
                for box in buckets.get((cx,cz),()):
                    if (box.min.z-1 <= point.z <= box.max.z+1
                            and box.min.y-1 <= point.y <= box.max.y+2
                            and box.min.x-1 <= hi and box.max.x+1 >= lo and box != own):
                        return True
        return False

    def blocking_z(self, endpoint: Vec3, lo: int, hi: int, *, own: Box | None) -> bool:
        # Every point has the endpoint's X/Y, so the entire interval is
        # eligible for the same own-envelope exemption as blocking().
        for shift, buckets in self.levels.items():
            cx = endpoint.x >> shift
            for cz in range(lo >> shift, (hi >> shift) + 1):
                for box in buckets.get((cx, cz), ()):
                    if (box.min.x-1 <= endpoint.x <= box.max.x+1
                            and box.min.y-1 <= endpoint.y <= box.max.y+2
                            and box.min.z-1 <= hi and box.max.z+1 >= lo
                            and box != own):
                        return True
        return False

    def blocking(self, point: Vec3, *, own: Box | None, endpoint: Vec3,
                 flat_leg_z: int | None = None) -> bool:
        for shift, buckets in self.levels.items():
            for box in buckets.get((point.x >> shift, point.z >> shift), ()):
                if not (box.min.x-1 <= point.x <= box.max.x+1
                        and box.min.z-1 <= point.z <= box.max.z+1
                        and box.min.y-1 <= point.y <= box.max.y+2):
                    continue
                # Only the declared terminal's flat access leg may enter its
                # native component envelope. Its stair must rise outside it.
                if box == own and point.y == endpoint.y and (
                    (point.x == endpoint.x) or (point.z == endpoint.z)
                    or (flat_leg_z is not None and point.z == flat_leg_z)
                ):
                    continue
                return True
        return False


def folded_memory_stairs(access, branch_y, south_face):
    """Turn only the bank-edge climbs that would enter the logic behind them."""
    folded = set()
    for p,modes in access.items():
        if modes not in (("edge-east",), ("edge-west",)):
            continue
        rise = abs(branch_y-4-p.y)
        landing = p.z-rise-2*max(0,(rise-1)//10)
        if landing < south_face+8:
            folded.add(p)
    return frozenset(folded)


def _edge_approaches(points, access, bounds, taken, fixed, runs, folded=()):
    """Give transverse storage buses successive X exits beyond their edge.

    Higher pins get the inner lanes so lower leads can pass beneath them.
    A folded stair rises south alongside the bank and turns across X before
    returning north four blocks above the landing. Its branch still gets
    a private X column. The joint planner checks the entire lower path.
    """
    faces, columns, distances = {}, {}, {}
    for direction, sign in (("east", 1), ("west", -1)):
        row = [p for p in points if access[p] == (f"edge-{direction}",)]
        if not row:
            continue
        edge = max((bounds[p].max.x if sign == 1 else -bounds[p].min.x) for p in row)
        for p in sorted(row, key=lambda p: (-p.y, p.z, p.x)):
            faces[p] = (direction,)
            bend = 3 if p in folded else 0
            edge = max(edge + 3, sign*p.x + 6 + bend)
            if fixed is None:
                while any(sign*edge + d in taken for d in range(-2, 3)):
                    edge += 3
                x = sign*edge
            else:
                x = fixed[p]
                if sign*(x-p.x) < 6:
                    raise ValueError("memory branch points into its bank")
            columns[p] = x
            distances[p] = max(abs(x-p.x)-bend, (runs or {}).get(p, 0))
    return faces, columns, distances


def _plan_escapes(
    points: Iterable[Vec3], branch_y: int, obstacles: Iterable[Placement] = (), *,
    access: Mapping[Vec3,tuple[str,...]] | None = None,
    minimum_y: int = -64,
    maximum_y: int = 319,
    endpoint_bounds: Mapping[Vec3,Box] | None = None,
    obstacle_bounds: Iterable[Box] = (),
    track_targets: Mapping[Vec3,int] | None = None,
    transition_run: int = 4,
    reserved_branch_x: Iterable[int] = (),
    north_lane_limit: int = 128,
    reservations: _PrefixReservations | None = None,
    branch_columns: Mapping[Vec3,int] | None = None,
    delivery_runs: Mapping[Vec3,int] | None = None,
    compact_faces: bool = False,
    half_pitch: bool = False,
    close_columns: bool = False,
    outward_first: bool = False,
    folded=frozenset(),
) -> dict[Vec3,_Escape]:
    if isinstance(north_lane_limit,bool) or not isinstance(north_lane_limit,int) or north_lane_limit<1:
        raise ValueError("North escape search budget must be a positive integer")
    if close_columns and (branch_columns is None or not half_pitch or reserved_branch_x
                          or folded or delivery_runs or track_targets):
        raise ValueError("close columns require a local bank with dedicated landings")
    # Local parallel legs run in Z with one clear X between them.
    # The X climbs still pass the full block, neighbor and headroom
    # checks. Exterior routes retain the wider pitch.
    neighbors = range(-1, 2) if close_columns else range(-2, 3)
    # Upper terminals escape first. A lower stair can then pass behind their
    # short escape legs instead of cutting through a higher pin's future leg.
    is_wall=lambda p:(access or {}).get(p) in (("wall-south",),("wall-north",))
    def approach(p):
        east = (is_wall(p) or outward_first) and (branch_columns is None or branch_columns[p] >= p.x)
        return -p.y,-p.x if east else p.x,p.z
    points=sorted(set(points),key=approach)
    reservations = reservations or _PrefixReservations(points, obstacles)
    terminals, placed = reservations.terminals, reservations.placed
    blocked_wires = reservations.blocked_wires
    reserved, reserved_heads = reservations.reserved, reservations.heads
    # Bounded sibling domains can share the same routing planes while retaining
    # separate net/track budgets. Their already emitted columns remain reserved;
    # callers also supply their literal blocks as obstacles below.
    used_branch_x = reservations.branch_x
    used_branch_x.update(reserved_branch_x)
    result={}
    edge = [p for p in points if access and access.get(p) in (("edge-east",), ("edge-west",))]
    if edge:
        if not endpoint_bounds or any(p not in endpoint_bounds for p in edge):
            raise ValueError("memory bus exits require a physical bank envelope")
        obstacle_bounds = tuple(obstacle_bounds)
        # The read-enable gap is fixed, even with enough room to leave
        # every side stair unfolded. Reserve these narrow exits first,
        # then let the longer east/west leads move around them.
        owners = {endpoint_bounds[p] for p in edge}
        reads = [p for p in points if access.get(p) == ("north",)
                 and endpoint_bounds.get(p) in owners]
        result.update(_plan_escapes(reads,branch_y,access=access,minimum_y=minimum_y,
            maximum_y=maximum_y,endpoint_bounds=endpoint_bounds,obstacle_bounds=obstacle_bounds,
            track_targets=track_targets,transition_run=transition_run,north_lane_limit=north_lane_limit,
            reservations=reservations,branch_columns=branch_columns,delivery_runs=delivery_runs))
        faces, columns, runs = _edge_approaches(edge, access, endpoint_bounds, used_branch_x,
                                                branch_columns, delivery_runs, folded)
        result.update(_plan_escapes(edge, branch_y, access=faces, minimum_y=minimum_y, maximum_y=maximum_y,
            endpoint_bounds=endpoint_bounds, obstacle_bounds=obstacle_bounds, track_targets=track_targets,
            transition_run=transition_run, north_lane_limit=north_lane_limit, reservations=reservations,
            branch_columns=columns, delivery_runs=runs, folded=folded))
        points = [p for p in points if p not in result]
    volumes=_VolumeIndex(obstacle_bounds)
    # A vertical wall must not greedily put a few lower-row stairs into
    # every higher row's corridor. Reserve successively deeper Z escapes
    # for its lower Y levels; same-height terminals can share that depth.
    forced_levels: dict[tuple[int,str],set[int]]={}
    for point in points:
        modes=(access or {}).get(point,())
        # Compact trials already know the branch columns. Let physically
        # disjoint stairs try the same near lane, even at different heights.
        # Each occupied step, approach and headroom still goes through all
        # of the collision and isolation checks below.
        if not compact_faces and len(modes)==1 and modes[0] in ("south","north"):
            forced_levels.setdefault((point.z,modes[0]),set()).add(point.y)
    level_runs={(z,mode,y):6*(index+1)
                for (z,mode),ys in forced_levels.items()
                for index,y in enumerate(sorted(ys,reverse=True))}
    wall_runs={}
    wall_columns={point.z:max(q.x for q in points if q.z==point.z and is_wall(q))+8
                  for point in points if is_wall(point)}
    for z,y in {(point.z,point.y) for point in points if is_wall(point)}:
        row=[point for point in points if point.z==z and point.y==y and is_wall(point)]
        step = 3 if half_pitch and branch_columns is not None else 6
        wall_runs.update({point:6+step*index for index,point in enumerate(row)})
    # Tall components can consume more than 128 staggered corridors before
    # their lowest data pins reach the common branch plane. Keep the existing
    # northbound limit (and its analytical branch-length bound), but let south
    # escapes search one corridor per endpoint when necessary: an earlier
    # endpoint can occupy a distinct stair/landing lane at the common height.
    # These extra lanes extend away from the global trunks, so they cannot
    # shorten a guaranteed long branch or cross behind its target track.
    south_lane_limit=max(128,len(points))
    for p in points:
        # This terminal is the one contact its own new prefix may approach.
        # All other terminals were reserved before the first allocation.
        blocked_wires.discard(p)
        if p.y-1 < minimum_y or p.y > maximum_y:
            raise ValueError(f"endpoint {p} support would violate build height {minimum_y}..{maximum_y}")
        modes=(access or {}).get(p,("south","north","west"))
        # On a fixed N/S face, try the middle of each six-block gap
        # before advancing to the next lane. Keep the same first landing,
        # search distance, wire halo, stair headroom and branch clearance.
        paired = half_pitch and modes in (("north",), ("south",))
        if close_columns and not paired:
            raise ValueError("close columns require a fixed north or south face")
        pitch = 3 if paired else 6
        lanes = 2 if paired else 1
        if not modes or any(mode not in ("south","north","west","east","wall-south","wall-north") for mode in modes):
            raise ValueError(f"invalid access directions for endpoint {p}: {modes}")
        vertical=abs(branch_y-4-p.y)
        plateaus=max(0,(vertical+9)//10-1)
        own=(endpoint_bounds or {}).get(p)
        candidate=wall_columns[p.z] if is_wall(p) else p.x+vertical+plateaus*2
        if branch_columns is not None:
            candidate = branch_columns[p]
        if is_wall(p) and own is not None:
            # Wall access turns at the native terminal height, then climbs
            # beyond the whole backend. Literal obstacles validate both
            # flat legs; the envelope forbids a riser through higher rows.
            candidate=max(candidate,own.max.x+3)
        while any(candidate+dx in used_branch_x for dx in neighbors):
            if branch_columns is not None:
                raise ValueError("physical prefix-bank columns overlap")
            candidate+=4
        used_branch_x.add(candidate)
        if is_wall(p):
            wall_columns[p.z]=candidate+4
        def clearance(mode: str) -> int:
            minimum_run=max(level_runs.get((p.z,mode,p.y),6), (delivery_runs or {}).get(p, 0))
            if own is None:
                return minimum_run
            distance={"south":own.max.z-p.z+3,"north":p.z-own.min.z+3,
                      "west":p.x-own.min.x+3,"east":own.max.x-p.x+3}[mode]
            return max(minimum_run,((distance+5)//6)*6)
        alternatives=(
            (p.z+(1 if mode=="wall-south" else -1)*(wall_runs[p]+6*lane)-vertical-plateaus*2,
             None,p.z+(1 if mode=="wall-south" else -1)*(wall_runs[p]+6*lane))
            if mode in ("wall-south","wall-north") else
            (p.z+(1 if mode == "south" else -1)*(clearance(mode)+pitch*lane),None,None)
            # West-facing stacked terminals can have incompatible stair
            # plateau phases at the same landing Z. Move the landing north
            # as well as the riser west when searching another corridor.
            if mode not in ("west","east") else
            (p.z+(1 if p in folded else -1)*(vertical+plateaus*2+6*lane),
             p.x+(1 if mode=="east" else -1)*(clearance(mode)+6*lane),None)
            for lane in range(lanes*(max(south_lane_limit,north_lane_limit)-1)+1) for mode in modes
            if lane<=lanes*((south_lane_limit if mode in ("south","wall-south")
                     else north_lane_limit if mode in ("north","wall-north") else 128)
                     -1)
        )
        fixed_face = len(modes) == 1 and modes[0] in ("north", "south")
        checked_z = p.z
        blocked_head = False
        blocked_step = None
        blocked_halo = None
        failure = (f"cannot isolate physical endpoint {p}; dense endpoint placement "
                   "needs a wider access corridor or a different placement")
        for escape_z,escape_x,wall_lead_z in alternatives:
            if p in folded and (escape_x is None or abs(escape_x-candidate)<3):
                continue
            branch_direction=-1
            if track_targets is not None:
                distance=track_targets[p]-escape_z
                if abs(distance)<6+transition_run:
                    continue
                branch_direction=1 if distance>0 else -1
            # The X stair of a fixed N/S outlet only translates along Z.
            # A long crossing often covers the same step for many lanes.
            # Retest that exact obstruction before building a whole stair.
            # Neither the flat approach nor the final turn is invariant.
            if blocked_step is not None:
                x, y, head = blocked_step
                q = Vec3(x, y, escape_z)
                if ((head and (q in reserved or q in terminals))
                        or (not head and q in reserved_heads)):
                    continue
                blocked_step = None
            # Every later fixed-face choice translates the same X stair.
            # A long parallel wire can reject many pitches along its length.
            if blocked_halo is not None:
                x, y = blocked_halo
                if blocked_wires.nearby(Vec3(x, y, escape_z)):
                    continue
                blocked_halo = None
            # The final turn can reach six blocks back along Z. Keep that
            # whole region literal so no stair, head or U-turn can overlap
            # the strictly flat, disjoint interval omitted from geometry.
            start = p
            if fixed_face and abs(escape_z - p.z) >= _LONG_FLAT_RUN:
                step = 1 if escape_z > p.z else -1
                start = Vec3(p.x, p.y, escape_z - 6 * step)
            span = None
            if wall_lead_z is not None and abs(candidate-p.x) >= max(16,_LONG_FLAT_RUN):
                # Both turns stay literal. The part checked here is flat
                # at the terminal height and cannot contain a stair head.
                anchor = Vec3(p.x,p.y,wall_lead_z)
                lo,hi = min(p.x,candidate)+7,max(p.x,candidate)-7
                if (reserved_heads.intersects_x(anchor,lo,hi) or placed.blocking_x(anchor,lo,hi)
                        or volumes.blocking_x(anchor,lo,hi,own=own) or blocked_wires.nearby_x(anchor,lo,hi)):
                    continue
                span = anchor,lo,hi
            args = start,escape_z,candidate,branch_y,escape_x,wall_lead_z,branch_direction
            early = close_columns and not compact_faces and escape_x is None and wall_lead_z is None
            if (fixed_face and not early and escape_x is None and wall_lead_z is None
                    and abs(candidate-p.x)-vertical-2*plateaus >= max(16,_LONG_FLAT_RUN)):
                sign = 1 if candidate>p.x else -1
                edge = p.x + sign*(vertical+2*plateaus)
                anchor = Vec3(edge, branch_y-4, escape_z)
                lo,hi = min(edge,candidate)+7, max(edge,candidate)-7
                # The flat segment is above the climbing terminal. It has
                # no own-body exemption except on the same flat access leg.
                allowed = own if p.y==anchor.y and p.z==anchor.z else None
                if (reserved_heads.intersects_x(anchor,lo,hi) or placed.blocking_x(anchor,lo,hi)
                        or volumes.blocking_x(anchor,lo,hi,own=allowed) or blocked_wires.nearby_x(anchor,lo,hi)):
                    continue
                span = anchor,lo,hi
            if early:
                geometry = _escape_points(*args,early_rise=True)
            else:
                geometry = _escape_points(*args,omit_middle=True) if span else _escape_points(*args)
            heads=_climb_headroom(geometry)
            conflict=False
            # Nearby local tracks can reverse the final turn. Reject a
            # resulting U-turn that revisits its own dust or puts a support
            # in its own climbing headroom; different block states at such
            # points are a real short, even when no other net is nearby.
            distinct=[]
            for point in geometry:
                if not distinct or point!=distinct[-1]:
                    distinct.append(point)
            own_wires=set(distinct)
            if len(own_wires)!=len(distinct) or heads.intersection(own_wires):
                continue
            occupied = next((h for h in heads if h in reserved or h in terminals), None)
            if occupied is not None:
                if fixed_face and occupied.z == escape_z:
                    blocked_step = (occupied.x, occupied.y, True)
                continue
            blocked = next((q for q in geometry if q in reserved_heads), None)
            if blocked is not None:
                if fixed_face and blocked.z == escape_z:
                    blocked_step = (blocked.x, blocked.y, False)
                continue
            if start != p:
                # Single-face alternatives only extend this interval. The
                # endpoint itself is checked for reserved headroom but is
                # exempt from block and halo tests. Its Y was checked above.
                last_z = start.z - step
                if blocked_head or reserved_heads.intersects_z(p, *sorted((checked_z, last_z))):
                    blocked_head = True
                    continue
                lo, hi = sorted((checked_z + step, last_z))
                if (volumes.blocking_z(p, lo, hi, own=own) or placed.blocking_z(p, lo, hi)
                        or blocked_wires.nearby_z(p, lo, hi)):
                    raise ValueError(failure)
                checked_z = last_z
            for q in geometry:
                if q == p:
                    continue
                below = placed.get(q.offset(dy=-1))
                if (q.y-1 < minimum_y or q.y > maximum_y
                        or volumes.blocking(q, own=own, endpoint=p, flat_leg_z=wall_lead_z)
                        or q in placed or (below is not None and below != SUPPORT)
                        or blocked_wires.nearby(q)):
                    # Each later lane of a single N/S face contains this same
                    # flat leg. A fixed obstruction on it rules them all out.
                    if (fixed_face and q.x == p.x and q.y == p.y
                            and min(p.z, escape_z) <= q.z <= max(p.z, escape_z)):
                        raise ValueError(failure)
                    if (fixed_face and q.z == escape_z and not early and
                            blocked_wires.nearby(q)):
                        blocked_halo = (q.x, q.y)
                    conflict=True
                    break
                # Headroom depends on where this candidate starts climbing;
                # a longer flat approach may clear the block above it.
                if q.offset(dy=2) in heads and q.offset(dy=1) in placed:
                    conflict=True
                    break
            if not conflict:
                record = _GateEscape if early else _Escape
                result[p]=record(p,escape_z,candidate,escape_x,wall_lead_z,branch_direction)
                if start != p:
                    lo, hi = sorted((p.z, checked_z))
                    reserved.update_z(p, lo, hi)
                    blocked_wires.update_z(p, lo, hi)
                if span:
                    reserved.update_x(*span)
                    blocked_wires.update_x(*span)
                reserved.update(geometry)
                for wire in geometry:
                    blocked_wires.add(wire)
                reserved_heads.update(heads)
                break
        else:
            raise ValueError(failure)
    return result


def _wire_x(
    start: Vec3,
    end: Vec3,
    *,
    signal_forward: bool,
    component: str,
    include_start: bool = True,
    include_end: bool = True,
) -> Iterator[Placement]:
    if start.y != end.y or start.z != end.z:
        raise ValueError("X wire requires equal Y/Z")
    step = 1 if end.x >= start.x else -1
    facing = "east" if (step > 0) == signal_forward else "west"
    length=abs(end.x-start.x)
    for n, x in enumerate(range(start.x, end.x + step, step)):
        if (n == 0 and not include_start) or (n == length and not include_end):
            continue
        p = Vec3(x, start.y, start.z)
        yield Placement(p.offset(dy=-1), SUPPORT, component)
        yield Placement(
            p,
            repeater(facing) if 0 < n < length and (n % 10 == 0 or n in (1,length-1)) else DUST,
            component,
        )


def _wire_z(
    start: Vec3,
    end: Vec3,
    *,
    signal_forward: bool,
    component: str,
    include_start: bool = True,
    include_end: bool = True,
) -> Iterator[Placement]:
    if start.x != end.x or start.y != end.y:
        raise ValueError("Z wire requires equal X/Y")
    step = 1 if end.z >= start.z else -1
    facing = "south" if (step > 0) == signal_forward else "north"
    length=abs(end.z-start.z)
    for n, z in enumerate(range(start.z, end.z + step, step)):
        if (n == 0 and not include_start) or (n == length and not include_end):
            continue
        p = Vec3(start.x, start.y, z)
        yield Placement(p.offset(dy=-1), SUPPORT, component)
        yield Placement(
            p,
            repeater(facing) if 0 < n < length and (n % 10 == 0 or n in (1,length-1)) else DUST,
            component,
        )


def _route_endpoint_to_branch(
    endpoint: Vec3,
    escape: _Escape,
    branch_y: int,
    track_z: int,
    *,
    source: bool,
    component: str,
) -> tuple[Vec3, Iterator[Placement]]:
    raise RuntimeError("helper is a type marker and is not called directly")


def _endpoint_path(
    endpoint: Vec3,
    escape_z: int,
    branch_x: int,
    branch_y: int,
    track_z: int,
    *,
    source: bool,
    component: str,
    escape_x: int | None = None,
    wall_lead_z: int | None = None,
    branch_direction: int = -1,
    early_rise: bool = False,
) -> Iterator[Placement]:
    """Source: endpoint -> branch plane -> track. Sink: reverse direction."""
    landing = Vec3(branch_x, branch_y-4, escape_z)
    plateau = Vec3(branch_x, branch_y-4, escape_z+branch_direction*2)
    high = Vec3(branch_x, branch_y, escape_z+branch_direction*6)
    track = Vec3(branch_x, branch_y, track_z)

    def lower_path(forward: bool):
        if early_rise:
            points = _corner_stair(endpoint, landing)
            yield from _wire_z(endpoint, points[0], signal_forward=forward, component=component, include_end=False)
            yield from _gate_turn(points, forward, component)
        elif wall_lead_z is not None:
            local=Vec3(endpoint.x,endpoint.y,wall_lead_z)
            corner=Vec3(branch_x,endpoint.y,wall_lead_z)
            yield from _wire_z(endpoint,local,signal_forward=forward,component=component,include_end=False)
            yield from _wire_x(local,corner,signal_forward=forward,component=component,include_end=False)
            yield from iter_stair(corner,landing,axis="z",signal_forward=forward,component=component)
        elif escape_x is None:
            local=Vec3(endpoint.x,endpoint.y,escape_z)
            yield from _wire_z(endpoint,local,signal_forward=forward,component=component,include_end=False)
            yield from iter_stair(local,landing,axis="x",signal_forward=forward,component=component)
        else:
            local=Vec3(escape_x,endpoint.y,endpoint.z)
            corner=Vec3(escape_x,branch_y-4,escape_z)
            yield from _wire_x(endpoint,local,signal_forward=forward,component=component,include_end=False)
            yield from iter_stair(local,corner,axis="z",signal_forward=forward,component=component)
            yield from _wire_x(corner,landing,signal_forward=forward,component=component,include_start=False)

    if source:
        yield from lower_path(True)
        yield from _wire_z(landing, plateau, signal_forward=True, component=component,include_start=False,include_end=False)
        yield from iter_stair(plateau, high, axis="z", signal_forward=True, component=component)
        yield from _wire_z(high, track, signal_forward=True, component=component,include_start=False,include_end=False)
    else:
        yield from _wire_z(track, high, signal_forward=True, component=component,include_start=False,include_end=False)
        yield from iter_stair(high, plateau, axis="z", signal_forward=True, component=component)
        yield from _wire_z(plateau, landing, signal_forward=True, component=component,include_start=False,include_end=False)
        # Use the same physical geometry as a source, reversing only diodes.
        # Rebuilding a reversed stair moves its flat tail across cell pins.
        yield from lower_path(False)


def _trunk(
    source: Vec3,
    sinks: tuple[Vec3, ...],
    *,
    component: str,
    toward_source: bool = False,
) -> Iterator[Placement]:
    if any(p.y != source.y or p.z != source.z for p in sinks):
        raise ValueError("trunk points must share Y/Z")
    xs=[source.x,*[p.x for p in sinks]]
    lo,hi=min(xs),max(xs)
    endpoints=set(xs)

    # Plan directional repeaters before emitting, so each coordinate has one
    # block state. Dust-then-repeater overlays hid real collisions in writers.
    repeaters={}
    x=source.x+1
    while x<hi:
        while x in endpoints and x<hi:
            x+=1
        if x<hi:
            repeaters[x]=repeater("west" if toward_source else "east")
            x+=10
    x=source.x-1
    while x>lo:
        while x in endpoints and x>lo:
            x-=1
        if x>lo:
            repeaters[x]=repeater("east" if toward_source else "west")
            x-=10
    # Regenerate just before a descending sink transition. A route that is
    # individually under 15 dust blocks can still die across several joined
    # legs unless the junction budgets include the vertical stair.
    for sink in sinks:
        if sink.x != source.x:
            x=sink.x-(1 if sink.x>source.x else -1)
            if x not in endpoints:
                direction="east" if sink.x>source.x else "west"
                if toward_source:
                    direction="west" if direction == "east" else "east"
                repeaters[x]=repeater(direction)
    for x in range(lo,hi+1):
        p=Vec3(x,source.y,source.z)
        yield Placement(p.offset(dy=-1),SUPPORT,component)
        yield Placement(p,repeaters.get(x,DUST),component)


def iter_external_router(
    nets: tuple[ExternalNet, ...] | list[ExternalNet],
    *,
    component: str = "system-interconnect",
    branch_y: int = 314,
    trunk_y: int = 318,
    track_spacing: int = 8,
    obstacles: Iterable[Placement] = (),
    access: Mapping[Vec3,tuple[str,...]] | None = None,
    minimum_y: int = -64,
    maximum_y: int = 319,
    endpoint_bounds: Mapping[Vec3,Box] | None = None,
    obstacle_bounds: Iterable[Box] = (),
    track_base_z: int | None = None,
) -> Iterator[Placement]:
    """Route arbitrary long-distance nets without redstone crossings.

    Endpoint escape segments live on branch_y. Net trunks live on trunk_y.
    Every net gets a unique Z track, so branch lines cross trunks four blocks
    below them instead of electrically joining.
    """
    if trunk_y <= branch_y:
        raise ValueError("trunk_y must be above branch_y")
    if branch_y-5 < minimum_y or trunk_y > maximum_y:
        raise ValueError(f"routing planes exceed build height {minimum_y}..{maximum_y}")
    nets=tuple(nets)
    if not nets:
        return

    all_points=[p for net in nets for p in (net.source,*net.sinks)]
    min_z=min(p.z for p in all_points)
    track_base=min_z-(len(nets)+1)*track_spacing-4096 if track_base_z is None else track_base_z
    transition_run=trunk_y-branch_y
    track_targets=None
    if track_base_z is not None:
        track_targets={}
        for index,net in enumerate(nets):
            for point in (net.source,*net.sinks):
                target=track_base+index*track_spacing
                if point in track_targets and track_targets[point]!=target:
                    raise ValueError(f"endpoint {point} belongs to multiple local tracks; combine its fanout explicitly")
                track_targets[point]=target

    # Escape every endpoint a short fixed distance in Z before it rises
    # onto the branch plane. Logic-cell rows are spaced farther apart than
    # this, so different 2-D placement rows cannot share an escape wire.
    # Vertically stacked endpoints (such as display rows) remain isolated by
    # Y until their individually assigned X branch.
    escapes=_plan_escapes(all_points,branch_y,obstacles,access=access,minimum_y=minimum_y,
                         maximum_y=maximum_y,endpoint_bounds=endpoint_bounds,
                         obstacle_bounds=obstacle_bounds,track_targets=track_targets,
                         transition_run=transition_run)

    for net_index,net in enumerate(nets):
        track_z=track_base+net_index*track_spacing
        comp=f"{component}:{net.name}"
        fanout=not net.wired_or

        branch_track_z=track_z-escapes[net.source].branch_direction*transition_run
        source_branch=Vec3(
            escapes[net.source].branch_x,
            branch_y,
            branch_track_z,
        )
        yield from _endpoint_path(
            net.source,
            escapes[net.source].escape_z,
            source_branch.x,
            branch_y,
            branch_track_z,
            source=fanout,
            component=comp,
            escape_x=escapes[net.source].escape_x,
            wall_lead_z=escapes[net.source].wall_lead_z,
            branch_direction=escapes[net.source].branch_direction,
        )

        # Approach the horizontal trunk along Z. Descending along X would put
        # the sink's first dust steps directly under the trunk's solid support
        # row, which overwrote them and disconnected even a single net.
        source_trunk=Vec3(
            source_branch.x,
            trunk_y,
            track_z,
        )
        yield from iter_stair(
            source_branch,
            source_trunk,
            axis="z",
            signal_forward=fanout,
            component=comp,
        )

        sink_trunks=[]
        for sink in net.sinks:
            sink_track_z=track_z-escapes[sink].branch_direction*transition_run
            sink_branch=Vec3(escapes[sink].branch_x,branch_y,sink_track_z)
            sink_trunk=Vec3(
                sink_branch.x,
                trunk_y,
                track_z,
            )
            sink_trunks.append(sink_trunk)

            # Signal runs source trunk -> sink trunk -> branch -> endpoint.
            yield from iter_stair(
                sink_trunk,
                sink_branch,
                axis="z",
                signal_forward=fanout,
                component=comp,
            )
            yield from _endpoint_path(
                sink,
                escapes[sink].escape_z,
                sink_branch.x,
                branch_y,
                sink_track_z,
                source=not fanout,
                component=comp,
                escape_x=escapes[sink].escape_x,
                wall_lead_z=escapes[sink].wall_lead_z,
                branch_direction=escapes[sink].branch_direction,
            )

        yield from _trunk(source_trunk,tuple(sink_trunks),component=comp,toward_source=net.wired_or)
