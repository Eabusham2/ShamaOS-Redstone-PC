"""Fit intact vertical stacks around already connected pins in the XZ plane."""
from __future__ import annotations

from collections import Counter
from statistics import median_low

from .compact_placement import SIDE_GAP, _translate
from .fold_placement import _distance, _groups, _spans
from .model import Vec3


def _attached(nets, offsets):
    """Summarize the already placed pins on each incident net."""
    contacts = []
    for terminal, net in nets:
        ends = [(a + dx, b + dx, z + dz, count)
                for i, a, b, z, _, count in net if (move := offsets[i]) is not None
                for dx, dz in (move,)]
        if ends:
            left = min(a for a, _, _, _ in ends)
            right = max(b for _, b, _, _ in ends)
            north = min(z for _, _, z, _ in ends)
            pins = sum(count for _, _, _, count in ends)
            contacts.append((*terminal[1:], left, right, north, pins))
    return contacts


def _insertion(column, boxes, contacts, south, wire_weight):
    """Try the wire median and both inner and outer edges of each open gap."""
    a, b, top, escape = column
    starts = set()
    for left, right, _ in boxes:
        starts.update((left-a, right-b, left-b-SIDE_GAP-1, right-a+SIDE_GAP+1,
                       (left+right-a-b)//2))
    anchors = [offset for x, y, _, _, _, left, right, _, _ in contacts
               for offset in (left-x, right-y)]
    if anchors:
        starts.add(median_low(anchors))
    west = min(left for left, _, _ in boxes)
    east = max(right for _, right, _ in boxes)
    rear = min(z for _, _, z in boxes)

    def rank(dx):
        low, high = a + dx, b + dx
        dz = min((z-south-escape for left, right, z in boxes
                  if low <= right+SIDE_GAP and high >= left-SIDE_GAP), default=0)
        # Increment to the exact same contact distance as _distance.
        # Moving a landing north of a trunk extends every existing branch.
        added = 0
        for x, y, z, total, count, left, right, north, pins in contacts:
            added += max(0, left-x-dx) + max(0, y+dx-right)
            added += total + count*(dz-north) + (pins+count)*max(0, north-z-dz)
        area = (max(east, high)-min(west, low)+1)*(south-min(rear, top+dz)+1)
        return wire_weight*added + area, area, abs(dx), dx, dz

    _, _, _, dx, dz = min(map(rank, starts))
    return dx, dz


def pack_columns(columns, gate, south, spans):
    """Rank bounded packing trials using real bus positions, before routing.

    Columns are (west, east, north, escape depth) in blocks and share a
    southern face. The stationary shell occupies the final slot, index -1.
    Each trial keeps whole stacks together. A compact candidate must reduce
    width with no increase in the component rectangle or pin-distance sum.
    """
    n = len(columns)
    if n < 2:
        return None
    incident = [[] for _ in columns]
    for net in spans:
        for terminal in net:
            if terminal[0] != -1:
                incident[terminal[0]].append((terminal, net))
    initial = [gate, *(col[:3] for col in columns)]

    def extent(boxes):
        width = max(b for _, b, _ in boxes) - min(a for a, _, _ in boxes) + 1
        return width, width * (south - min(z for _, _, z in boxes) + 1)

    original_width, original_area = extent(initial)
    original_distance = _distance(spans, [(0, 0)]*(n+1))
    best = None
    # Use the count of connected buses per block to prioritize compact
    # controllers. Squaring or cubing the count favors the widest buses.
    # A single horizontal chunk is the reference length for the area term.
    for exponent, wire_weight in ((1, 16), (2, 16), (3, 16), (2, 256)):
        offsets = [None]*n + [(0, 0)]
        boxes = [gate]
        remaining = set(range(n))
        # A broadcast net counts once even after several pins have landed.
        live = Counter()
        for net in spans:
            if any(end[0] == -1 for end in net):
                live.update(end[0] for end in net if end[0] != -1)
        while remaining:
            i = max(remaining, key=lambda j: (live[j]**exponent/(columns[j][1]-columns[j][0]+1), -j))
            contacts = _attached(incident[i], offsets)
            dx, dz = _insertion(columns[i], boxes, contacts, south, wire_weight)
            a, b, top, _ = columns[i]
            boxes.append((a+dx, b+dx, top+dz))
            remaining.remove(i)
            for _, net in incident[i]:
                if all(offsets[j] is None for j, *_ in net):
                    live.update(j for j, *_ in net if j in remaining)
            offsets[i] = dx, dz
        width, area = extent(boxes)
        if width >= original_width or area > original_area:
            continue
        length = _distance(spans, offsets)
        if length > original_distance:
            continue
        rank = length*area, length, area, width, tuple(offsets)
        if best is None or rank < best:
            best = rank
    return best[-1] if best is not None else None


def tighten_columns(columns, gate, south, spans, initial, *, clock=None):
    """Revisit each stack once its neighbors are known, without growing either axis.

    The wire cost separates into convex X and Z terms. Their minima and
    the boundaries of the forbidden rectangles suffice, even for a very
    long bus. Coordinates refer to the original unshifted columns.
    """
    moves = list(initial)
    incident = [[] for _ in columns]
    for net in spans:
        for end in net:
            if end[0] != -1:
                incident[end[0]].append((end, net))

    def box(i):
        a,b,north,escape = columns[i]
        dx,dz = moves[i]
        return a+dx,b+dx,north+dz,south+dz,escape

    def adjust(i):
        old = moves[i]
        a,b,north,escape = columns[i]
        bounds = [(*gate,south,0), *(box(j) for j in range(len(columns)))]
        west = min(r[0] for r in bounds)-a
        east = max(r[1] for r in bounds)-b
        rear = min(r[2] for r in bounds)-north
        del bounds[i+1]
        moves[i] = None
        contacts = _attached(incident[i], moves)
        moves[i] = old
        if not contacts:
            return
        anchors, changes = [], []
        target = 0
        for x,y,z,_,count,left,right,front,pins in contacts:
            anchors.extend((left-x,right-y))
            changes.append((front-z,pins+count))
            target += pins
        for dz,weight in sorted(changes):
            target -= weight
            if target <= 0:
                break
        xs = {old[0], west, east, median_low(anchors)}
        zs = {old[1], rear, 0, dz}
        for left,right,top,face,gap in bounds:
            xs.update((left-b-SIDE_GAP-1, right-a+SIDE_GAP+1))
            zs.update((top-south-escape, face+gap-north))

        def horizontal(dx):
            return sum(max(0,left-x-dx)+max(0,y+dx-right)
                       for x,y,_,_,_,left,right,_,_ in contacts)

        def vertical(dz):
            return sum(total+count*(dz-front)+(pins+count)*max(0,front-z-dz)
                       for _,_,z,total,count,_,_,front,pins in contacts)

        z_order = sorted((vertical(v),abs(v-old[1]),v) for v in zs if rear <= v <= 0)
        best = horizontal(old[0])+vertical(old[1]),0,*old
        for dx in sorted(x for x in xs if west <= x <= east):
            cost = horizontal(dx)
            blockers = [(top-south-escape,face+gap-north) for left,right,top,face,gap in bounds
                        if a+dx <= right+SIDE_GAP and b+dx >= left-SIDE_GAP]
            for z_cost,shift,v in z_order:
                if cost+z_cost >= best[0]:
                    break
                if not any(low < v < high for low,high in blockers):
                    best = (cost+z_cost,abs(dx-old[0])+shift,dx,v)
                    break
        moves[i] = best[2:]

    # Prioritize the counter and broad buses on the first pass. A short
    # reverse pass can reclaim the gap freed by a later insertion.
    order = sorted(range(len(columns)), key=lambda i:(i != clock, -len(incident[i]), i))
    for i in (*order,*reversed(order)):
        adjust(i)
    if _distance(spans, moves) > _distance(spans, initial):
        raise ValueError("stack refinement lengthened the pin paths")
    return tuple(moves)


def cluster_trials(parts, *, provisional, shell_origin, left, right, north):
    """Keep the first packing available if moving neighboring stacks hurts timing."""
    gate = Vec3(left, shell_origin.y, shell_origin.z)
    stacks = _groups(parts, gate, right-left)
    owner = {name: i for i, (_, _, names) in enumerate(stacks) for name in names}
    spans = tuple(_spans(provisional, parts, owner, shell_origin))
    columns = []
    for a, b, names in stacks:
        levels = {point.y for name in names
                  for bank in (parts[name].input_ports, parts[name].output_ports)
                  for pins in bank.values() for point in pins if point.z == shell_origin.z}
        clearance = max(12, 6*len(levels)+3)
        columns.append((a, b, min(parts[name].bounds.min.z for name in names), clearance))
    offsets = pack_columns(columns, (left, right, north), shell_origin.z, spans)
    if offsets is None:
        return
    def move(steps):
        return _translate(parts, {name: Vec3(steps[i][0], 0, steps[i][1]) for name,i in owner.items()})
    yield "tight-clustered", move(offsets)
    adjusted = tighten_columns(columns, (left,right,north), shell_origin.z, spans, offsets,
                               clock=owner.get("u_clock_control"))
    if adjusted != offsets:
        yield "tight-neighbors", move(adjusted)
    from .band_placement import band_offsets
    bands = band_offsets(columns, (left, right, north), shell_origin.z, spans, adjusted,
                         clock=owner.get("u_clock_control"))
    if bands is not None:
        yield "tight-bands", move(bands)


def cluster_components(parts, **geometry):
    """Return the initial rigid packing without the secondary wire trial."""
    return next((group for _,group in cluster_trials(parts, **geometry)), None)
