"""Close a gap opened by shorter interior rows, retaining both approach faces."""
from __future__ import annotations

from dataclasses import replace

from ..model import Vec3
from . import bounded_facade as facade, io_compaction
from .interior_rows import _refresh
from .local_router import ClockCapacityError
from .partition_placement import PlacementError
from .processor_array import _preserves_links
from .processor_channels import _isolate


def _bounds(run, rear, distance):
    """Bound each source-to-sink distance while preserving its turn direction."""
    old, ends = run
    low, high = old, old+distance
    for face, landing, _, sign in ends:
        contact = landing+(distance if face == rear else 0)
        if sign < 0:
            high = min(high, contact-12)
        else:
            low = max(low, contact+12)
    source = ends[0]
    for sink in ends[1:]:
        a,b = source[0] == rear, sink[0] == rear
        if source[3] == sink[3]:
            if source[3] < 0 and (a or b):
                low = max(low, old+distance)
            elif source[3] > 0 and not (a and b):
                high = min(high, old)
        elif a == b:
            # Keep the exact two-leg repeater phase for a local return.
            anchor = old+distance if a else old
            low, high = max(low, anchor), min(high, anchor)
    return low, high


def _spacing(runs):
    """Include every overlapping X interval on the common upper plane."""
    order = sorted(runs, key=lambda k: runs[k][0])
    spans = {}
    prior = {k:[] for k in order}
    for key in order:
        _, parts = runs[key]
        left, right = min(p[2] for p in parts), max(p[2] for p in parts)
        for k,(a,b,taps) in spans.items():
            if left > b+2 or a > right+2:
                continue
            bend = (any(left-2 <= p[2] <= right+2 and p[3] < 0 for p in taps)
                    or any(a-2 <= p[2] <= b+2 and p[3] > 0 for p in parts))
            prior[key].append((k, 3 if bend else 2))
        spans[key] = left, right, parts
    return prior


def _place(runs, rear, distance, prior, clock):
    """Solve the ordered spacing constraints, then choose the shorter side."""
    lower, upper = {}, {}
    for key, before in prior.items():
        a,b = _bounds(runs[key], rear, distance)
        if key == clock:
            a = max(a, runs[key][0]+distance)
        for k,gap in before:
            a = max(a, lower[k]+gap)
        if b < a:
            return None
        lower[key], upper[key] = a,b
    rows = {}
    for key in reversed(prior):
        slope = sum(p[3] for p in runs[key][1])
        z = upper[key] if slope < 0 else lower[key]
        rows[key] = z
        for k,gap in prior[key]:
            upper[k] = min(upper[k], z-gap)
    return rows


def _search(node):
    faces = sorted({c.bounds.max.z for c in node.children})
    if len(faces) != 2 or "row_gap" not in node.packing:
        return None
    rear, front = faces
    reserve = node.packing["row_gap"]
    spare = min(c.bounds.min.z for c in node.children if c.bounds.max.z == front)-rear-reserve-1
    if min(reserve, spare) < 4:
        return None
    runs, clocks = {}, []
    for k,t in node.modules.items():
        if t.lower_bits:
            return None
        for net in t.physical.nets:
            ends = (net.source, *net.sinks)
            if net.bit not in t.tracks:
                if any(p.pos.z == rear for p in ends):
                    return None
                continue
            taps = []
            for p in ends:
                e = t.escapes[p.pos]
                if e.escape_x is not None or e.wall_lead_z is not None or e.branch_direction not in (-1, 1):
                    return None
                taps.append((p.pos.z, e.escape_z, e.branch_x, e.branch_direction))
            runs[k,net.bit] = t.track_z(net.bit), taps
            if net.bit in t.clock_delays:
                clocks.append((k,net.bit))
    if len(clocks) != 1:
        return None
    prior = _spacing(runs)
    low, high = 0, spare//4
    winner = None
    while low < high:
        mid = (low+high+1)//2
        candidate = _place(runs, rear, 4*mid, prior, clocks[0])
        if candidate is None:
            high = mid-1
        else:
            low, winner = mid, candidate
    return (rear, 4*low, winner) if winner else None


def _move_tile(t, key, rear, distance, rows, terminals):
    def move(p):
        if p.pos.z != rear:
            return p
        terminals[p.pin] = p.pos.offset(dz=distance)
        return replace(p, pos=terminals[p.pin])

    nets = tuple(replace(n, source=move(n.source), sinks=tuple(map(move, n.sinks))) for n in t.physical.nets)
    escapes = {}
    for p,e in t.escapes.items():
        if p.z == rear:
            p = p.offset(dz=distance)
            e = replace(e, endpoint=p, escape_z=e.escape_z+distance)
        escapes[p] = e
    offsets, tracks = dict(t.row_offsets), dict(t.tracks)
    for bit in tracks:
        delta = rows[key,bit]-t.track_z(bit)
        if not delta:
            continue
        if bit in t.clock_delays or bit in t._balanced_positions:
            if delta % 4:
                raise PlacementError("clock moved off its programmed phase")
            tracks[bit] += delta//4
        else:
            offsets[bit] = offsets.get(bit, 0)+delta
    return replace(t, physical=replace(t.physical, nets=nets), escapes=escapes,
                   tracks=tracks, row_offsets=offsets, overrides=dict(t.overrides),
                   clock_delays=dict(t.clock_delays), _balanced_positions=dict(t._balanced_positions))


def close(ctx, root):
    """Keep the exposed ports fixed while moving the back pair forward."""
    core, = [c for c in root.children if not c.exposed_ports]
    fit = _search(core)
    if fit is None:
        return root
    rear, distance, rows = fit
    terminals = dict(core.terminals)
    modules = {k:_move_tile(t, k, rear, distance, rows, terminals) for k,t in core.modules.items()}
    shift = Vec3(0, 0, distance)
    moved = {c.cluster_id for c in core.children if c.bounds.max.z == rear}
    children = tuple(c.translated(shift) if c.cluster_id in moved else c for c in core.children)
    contacts = dict(core.shared_contacts)
    for link,v in core.shared_contacts.items():
        if v["parent_cluster"] == core.cluster_id and v["child_cluster"] in moved:
            contacts[link] = dict(v, position=v["position"].offset(dz=distance))
    for child in children:
        terminals.update(child.terminals)
        contacts.update(child.shared_contacts)
    trial = replace(core, children=children, modules=modules, terminals=terminals,
                    shared_contacts=contacts, packing=dict(core.packing, closed_gap=distance))
    try:
        facade._match_subtree(ctx, trial)
        if not _preserves_links(core, trial):
            return root
        revised = _isolate(ctx, trial)
    except (PlacementError, ClockCapacityError):
        return root
    if revised.unique_blocks >= core.unique_blocks:
        return root
    children = tuple(revised if c is core else c for c in root.children)
    result = _refresh(ctx, root, children)
    io_compaction._check_inventories(ctx, result, facade._match_subtree(ctx, result))
    return result
