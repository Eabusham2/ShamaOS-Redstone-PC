"""Give a facing screen or wall output a continuous, isolated branch column."""
from __future__ import annotations

from functools import lru_cache
from statistics import median_low

from ..layout import debug_origin, default_origins, memory_specs, shared_end_stacks, vram_spec
from .clock import clock_ports, system_clock_origin
from .controls import control_bounds, control_route_access
from .debug import debug_ports
from .display import LampPanelSpec, panel_ports
from .external_router import _PrefixReservations, _plan_escapes
from .fabric_routes import FabricRoutes, _bounds, _check_upper
from .compact_links import _nearest_rows


def _reach(y, branch_y=315):
    height = abs(branch_y-4-y)
    return height + 2*max(0,(height-1)//10)


def _control_columns(origin):
    """Reserve the control and clock exits in the same order as the stair planner."""
    access = control_route_access(origin)
    clock = clock_ports(system_clock_origin(origin))
    for p in (clock.enable,clock.hold,clock.clock,origin.offset(300,1,0)):
        access[p] = ("south",)
    edge = control_bounds(origin).max.x+3
    def wall(p):
        return access[p] == ("wall-south",)
    next_x = {p.z:max(q.x for q in access if q.z == p.z and wall(q))+8 for p in access if wall(p)}
    columns, used = {},set()
    for p in sorted(access,key=lambda p:(-p.y,-p.x if wall(p) else p.x,p.z)):
        x = max(edge,next_x[p.z]) if wall(p) else p.x+_reach(p.y)
        while any(x+d in used for d in range(-2,3)):
            x += 4
        columns[p] = x
        used.add(x)
        if wall(p):
            next_x[p.z] = x+4
    return columns


def device_columns(geometry, inputs, outputs):
    """Assign each external bit a slot. Only whole-pin order changes.

    Work in the fixed device frame. The shell chooses its own X origin
    before a final rigid translation brings the two sides into alignment.
    """
    banks = (inputs,outputs)
    spec = tuple(tuple((k,len(v)) for k,v in sorted(bank.items())) for bank in banks)
    local = getattr(geometry,"processor_flash",False) and "debug_registers" not in outputs
    if local:
        # The 512 taps terminate on the register file. Keep all other
        # contacts on their existing X lanes, including the screen and
        # the two extremes used to align the embedded memory banks.
        spec = spec[0],tuple(sorted((*spec[1],("debug_registers",512))))
    template = _column_template(geometry,spec)
    if local:
        template = tuple((pin,x) for pin,x in template if pin[1]!="debug_registers")
    slots = {banks[side][key][bit]:x for (side,key,bit),x in template}
    if len(slots) != len(template):
        raise ValueError("device connections share a physical pin")
    return slots


@lru_cache(maxsize=4)
def _column_template(g, spec):
    # Physical trials move intact components and the port origin. The
    # peripheral geometry and the declared bit roles stay the same.
    inputs,outputs = ({key:tuple((side,key,i) for i in range(width)) for key,width in bank}
                      for side,bank in enumerate(spec))
    if not (g.memory_across and g.compact_regular_layout and g.display_orientation == "upright"
            and g.pixel_pitch_x == 3 and g.pixel_pitch_y == 2):
        raise ValueError("facing columns require the compact upright panel and transverse banks")
    origins = default_origins(g)
    screen = panel_ports(origins.display,LampPanelSpec(g.display_width,g.display_height,
        g.pixel_pitch_x,g.pixel_pitch_y,g.display_orientation))
    panels = debug_ports(debug_origin(g, origins.input),display_signals=True,
                         capture_signal="input_capture_busy" in outputs)
    wall = {pin:device for name,points in panels.items()
            for pin,device in zip(outputs[name],points,strict=True)}
    data,select = outputs["display_row_data"],outputs["display_row_select"]
    slots = {p:v.x-_reach(v.y) for p,v in zip(data,screen.data_in,strict=True)}
    # Row selects use an outward lead at their actual terminal height
    # and climb north beside the panel. No extra row per display height.
    first = max(p.x+_reach(p.y) for p in screen.row_select)+6
    if len(select) != len(screen.row_select):
        raise ValueError("display selector width changed")
    # Return data enters from the west. Keep clock, key and switch
    # handoffs by the controls and use the available eastern edge for
    # outgoing writes. All vector indices retain their original roles.
    panel = {"clk","power_switch","reset_button","pause_switch","step_button","turbo_switch",
             "controller","kb_rows","kb_cols","display_row_ready"}
    left = [p for name in sorted(inputs) if name not in panel for p in inputs[name]]
    operator = [p for name in sorted(inputs) if name in panel for p in inputs[name]]
    operator.extend(outputs.get("clock_hold",()))
    bounds = [s.bounds(getattr(origins,key)) for key,s in
              zip(("cache","ram","flash","vram"),(*memory_specs(g),vram_spec(g)),strict=True)
              if key+"_selected_word" in inputs]
    # With no exterior storage there is no enclosing flash column.
    # Keep the western wall leads on the CPU/debug side and the
    # panel's native data and select ramps in their original columns.
    onboard = getattr(g,"processor_flash",False)
    if not bounds and not onboard:
        raise ValueError("missing the exterior memory interface")
    west_edge = slots[data[0]]-732*3 if onboard else max(b.min.x for b in bounds)+6
    # Allow more wall outlets on the return side when RAM and flash
    # share a column. Each freed east slot shortens a memory crossing.
    # Cut in column order so the two sides never cross within a row.
    expanded = shared_end_stacks(g)
    columns = sorted({p.x for p in wall.values()})
    split = columns[len(columns)//2]
    count = sum(p.x <= split for p in wall.values())
    if expanded:
        count = max(count, (slots[data[0]] - west_edge)//3 - len(left))
    ordered = sorted(wall, key=lambda k:(wall[k].x,wall[k].y))
    # High outlets stay inside the lower stairs on both sides.
    west = sorted(ordered[:count], key=lambda k:(wall[k].y,wall[k].x))
    east = sorted(ordered[count:], key=lambda k:(-wall[k].y,wall[k].x))
    right = [*select,*east]
    slots.update({p:first+i*3 for i,p in enumerate(right)})

    # The cache has the farthest write exits. Give it the east end,
    # followed by the two multi-tile data buses. Keep bit order intact.
    banks = (("ram","vram","vram_write_data","flash","ram_write_data",
              "flash_write_data","cache") if expanded else ("cache","vram","flash","ram"))
    def role(name):
        owner = name if name in banks else name.partition("_")[0]
        return banks.index(owner) if owner in banks else len(banks),name
    others = [p for name in sorted(outputs,key=role) if name!="clock_hold"
              for p in outputs[name] if p not in slots and p not in wall]
    controls = set(_control_columns(origins.input).values())
    center = median_low(controls)
    openings = [x for x in range(slots[data[-1]]+3,first-2,3)
                if all(x+d not in controls for d in range(-2,3))]
    near = sorted(sorted(openings,key=lambda x:abs(x-center))[:len(operator)])
    slots.update(zip(operator,near,strict=True))
    middle = sorted(set(openings)-set(near))
    edge = first+3*(len(right)+len(others)) if onboard else min(b.max.x for b in bounds)-6
    room = max(0,(edge-slots[right[-1]])//3)
    outside = min(len(others),room)
    inside = len(others)-outside
    if inside > len(middle):
        raise ValueError("insufficient room between the control and display wires")
    slots.update(zip(others[:inside],middle[len(middle)-inside:],strict=True))
    left.extend(west)
    slots.update({p:slots[data[0]]-3*(len(left)-i) for i,p in enumerate(left)})
    slots.update({p:first+3*(len(right)+i) for i,p in enumerate(others[inside:])})
    xs = sorted(slots.values())
    if (any(b-a<3 for a,b in zip(xs,xs[1:])) or any(x+d in controls for x in xs for d in range(-2,3))
            or xs[0]<west_edge or xs[-1]>edge
            or len(xs) != sum(len(v) for bank in (inputs,outputs) for v in bank.values())):
        raise ValueError("device contact banks overlap or obstruct the controls")
    return tuple(slots.items())


def _join(nets, escapes, direct, routing):
    """Only the remaining crossovers need X trunks on the ceiling plane."""
    rows = [0]*len(nets)
    spans, weights, ids, columns = [], [], [], []
    for i,n in enumerate(nets):
        starts = [escapes[p] for p in (n.source,*n.sinks)]
        xs = [e.branch_x for e in starts]
        if n.source in direct:
            if (len(xs) != 2 or xs[0] != xs[1] or n.wired_or or
                    (starts[0].branch_direction,starts[1].branch_direction) != (1,-1)):
                raise ValueError("invalid facing device pair")
            # Put the join just beyond the first stair. The long remaining
            # segment is available to match a display data or select bus.
            rows[i] = starts[0].escape_z+12
            if rows[i] > starts[1].escape_z-8:
                raise ValueError("insufficient space between the two device stairs")
            columns.append(xs[0])
        else:
            columns.extend(xs)
            spans.append((min(xs),max(xs),min(e.escape_z for e in starts)-12,len(ids)))
            weights.append(len(xs))
            ids.append(i)
    columns.sort()
    if any(b-a < 3 for a,b in zip(columns,columns[1:])):
        raise ValueError("unrelated device branches share an exit column")
    if spans:
        for i,z in zip(ids,_nearest_rows(spans,weights,4),strict=True):
            rows[i] = z
    result = FabricRoutes(nets,"system-interconnect",315,319,4,tuple(rows),escapes,
                          _bounds(escapes,rows,315,319 if spans else 315),direct=frozenset(direct))
    _check_upper(result,[p for p in routing.obstacles if p.pos.y>=313],
                 [b for b in routing.obstacle_bounds if b.max.y>=313])
    return result


def _console_runs(points, access, owners):
    """Give low keyboard and controller stairs a staggered X fanout.

    The default edge search advances both axes together. Starting the
    lowest climbs farther to the side lets them pass beside the other
    controls without also moving the whole processor assembly north.
    Every step still goes through the physical prefix reservations.
    """
    runs = {}
    for face in ("west","east"):
        pins = [p for p in points if access[p]==(face,)]
        for lane,p in enumerate(sorted(pins,key=lambda q:(-q.y,-q.x,q.z))):
            wall = owners[p].min.x if face=="west" else owners[p].max.x
            runs[p] = abs(p.x-wall)+306+lane*8
    return runs


def facing_device_routes(nets, routing, pins, *, folded, compact_controls=False):
    """Check both sides of every direct run against the same physical obstacles."""
    nets = tuple(nets)
    points = [p for n in nets for p in (n.source,*n.sinks)]
    if len(points)!=len(set(points)) or set(points)!=set(routing.access):
        raise ValueError("device plan must use each physical outlet exactly once")
    control, access = routing.endpoint_bounds, routing.access
    direct, mates = set(), {}
    columns = {p:p.x+_reach(p.y) for p in pins}
    targets = dict.fromkeys(pins,-1)
    groups = {name:{} for name in ("data","select","west","east")}
    for net in nets:
        if net.source not in pins or len(net.sinks)!=1 or net.wired_or:
            continue
        out, = net.sinks
        if net.name.startswith("display_row_data["):
            group = "data"
        elif net.name.startswith("display_row_select["):
            group = "select"
        elif access.get(out)==("wall-south",) and out not in control:
            group = "west" if columns[net.source]<out.x else "east"
        else:
            continue
        direct.add(net.source)
        mates[out] = net.source
        groups[group][out] = columns[net.source]
        targets[net.source] = 1

    if not direct or not pins or any(access.get(p)!=("south",) for p in pins):
        raise ValueError("facing device columns need a clear south-facing logic strip")
    reserved = _PrefixReservations(points,routing.obstacles)
    options = dict(endpoint_bounds=control, obstacle_bounds=routing.obstacle_bounds,
                   minimum_y=routing.minimum_y, north_lane_limit=max(128,len(points)),reservations=reserved)
    # Use far targets only to choose the turn direction. The final join
    # and each bus length are checked using their real landings below.
    directions = {p:p.z+sign*(12*len(points)+64) for p,sign in targets.items()}
    escaped = _plan_escapes(pins,315,access=access,branch_columns=columns,
                            track_targets=directions,half_pitch=True,**options)

    other = [p for p in points if p not in pins and p not in mates]
    banks = {control[p] for p in other if access[p] in (("edge-east",),("edge-west",))}
    storage = [p for p in other if control.get(p) in banks]
    escaped.update(_plan_escapes(storage,315,access=access,folded=folded,**options))
    operator = [p for p in other if p not in escaped]
    runs = _console_runs(operator,access,control) if compact_controls else None
    escaped.update(_plan_escapes(operator,315,access=access,delivery_runs=runs,**options))
    for kind,exits in groups.items():
        # A device may reuse its own driver column, once. No other
        # prefix or headroom reservation is released.
        if any(escaped[mates[p]].branch_x != x for p,x in exits.items()):
            raise ValueError("direct device landing changed columns")
        reserved.branch_x.difference_update(exits.values())
        faces = access
        if kind=="select":
            # Keep each south lead at the original tap height, then rise
            # north outside the screen. The full panel keepout stays live.
            if any(access[p]!=("south",) or p not in control or x<=control[p].max.x+2
                   for p,x in exits.items()):
                raise ValueError("row-select climb enters the display")
            faces = {**access,**dict.fromkeys(exits,("wall-south",))}
        escaped.update(_plan_escapes(exits,315,access=faces,branch_columns=exits,
                                     half_pitch=True,compact_faces=True,**options))
    if set(escaped)!=set(points):
        raise ValueError("missing device landing")
    return _join(nets,escaped,direct,routing)
