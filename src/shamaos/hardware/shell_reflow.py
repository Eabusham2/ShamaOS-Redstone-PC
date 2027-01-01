"""Refit already connected height buses without moving their terminals.

A wall lead first travels on Z and X at the terminal's own height. Its
remaining climb and branch stay in one X column. Reuse that column only
over a disjoint Z interval. The horizontal trunks can cross the branches
on either of the two levels supported by both existing wire emitters.

This is a final shell pass. Start from the jointly routed and clock-matched
shell, then run the full interconnect and device qualification as usual.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import replace

from .external_router import _PrefixReservations, _VolumeIndex, _climb_headroom, _escape_points, _x_masks
from .fabric_routes import _bounds, _check_upper, _wire_length
from .height_buses import _crossings, _turn_clear
from .route_timing import delay_reader
from .shell_clock import _ack_arrivals, _routed_resources, check_clock_arrivals, fixed_wires
from .shell_columns import _reach
from ..model import Vec3
from ..placement_footprint import ChunkFootprint
from ..worldio import WorldWriteError


def _mask(first, last):
    """Inclusive interval relative to the layout's western edge."""
    return ((1 << (last-first+1))-1) << first if last >= first else 0


def _contacts(net):
    return (net.source, *net.sinks)


def _span(plan, net):
    xs = [plan.escapes[p].branch_x for p in _contacts(net)]
    return min(xs), max(xs)


def _layout(plan, *, rows=None, lower=None, escapes=None):
    rows = plan.track_zs if rows is None else tuple(rows)
    escapes = plan.escapes if escapes is None else escapes
    lowered = plan.lowered if lower is None else frozenset(plan.nets[i].name for i in lower)
    return replace(plan, track_zs=rows, lowered=lowered, escapes=escapes,
                   bounds=_bounds(escapes, rows, plan.branch_y, plan.trunk_y))


class _Deck:
    """Legal X spans on the two sides of a fixed Z routing level.

    Upper rows have the original three- or four-block pitch. Descending
    turns need one additional flat and twice the pitch. Mark the complete
    reach of every lower turn, including the block above a climbing wire.
    Each row is an X bitset. In particular, a distant landing does not
    exclude a free corridor at the same Z on the other side of the board.
    """

    def __init__(self, plan, routing, phase=0):
        self.plan = plan
        self.pitch = pitch = plan.track_spacing
        self.first = min(plan.track_zs)
        self.limit = max(e.escape_z for e in plan.escapes.values())
        self.west = plan.bounds.min.x - 4
        self.east = plan.bounds.max.x + 4
        start = next((z for n,z in zip(plan.nets,plan.track_zs,strict=True)
                      if n.name in plan.lowered), self.first + phase*pitch)
        self.phase = start % (2*pitch)
        self.blocked = defaultdict(int)
        self.top = defaultdict(int)
        self.spans = []
        self.limits = []
        self._approaches(routing)
        for net, row in zip(plan.nets, plan.track_zs, strict=True):
            lo, hi = _span(plan, net)
            # Leave four blocks from one trunk end to the next.
            span = _mask(lo-self.west, hi+3-self.west)
            self.spans.append(span)
            self.limits.append(min(plan.escapes[p].escape_z for p in _contacts(net))-13)
            if net.name in plan.lowered:
                if row % (2*pitch) != self.phase or self.blocked[row] & span:
                    raise ValueError("occupied lower shell corridor")
                self.blocked[row] |= span
            else:
                if (row-self.first) % pitch or self.top[row] & span:
                    raise ValueError("overlapping or off-grid upper shell trunks")
                self.top[row] |= span

    def _exclude(self, x0, x1, z0, z1):
        x0, x1 = sorted((x0,x1))
        z0, z1 = sorted((z0,z1))
        bits = _mask(max(0,x0-1-self.west), min(self.east,x1+1)-self.west)
        if not bits:
            return
        # For row z the northbound descending turn can touch z..z+5.
        lo, hi = max(self.first,z0-6), min(self.limit,z1+1)
        step = 2*self.pitch
        for row in range(lo+(self.phase-lo)%step, hi+1, step):
            self.blocked[row] |= bits

    def _approaches(self, routing):
        # A lower trunk is four below the branch. Reserve the approaches
        # until three below that trunk, including supports and stair heads.
        level = self.plan.branch_y
        floor = level-7
        for p, arm in self.plan.escapes.items():
            x, z = arm.branch_x, arm.escape_z
            direction = arm.branch_direction
            self._exclude(x, x, z, z+6*direction)
            if arm.wall_lead_z is not None:
                lead = arm.wall_lead_z
                if p.y >= floor:
                    self._exclude(p.x, p.x, p.z, lead)
                    self._exclude(p.x, x, lead, lead)
                # A facing pair climbs south. The final three rises can
                # encounter one two-block refresh plateau. Include any
                # flat tail at the top of a longer-than-minimum landing.
                distance = (z-lead)*direction
                extra = distance-_reach(p, level)
                if extra < 0:
                    raise ValueError("unsupported wall turn")
                self._exclude(x, x, z, z-direction*min(distance,7+extra))
            elif arm.escape_x is not None:
                if p.y >= floor:
                    self._exclude(p.x, arm.escape_x, p.z, p.z)
                self._exclude(arm.escape_x, arm.escape_x, p.z, z)
                self._exclude(arm.escape_x, x, z, z)
            else:
                if p.y >= floor:
                    self._exclude(p.x, p.x, p.z, z)
                self._exclude(p.x, x, z, z)
        for box in routing.obstacle_bounds:
            if box.max.y >= floor:
                self._exclude(box.min.x, box.max.x, box.min.z, box.max.z)
        for block in routing.obstacles:
            p = block.pos
            if p.y >= floor:
                self._exclude(p.x, p.x, p.z, p.z)

    @staticmethod
    def _available(deck, mask, low, high, step, phase):
        row = high - (high-phase) % step
        while row >= low and deck.get(row,0) & mask:
            row -= step
        return row if row >= low else None

    def fit(self, fixed, *, initial=False):
        # Each accepted move releases the old row immediately. Start with
        # the longest northward detours, then slide their neighbors into
        # the freed spans without pushing any wire farther from its pins.
        rows = list(self.plan.track_zs)
        lower = {i for i,n in enumerate(self.plan.nets) if n.name in self.plan.lowered}
        indices = [i for i in range(len(rows)) if i not in fixed and self.limits[i]>rows[i]]
        if initial:
            for i in sorted(indices, key=rows.__getitem__):
                mask = self.spans[i]
                z = self._available(self.blocked,mask,rows[i]+12,self.limits[i],2*self.pitch,self.phase)
                if z is not None:
                    self.top[rows[i]] ^= mask
                    self.blocked[z] |= mask
                    lower.add(i)
                    rows[i] = z
        for _ in range(3):
            changed = False
            for i in sorted(indices, key=lambda i:-rows[i]):
                old, mask, cap = rows[i], self.spans[i], self.limits[i]
                # A plane transition must save at least a complete
                # repeater run. Final delays still come from the emitters.
                low = old + (12 if i in lower else 1)
                above = self._available(self.top, mask, low, cap, self.pitch, self.first)
                low = max(old + (1 if i in lower else 12), old if above is None else above+1)
                below = self._available(self.blocked, mask, low, cap, 2*self.pitch, self.phase)
                if above is None and below is None:
                    continue
                changed = True
                (self.blocked if i in lower else self.top)[old] ^= mask
                if below is not None:
                    rows[i] = below
                    self.blocked[below] |= mask
                    lower.add(i)
                else:
                    rows[i] = above
                    self.top[above] |= mask
                    lower.discard(i)
            if not changed:
                break
        return _layout(self.plan, rows=rows, lower=lower)


def _prefixes(plan, routing):
    """Rebuild horizontal leads and fixed stair reservations from actual pins.

    Wall rises stay in one X column. _Columns reserves their complete Z
    intervals separately so releasing one such column never releases an
    unrelated wire. The masks below retain every flat lead at its true Y.
    """
    from .register_leads import RegisterEscape
    pool = _PrefixReservations(plan.escapes, routing.obstacles)
    guard = pool.blocked_wires
    # This index includes all terminals and active obstacles as well.
    pool.reserved = guard
    for point, arm in plan.escapes.items():
        start = point
        if arm.wall_lead_z is not None:
            lead = arm.wall_lead_z
            guard.update_z(point, *sorted((point.z,lead)))
            guard.update_x(Vec3(point.x,point.y,lead), *sorted((point.x,arm.branch_x)))
            continue
        if arm.escape_x is None:
            guard.update_z(point, *sorted((point.z,arm.escape_z)))
            start = Vec3(point.x,point.y,arm.escape_z)
        if isinstance(arm, RegisterEscape):
            foot = arm.foot(plan.branch_y)
            guard.update_x(start, *sorted((start.x,foot.x)))
            start = foot
        path = _escape_points(start, arm.escape_z, arm.branch_x, plan.branch_y, arm.escape_x)
        pool.heads.update(_climb_headroom(path))
        guard.update(path)
    return pool


class _Columns:
    """Reserve each climb and Z branch with an extra three blocks at both ends.

    Rounding to a 32-block strip can only remove opportunities. The final
    geometry is also checked with the precise intervals, independent of
    these temporary allocation masks.
    """

    def __init__(self, plan):
        self.west = plan.bounds.min.x-4
        self.radius = plan.column_pitch-1
        self.columns = defaultdict(int)
        self.turns = defaultdict(int)
        self.leads = defaultdict(int)
        for net, row in zip(plan.nets,plan.track_zs,strict=True):
            for point in _contacts(net):
                arm = plan.escapes[point]
                self.reserve(row,arm)
                if arm.wall_lead_z is not None:
                    lo, hi = sorted((point.x,arm.branch_x))
                    self.leads[point.y,arm.wall_lead_z] |= _mask(lo-self.west,hi-self.west)
            if net.name in plan.lowered:
                # Invert _Deck._exclude for a moving wall landing. Its
                # uppermost approaches occupy escape_z-6..escape_z+7.
                lo, hi = _span(plan, net)
                bits = _mask(lo-1-self.west,hi+4-self.west)
                for k in range((row-9)//8,(row+14)//8+1):
                    self.turns[k] |= bits

    def reserve(self, row, arm):
        x = arm.branch_x-self.west
        mask = _mask(x-self.radius,x+self.radius)
        last = arm.escape_z if arm.wall_lead_z is None else arm.wall_lead_z
        # Paired runs meet between the two terminals. Keep both
        # intervals, including the arm approaching from the north.
        for k in range((min(row,last)-3)//32,(max(row,last)+3)//32+1):
            self.columns[k] |= mask

    def available(self, row, arm):
        used = self.turns[arm.escape_z//8]
        for k in range(row//32,arm.wall_lead_z//32+1):
            used |= self.columns[k]
        return ~used

    def blocked(self, point, arm, level):
        # A single lookup per stair elevation filters whole X intervals.
        # A surviving column still requires a literal bend and stair check.
        front = arm.wall_lead_z
        result = 0
        for dy, (a,b) in _crossings(level-point.y,-1).items():
            for z in range(front-b,front-a+1):
                if dy or z != front:
                    result |= self.leads.get((point.y+dy,z),0)
        return result | (result<<1) | (result>>1)


def _targets(plan, fixed, slots):
    """Move only the outside taps toward the next tap and their own pins."""
    escapes = plan.escapes
    offers = []
    for i, net in enumerate(plan.nets):
        if i in fixed:
            continue
        pins = sorted(_contacts(net), key=lambda p:escapes[p].branch_x)
        for p, peer, sign in ((pins[0],pins[1],-1), (pins[-1],pins[-2],1)):
            arm = escapes[p]
            x = arm.branch_x
            if (arm.wall_lead_z is None or p.y > plan.branch_y-8 or
                    arm.wall_lead_z-arm.escape_z != _reach(p,plan.branch_y)):
                continue
            if sign < 0:
                lo, hi = x+10, min(p.x-6,escapes[peer].branch_x-4)
            else:
                lo, hi = max(p.x+6,escapes[peer].branch_x+4), x-10
            if lo > hi:
                continue
            extent = _mask(lo-slots.west,hi-slots.west)
            hits = extent & slots.available(plan.track_zs[i],arm)
            if hits:
                nearest = _closest(hits,sign)
                offers.append((-abs(x-slots.west-nearest),i,p,sign,extent,peer))
    return sorted(offers)


def _closest(mask, sign):
    return (mask & -mask).bit_length()-1 if sign > 0 else mask.bit_length()-1


def _clear(pool, volumes, point, arm, level, x, sign, *, checking=False):
    corner = Vec3(x,point.y,arm.wall_lead_z)
    # Lift just the incoming dust and its adjacent point at this bend.
    # During selection one further point still belongs to the old lead.
    prior = [corner,corner.offset(dx=-sign)]
    if not checking:
        prior.append(corner.offset(dx=sign))
    guard = pool.blocked_wires
    if not all(v in guard for v in prior):
        raise ValueError("missing original wall approach")
    for v in prior:
        guard.discard(v)
    try:
        return _turn_clear(pool,volumes,corner,x,level,corner.z,arm.escape_z,arm.branch_direction) is not None
    finally:
        guard.update(prior)


def _shorten(plan, fixed, pool, volumes):
    slots = _Columns(plan)
    escapes = dict(plan.escapes)
    count = 0
    for _,i,p,sign,extent,peer in _targets(plan,fixed,slots):
        old = escapes[p]
        options = extent & slots.available(plan.track_zs[i],old)
        # The other external tap can already have moved.
        neighbor = escapes[peer].branch_x-slots.west
        if sign > 0:
            options &= -1 << (neighbor+4)
        else:
            options &= (1 << max(0,neighbor-3))-1
        if not options:
            continue
        options &= ~slots.blocked(p,old,plan.branch_y)
        # Try nearby columns first and then skip past a blocked corridor.
        for skip in (4,12,36,0):
            if not options:
                break
            n = _closest(options,sign)
            x = n+slots.west
            if not _clear(pool,volumes,p,old,plan.branch_y,x,sign):
                options &= (-1 << (n+skip)) if sign>0 else (1 << max(0,n-skip+1))-1
                continue
            moved = replace(old,branch_x=x)
            escapes[p] = moved
            slots.reserve(plan.track_zs[i],moved)
            # The only released flat is this terminal's shortened tail.
            # Neither the corner nor any climb is part of the removed set.
            corner = Vec3(x,p.y,old.wall_lead_z)
            lo, hi = sorted((x+sign,old.branch_x))
            for key,bits in _x_masks(corner,lo,hi):
                pool.blocked_wires.planes[key] &= ~bits
            count += 1
            break
    return _layout(plan,escapes=escapes) if count else plan


def _cost(plan):
    footprint = ChunkFootprint()
    plan.add_footprint(footprint)
    chunks = sum(mask.bit_count() for mask in footprint.regions.values())
    length = _wire_length(plan)
    return chunks*length, chunks, length


def _protected(wiring, preserve_leads=(), preserve_macros=()):
    plan = wiring.routes
    tile = wiring.tile
    if (plan.track_spacing != tile.row_pitch or plan.branch_y != tile.branch_y
            or plan.trunk_y != tile.trunk_y or plan.escapes != tile.escapes):
        raise ValueError("shell sketch and timing tile disagree")
    points = set()
    reserved, owners = frozenset(preserve_leads), frozenset(preserve_macros)
    if any(not isinstance(key,str) or not key for key in owners):
        raise ValueError("expected an owner name for each protected shell macro")
    fixed = fixed_wires(wiring)
    facing = {p for p,e in plan.escapes.items() if e.branch_direction==1}
    if facing:
        from .column_pairs import inventory, check
        # After interval reuse the same column can also be occupied
        # far outside this join. Validate each pair independently, then
        # compare complete climb intervals in _verify_columns.
        pairs = {}
        for i,net in enumerate(plan.nets):
            if facing.intersection(_contacts(net)):
                bounds = inventory([net],plan.escapes)
                if 0 in bounds:
                    pairs[i] = bounds[0]
        check(plan.track_zs,pairs)
        if len(pairs)!=len(facing) or not facing <= {
                p for i in pairs for p in _contacts(plan.nets[i])}:
            raise ValueError("unpaired southbound data path")
        fixed.update(pairs)
    for i, (wire, net, z) in enumerate(zip(plan.nets,tile.physical.nets,plan.track_zs,strict=True)):
        for endpoint in (net.source, *net.sinks):
            owner = endpoint.name.removeprefix("macro:").lstrip("\\").split("[")[0]
            if endpoint.pos in reserved or (endpoint.name.startswith("macro:") and owner in owners):
                fixed.add(i)
        if (wire.name != f"shell-bit-{net.bit}" or net.source.pos != wire.source or not net.sinks
                or tuple(s.pos for s in net.sinks) != wire.sinks or tile.track_z(net.bit) != z):
            raise ValueError("shell row order or physical pin changed")
        for p in _contacts(wire):
            arm = plan.escapes[p]
            if p in points or arm.endpoint != p or (z-arm.escape_z)*arm.branch_direction < 12:
                raise ValueError("unknown, shared or truncated shell endpoint")
            points.add(p)
    if points != plan.escapes.keys():
        raise ValueError("extra shell wire endpoints")
    if not reserved <= points:
        raise ValueError("protected lead is not a contact on this shell")
    return fixed


def _verify_columns(plan, *, through=frozenset()):
    """Check the true segment intervals even across neighboring X columns."""
    spans = defaultdict(list)
    for net, z in zip(plan.nets,plan.track_zs,strict=True):
        arms = [plan.escapes[p] for p in _contacts(net)]
        if any(a.branch_direction==1 and a.endpoint not in through for a in arms):
            if (len(arms)!=2 or arms[0].branch_x!=arms[1].branch_x
                    or {a.branch_direction for a in arms}!={1,-1} or net.wired_or):
                raise ValueError("unpaired southbound data path")
            # Both inclines continue into a single protected Z span.
            ends = [a.wall_lead_z if a.wall_lead_z is not None else a.escape_z for a in arms]
            intervals = [(arms[0].branch_x,min(ends),max(ends))]
        else:
            intervals = []
            for a in arms:
                end = a.wall_lead_z if a.wall_lead_z is not None else a.escape_z
                intervals.append((a.branch_x,min(z,end),max(z,end)))
        for x, first, last in intervals:
            for dx in range(1-plan.column_pitch,plan.column_pitch):
                for start, stop in spans.get(x+dx, ()):
                    if last+3 >= start and stop+3 >= first:
                        raise ValueError("shell climbs share an active column interval")
            spans[x].append((first,last))
    return len(plan.escapes)-len(spans)


def _repeat_turns(plan, routing, moved):
    # Rebuild from scratch. Remove just the new corner and the incoming
    # wire's previous block. Every other flat, pin, climb and obstacle stays.
    pool = _prefixes(plan,routing)
    volumes = _VolumeIndex(routing.obstacle_bounds)
    for point in moved:
        arm = plan.escapes[point]
        step = 1 if arm.branch_x > point.x else -1
        if not _clear(pool,volumes,point,arm,plan.branch_y,arm.branch_x,step,checking=True):
            raise ValueError("new height bus failed the final stair clearance check")


def _qualify(wiring, routing, plan, fixed, *, through=frozenset()):
    """Replay the physical wire and timing checks independently of the search."""
    from .panel_timing import check_panel
    original, tile = wiring.routes, wiring.tile
    if (replace(plan,escapes=original.escapes,track_zs=original.track_zs,
                lowered=original.lowered,bounds=original.bounds) != original or
            plan.escapes.keys() != original.escapes.keys() or
            plan.bounds != _bounds(plan.escapes,plan.track_zs,plan.branch_y,plan.trunk_y)):
        raise ValueError("shell identity or route bounds changed")
    if not plan.lowered <= {net.name for net in plan.nets}:
        raise ValueError("unknown lower trunk")
    nets = tile.physical.nets
    moved, changed = [], []
    turns = []
    for i, (wire,z,prior) in enumerate(zip(plan.nets,plan.track_zs,original.track_zs,strict=True)):
        lower = wire.name in plan.lowered
        if lower:
            turns.append(z)
        pins = _contacts(wire)
        if any(original.escapes[q].branch_direction==1 for q in pins):
            if (i not in fixed or z!=prior or lower
                    or any(plan.escapes[q]!=original.escapes[q] for q in pins)):
                raise ValueError("protected facing pair moved")
            continue
        if z < prior or any((z-plan.escapes[q].escape_z)*plan.escapes[q].branch_direction
                           < (13 if lower else 12) for q in pins):
            raise ValueError("shell branch length or turn clearance regressed")
        order = sorted(pins,key=lambda q:original.escapes[q].branch_x)
        columns = [plan.escapes[q].branch_x for q in order]
        if any(a+plan.column_pitch > b for a,b in zip(columns,columns[1:])):
            raise ValueError("shell taps crossed or converged")
        altered = z!=prior or lower!=(wire.name in original.lowered)
        for q in pins:
            old, arm = original.escapes[q], plan.escapes[q]
            if old == arm:
                continue
            if q in through:
                if (old.wall_lead_z is None or old.branch_direction!=-1 or lower
                        or old.wall_lead_z-old.escape_z!=_reach(q,plan.branch_y)
                        or replace(old,branch_direction=1,escape_z=2*old.wall_lead_z-old.escape_z)!=arm):
                    raise ValueError("through wire changed a contact or its stair")
                moved.append(q)
                altered = True
                continue
            sign = 1 if old.branch_x>q.x else -1
            edge = order[-1] if sign>0 else order[0]
            if (q != edge or old.wall_lead_z is None or q.y>plan.branch_y-8
                    or replace(old,branch_x=arm.branch_x)!=arm
                    or old.wall_lead_z-old.escape_z!=_reach(q,plan.branch_y)
                    or (arm.branch_x-q.x)*sign<6 or (old.branch_x-arm.branch_x)*sign<10):
                raise ValueError("wall lead changed face, approach, height or direction")
            altered = True
            moved.append(q)
        if altered:
            if i in fixed:
                raise ValueError("protected shell path moved")
            changed.append(i)
    if not changed:
        return wiring
    if through and set(moved)!=through:
        raise ValueError("unverified middle bus connection")
    reused = _verify_columns(plan,through=through)
    _Deck(plan,routing)  # Replay all row, layer and prefix clearances.
    if moved:
        _repeat_turns(plan,routing,moved)
    # Below the branch plane only a descending turn or a lower X trunk
    # can enter a new Z interval. Include a neighbor on either side.
    level = plan.branch_y
    a,b = (min(turns)-1,max(turns)+6) if turns else (0,-1)
    obstacles = [p for p in routing.obstacles if
                 p.pos.y>=level-2 or (p.pos.y>=level-6 and a<=p.pos.z<=b)]
    _check_upper(plan,obstacles,[box for box in routing.obstacle_bounds if box.max.y>=level-6])

    tracks = {net.bit:(z-tile.track_base_z)//tile.row_pitch
              for net,z in zip(nets,plan.track_zs,strict=True)}
    trial = replace(tile,tracks=tracks,escapes=plan.escapes,
                    lower_bits=frozenset(n.bit for n,e in zip(nets,plan.nets,strict=True)
                                         if e.name in plan.lowered))
    if tuple(trial.track_z(n.bit) for n in nets) != plan.track_zs:
        raise ValueError("shell reflow moved off the original grid")
    if check_clock_arrivals(trial,wiring.loads,step="step" in wiring.timing) != wiring.timing:
        return wiring
    period = wiring.panel_schedule.queue if wiring.panel_schedule else None
    if wiring.ack_paths and _ack_arrivals(trial,wiring.ack_paths,period) != wiring.acknowledgment:
        return wiring
    if wiring.panel_lanes and check_panel(trial,wiring.panel_lanes,wiring.panel_schedule) != wiring.panel_report:
        return wiring
    old_delay, new_delay = delay_reader(tile), delay_reader(trial)
    paths = saved = 0
    for i in changed:
        net = nets[i]
        for old,new in zip(old_delay(net),new_delay(net),strict=True):
            if (old.source,old.sink) != (new.source,new.sink) or new.ticks>old.ticks:
                return wiring
            paths += 1
            saved += old.ticks-new.ticks
    before = wiring.resources
    report = _routed_resources(trial,plan)
    delta = _wire_length(original)-_wire_length(plan)
    if (delta<=0 or before["emitted_route_placements"]-report["emitted_route_placements"]!=2*delta
            or report["exact_chunk_count"]>before["exact_chunk_count"]
            or report["maximum_single_net_repeater_ticks"]>before["maximum_single_net_repeater_ticks"]):
        return wiring
    for key in ("interior_trunks", "bundled_rows", "shortened_clock_trunks"):
        if key in before:
            report[key] = before[key]
    if through:
        if "height_bus_reflow" in before:
            report["height_bus_reflow"] = before["height_bus_reflow"]
        report["through_rows"] = dict(changed_data_nets=len(changed), checked_paths=paths,
            turned_climbs=len(through), horizontal_steps_saved=delta, summed_path_ticks_saved=saved)
    else:
        report["height_bus_reflow"] = dict(changed_data_nets=len(changed), checked_paths=paths,
            shorter_wall_leads=len(moved), reused_columns=reused, horizontal_steps_saved=delta,
            summed_path_ticks_saved=saved)
    return replace(wiring,tile=trial,routes=plan,resources=report)


def retune_shell(wiring, routing, *, maximum_y=319, preserve_leads=(), preserve_macros=()):
    """Offer a final, timing-checked alternative on the matched height buses.

    Preserve every wire touching the requested Vec3 contacts or macro
    names, including the complete signal on a fanout. Use the live,
    translated contact positions. Compare the returned circuit against
    the whole board. Retiming starts from the original unprogrammed shell.
    """
    plan, tile = wiring.routes, wiring.tile
    if (not plan.nets or plan.direct or plan.bus_timing or plan.extra_ticks or plan.lowered
            or tile.lower_bits or tile.row_offsets or "height_bus_reflow" in wiring.resources
            or "through_rows" in wiring.resources
            or plan.track_spacing not in (3,4) or plan.column_pitch not in (2,3)
            or plan.branch_y-5<max(routing.minimum_y,tile.physical.minimum_build_y)
            or plan.trunk_y>maximum_y or plan.trunk_y-plan.branch_y!=4
            or tile.physical.top.startswith(("leaf-","domain-"))
            or any(n.wired_or for n in plan.nets)
            or any(e.branch_direction not in (-1,1) or e.early_rise for e in plan.escapes.values())
            or not any(e.wall_lead_z is not None for e in plan.escapes.values())):
        return wiring
    fixed = _protected(wiring, preserve_leads, preserve_macros)
    if (not plan.bounds or plan.bounds!=_bounds(plan.escapes,plan.track_zs,plan.branch_y,plan.trunk_y)
            or plan.bounds.size.x * (len(plan.escapes)+plan.bounds.size.z) > (1<<29)):
        return wiring  # Keep very wide layouts off the temporary bitset path.
    try:
        _verify_columns(plan)
        initial = _cost(plan)
        # Two legal phases place different groups of trunks in the gaps.
        choices = (_Deck(plan,routing,phase).fit(fixed,initial=True) for phase in (0,1))
        packed = min(choices,key=_cost)
    except (ValueError, WorldWriteError):
        return wiring

    best, score = packed, _cost(packed)
    try:
        current = packed
        pool = _prefixes(current,routing)
        volumes = _VolumeIndex(routing.obstacle_bounds)
        for _ in range(6):
            proposed = _shorten(current,fixed,pool,volumes)
            if proposed is current:
                break
            # A shorter lateral run can free a column for a different net
            # on the next pass. Also refit the rows to the new X spans.
            current = _Deck(proposed,routing).fit(fixed)
            for option in (proposed,current):
                rank = _cost(option)
                if rank[1]<=initial[1] and rank[2]<initial[2] and rank<score:
                    best, score = option, rank
        del pool
        result = _qualify(wiring,routing,best,fixed)
        if result is not wiring:
            return result
    except (ValueError, WorldWriteError):
        pass
    if best is not packed and score[1] <= initial[1]:
        try:
            return _qualify(wiring,routing,packed,fixed)
        except (ValueError, WorldWriteError):
            pass
    return wiring
