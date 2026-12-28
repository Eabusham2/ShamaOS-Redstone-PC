"""Place complete stacked modules above the low end of the immutable clock."""
from __future__ import annotations

from dataclasses import replace
from itertools import combinations

from .cluster_placement import pack_columns, tighten_columns
from .compact_placement import SIDE_GAP, _translate
from .fold_placement import _distance, _groups, _spans
from .model import Vec3


def _bundle(columns, spans, clock, moves):
    """Treat the clock and its extra tier as one column, keeping individual taps."""
    remain = [i for i in range(len(columns)) if i not in moves]
    index = {old: new for new,old in enumerate(remain)}
    index[-1] = -1
    packed = []
    for net in spans:
        ends = {}
        for i, left, right, north, total, count in net:
            if i in moves:
                delta = moves[i]
                left += delta.x
                right += delta.x
                north += delta.z
                total += count * delta.z
                i = clock
            j = index[i]
            lo, hi, z, t, n = ends.get(j, (left, right, north, 0, 0))
            ends[j] = (min(lo, left), max(hi, right), min(z, north), t+total, n+count)
        if len(ends) > 1:
            packed.append(tuple((j, *v) for j,v in ends.items()))
    return [columns[i] for i in remain], tuple(packed), index


def counter_offsets(columns, heights, gate, south, spans, clock, low):
    """Fill one upper row and repack the exposed edges.

    Positions are in blocks. The tower and counter stay rigidly joined.
    Leave room on the south face of every upper tier for its own stairs.
    """
    floor = low.max.y + SIDE_GAP + 1
    left, right = low.min.x+SIDE_GAP, low.max.x-SIDE_GAP
    fits = []
    for i,(a,b,top,escape) in enumerate(columns):
        base, highest, ceiling = heights[i]
        if (i != clock and base <= floor and highest + floor-base <= ceiling
                and b-a <= right-left and top+low.max.z-escape-south >= low.min.z):
            fits.append(i)
    # Rank nearby groups before trying the more expensive packing passes.
    # Keep the order of the existing bus-sorted row.
    windows = []
    for start in range(len(fits)):
        cursor, area, moves = left, 0, {}
        for i in fits[start:]:
            a,b,top,escape = columns[i]
            if cursor + b-a > right:
                break
            moves[i] = Vec3(cursor-a, floor-heights[i][0], low.max.z-escape-south)
            area += (b-a+1)*(south-top+1)
            cursor += b-a+1+SIDE_GAP
        if moves:
            windows.append((area, moves, right+1+SIDE_GAP-cursor))
    best = None
    for _, moves, slack in sorted(windows, key=lambda item: -item[0])[:3]:
        # Try both edges. The time bus spans nearly the whole counter.
        for inset in sorted({0, slack}):
            fixed = {i: v.offset(dx=inset) for i,v in moves.items()}
            compact, nets, indices = _bundle(columns, spans, clock, fixed)
            shifts = pack_columns(compact, gate, south, nets)
            if shifts is None:
                shifts = ((0, 0),)*(len(compact)+1)
            shifts = tighten_columns(compact, gate, south, nets, shifts, clock=indices[clock])
            result = []
            for i in range(len(columns)):
                dx, dz = shifts[indices[clock if i in fixed else i]]
                result.append(fixed.get(i, Vec3(0,0,0)).offset(dx=dx,dz=dz))
            length = _distance(spans, [(v.x,v.z) for v in result]+[(0,0)])
            bounds = [gate, *((a+d.x,b+d.x,z+d.z) for (a,b,z,_),d in zip(columns,result,strict=True))]
            width = max(b for _,b,_ in bounds) - min(a for a,_,_ in bounds)+1
            depth = south - min(z for _,_,z in bounds)+1
            score = length*width*depth, length, width*depth
            if best is None or score < best[0]:
                best = score, result
    if best is None or best[0][1] > _distance(spans, [(0,0)]*(len(columns)+1)):
        return None
    return best[1]


def share_counter_space(parts, *, provisional, shell_origin, left, right, north, roof,
                        underpass=False, shelf=False, device_slots=None):
    """Offer one clock-sharing candidate to the same router and timing checks."""
    from .hardware.clock_control import ClockControlPartition

    name = "u_clock_control"
    if type(parts.get(name)) is not ClockControlPartition:
        return None
    clock = replace(parts[name], share_counter_space=True, counter_underpass=underpass, counter_shelf=shelf)
    boxes = clock.collision_boxes
    if len(boxes) != (4 if shelf else 2 if underpass else 3):
        return None
    gate = Vec3(left, shell_origin.y, shell_origin.z)
    stacks = _groups(parts, gate, right-left)
    owners = {key: i for i,(_,_,group) in enumerate(stacks) for key in group}
    if stacks[owners[name]][2] != [name]:
        return None
    spans = tuple(_spans(provisional, parts, owners, shell_origin, port_pitch=3 if underpass else None,
                         device_slots=device_slots))
    columns, heights = [], []
    for a, b, group in stacks:
        levels = {pin.y for key in group
                  for ports in (parts[key].input_ports, parts[key].output_ports)
                  for pins in ports.values() for pin in pins if pin.z == shell_origin.z}
        columns.append((a,b,min(parts[key].bounds.min.z for key in group),max(12,6*len(levels)+3)))
        heights.append((min(parts[key].bounds.min.y for key in group),
                        max(parts[key].bounds.max.y for key in group),
                        min(roof, *(parts[key].maximum_y for key in group))))
    from .infill_placement import gpu_shelf, overpass_offsets
    options = {}
    if shelf:
        fixed = gpu_shelf(columns,heights,shell_origin.z,boxes[3],owners, extend=clock.folded)
        if fixed is None:
            return None
        options["shelf_moves"] = fixed
    choose = overpass_offsets if underpass else counter_offsets
    moves = choose(columns, heights, (left,right,north), shell_origin.z, spans, owners[name], boxes[1],**options)
    if moves is None:
        return None
    result = _translate({**parts, name: clock}, {key: moves[i] for key,i in owners.items()})
    for first, second in combinations(result.values(), 2):
        a = first.collision_boxes if first is result[name] else (first.bounds,)
        b = second.collision_boxes if second is result[name] else (second.bounds,)
        if any(u.intersects(v) for u in a for v in b):
            raise ValueError("clock overlap after vertical packing")
    return result
