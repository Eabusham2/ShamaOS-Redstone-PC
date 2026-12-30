"""Shorten the automatic trunk and stair layout before clock programming."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import replace

from .external_router import _plan_escapes
from .fabric_routes import _assign, _bounds, _check_upper, _split_escapes, _wire_length
from ..worldio import WorldWriteError


def _nearest_rows(spans, weights, pitch, *, from_east=False):
    """Try both sweep directions and each distinct landing phase.

    Moving a trunk toward the contacts saves one step per branch, so a
    long bus with several receivers benefits more than a point-to-point net.
    """
    mirrored = [(-right,-left,ceiling,i) for left,right,ceiling,i in spans]
    if from_east:
        # This is an independent candidate with its own timing checks.
        # A phase up to one pitch behind the extreme landing can still
        # coalesce many returns over the same group of chunks.
        def rank(rows):
            return sum(z*n for z,n in zip(rows,weights,strict=True)), min(rows)
        return max((_assign(mirrored,pitch,phase=phase) for phase in range(pitch)),key=rank)
    base = _assign(spans, pitch)
    limit = min(base)
    def score(rows):
        return sum(z * n for z, n in zip(rows, weights, strict=True)), min(rows)
    best = score(base)
    for phase in sorted({ceiling % pitch for _, _, ceiling, _ in spans}):
        for sweep in (spans, mirrored):
            trial = _assign(sweep, pitch, phase=phase)
            if min(trial) < limit:
                continue
            value = score(trial)
            if value > best:
                best, base = value, trial
    return base


def close_shell_tracks(plan, routing, *, from_east=False):
    """Pack unprogrammed trunks one block closer, keeping the full stair rise.

    At three rows apart, a crossing stair is three blocks below the
    neighboring trunk. One clear block remains between the stair and that
    trunk's support. At two rows the support would block the climb. The
    two routing planes therefore still need their four-block separation.
    """
    from . import column_pairs
    pairs = column_pairs.inventory(plan.nets,plan.escapes)
    if (plan.bus_timing or plan.extra_ticks or plan.track_spacing != 4
            or plan.trunk_y - plan.branch_y != 4
            or sum(e.branch_direction!=-1 for e in plan.escapes.values())!=len(pairs)):
        raise ValueError("packing needs ordinary unprogrammed shell tracks")
    columns = sorted({e.branch_x for e in plan.escapes.values()})
    # Neighboring parallel Z runs may use a single clear column. The
    # perpendicular X turns above them still need a three-row pitch.
    if plan.column_pitch not in (2,3) or any(b-a < plan.column_pitch for a,b in zip(columns,columns[1:])):
        raise ValueError("shell staircase columns overlap")
    spans, weights = [], []
    for i,net in enumerate(plan.nets):
        ends = [plan.escapes[p] for p in (net.source,*net.sinks)]
        xs = [e.branch_x for e in ends]
        spans.append((min(xs),max(xs),min(e.escape_z for e in ends)-12,i))
        weights.append(len(ends))
    spans = column_pairs.limits(spans,pairs,3)
    rows = _nearest_rows(spans,weights,3,from_east=from_east) if spans else ()
    column_pairs.check(rows,pairs)
    trial = replace(plan, track_spacing=3, track_zs=rows,
                    bounds=_bounds(plan.escapes, rows, plan.branch_y, plan.trunk_y))
    _check_upper(trial, [p for p in routing.obstacles if p.pos.y >= plan.branch_y-2],
                 [b for b in routing.obstacle_bounds if b.max.y >= plan.branch_y-2])
    return trial


def _choose_west(choices, center):
    """Smallest X interval containing at least one legal landing per contact."""
    points = sorted((x, i) for i, xs in enumerate(choices) for x in xs)
    counts = Counter()
    best = None
    first = 0
    for end, i in points:
        counts[i] += 1
        while len(counts) == len(choices):
            start, old = points[first]
            score = end-start, abs(start+end-center), -start
            if best is None or score < best[0]:
                best = score, start, end
            counts[old] -= 1
            if not counts[old]:
                del counts[old]
            first += 1
    _, start, end = best
    return [len(xs) == 2 and not start <= xs[1] <= end for xs in choices]


def _columns(plan, access):
    """Aim ordinary stairs at their peers. Preserve special outlet directions."""
    xs = [p.x for p in plan.escapes]
    center = min(xs) + max(xs)
    west = set()
    for net in plan.nets:
        pins = (net.source, *net.sinks)
        choices = []
        for p in pins:
            e = plan.escapes[p]
            if access.get(p) in (("north",), ("south",)) and e.branch_x > p.x:
                rise = abs(plan.branch_y-4-p.y)
                run = rise + 2 * max(0, (rise+9)//10-1)
                choices.append((p.x-run, e.branch_x))
            else:
                choices.append((e.branch_x,))
        west.update(p for p, use in zip(pins, _choose_west(choices, center), strict=True) if use)
    if not west:
        return None
    columns = {p: e.branch_x for p, e in plan.escapes.items() if p not in west}
    used = set(columns.values())
    # Start with the highest pins, just as in the physical escape planner.
    for p in sorted(west, key=lambda p: (-p.y, p.x, p.z)):
        rise = abs(plan.branch_y-4-p.y)
        x = p.x - rise - 2 * max(0, (rise+9)//10-1)
        while any(x + dx in used for dx in range(-2,3)):
            x -= 4
        used.add(x)
        columns[p] = x
    return columns


def _approach_runs(columns, access):
    """Reserve separate lanes by height only where the stair X spans overlap."""
    spans = defaultdict(list)
    for point, x in columns.items():
        face = access.get(point)
        if face in (("south",), ("north",)):
            spans[point.z,face].append((min(point.x,x), max(point.x,x), point))
    runs = {}
    def flush(group):
        heights = sorted({p.y for p in group}, reverse=True)
        distances = {y:6*(index+1) for index,y in enumerate(heights)}
        for p in group:
            runs[p] = distances[p.y]
    for intervals in spans.values():
        group = []
        for lo, hi, point in sorted(intervals):
            if group and lo >= end + 4:
                flush(group)
                group.clear()
            end = max(end,hi) if group else hi
            group.append(point)
        flush(group)
    return runs


def shorter_links(plan, routing, *, maximum_y=319, fixed_prefixes=False):
    """Choose a physically isolated alternative with fewer routed steps.

    Only unprogrammed four-pitch automatic routes using short landings
    are eligible. Clock and bus matching must run on the resulting layout.
    """
    if plan.bus_timing or plan.extra_ticks or plan.track_spacing != 4:
        raise ValueError("shorten the automatic four-pitch routes before programming")
    if not plan.nets or any(e.branch_direction != -1 for e in plan.escapes.values()):
        return plan
    best, cost = plan, _wire_length(plan)
    weights = [len(n.sinks)+1 for n in plan.nets]
    upper = [p for p in routing.obstacles if p.pos.y >= plan.branch_y-2]
    boxes = [b for b in routing.obstacle_bounds if b.max.y >= plan.branch_y-2]

    def offer(escapes):
        nonlocal best, cost
        spans = []
        for i, net in enumerate(plan.nets):
            ends = [escapes[p] for p in (net.source, *net.sinks)]
            columns = [e.branch_x for e in ends]
            spans.append((min(columns), max(columns), min(e.escape_z for e in ends) - 12, i))
        rows = _nearest_rows(spans, weights, plan.track_spacing)
        variant = replace(plan, escapes=escapes, track_zs=rows,
                          bounds=_bounds(escapes, rows, plan.branch_y, plan.trunk_y))
        length = _wire_length(variant)
        if length < cost:
            _check_upper(variant, upper, boxes)
            best, cost = variant, length

    try:
        offer(plan.escapes)
    except (ValueError, WorldWriteError):
        pass
    if fixed_prefixes:
        return best
    columns = _columns(plan, routing.access)
    if columns is None and any(e.wall_lead_z is None and e.escape_x is None and
                               abs(e.escape_z-p.z) > 6 for p,e in plan.escapes.items()):
        columns = {p:e.branch_x for p,e in plan.escapes.items()}
    if columns:
        try:
            # Rebuild the mirrored half of a debug wall first so its
            # entire horizontal leg and stair headroom remain reserved.
            west = {p for p,e in plan.escapes.items() if e.wall_lead_z is not None and e.branch_x < p.x}
            folded = frozenset(p for p,e in plan.escapes.items() if e.escape_z > p.z
                               and routing.access.get(p) in (("edge-west",),("edge-east",)))
            if west:
                escapes = _split_escapes(plan.escapes, west, plan.branch_y, routing.obstacles,
                    routing.obstacle_bounds, routing.access, routing.endpoint_bounds, routing.minimum_y,
                    maximum_y, branch_columns=columns,folded=folded)
            else:
                escapes = _plan_escapes(plan.escapes, plan.branch_y, routing.obstacles, access=routing.access,
                    endpoint_bounds=routing.endpoint_bounds, obstacle_bounds=routing.obstacle_bounds,
                    minimum_y=routing.minimum_y, maximum_y=maximum_y, branch_columns=columns,
                    north_lane_limit=max(128,len(columns)),compact_faces=True,
                    delivery_runs=_approach_runs(columns, routing.access),folded=folded)
            offer(escapes)
        except (ValueError, WorldWriteError):
            # A new step may run into the front of a neighboring stack.
            # The original thoroughly checked route remains available.
            pass
    return best
