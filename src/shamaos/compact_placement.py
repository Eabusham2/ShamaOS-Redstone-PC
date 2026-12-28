"""Pack intact circuits around the real gate row behind the external ports."""

from __future__ import annotations

from dataclasses import dataclass
from statistics import median_low

from .fold_placement import _distance, _spans
from .model import Vec3

# Keep room for a case on both sides. Vertical pin clearance and the
# shell's own stair allocator still have to pass for every proposed move.
SIDE_GAP = 4
TIER_GAP = 2


def packed_front(physical, *, pitch=4, device_slots=None):
    """Fit the two port banks to the chosen slots, retaining every bit identity.

    A span between two pin sets is minimized on an interval of offsets.
    The median of all interval ends minimizes their sum. Bound that optimum
    to the original port rectangle to avoid extending either side.
    """
    if pitch not in (3,4):
        raise ValueError("compact shell contacts require a three- or four-block pitch")
    pins = sorted(p for vectors in (physical.input_ports, physical.output_ports)
                  for vector in vectors.values() for p in vector)
    if not pins:
        return {}
    if any(b.x-a.x < 4 for a,b in zip(pins, pins[1:])):
        raise ValueError("external pin strip does not have independent four-block contacts")
    if device_slots is None:
        slots = {p:pitch*i for i,p in enumerate(pins)}
    else:
        if set(device_slots) != set(pins):
            raise ValueError("device strip does not contain every physical pin")
        xs = sorted(device_slots.values())
        if any(b-a < 3 for a,b in zip(xs,xs[1:])):
            raise ValueError("device columns overlap")
        slots = {p:device_slots[p]-xs[0] for p in pins}
    anchors = []
    for net in physical.nets:
        internal, external = [], []
        for end in (net.source, *net.sinks):
            if end.name.startswith("port:"):
                external.append(slots[end.pos])
            else:
                internal.append(end.pos.x)
        if internal and external:
            anchors.extend((min(internal)-min(external), max(internal)-max(external)))
    left, right = pins[0].x, pins[-1].x - max(slots.values())
    start = max(left, min(median_low(anchors), right)) if anchors else (left+right)//2
    return {p:start+index for p,index in slots.items()}


def native_extent(provisional, shell):
    """Only the gates occupy this row. The exterior pins move forward before routing."""
    dx = shell.x - provisional.origin.x
    left = right = None
    north = shell.z
    for name, origin in provisional.cell_origins.items():
        for block in provisional.cell_template(name).emitter(origin, "shell-cell"):
            x = block.pos.x + dx
            left = x if left is None else min(left, x)
            right = x if right is None else max(right, x)
            north = min(north, shell.z + block.pos.z - provisional.origin.z)
    if left is None:
        # A pass-through shell has only external pins and no local cells.
        pins = [p.x + dx for bank in (provisional.input_ports, provisional.output_ports)
                for vector in bank.values() for p in vector]
        left = right = (min(pins) + max(pins)) // 2 if pins else shell.x
    return left, right, north


@dataclass(frozen=True)
class _Stack:
    members: tuple[str, ...]
    width: int


def _stacks(names, parts, minimum_y, roof):
    """Shortest row of ordered stacks, allowing a tier to span the old shell break."""
    best = [((0, minimum_y-1), ())] + [None] * len(names)
    for start in range(len(names)):
        width = 0
        floor = minimum_y
        (length, highest), prefix = best[start]
        for end in range(start, len(names)):
            part = parts[names[end]]
            if end != start and part.top == "shama_clock_control":
                break
            top = floor + part.bounds.size.y - 1
            if top > min(roof, part.maximum_y):
                break
            width = max(width, part.bounds.size.x)
            # Among equally narrow columns prefer the lowest common
            # wiring plane. This shortens stairs on the entire machine.
            cost = length + width + SIDE_GAP, max(highest,top)
            if best[end+1] is None or cost < best[end+1][0]:
                best[end+1] = cost, (*prefix, _Stack(names[start:end+1], width))
            if part.top == "shama_clock_control":
                break
            floor = top + TIER_GAP + 1
    if best[-1] is None:
        raise ValueError("the grounded component row leaves the shell envelope")
    return best[-1][1]


def _translate(parts, shifts):
    """Move complete modules and require identical local coordinates on every bus."""
    result = {}
    for name, part in parts.items():
        delta = shifts[name]
        other = part.translated(delta) if delta != Vec3(0, 0, 0) else part
        if (type(other) is not type(part) or other.top != part.top or other.bounds.size != part.bounds.size
                or other.bounds.min != part.bounds.min.offset(delta.x, delta.y, delta.z)
                or other.surface_y != part.surface_y or other.maximum_y != part.maximum_y):
            raise ValueError("tight placement changed the component envelope")
        for before, after in ((part.input_ports, other.input_ports), (part.output_ports, other.output_ports)):
            if {k: tuple(p.offset(delta.x, delta.y, delta.z) for p in v) for k, v in before.items()} != after:
                raise ValueError("tight placement changed a component pin")
        result[name] = other
    return result


def _stack_offsets(stacks, parts, split, left, right, minimum_y, alignment):
    # Keep every component on the original Z face. Only the split between
    # columns changes, so this search never needs another path through a gate.
    cursor = left - sum(s.width + SIDE_GAP for s in stacks[:split])
    shifts = {}
    for i, stack in enumerate(stacks):
        if i == split:
            cursor = right + SIDE_GAP + 1
        floor = minimum_y
        for name in stack.members:
            box = parts[name].bounds
            inset = (stack.width - box.size.x) * alignment // 2
            shifts[name] = Vec3(cursor + inset - box.min.x, floor - box.min.y, 0)
            floor += box.size.y + TIER_GAP
        cursor += stack.width + SIDE_GAP
    return shifts


def _adjust_tiers(stacks, names, parts, nets, shifts):
    """Slide narrower tiers to minimize incident bus spans within their column."""
    index = {name:i for i,name in enumerate(names)}
    incident = [[] for name in names]
    for net in nets:
        for i, lo, hi, *_ in net:
            if i != -1:
                incident[i].append((net,lo,hi))
    limits = {}
    for stack in stacks:
        left = min(parts[n].bounds.min.x + shifts[n].x for n in stack.members)
        for n in stack.members:
            b = parts[n].bounds
            if b.size.x < stack.width:
                limits[n] = left-b.min.x, left+stack.width-1-b.max.x
    offsets = [shifts[name].x for name in names] + [0]
    for sweep in (tuple(limits), tuple(reversed(limits))):
        for name in sweep:
            i = index[name]
            anchors = []
            for net,lo,hi in incident[i]:
                anchors.append(min(a+offsets[j] for j,a,*_ in net if j!=i)-lo)
                anchors.append(max(b+offsets[j] for j,_,b,*_ in net if j!=i)-hi)
            if anchors:
                low, high = limits[name]
                offsets[i] = min(high,max(low,median_low(anchors)))
    return {name: Vec3(offsets[i],shifts[name].y,0) for i,name in enumerate(names)}


def compact_rows(parts, *, provisional, shell_origin, minimum_y, roof, device_slots=None):
    """Choose a few high-value trials before running the physical router.

    Rank both edges and the center of each stack using the real endpoints
    of every shared bus. A route and a projected chunk union, never this
    estimate, decide whether any trial is used.
    """
    names = tuple(sorted(parts, key=lambda n: (parts[n].bounds.min.x, n)))
    if any(p.bounds.min.y != minimum_y or p.bounds.max.z != shell_origin.z
           or p.bounds.max.y > min(roof, p.maximum_y) for p in parts.values()):
        raise ValueError("tight placement needs a complete grounded row")
    left, right, north = native_extent(provisional, shell_origin)
    stacks = _stacks(names, parts, minimum_y, roof)
    indices = {name: i for i, name in enumerate(names)}
    nets = tuple(_spans(provisional, parts, indices, shell_origin))
    tried = set()
    ranks = []
    for split in range(len(stacks)+1):
        for alignment in (1, 0, 2):
            shifts = _stack_offsets(stacks, parts, split, left, right, minimum_y, alignment)
            key = tuple(shifts[name] for name in names)
            if key in tried:
                continue
            tried.add(key)
            offsets = [(shift.x, 0) for shift in key] + [(0, 0)]
            distance = _distance(nets, offsets)
            ranks.append((distance, split, alignment, shifts))
    # A second inset can let a stair start much closer to the front.
    # Keep evaluations bounded even when the complete system has many buses.
    trials = sorted(ranks, key=lambda r: r[0])[:3]
    nearest = None
    for _, split, alignment, shifts in trials:
        group = _translate(parts, shifts)
        if nearest is None:
            nearest = group
        yield f"tight-{split}-{('left','center','right')[alignment]}", group
    # Each narrow tier may use a different inset. Rebind only when its
    # net span is better than all the rigid alignments above.
    adjusted = _adjust_tiers(stacks, names, parts, nets, trials[0][3])
    if _distance(nets, [(adjusted[n].x,0) for n in names]+[(0,0)]) < trials[0][0]:
        nearest = _translate(parts, adjusted)
        yield "tight-pin-aligned", nearest
    if len(stacks) > 1:
        from .fold_placement import fold_components
        from .shell_placement import use_clock_front
        gate = Vec3(left, shell_origin.y, shell_origin.z)
        corner = use_clock_front(nearest, shell_origin=gate, native_width=right-left)
        if corner is not None:
            yield "tight-clock-front", corner
        folded = fold_components(nearest, provisional=provisional, shell_origin=shell_origin,
                                 native_width=right-left, gate_edge=(left,north))
        if folded is not None:
            yield "tight-folded", folded
        from .cluster_placement import cluster_trials
        for label,group in cluster_trials(nearest, provisional=provisional, shell_origin=shell_origin,
                                          left=left, right=right, north=north):
            if folded is None or any(p.bounds != folded[name].bounds for name,p in group.items()):
                yield label, group
        from .clock_placement import share_counter_space
        overhead = share_counter_space(nearest, provisional=provisional, shell_origin=shell_origin,
                                       left=left, right=right, north=north, roof=roof)
        if overhead is not None:
            yield "tight-over-counter", overhead
        for suffix,shelf in (("deck",False),("shelf",True)):
            raised = share_counter_space(nearest, provisional=provisional, shell_origin=shell_origin,
                left=left,right=right,north=north,roof=roof,underpass=True,shelf=shelf,
                device_slots=device_slots)
            if raised is not None:
                yield "tight-counter-"+suffix, raised
                if shelf:
                    for label, aligned in _video_candidates(raised, provisional, shell_origin):
                        yield "tight-counter-"+label, aligned


def video_bus_offsets(boxes, links, *, shared_bus=False, balanced=False):
    """Center the long GPU runs and the display inputs over the CPU outlets.

    `links` lists (owner, contact X) pairs with the driver first. Each
    module keeps all of its original pin ordering. Move the front group
    rigidly, so the two private stacks keep their matching faces. The
    candidate goes through the same routing, setup and hold tests as the
    original arrangement before it can be selected.
    """
    if not {"u_cpu", "u_gpu", "u_display_bridge"} <= boxes.keys():
        return {}
    cpu = boxes["u_cpu"]
    front = {name for name, box in boxes.items() if box[2] > cpu[3]}
    if "u_display_bridge" not in front or boxes["u_gpu"][3] >= cpu[2]:
        return {}
    external, video, bridge, processor = [], [], [], []
    shared = 0
    for link in links:
        pins = dict(link)
        if "u_cpu" in pins:
            processor.append(pins["u_cpu"])
        if len(link) == 2 and link[0][0] == "u_cpu" and None in pins:
            external.append(pins["u_cpu"])
        if (link[0][0] == "u_cpu" and "u_gpu" in pins and "u_flash" in pins
                and "u_flash" in front):
            shared += 1
        if "u_gpu" in pins and not front.isdisjoint(pins):
            video.append(pins["u_gpu"])
            if "u_display_bridge" in pins:
                bridge.append(pins["u_display_bridge"])
    if not external or not video or not bridge:
        return {}

    target = median_low(external)
    # Adjacent ports need three independent blocks per staircase.
    # Give the two ends of a parallel video transfer neighboring strips
    # instead of forcing the router to untangle coincident landings.
    separation = ((3*len(bridge)+15)//16)*16 if len(bridge)>1 else 0
    if shared_bus:
        # The GPU and flash also listen to the CPU request bus. Keep
        # these landing columns together instead of threading the front
        # video inputs through them. No width is added to the outer box.
        if not shared:
            return {}
        separation += ((3*shared+15)//16)*16
    west = min(b[0] for b in boxes.values())
    east = max(b[1] for b in boxes.values())
    shifts = {}
    # Wide debug and memory interfaces can pull the median far from the
    # other CPU pins. Try the midpoint of both medians for the GPU alone.
    gpu_center = (target+median_low(processor))//2 if balanced else target
    for group, contacts, center in ((front, bridge, target-separation), ({"u_gpu"}, video, gpu_center)):
        low = west - min(boxes[k][0] for k in group)
        high = east - max(boxes[k][1] for k in group)
        for k in group:
            a, b, north, south = boxes[k]
            for name, (x0, x1, z0, z1) in boxes.items():
                if name in group or z0 > south or z1 < north:
                    continue
                if x1 < a:
                    low = max(low, x1+1+SIDE_GAP-a)
                elif b < x0:
                    high = min(high, x0-1-SIDE_GAP-b)
                else:
                    # Do not split a vertical stack spanning either row.
                    return {}
        if not low <= 0 <= high:
            return {}
        dx = min(high, max(low, center-median_low(contacts)))
        if dx:
            shifts.update(dict.fromkeys(group, dx))
    return shifts


def _queue_slide(boxes, links, shifts):
    """Bring the private command banks under the same bus as the GPU.

    All four banks must be wholly behind the VRAM controller. Their new
    X interval stays within the controller's existing strip of the shelf.
    The stacked columns move together, so no bank changes level or order.
    """
    from .system_build import PRIVATE_BANKS
    banks = PRIVATE_BANKS["u_gpu"]
    if "u_vram" not in boxes or not set(banks) <= boxes.keys():
        return {}
    left, right, back, _ = boxes["u_vram"]
    if any(boxes[b][3]+SIDE_GAP >= back for b in banks):
        return {}
    west = min(boxes[b][0] for b in banks)
    east = max(boxes[b][1] for b in banks)
    if not left <= west <= east <= right:
        return {}
    columns, gpu = [], []
    for link in links:
        pins = dict(link)
        # Exclude the shared address and write strobe. Only private
        # word bits need a separate return column for each bank.
        if len(link) != 2 or "u_gpu" not in pins:
            continue
        for bank in banks:
            if bank in pins:
                columns.append(pins[bank])
                gpu.append(pins["u_gpu"]+shifts.get("u_gpu",0))
    if not columns:
        return {}
    # Meet the video bank partway. Keep each direction of a 32-bit
    # transfer in its own group of three-block landing columns.
    target = median_low(gpu)
    center = median_low(columns)
    difference = target-center
    step = min(abs(difference), 3*len(columns)//len(banks))
    dx = min(right-east, max(left-west, step if difference>0 else -step))
    if not dx:
        return {}
    for bank in banks:
        x0,x1,z0,z1 = boxes[bank]
        for name,(a,b,n,s) in boxes.items():
            if name in banks or name == "u_clock_control" or s < z0 or z1 < n:
                continue
            offset = shifts.get(name,0)
            if x0+dx <= b+offset+SIDE_GAP and a+offset <= x1+dx+SIDE_GAP:
                return {}
    return dict.fromkeys(banks,dx)


def _video_candidates(parts, provisional, shell):
    bounds = {n:(p.bounds.min.x, p.bounds.max.x, p.bounds.min.z, p.bounds.max.z)
              for n,p in parts.items()}
    spans = _spans(provisional, parts, {n:n for n in parts}, shell)
    links = [tuple((None if k == -1 else k, (a+b)//2) for k,a,b,_,_,_ in net)
             for net in spans]
    for label,shifts in video_trials(bounds,links):
        moved = {n:part.translated(Vec3(shifts[n],0,0)) if n in shifts else part
                 for n,part in parts.items()}
        if label == "local" and "u_clock_control" in parts:
            # A real shelf depends on the exact extent of the reset rail.
            # The horizontal model alone cannot authorize a move over it.
            regions = parts["u_clock_control"].collision_boxes
            if any(moved[name].bounds.intersects(box) for name in shifts for box in regions):
                continue
        yield label,moved


def video_trials(bounds, links):
    """Use the same complete module moves in the estimate and generator."""
    links = tuple(links)
    standard = video_bus_offsets(bounds, links)
    if standard:
        yield "video", standard
    split = video_bus_offsets(bounds, links, shared_bus=True)
    if split and split != standard:
        yield "bus", split
    if split:
        local = video_bus_offsets(bounds,links,shared_bus=True,balanced=True)
        queue = _queue_slide(bounds,links,local)
        if local and queue:
            yield "local", {**local,**queue}


def _align_video(parts, provisional, shell):
    return next((candidate for name,candidate in _video_candidates(parts,provisional,shell)
                 if name == "video"), None)


def tier_order(logic):
    """Put wide modules below narrow ones, with busy faces near the wiring.

    Reorder only simple stacks with exactly the original tier spacing.
    The XZ projection of every component is identical, so the existing
    footprint applies. The router rebinds each input and output from scratch.
    """
    from collections import Counter
    from fractions import Fraction

    parts = dict(logic.partitions)
    groups = []
    for name in sorted(parts, key=lambda n:(parts[n].bounds.max.z,parts[n].bounds.min.x,n)):
        b = parts[name].bounds
        if not groups or b.max.z != groups[-1][0] or b.min.x > groups[-1][1]:
            groups.append([b.max.z,b.max.x,[name]])
        else:
            groups[-1][1] = max(groups[-1][1],b.max.x)
            groups[-1][2].append(name)

    loads = Counter()
    for net in logic.shell.physical.nets:
        for end in (net.source,*net.sinks):
            if end.name.startswith("macro:"):
                owner = end.name.removeprefix("macro:").lstrip("\\").rsplit("[",1)[0]
                loads[owner] += 1
    zero = Vec3(0,0,0)
    shifts = dict.fromkeys(parts,zero)
    for _,_,group in groups:
        if len(group) < 2 or any(parts[k].top == "shama_clock_control" for k in group):
            continue
        group.sort(key=lambda k:parts[k].bounds.min.y)
        if any(parts[b].bounds.min.y != parts[a].bounds.max.y + TIER_GAP+1
               for a,b in zip(group,group[1:])):
            continue
        def rank(k):
            size = parts[k].bounds.size
            return -size.x, Fraction(loads[k],size.y)
        y = parts[group[0]].bounds.min.y
        trial = {}
        for name in sorted(group,key=rank):
            part = parts[name]
            trial[name] = Vec3(0,y-part.bounds.min.y,0)
            y += part.bounds.size.y
            if y-1 > part.maximum_y:
                break
            y += TIER_GAP
        else:
            shifts.update(trial)
    if any(v != zero for v in shifts.values()):
        return _translate(parts,shifts)
    return None
