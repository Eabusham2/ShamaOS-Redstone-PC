"""Plan isolated branch columns across the production motherboard.

Fixed device contacts and the three-sided register array have little freedom.
Reserve them first. Assign each remaining pin the nearest free landing on
either side, then fit the stair approaches from the upper rows down.
"""
from __future__ import annotations

from collections import defaultdict
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from heapq import heappop, heappush

from .external_router import _PrefixReservations, _plan_escapes
from .parent_density import _Columns


def _reach(point, branch_y):
    steps = abs(branch_y - 4 - point.y)
    return steps + 2 * max(0, (steps - 1) // 10)


def approach_runs(columns, access, branch_y):
    """Color the flat interval between each stair and its branch column.

    Parallel inclines can share a level. Where their upper flat ends
    overlap, reserve separate rows before performing the block checks.
    """
    groups = defaultdict(list)
    for point, x in columns.items():
        rise = _reach(point, branch_y)
        start = point.x + (rise if x > point.x else -rise)
        groups[point.z, point.y, access[point]].append((min(start, x), max(start, x), point))
    runs = {}
    for row in groups.values():
        ends = []
        for low, high, point in sorted(row, key=lambda r: (r[0], r[1], r[2].x)):
            if ends and ends[0][0] + 4 <= low:
                _, slot = heappop(ends)
            else:
                slot = len(ends)
            runs[point] = 6 + 3 * slot
            heappush(ends, (high, slot))
    return runs


def _rise(distance, steps):
    """Height of a rising X stair, including two refresh blocks per ten climbs."""
    groups, remainder = divmod(distance,12)
    return min(steps, 10*groups + min(10,remainder))


def clear_runs(columns, access, branch_y, boxes, owners):
    """Skip obstructed rows before expanding any candidate into individual blocks.

    For a north/south pin each lateral climb is translated along Z unchanged.
    Its height is monotone. The two ends of its X intersection with a box
    therefore suffice to reject all landing rows across that box. This only
    advances the search. The exact router still checks every selected step,
    turn, support, neighbor and headroom reservation.
    """
    runs = approach_runs(columns,access,branch_y)
    for point,x in columns.items():
        steps = branch_y-4-point.y
        if steps <= 0:
            continue
        sign = 1 if x>point.x else -1
        size = abs(x-point.x)
        south = access[point] == ("south",)
        blocked = []
        for box in boxes:
            if (box.max.y+2 < point.y or box.min.y-1>branch_y-4
                    or box==owners.get(point)):
                continue
            if sign>0:
                lo,hi = box.min.x-1-point.x, box.max.x+1-point.x
            else:
                lo,hi = point.x-box.max.x-1, point.x-box.min.x+1
            lo,hi = max(lo,1), min(hi,size)
            if (hi < lo or point.y+_rise(hi,steps)<box.min.y-1
                    or point.y+_rise(lo,steps)>box.max.y+2):
                continue
            first,last = ((box.min.z-point.z-1,box.max.z-point.z+1) if south else
                          (point.z-box.max.z-1,point.z-box.min.z+1))
            if last >= runs[point]:
                blocked.append((first,last))
        for first,last in sorted(blocked):
            if first>runs[point]:
                break
            if last >= runs[point]:
                runs[point] = 3*(last//3+1)
    return runs


@dataclass(frozen=True)
class Approach:
    early: frozenset = frozenset()
    west: frozenset = frozenset()
    front: int | None = None
    pairs: tuple = ()
    rear: int | None = None
    ordered: bool = False
    tiers: tuple[int,int] | None = None
    banks: object | None = None
    high_first: bool = False
    side_faces: tuple = ()
    short_rises: bool = False
    stack_contacts: frozenset = frozenset()
    row_outputs: frozenset = frozenset()
    debug_rows: frozenset = frozenset()
    low_contacts: frozenset = frozenset()
    reset_contacts: frozenset = frozenset()
    transverse_stacks: bool = False


def processor_approach(parts,origin,*,layered=False,nets=()):
    """Protect the recessed clock face when a bank flanks the processor."""
    front = origin.z-50 if layered else None
    from .column_pairs import contacts
    pairs = contacts(nets) if layered=="paired" else ()
    short_rises = layered in ("short-tiers","graphics-row","direct-rows","central-rows")
    tiers = (origin.y-70,origin.z+590) if layered=="tiers" or short_rises else None
    ordered = layered in ("ordered","paired","tiers") or short_rises
    rear = None
    if layered and parts["u_gpu"].bounds.max.z < parts["u_cpu"].bounds.max.z:
        rear = parts["u_gpu"].bounds.max.z
    bank = parts.get("u_registers")
    if bank is None or (tiers is None and bank.bounds.max.z>=parts["u_cpu"].bounds.max.z):
        return Approach(front=front,pairs=pairs,rear=rear,ordered=ordered,short_rises=short_rises)
    cpu = parts["u_cpu"].bounds
    clock = parts["u_clock_control"]
    edge = clock.collision_boxes[0].max.x
    first = frozenset(p for group in (clock.input_ports,clock.output_ports)
                      for pins in group.values() for p in pins if p.x<=edge)
    west = frozenset(clock.output_ports["core_clk"]) if tiers or bank.bounds.max.x<cpu.min.x else frozenset()
    stacks = frozenset()
    transverse = False
    if getattr(clock,"stack_bay",False) or getattr(clock,"plate_clock",False):
        stacks = frozenset(p for k in ("u_call_stack","u_data_stack")
                           for ports in (parts[k].input_ports,parts[k].output_ports)
                           for pins in ports.values() for p in pins)
        from .command_banks import QueueBank
        turned = {isinstance(parts[k],QueueBank) for k in ("u_call_stack","u_data_stack")}
        if len(turned)!=1:
            raise ValueError("both private stacks must share the same orientation")
        transverse = turned.pop()
        if len(stacks)!=146 or not short_rises:
            raise ValueError("incomplete clock bay contacts")
    rows,debug = frozenset(),frozenset()
    if layered in ("graphics-row","direct-rows","central-rows"):
        # The low display strips put data on the west and GPU feeds
        # on the east. Keep this order when joining the front outputs.
        display = parts["u_display_bridge"]
        rows = frozenset(p for p in display.output_ports["row_data"] if p.y<=display.bounds.min.y+150)
    if layered in ("direct-rows","central-rows"):
        # A homogeneous row can face the debug panel directly. Mixed
        # rows need their initial directions to keep neighboring exits.
        unit = parts["u_cpu"]
        state = frozenset(unit.output_ports["debug_sha_state"])
        shared = {p.y for ports in (unit.input_ports,unit.output_ports)
                  for group in ports.values() for p in group if p not in state}
        debug = frozenset(p for p in state if p.y not in shared)
    low,reset = frozenset(),frozenset()
    if layered=="central-rows":
        def pins(part):
            return {p for ports in (part.input_ports,part.output_ports)
                    for vector in ports.values() for p in vector}
        floor = min(p.y for p in pins(unit))-2
        low = frozenset(p for part in (display,parts["u_shell_logic"]) for p in pins(part)
                        if p.y<floor)
        latch = pins(parts["u_panel_pulse"])
        top = max(p.y for p in latch)
        reset = frozenset(p for p in latch if p.y==top)
        if not low or len(reset)!=3:
            raise ValueError("central control placement needs the complete input reset row")
    return Approach(first,west,front,pairs,rear,ordered,tiers,
                    high_first=(getattr(clock,"tall_clock",False) or getattr(clock,"plate_clock",False)),
                    short_rises=short_rises,
                    stack_contacts=stacks,row_outputs=rows,debug_rows=debug,
                    low_contacts=low,reset_contacts=reset,transverse_stacks=transverse)


def align_columns(columns,level,front):
    """Uncross arms on each front level without moving an architectural pin.

    Matching two ordered sequences minimizes summed lateral distance.
    Keep the original assignment wherever that leaves too little room
    to climb. A remaining inversion can still exchange just its two
    columns. Literal routing follows this assignment in both cases.
    """
    rows = defaultdict(list)
    for p in columns:
        if p.z>=front and p.y<level-6:
            rows[p.z,p.y].append(p)
    for line in rows.values():
        ordered = sorted(line,key=lambda p:p.x)
        slots = sorted(columns[p] for p in line)
        reach = _reach(line[0],level)
        if all(abs(x-p.x)>=reach for p,x in zip(ordered,slots,strict=True)):
            columns.update(zip(ordered,slots,strict=True))
            continue
        a,b = 0,len(ordered)-1
        while a<b:
            p,q = ordered[a],ordered[b]
            if columns[p]<p.x:
                a += 1
                continue
            if columns[q]>q.x:
                b -= 1
                continue
            if p.x-columns[q]>=reach and columns[p]-q.x>=reach:
                columns[p],columns[q] = columns[q],columns[p]
            a += 1
            b -= 1


def nearest_columns(points, branch_y, occupied, *, pitch=3, west=()):
    """Keep parallel taps two blocks apart climbing in the same direction."""
    if type(pitch) is not int or pitch not in (2,3):
        raise ValueError("parallel branch columns require two or three blocks")
    slots = _Columns(pitch)
    for x in sorted(occupied):
        slots.reserve(x)
    contacts = set(points)
    columns = {}
    for p in points:
        reach = _reach(p, branch_y)
        if p in west:
            columns[p] = slots.reserve(slots._free(slots.left,p.x-reach))
        elif p.offset(dx=2) in contacts or p.offset(dx=-2) in contacts:
            # Adjacent terminals with one air column cannot turn inward
            # without a step crossing the other terminal's flat leg.
            columns[p] = slots.reserve(slots._free(slots.right, p.x + reach))
        else:
            columns[p] = slots.take(p.x, reach)
    return columns


_REPLAY = ContextVar("shama_shell_approaches", default=None)


@contextmanager
def repeat_geometry(cache):
    """Scope reuse to one connected board while changing its divider taps."""
    token = _REPLAY.set(cache)
    try:
        yield
    finally:
        _REPLAY.reset(token)


def shell_prefixes(points, obstacles, *, access, branch_y, minimum_y, maximum_y,
                   endpoint_bounds, boxes, register_bank, clock_pins=(), center=None, pitch=3,
                   approach=Approach()):
    """Reuse just the pin approaches when a clock tap changes.

    All obstacles, access directions, native contacts and heights must
    still compare equal. Trunks, matching delays and timing always come
    from the newly bound nets. Keep no persistent routing verdict.
    """
    cache = _REPLAY.get()
    if cache is not None:
        obstacles = tuple(obstacles)
        key = (frozenset(points), obstacles, dict(access), branch_y, minimum_y,
               maximum_y, dict(endpoint_bounds), tuple(boxes), register_bank, frozenset(clock_pins), center,
               pitch,approach)
        for previous, routes in cache:
            if previous == key:
                return routes.copy()
    result = _route(points, obstacles, access, branch_y, minimum_y, maximum_y,
                    endpoint_bounds, boxes, register_bank, clock_pins, center, pitch,approach)
    if cache is not None:
        cache[:] = [(key, result.copy()), *cache[:1]]
    return result


def _route(points, obstacles, access, branch_y, minimum_y, maximum_y, endpoint_bounds, boxes,
           register_bank, clock_pins, center, pitch,approach):
    """Return only fully collision-checked approaches in one reservation pool."""
    pool = _PrefixReservations(points, obstacles)
    front = [p for p in points if p.y == branch_y - 6 and p not in endpoint_bounds
             and access.get(p) == ("north",)]
    options = dict(access=access, minimum_y=minimum_y, maximum_y=maximum_y,
                   endpoint_bounds=endpoint_bounds, obstacle_bounds=boxes,
                   north_lane_limit=max(128, len(points)), reservations=pool)
    exits = _plan_escapes(front, branch_y, **options)
    if approach.banks is not None:
        exits.update(approach.banks.reserve(set(points),pool,boxes,endpoint_bounds,branch_y))
    if approach.tiers is not None:
        if pitch!=2 or center is None or approach.front is None or register_bank is None:
            raise ValueError("tiered wiring requires the paired register and clock layout")
        # The divider has recessed output pins with as few as six
        # unobstructed blocks before the next circuit. Route them before
        # the register array can consume their short column choices.
        # The physical timer has spare outputs for other divider settings.
        # They remain obstacles, never phantom wires in this tap inventory.
        # The additional clock levels put an upper digit over the
        # returns. Give its upper pins the innermost turns.
        priority = sorted((p for p in points if p in approach.early and access.get(p)==("south",)),
                          key=lambda p:(-p.y,p.x,p.z) if approach.high_first
                          else (abs(p.x-center),-p.y,p.z,p.x))
        fixed_columns = nearest_columns(priority,branch_y,pool.branch_x,pitch=pitch,west=approach.west)
        exits.update(_plan_escapes(priority,branch_y,branch_columns=fixed_columns,
            half_pitch=True,compact_faces=True,outward_first=True,close_columns=True,**options))
    if approach.transverse_stacks:
        # These two banks sit directly in front of the processor. The
        # access leads leave the side faces and rise to the south, away
        # from the CPU. Reserve the highest comb of pins first.
        from .memory_edges import side_exits
        todo = set(approach.stack_contacts)
        if (len(todo)!=146 or not todo<=set(points) or not todo.isdisjoint(exits)
                or any(access[p] not in (("edge-west",),("edge-east",)) for p in todo)):
            raise ValueError("transverse stacks require all 146 independent contacts")
        owners = {endpoint_bounds[p] for p in todo}
        fold = max(p.z+_reach(p,branch_y) for p in todo)+1
        for box in sorted(owners,key=lambda b:(-b.min.y,b.min.x,b.min.z)):
            contacts = {p for p in todo if endpoint_bounds[p]==box}
            exits.update(side_exits(contacts,branch_y,fold,**options))
    elif approach.stack_contacts:
        # The clock and the two interleaved stack banks share the
        # same narrow opening. Protect the clock's side-facing reset
        # before assigning the remaining addresses and data together.
        if not approach.stack_contacts<=set(points) or not approach.short_rises:
            raise ValueError("missing processor stack connections")
        side = [p for p in points if p in approach.early and p not in exits
                and access[p] not in (("north",),("south",))]
        exits.update(_plan_escapes(side,branch_y,**options))
        registers = [p for p in points if p in approach.stack_contacts
                     or (p in approach.early and p not in exits)]
        registers.sort(key=lambda p:(abs(p.x-center),-p.y,p.z,p.x))
        bank_columns = nearest_columns(registers,branch_y,pool.branch_x,pitch=2)
        exits.update(_plan_escapes(registers,branch_y,branch_columns=bank_columns,
                                   half_pitch=True,compact_faces=True,outward_first=True,
                                   close_columns=True,**options))
    if register_bank is not None:
        from .register_bank_boundary import plan_register_prefixes
        bound = plan_register_prefixes(register_bank, branch_y=branch_y, pool=pool, boxes=boxes,
                                       parallel=approach.tiers is not None,compact=approach.short_rises,
                                       reuse=approach.transverse_stacks)
        if not bound.keys() <= set(points) or not bound.keys().isdisjoint(exits):
            raise ValueError("CPU register bank has unconnected or repeated pins")
        exits.update(bound)
    # Custom exits, including the clock's west-facing reset, retain
    # their own access directions and real component keepouts.
    fixed = [p for p in points if p not in exits and access.get(p) not in (("north",), ("south",))]
    for box in approach.side_faces:
        # A turned input circuit has its own western edge. The memory
        # banks on the other side of the processor must retain theirs.
        pins = [p for p in fixed if endpoint_bounds.get(p)==box]
        if not pins or any(access[p] not in (("edge-west",),("edge-east",)) for p in pins):
            raise ValueError("invalid turned input contacts")
        exits.update(_plan_escapes(pins,branch_y,**options))
        fixed = [p for p in fixed if p not in exits]
    exits.update(_plan_escapes(fixed, branch_y, **options))
    free = sorted((p for p in points if p not in exits), key=lambda p: (-p.y, p.x, p.z))
    # The raw counter has recessed edge pins with little room before
    # their first turn. Assign those columns before filling the field
    # with wide buses. The actual stairs are still reserved top down.
    if center is not None:
        free.sort(key=lambda p:(abs(p.x-center),-p.y,p.z,p.x))
    if clock_pins:
        priority = frozenset(clock_pins)
        free.sort(key=lambda p:p not in priority)
    targets = {}
    # A facing pair can avoid a northward round trip entirely. Every
    # short-rise candidate also retains a private fallback stair.
    if approach.pairs:
        from .column_pairs import partners
        targets = partners(approach.pairs,exits,set(free)-set(clock_pins),access=access,
                           level=branch_y,owners=endpoint_bounds,
                           first_z=approach.front-(30 if approach.debug_rows else 0))
    # A dense array has many distinct high and low outlets in the very
    # same X lane. Reserve a private fallback for each one. Omitting the
    # target pins here reshuffles even unrelated rows behind the memory.
    flexible = approach.tiers is not None and bool(targets)
    ordinary = free if flexible else [p for p in free if p not in targets]
    columns = nearest_columns(ordinary, branch_y, pool.branch_x, pitch=pitch, west=approach.west)
    if approach.ordered and approach.front is not None:
        align_columns(columns,branch_y,approach.front)
    if not flexible:
        columns.update({p:peer.branch_x for p,peer in targets.items()})
    # At two-block pitch use the tested parallel branch planner. It
    # checks the full approach without any precomputed delivery hint.
    # Side taps and public contacts already reserved their wider pitch.
    if pitch==2:
        options["close_columns"] = True
    else:
        options["delivery_runs"] = clear_runs(columns, access, branch_y, boxes, endpoint_bounds)
    if approach.early or approach.tiers is not None:
        initial = set(approach.early)
        if approach.tiers is not None:
            initial.update(p for p in free if p not in endpoint_bounds)
        priority = [p for p in free if p in initial]
        free = [p for p in free if p not in initial]
        exits.update(_plan_escapes(priority,branch_y,branch_columns=columns,
            half_pitch=True,compact_faces=True,outward_first=True,**options))
    if approach.front is not None:
        from .height_buses import height_buses
        if approach.rear is not None:
            high = [p for p in free if p.z==approach.rear and p.y>branch_y-64]
            rear = height_buses(high,columns,access,branch_y,endpoint_bounds,boxes,pool,
                                minimum_y,maximum_y,first_z=approach.rear,tiers=approach.tiers,
                                short_rises=approach.transverse_stacks)
            free = [p for p in free if p not in rear]
            exits.update(rear)
        stacked = height_buses(free,columns,access,branch_y,endpoint_bounds,boxes,pool,
                               minimum_y,maximum_y,first_z=approach.front-(30 if approach.tiers else 0),
                               targets=targets or None,tiers=approach.tiers,flexible=flexible,
                               short_rises=approach.short_rises,row_outputs=approach.row_outputs,
                               debug_rows=approach.debug_rows,low_contacts=approach.low_contacts)
        free = [p for p in free if p not in stacked]
        exits.update(stacked)
    # If a facing approach has a blocked turn, give it another private X
    # column. Never borrow a public column without the full rising route.
    # Height buses can turn after six blocks. A pin that had to
    # fall back to an ordinary X stair needs its full rise length.
    if approach.short_rises:
        short = {p for p in free if abs(columns[p]-p.x)<_reach(p,branch_y)}
        if short:
            used = pool.branch_x.union(columns[q] for q in free if q not in short)
            columns.update(nearest_columns([p for p in free if p in short],branch_y,used,pitch=pitch))
    unpaired = [] if flexible else [p for p in free if p in targets]
    if unpaired:
        fresh = nearest_columns(unpaired,branch_y,pool.branch_x.union(columns.values()),pitch=pitch)
        columns.update(fresh)
        if pitch==3:
            options["delivery_runs"].update(clear_runs(fresh,access,branch_y,boxes,endpoint_bounds))
    if approach.reset_contacts:
        # Reserve the feedback loop after the wide direct links have
        # vacated their private alternatives. Long detours on these
        # three wires can cost a complete input divider stage.
        reset = [p for p in free if p in approach.reset_contacts]
        if len(reset)!=3 or pitch!=2:
            raise ValueError("incomplete shared input reset approach")
        used = pool.branch_x.union(columns[p] for p in free if p not in approach.reset_contacts)
        columns.update(nearest_columns(reset,branch_y,used,pitch=pitch))
    # _plan_escapes orders by height itself. Keep the full endpoint
    # inventory in this call so a small low row can search past the
    # other rows' occupied lanes without running out of approach space.
    exits.update(_plan_escapes(free, branch_y, branch_columns=columns,
        half_pitch=True, compact_faces=True, outward_first=True, **options))
    shared = sum(e.branch_direction==1 for e in exits.values())
    if len(exits) != len(points) or len({e.branch_x for e in exits.values()}) != len(points)-shared:
        raise ValueError("incomplete or aliased shell branch columns")
    return exits
