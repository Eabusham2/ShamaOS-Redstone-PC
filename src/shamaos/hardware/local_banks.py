"""Local controller sockets between the processor rows.

Cache, VRAM and optionally RAM use a separate, lower pair of planes.
No logic or storage bit is virtual. Each existing point-to-point port from a
memory controller becomes the actual motherboard contact for that device.
The two bus systems share a single reservation at each adapter. Only the
processor-facing wires rise to the upper deck.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from itertools import groupby

from ..model import Box, Placement, Vec3
from .bus_timing import match_bus_routes
from .contours import isolated
from .device_rows import tighten_device_rows
from .external_router import _PrefixReservations, _escape_points, _plan_escapes
from .fabric_routes import FabricRoutes, _assign, _bounds, _check_upper
from .interfaces import memory_interfaces
from .memory import DUST
from .parent_density import _Columns
from .shell_columns import _reach


NAMES = ("cache","vram")
PROCESSOR = (*NAMES,"ram")
ALL_STORES = (*PROCESSOR,"flash")
BANKS = {"cache":2,"vram":8,"ram":32,"flash":64}
# Number of controller-facing lifts and total device/controller contacts.
CONTACTS = {NAMES:(170,494), PROCESSOR:(258,874), ALL_STORES:(347,1395)}
FIELDS = ("bank_select","row_address","read_enable","write_commit","write_data","selected_word")


def local_stores(geometry):
    if getattr(geometry,"processor_flash",False):
        return ALL_STORES
    return PROCESSOR if getattr(geometry,"processor_ram",False) else NAMES


def adapter_ports(parts, names=NAMES):
    if names not in CONTACTS:
        raise ValueError("unrecognized local memory sockets")
    inputs, outputs = {}, {}
    for name in names:
        part = parts["u_"+name]
        for field in FIELDS:
            bank = inputs if field=="selected_word" else outputs
            group = part.input_ports if field=="selected_word" else part.output_ports
            width = {"bank_select":BANKS[name], "row_address":10,
                     "read_enable":1,"write_commit":1}.get(field,32)
            pins = group.get(field,())
            if len(pins)!=width:
                raise ValueError(f"incomplete local memory contact {name}.{field}")
            bank[name+"_"+field] = pins
    pins = [p for ports in (inputs,outputs) for v in ports.values() for p in v]
    if len(set(pins))!=len(pins):
        raise ValueError("local memory contacts overlap")
    return inputs,outputs


def connect_at_adapter(physical,parts,names=NAMES):
    """Remove only proven one-to-one shell extensions, retaining the pin identity.

    A controller bit remains on the very same mapped net to the memory
    fabric. Reject fanout, inversion, a changed direction or index, aliases
    and constants before eliminating any exterior stretch of wire.
    """
    inputs,outputs = adapter_ports(parts,names)
    pending = {}
    for receive,ports,group in ((True,inputs,physical.input_ports),(False,outputs,physical.output_ports)):
        for name,pins in ports.items():
            unit,field = name.split("_",1)
            if len(group.get(name,()))!=len(pins):
                raise ValueError("missing local memory bus "+name)
            for i,(outer,inner) in enumerate(zip(group[name],pins,strict=True)):
                port = (f"port:{name}[{i}]",name,outer,receive)
                macro = (f"macro:u_{unit}[{i}]",field,inner,not receive)
                pending[port[0]] = (port,macro) if receive else (macro,port)
    def key(end):
        return end.name.replace("macro:\\","macro:"),end.pin,end.pos,end.is_source
    wires = []
    for net in physical.nets:
        endpoints = [key(e) for e in (net.source,*net.sinks)]
        direct = [n for n,p,_,_ in endpoints if n.startswith("port:") and (p in inputs or p in outputs)]
        if not direct:
            wires.append(net)
        elif len(direct)!=1 or pending.pop(direct[0],None)!=tuple(endpoints):
            raise ValueError("local storage is not a direct controller contact")
    removed = {p for group in (physical.input_ports,physical.output_ports)
               for n,row in group.items() if n in inputs or n in outputs for p in row}
    if pending or len(removed)!=sum(BANKS[k]+76 for k in names) or removed.intersection(
            (*physical.north_constant_high,*physical.constant_high)):
        raise ValueError("local storage lost a mapped contact or contains a constant")
    return replace(physical,nets=tuple(wires),
        input_ports={k:v for k,v in physical.input_ports.items() if k not in inputs},
        output_ports={k:v for k,v in physical.output_ports.items() if k not in outputs})


def _columns(taps,host,edges,level,high,limits,sides,*,pitch=3):
    """Place low Z lines around the steps of every upper climb."""
    if type(pitch) is not int or pitch not in (2,3):
        raise ValueError("controller columns require one or two clear blocks")
    occupied = _Columns(pitch)
    for e in edges.values():
        occupied.reserve(e.branch_x)
    avoid = set()
    for p in host:
        x = p.x+sides[p]*_reach(p,high)
        for q in _escape_points(p,p.z+6,x,high):
            if level-2<=q.y<=level+2:
                avoid.update(range(q.x-2,q.x+3))
    columns = {}
    for group,top in ((taps,level),(host,high)):
        for p in sorted(group,key=lambda p:(-p.y,p.x,p.z)):
            sign = sides[p]
            wanted = p.x+sign*_reach(p,top)
            if group is host:
                # The exterior connector's entire X interval stays free
                # for the screen, wall, controls, main memory and flash.
                wanted = min(limits[0]-5,wanted) if sign<0 else max(limits[1]+4,wanted)
            direction = occupied.left if sign<0 else occupied.right
            x = occupied._free(direction,wanted)
            while group is taps and x in avoid:
                x = occupied._free(direction,x+sign)
            columns[p] = occupied.reserve(x)
    return columns


def split_leads(nets,links,ports,host,level,high,limits,sides,names=NAMES,*,fold_limit=None,
                queue=None,pitch=3):
    """Construct the two independent signal planes in a single pin order."""
    taps = {p for row in ports.values() for p in row}
    leaves = set(links.access)-host-taps
    # Each bank-select has one destination. Row, command and word
    # signals reach all the tiles belonging to the same store.
    def fanout(net):
        device,_,field = net.name.partition("_")
        return 1 if field.startswith("bank_select") else {"ram":2,"flash":3}.get(device,1)
    if (sum(len(n.sinks) for n in nets)!=len(leaves) or len(nets)!=len(taps)
            or len(sides)!=len(taps)+len(host)
            or {n.source for n in nets}!=taps or {p for n in nets for p in n.sinks}!=leaves
            or any(len(n.sinks)!=fanout(n) for n in nets) or any(s not in (-1,1) for s in sides.values())):
        raise ValueError("local storage is missing a controller or a tile contact")
    boxes = links.obstacle_bounds
    # The high RAM cells have no taps above the last read return.
    # Their leads must clear the top by five blocks and all four
    # levels of each rise are checked against the real boxes below.
    clearance = 6 if names==NAMES else 5
    if (max(b.max.y for b in boxes)+clearance>level or level+10>high or high+4>319
            or links.minimum_y < -64):
        raise ValueError("local storage does not clear both wiring planes")
    pool = _PrefixReservations(links.access,links.obstacles)
    args = dict(minimum_y=links.minimum_y,maximum_y=319,access=links.access,
                endpoint_bounds=links.endpoint_bounds,obstacle_bounds=boxes,
                reservations=pool,north_lane_limit=256)
    if names==ALL_STORES:
        from .memory_edges import side_exits
        if type(fold_limit) is not int:
            raise ValueError("missing physical limit for flash stairs")
        local = side_exits(leaves,level,fold_limit,**args)
    else:
        local = _plan_escapes(leaves,level,**args)
    if pitch==2 and names!=ALL_STORES:
        raise ValueError("two-block controller lanes require the complete lower deck")
    columns = _columns(taps,host,local,level,high,limits,sides,pitch=pitch)
    upper = {}
    row = sorted(host|taps,key=lambda p:(-p.y,-p.x,p.z))
    for _,group in groupby(row,key=lambda p:p.y):
        points = list(group)
        for subset,y,assignment in ((host,high,upper),(taps,level,local)):
            selected = [p for p in points if p in subset]
            if selected:
                assignment.update(_plan_escapes(selected,y,branch_columns=columns,half_pitch=True,close_columns=pitch==2,
                                               compact_faces=True,outward_first=True,**args))
    # When adapters sit over the cells their high inclines can cross
    # earlier than the far storage approaches. Stop each X row short
    # of both real obstructions. Later tuning rechecks every crossing.
    start = min(p.z for p in host)
    spans = []
    for i,n in enumerate(nets):
        ends = [local[p] for p in (n.source,*n.sinks)]
        xs = [e.branch_x for e in ends]
        spans.append((min(xs),max(xs),min(start,min(e.escape_z for e in ends))-12,i))
    rows = _assign(spans,4)
    plan = FabricRoutes(tuple(nets),"system-interconnect",level,level+4,4,rows,local,
                        _bounds(local,rows,level,level+4))
    # The private inclines were checked together. Also protect the high
    # stairs where they pierce either of the two horizontal bus layers.
    graphics,folded = {},frozenset()
    if queue is not None:
        from .graphics_socket import clear_socket
        parts,offset = queue
        graphics,folded = clear_socket(parts,offset,limits,level,high,links,local,upper)
    crossing = []
    for p,e in (upper|graphics).items():
        for q in _escape_points(p,e.escape_z,e.branch_x,high,e.escape_x):
            if level-2<=q.y<=level+6:
                crossing.append(Placement(q,DUST,"upper-climb"))
    offsets = dict.fromkeys(taps,0)
    final = None
    if names!=NAMES:
        from .bank_rows import processor_rows
        if names==ALL_STORES:
            plan = replace(plan,column_pitch=2)
        north = None
        if queue is not None and pitch==2:
            # Leave two clear blocks at the actual processor edge.
            north = parts["u_gpu"].bounds.max.z+offset.z+3
        final = processor_rows(plan,crossing,boxes,offsets,names,north=north)
    if final is None:
        _check_upper(plan,crossing,[])
        final = match_bus_routes(plan,offsets,obstacles=crossing,obstacle_bounds=boxes)
        final = tighten_device_rows(final,replace(links,obstacles=tuple(crossing)))
    if final.bus_timing.keys()!={name+"_"+k for name in names for k in (
            "address","read_enable","write_commit","write_data","selected_word")}:
        raise ValueError("incomplete local timing groups")
    return final,upper,graphics,folded


@dataclass(frozen=True)
class LocalBanks:
    # Banks and lower wires are fixed to device coordinates. Upper leads
    # and their keepout are in the processor frame until final alignment.
    offset: Vec3
    routes: FabricRoutes
    leads: tuple
    keepout: Box
    names: tuple[str,...] = NAMES
    queue_leads: tuple = ()
    folded_queue: frozenset = frozenset()

    def reserve(self,points,pool,boxes,owners,high):
        """Add the upper half of the joint escape program to the shell pool.

        Low devices and their matched tracks are protected as a whole.
        The local planner checked that each of these climbs clears
        the entire lower deck. Recheck against the other modules too.
        """
        from .external_router import _VolumeIndex, _climb_headroom

        bodies = tuple(b for b in boxes if b!=self.keepout)
        volumes = _VolumeIndex(bodies)
        result = {}
        for e in self.leads:
            p = e.endpoint
            if (p not in points or p in result or e.escape_x is not None or e.wall_lead_z is not None
                    or e.branch_direction!=-1 or any(e.branch_x+i in pool.branch_x for i in (-1,0,1))):
                raise ValueError("local memory climb has no private motherboard column")
            path = _escape_points(p,e.escape_z,e.branch_x,high)
            heads = _climb_headroom(path)
            if any(q in pool.reserved or q in pool.terminals for q in heads):
                raise ValueError("local memory climb enters another terminal")
            pool.blocked_wires.discard(p)
            try:
                for q in path[1:]:
                    if (q in pool.placed or q in pool.heads or pool.blocked_wires.nearby(q)
                            or volumes.blocking(q,own=owners[p],endpoint=p)):
                        raise ValueError(f"occupied upper memory climb at {q}")
            finally:
                pool.blocked_wires.add(p)
            result[p] = e
            pool.branch_x.add(e.branch_x)
            pool.heads.update(heads)
            pool.blocked_wires.update(path)
            pool.reserved.update(path)
        if len(result)!=CONTACTS[self.names][0]:
            raise ValueError("incomplete upper memory climbs")
        if self.queue_leads:
            from .graphics_socket import reserve_socket
            commands = reserve_socket(self.queue_leads,self.folded_queue,pool,high,owners,bodies)
            if len(commands)!=292 or not commands.keys()<=points or not result.keys().isdisjoint(commands):
                raise ValueError("missing or repeated GPU command pin")
            result.update(commands)
        return result


def fit(geometry,parts,offset,high,limits,*,level=89,pitch=3):
    from ..bounded_checkpoint import move_box
    from ..bounded_system import merge_interfaces
    from ..layout import OutletGeometry,default_origins,memory_specs,vram_spec
    from ..system_build import memory_fabric_nets

    if not isinstance(geometry,OutletGeometry) or offset.y:
        raise ValueError("local storage requires independent, grounded memory outlets")
    names = local_stores(geometry)
    shifted = {"u_"+n:parts["u_"+n].translated(offset) for n in names}
    inputs,outputs = adapter_ports(shifted,names)
    origins = default_origins(geometry)
    fixtures,nets,sides = [],[],{}
    cache,ram,flash = memory_specs(geometry)
    devices = dict(cache=cache,ram=ram,vram=vram_spec(geometry),flash=flash)
    for name in names:
        spec = devices[name]
        controller = shifted["u_"+name].routing_interfaces()
        storage = memory_interfaces(getattr(origins,name),spec,geometry.minimum_build_y)
        fixtures.extend((controller,storage))
        sides.update(dict.fromkeys(controller.access,1 if name in ("vram","flash") else -1))
        nets.extend(memory_fabric_nets(name,getattr(origins,name),spec,inputs=inputs,outputs=outputs))
    sockets = inputs|outputs
    host = set(sides)-{p for pins in sockets.values() for p in pins}
    links = merge_interfaces(*fixtures)
    if (len(host),len(links.access))!=CONTACTS[names]:
        raise ValueError("local memory interface count changed")
    # Fold a rise only when its complete run fits behind the RAM row.
    from .command_banks import QUEUES
    from .graphics_socket import move_exit
    fold_limit = geometry.origin.z+geometry.memory_outlets[0][1]-ram.group_stride_x+60
    queue = (parts,offset) if geometry.graphics_socket else None
    lower,upper,graphics,folded = split_leads(nets,links,sockets,host,level,high,limits,sides,names,
                                             fold_limit=fold_limit,queue=queue,pitch=pitch)
    low = (*links.obstacle_bounds,lower.bounds)
    box = Box(Vec3(*(min(getattr(b.min,k) for b in low) for k in "xyz")),
              Vec3(*(max(getattr(b.max,k) for b in low) for k in "xyz")))
    delta = Vec3(-offset.x,0,-offset.z)
    keepout = move_box(box,delta)
    for key,part in parts.items():
        if graphics and key in QUEUES:
            # This interleave was checked against all individual control
            # bodies, bus cells and rises in clear_socket and _check_upper.
            continue
        if key not in shifted and not isolated((keepout,),getattr(part,"collision_boxes",(part.bounds,))):
            raise ValueError(f"the memory deck overlaps {key}")
    leads = tuple(move_exit(e,delta) for e in upper.values())
    commands = tuple(move_exit(e,delta) for e in graphics.values())
    return LocalBanks(offset,lower,leads,keepout,names,commands,
                      frozenset(p.offset(delta.x,0,delta.z) for p in folded))


def aligned_banks(geometry,parts,physical,high,*,pitch=3):
    """Fix the motherboard frame at the same time as both local memory planes."""
    from ..layout import default_origins, memory_specs
    from .device_columns import device_columns, _reach as device_reach

    slots = device_columns(geometry,physical.input_ports,physical.output_ports)
    dx = {x-p.x-device_reach(p.y) for p,x in slots.items()}
    zs = {p.z for p in slots}
    if len(dx)!=1 or len(zs)!=1:
        raise ValueError("inconsistent front connector coordinates")
    origins = default_origins(geometry)
    _,ram,flash = memory_specs(geometry)
    # Once all four devices are local, the longest of the keyboard and
    # display staircases sets the position of the south connector.
    front = origins.input.z-424 if geometry.processor_flash else flash.bounds(origins.flash).min.z
    if not geometry.processor_ram:
        front = min(ram.bounds(origins.ram).min.z,front)
    offset = Vec3(dx.pop(),0,front-16-zs.pop())
    # The shell's northward approach rises two levels in X before
    # turning in Z. Leave the whole range clear at the high plane.
    columns = [p.x+offset.x+_reach(p,high) for p in slots]
    low = 236 if geometry.processor_ram else max(89,max(parts["u_"+name].bounds.max.y for name in NAMES)+9)
    return fit(geometry,parts,offset,high,(min(columns),max(columns)),level=low,pitch=pitch)
