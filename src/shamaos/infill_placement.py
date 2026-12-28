"""Fit bus-connected modules between wide components and above the counter."""
from __future__ import annotations

from collections import Counter
from itertools import combinations
from statistics import median_low

from .compact_placement import SIDE_GAP
from .model import Vec3


def _cuts(columns, gate, south, connectivity, width):
    """Keep the widest two components in separate rows, nearer the I/O first.

    Grouping the narrower components by depth avoids reserving a whole
    row for a single deep stack. Score the vertical run of each bus once
    per signal. Leave a short list for the more expensive X alignment.
    """
    widths = [b-a+1 for a,b,_,_ in columns]
    slabs = [i for i,w in enumerate(widths) if 3*w >= 2*width]
    if len(slabs) != 2 or not 4 <= len(columns) <= 18:
        return []
    sizes = [south-north+1+gap for _,_,north,gap in columns]
    others = [i for i in range(len(columns)) if i not in slabs]
    total = sum(widths[i]+SIDE_GAP for i in others)
    if total > 2*(width+SIDE_GAP):
        return []
    load = Counter()
    for ends, count in connectivity.items():
        if any(i == -1 for i,n in ends):
            for i,n in ends:
                load[i] += n*count
    first, last = sorted(slabs, key=lambda i:(-load[i],i))
    results = []
    for k in range(1,len(others)):
        for front in combinations(others,k):
            used = sum(widths[i]+SIDE_GAP for i in front)
            if max(used,total-used) > width+SIDE_GAP:
                continue
            middle = tuple(i for i in others if i not in front)
            depth = max(sizes[i] for i in front)
            back = depth + sizes[first]
            rear = back + max(sizes[i] for i in middle)
            distance = [0]*len(columns)+[0]
            distance[first], distance[last] = depth, rear
            for i in middle:
                distance[i] = back
            length = 0
            for ends, count in connectivity.items():
                if len(ends) == 2:
                    (i,a),(j,b) = ends
                    length += count*abs(distance[i]-distance[j])
                else:
                    taps = sorted(distance[i] for i,n in ends for _ in range(n))
                    center = taps[len(taps)//2]
                    length += count*sum(abs(center-d) for d in taps)
            results.append((rear+sizes[last],length,(front,(first,),middle,(last,))))
    return tuple(rows for _,_,rows in sorted(results)[:4])


def _align(columns, gate, south, edges, bands, *, reflected=False):
    """Slide and reorder complete stacks at their true widths and side gaps."""
    widths = [b-a+1 for a,b,_,_ in columns]
    width = max(widths)
    center = (gate[0]+gate[1]+1)//2
    west = center-width//2
    x = [center-w//2 for w in widths]+[0]
    def place(row):
        # Each net that crosses the row has a flat interval of optimal
        # starting positions. The median interval end minimizes their sum.
        local, end = {}, 0
        for i in row:
            local[i] = end
            end += widths[i]+SIDE_GAP
        right = west+width-end+SIDE_GAP
        internal = 0
        limits = []
        lengths = []
        for pins,count in edges.items():
            inside, outside = [], []
            for i,lo,hi in pins:
                if i in local:
                    inside.append((local[i]+lo,local[i]+hi))
                else:
                    outside.append((x[i]+lo,x[i]+hi))
            if not inside:
                continue
            a,b = min(inside)[0],max(v for _,v in inside)
            if outside:
                p,q = min(outside)[0],max(v for _,v in outside)
                limits.extend(((p-a,count),(q-b,count)))
                lengths.append((a,b,p,q,count))
            else:
                internal += (b-a)*count
        target = sum(n for _,n in limits)//2
        start = (west+right)//2
        for value,n in sorted(limits):
            target -= n
            if target <= 0:
                start = min(right,max(west,value))
                break
        length = internal + sum(n*(max(d+start,q)-min(a+start,p)) for a,d,p,q,n in lengths)
        return length, {i:left+start for i,left in local.items()}

    for sweep in range(2):
        for row in bands:
            if len(row) == 1:
                x[row[0]] = place(row)[1][row[0]]
                continue
            current = tuple(sorted(row, key=x.__getitem__,reverse=reflected and sweep == 0))
            score, placed = place(current)
            for _ in range(len(row)):
                best = score
                for k,i in enumerate(current):
                    rest = current[:k]+current[k+1:]
                    for j in range(len(current)):
                        if j == k:
                            continue
                        trial = rest[:j]+(i,)+rest[j:]
                        value, proposed = place(trial)
                        if value < best:
                            best, placed, picked = value, proposed, trial
                if best == score:
                    break
                score, current = best, picked
            for i in row:
                x[i] = placed[i]

    front = south
    shifts = [(0,0)]*(len(columns)+1)
    for r,row in enumerate(bands):
        rear = front
        for i in row:
            a,b,north,gap = columns[i]
            if r == 0:
                # Only the occupied gate row is a barrier. Modules beside
                # it may reach right up to the common face of the machine.
                face = south if x[i] > gate[1]+SIDE_GAP or x[i]+widths[i]+SIDE_GAP <= gate[0] else gate[2]-gap
            else:
                face = front-gap
            shifts[i] = x[i]-a,face-south
            rear = min(rear,north+face-south)
        front = rear
    return tuple(shifts)

def _supports(columns, heights, clock, low, south):
    """Keep the tower grounded. A rigid upper tier may project past the low base."""
    floor = low.max.y+SIDE_GAP+1
    left = low.min.x+SIDE_GAP
    limit = max(b-a+1 for a,b,*_ in columns)
    cw,ce,cn,cg = columns[clock]
    for i,(a,b,north,gap) in enumerate(columns):
        start,end,roof = heights[i]
        if i == clock or start > floor or end+floor-start > roof:
            continue
        if left+b-a-cw+1 > limit or left > ce-SIDE_GAP:
            continue
        # The lower time signals run out to the front of the clock.
        # Both sets of stairs emerge outside their own cases.
        delta = Vec3(left-a, floor-start, low.max.z-south-gap)
        envelope = cw, max(ce,b+delta.x), min(cn,north+delta.z), max(cg,gap)
        area = (min(ce,b+delta.x)-left+1)*(south-max(cn,north+delta.z)+1)
        yield area,i,delta,envelope


def _wire_cost(spans, shifts):
    """X span plus the shortest shared row on Z for an unprogrammed bus."""
    cost = 0
    for pins in spans:
        zs = []
        x0,x1 = None,None
        for i,a,b,z,total,count in pins:
            dx,dz = shifts[i]
            x0 = a+dx if x0 is None else min(x0,a+dx)
            x1 = b+dx if x1 is None else max(x1,b+dx)
            zs.extend([total//count+dz]*count)
        c = median_low(zs)
        cost += x1-x0+sum(abs(z-c) for z in zs)
    return cost


def _under_gates(columns, heights, gate, south, shifts):
    """Keep the gate row above the lower modules it can safely cover.

    The gate origin sits four blocks below the tallest stack. Leave a
    further fourteen blocks for native gates and their stair approaches.
    Preserve each other side and face gap in front-to-back order.
    """
    roof = max(heights)-18
    boxes = [(a+dx,b+dx,north,gap) for (a,b,north,gap),(dx,_) in zip(columns,shifts[:-1],strict=True)]
    def crosses(i):
        a,b,_,_ = boxes[i]
        return a<=gate[1]+SIDE_GAP and b>=gate[0]-SIDE_GAP

    opening = max((-dz for i,(_,dz) in enumerate(shifts[:-1])
                   if crosses(i) and heights[i]<=roof and south+dz+boxes[i][3]==gate[2]),default=0)
    if not opening:
        return shifts
    next_steps = list(shifts)
    placed = []
    for i in sorted(range(len(columns)),key=lambda i:-shifts[i][1]):
        a,b,north,gap = boxes[i]
        dx,dz = shifts[i]
        face = min(south,south+dz+opening)
        if crosses(i) and heights[i]>roof:
            face = min(face,gate[2]-gap)
        for left,right,back in placed:
            if a<=right+SIDE_GAP and b>=left-SIDE_GAP:
                face = min(face,back-gap)
        if face < south+dz:
            return shifts
        next_steps[i] = dx,face-south
        placed.append((a,b,north+face-south))
    return tuple(next_steps)


def gpu_shelf(columns, heights, south, shelf, owner, *, extend=False):
    """Fit intact video storage contacts above the low western counter cells.

    Place the VRAM controller on the south side and keep the queue's
    contacts near the GPU on the north. Never separate a vertically
    stacked group or cover the clock's rising reset line.
    """
    from .system_build import PRIVATE_BANKS
    banks = PRIVATE_BANKS["u_gpu"]
    names = {"u_vram",*banks}
    if not names.issubset(owner):
        return None
    adapter = owner["u_vram"]
    queue = list(dict.fromkeys(owner[n] for n in banks))
    selected = {adapter,*queue}
    if adapter in queue or any(i in selected and n not in names for n,i in owner.items()):
        return None
    floor = shelf.max.y + SIDE_GAP+1
    if any(not start <= floor or high+floor-start > roof
           for start,high,roof in (heights[i] for i in selected)):
        return None
    west, east = shelf.min.x+SIDE_GAP, shelf.max.x-SIDE_GAP
    a,b,n,g = columns[adapter]
    length = sum(columns[i][1]-columns[i][0]+1+SIDE_GAP for i in queue)-SIDE_GAP
    if max(b-a+1,length) > east-west+1:
        return None
    shifts = {adapter:Vec3((west+east-a-b)//2, floor-heights[adapter][0], shelf.max.z-south-g)}
    stop = n+shifts[adapter].z
    # A shortened raw counter can end before the video banks. Keep their
    # south faces clear and charge the entire overhang to the parent box.
    back = shelf.min.z+SIDE_GAP
    if extend:
        back = min(back, *(stop - (south-columns[i][2]+columns[i][3]) for i in queue))
    left = (west+east+1-length)//2
    for i in queue:
        a,b,n,g = columns[i]
        v = Vec3(left-a, floor-heights[i][0], back-n)
        if south+v.z+g > stop:
            return None
        shifts[i] = v
        left += b-a+1+SIDE_GAP
    return shifts


def overpass_offsets(columns, heights, gate, south, spans, clock, low, *, shelf_moves=None):
    """Rank a bounded set of rigid moves before calling the actual router."""
    from .clock_placement import _bundle
    from .cluster_placement import tighten_columns

    best = []
    reserved = shelf_moves or {}
    choices = sorted((row for row in _supports(columns,heights,clock,low,south)
                      if row[1] not in reserved),key=lambda v:(-v[0],v[1]))
    for _,i,delta,envelope in choices[:2]:
        seen = set()
        fixed = {**reserved,i:delta}
        compact, paths, ids = _bundle(columns,spans,clock,fixed)
        west, east, north, gap = envelope
        for k, move in reserved.items():
            x0, x1, z0, g = columns[k]
            west, east = min(west, x0+move.x), max(east, x1+move.x)
            north, gap = min(north, z0+move.z), max(gap, g+move.z)
        compact[ids[clock]] = west, east, north, gap
        tops = [high for j,(_,high,_) in enumerate(heights) if j not in fixed]
        tops[ids[clock]] = max(tops[ids[clock]],*(heights[j][1]+v.y for j,v in fixed.items()))
        width = max(b-a+1 for a,b,_,_ in compact)
        connectivity = Counter(tuple(sorted((j,n) for j,a,b,z,t,n in net)) for net in paths)
        edges = Counter()
        # Compress nearby bus pins for the insertion search only. The
        # subsequent slides and final rank use the original pin spans.
        unit = max(16, width//200)
        for net in paths:
            p = []
            for j,a,b,z,t,n in net:
                left = 0 if j == -1 else compact[j][0]
                p.append((j,round((a-left)/unit)*unit,round((b-left)/unit)*unit))
            edges[tuple(sorted(p))] += 1
        for rows in _cuts(compact,gate,south,connectivity,width):
            for flip in (False,True):
                offsets = _align(compact,gate,south,edges,rows,reflected=flip)
                if offsets in seen:
                    continue
                seen.add(offsets)
                offsets = tighten_columns(compact,gate,south,paths,offsets,clock=ids[clock])
                tucked = _under_gates(compact,tops,gate,south,offsets)
                if tucked != offsets and _wire_cost(paths,tucked) <= _wire_cost(paths,offsets):
                    offsets = tucked
                steps = []
                for k in range(len(columns)):
                    dx,dz = offsets[ids[clock if k in fixed else k]]
                    steps.append(fixed[k].offset(dx=dx,dz=dz) if k in fixed else Vec3(dx,0,dz))
                depth = 1+south-min(t+step.z for (_,_,t,_),step in zip(columns,steps,strict=True))
                length = _wire_cost(spans,[(v.x,v.z) for v in steps]+[(0,0)])
                best.append((length*depth,length,depth,steps))
    if not best:
        return None
    return min(best,key=lambda x:x[:3])[-1]
