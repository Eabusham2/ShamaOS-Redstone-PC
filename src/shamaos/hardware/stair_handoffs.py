"""Move part of an existing rise into the straight run below a graph handoff.

The contact can move up inside its own child envelope. A direct link keeps
two flat steps at each end and a refreshed Z incline in between. Its upper
stair can then face the receiver with a shorter X run. Neither side may
grow in delay and both reserve the full shape of each accepted move.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import replace

from .external_router import _climb_headroom
from .leaf_trunks import verify_lower_rows
from .local_router import _direct_escapes
from .middle_wires import _recount
from .partition_placement import PlacementError
from .processor_channels import _isolate
from .route_timing import delay_reader
from .routing import _build_stair_points
from .terminal_handoffs import _Lanes, _collect, _commit, _groups, _profile


def _reach(rise):
    return rise + 2*max(0, (rise-1)//10)


def _length(route, index, x):
    """Count the X rail and the portion of this tap below its private turn."""
    xs = [x if j == index else e.branch_x for j,e in enumerate(route.eg)]
    return max(xs)-min(xs)+abs(x-route.pins[index].pos.x)


def _toward(route, i, free, threshold):
    """Reflect a single approach without moving its graph contact."""
    e, tile = route.eg[i], route.tile
    p = e.endpoint
    horizontal = abs(p.x-e.branch_x)
    reach = _reach(tile.branch_y-4-p.y)
    if reach < 2 or horizontal < threshold:
        return None
    low = min(q.branch_x for q in route.eg)
    high = max(q.branch_x for q in route.eg)
    original = _length(route, i, e.branch_x)
    options = []
    opposite = 1 if e.branch_x < p.x else -1
    for sign in (opposite, -opposite):
        if sign == -opposite and horizontal-reach < threshold:
            continue
        for extra in range(max(20, reach//8)+1):
            x = p.x+sign*(reach+extra)
            if not low <= x <= high:
                break
            saved = original-_length(route, i, x)
            bit = x-free.x
            if saved <= 0 or bit < 4 or bit >= free.width-4:
                break
            if not free.cols & (7 << (bit-1)):
                options.append((-saved, extra, x))
                break
    if not options:
        return None
    old = _profile(tile, e)
    free.remove(old)
    for _,_,x in sorted(options):
        if e.escape_z > route.group.bounds.max.z-2:
            continue
        adjusted = replace(e, branch_x=x)
        shape = _profile(tile, adjusted)
        if not free.allow(shape, 0, 1):
            continue
        escapes = {v.endpoint:adjusted if v == e else v for v in route.eg}
        before = delay_reader(tile)(route.net)
        after = delay_reader(replace(tile, escapes=escapes))(route.net)
        if all(b.ticks <= a.ticks for a,b in zip(before, after, strict=True)):
            free.add(shape, 0)
            return adjusted
    free.add(old, 0)
    return None


def _reflect(ctx, node, threshold):
    rows = _collect(node)
    work = []
    for r in rows:
        if r.direct or r.net.bit in ctx.clock_signals:
            continue
        for i,e in enumerate(r.eg):
            p = e.endpoint
            if abs(p.x-e.branch_x) < threshold:
                continue
            reach = _reach(r.tile.branch_y-4-p.y)
            best = min(_length(r, i, p.x+reach), _length(r, i, p.x-reach))
            saved = _length(r, i, e.branch_x)-best
            if saved >= 10:
                work.append((saved, r, i))
    if not work:
        return node
    free = _Lanes(node, rows)
    touched = {}
    for _,r,i in sorted(work, key=lambda item: -item[0]):
        if r.net.bit in touched:
            continue
        if e := _toward(r, i, free, threshold):
            touched[r.net.bit] = r.key, e
    if not touched:
        return node
    modules = dict(node.modules)
    for key,t in node.modules.items():
        changed = {e.endpoint:e for k,e in touched.values() if k == key}
        if changed:
            modules[key] = replace(t, escapes={**t.escapes, **changed})
            verify_lower_rows(modules[key])
    try:
        trial = _isolate(ctx, replace(node, modules=modules))
    except PlacementError:
        return node
    return trial if trial.unique_blocks < node.unique_blocks else node


def reflect(ctx, root, *, threshold=60):
    """Remove protruding X turns and recheck the affected parent envelopes."""
    if not root.children:
        return root
    kids = tuple(reflect(ctx, c, threshold=threshold) for c in root.children)
    changed = any(c is not p for c,p in zip(kids, root.children, strict=True))
    node = root
    if changed:
        count = root.unique_blocks + sum(c.unique_blocks-p.unique_blocks
                                         for c,p in zip(kids, root.children, strict=True))
        node = replace(root, children=kids, unique_blocks=count)
    trial = _reflect(ctx, node, threshold)
    if (trial is node and changed and
            any(c.bounds != p.bounds for c,p in zip(kids, root.children, strict=True))):
        return _recount(ctx, node)
    return trial


def _corridor(inner, outer):
    """Reproduce the geometry of the native directed axial handoff."""
    steps = _build_stair_points(outer.offset(dz=-2), inner.offset(dz=2), axis="z")
    path = [inner, inner.offset(dz=1), *steps, outer.offset(dz=-1), outer]
    return set(path), _climb_headroom(path), None


def _try_rise(a, i, c, j, upper, lower, full):
    e = a.eg[i]
    p, inner = e.endpoint, c.pins[1-j].pos
    gap = p.z-inner.z
    if not 6 <= gap <= 512 or p.y != inner.y or p.x != inner.x:
        return None
    top = min(a.tile.branch_y-6, c.tile.branch_y-6, c.group.bounds.max.y)
    highest = min(top-p.y, gap-4)
    while highest > 0 and _reach(highest) > gap-4:
        highest -= 1
    if highest < 8:
        return None
    lo = min(q.branch_x for q in a.eg)
    hi = max(q.branch_x for q in a.eg)
    cost = _length(a, i, e.branch_x)
    direction = 1 if e.branch_x > p.x else -1
    high_shape, low_shape = a.shape(i), c.shape(j)
    upper.remove(high_shape)
    lower.remove(low_shape)
    old = [t.ticks for t in delay_reader(a.tile)(a.net)]
    old_d, = delay_reader(c.tile)(c.net)
    steps = list(range(highest, 7, -1))
    if not full and len(steps) > 6:
        steps = steps[:3]+steps[3::max(1, len(steps)//3)]
    for dy in steps:
        q = p.offset(dy=dy)
        if not upper.allow(({q}, set(), None), 0, 1):
            continue
        short = _corridor(inner, q)
        if not lower.allow(short, 0, 1):
            continue
        reach = _reach(a.tile.branch_y-4-q.y)
        options = []
        for side in (-direction, direction):
            for extra in range(13):
                x = q.x+side*(reach+extra)
                bit = x-upper.x
                if bit < 4 or bit >= upper.width-4 or not lo <= x <= hi:
                    break
                saving = cost-_length(a, i, x)
                if saving < 16:
                    break
                if not upper.cols & (7 << (bit-1)):
                    options.append((-saving, side, extra, x))
                    break
        for _,_,_,x in sorted(options):
            esc = replace(e, endpoint=q, branch_x=x)
            shape = _profile(a.tile, esc)
            if not upper.allow(shape, 0, 1):
                continue

            def moved(net):
                def pin(t):
                    return replace(t, pos=q) if t.pos == p else t
                return replace(net, source=pin(net.source), sinks=tuple(map(pin, net.sinks)))

            direct = _direct_escapes(q, inner)
            low = moved(c.net)
            new_d, = delay_reader(replace(c.tile, escapes=direct))(low)
            if new_d.ticks > old_d.ticks:
                continue
            high = moved(a.net)
            turns = {q if t.pos == p else t.pos:esc if t.pos == p else a.tile.escapes[t.pos]
                     for t in a.pins}
            following = delay_reader(replace(a.tile, escapes=turns))(high)
            if any(n.ticks > value for n,value in zip(following, old, strict=True)):
                continue
            lower.add(short, 0)
            upper.add(shape, 0)
            return q, (low, direct), (high, turns)
    upper.add(high_shape, 0)
    lower.add(low_shape, 0)
    return None


def lift(ctx, root, *, threshold=90):
    """Use a flat transit's excess length to bring a contact closer to its rail."""
    groups = _groups(root)
    direct = {}
    for rows in groups.values():
        for r in rows:
            if r.direct and r.net.bit not in ctx.clock_signals:
                for j,p in enumerate(r.pins):
                    if p.pos.z == r.group.bounds.max.z:
                        direct[r.net.bit,p.pos] = r,j
    jobs = []
    for rows in groups.values():
        for a in rows:
            if a.direct:
                continue
            for i,p in enumerate(a.pins):
                match = direct.get((a.net.bit, p.pos))
                if match is None:
                    continue
                c,j = match
                if c.group.cluster_id not in {q.cluster_id for q in a.group.children}:
                    raise PlacementError("direct handoff does not belong to this parent")
                x = a.eg[i].branch_x
                distance = abs(x-p.pos.x)
                if distance < threshold:
                    continue
                xs = [e.branch_x for e in a.eg]
                outward = (x == max(xs) and p.pos.x < x) or (x == min(xs) and x < p.pos.x)
                if not outward:
                    continue
                box = a.group.bounds
                boundary = x in (box.min.x, box.max.x)
                full = distance >= 200 or min(x-box.min.x, box.max.x-x) < 128
                jobs.append((boundary, distance, a, i, c, j, full))
    lanes = {}

    def corridor(group):
        k = group.cluster_id
        if k not in lanes:
            lanes[k] = _Lanes(group, groups[k])
        return lanes[k]

    touched, changed = defaultdict(dict), {}
    for _,_,a,i,c,j,full in sorted(jobs, key=lambda item: item[:2], reverse=True):
        b = a.net.bit
        if b in touched.get(a.key, ()) or b in touched.get(c.key, ()):
            continue
        hit = _try_rise(a, i, c, j, corridor(a.group), corridor(c.group), full)
        if hit is not None:
            point, low, high = hit
            touched[c.key][b], touched[a.key][b] = low, high
            changed[a.pins[i].pin] = changed[c.pins[j].pin] = point
    lanes.clear()
    return _commit(ctx, root, touched, changed) if changed else root
