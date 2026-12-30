"""Face matching raster and Boolean gates across a row of storage cells.

Every DFF is still individually mapped. The upper gate faces north into
its source registers and the next D. Exterior input and result wires go
under the gate. All clock contacts keep dedicated programmable branches.
"""

from dataclasses import replace

from .external_router import _PrefixReservations
from .local_router import _direct_escapes, plan_existing_layout
from .logic import normalize_cell_type
from .parent_density import _reserve
from ..model import Vec3


_PAIR_GATES = {"AO22", "AOI4", "OAI4"}
_ALIGNED = {"XOR", "XNOR", "MUX", "NMUX", "OR", "AND", "NOR", "NAND", "ANDNOT", "ORNOT"} | _PAIR_GATES


def _lanes(physical, clocks):
    """Recover bit lanes solely from directed private pin connections."""
    if physical.constant_high or physical.north_constant_high:
        return None
    kinds = {k:normalize_cell_type(v) for k,v in physical.cell_types.items()}
    gates = {k for k,v in kinds.items() if v != "DFF"}
    if not gates or any(kinds[k] not in _ALIGNED for k in gates):
        return None
    registers = set(kinds)-gates
    drivers, loads, clock = {}, {}, None
    for n in physical.nets:
        if n.bit in clocks:
            if (clock is not None or not n.source.name.startswith("port:")
                    or {p.name for p in n.sinks} != registers or any(p.pin != "C" for p in n.sinks)):
                return None
            clock = n
        elif len(n.sinks) == 1 and (n.source.name in kinds or n.sinks[0].name in kinds):
            drivers[n.sinks[0].name,n.sinks[0].pin] = n.source
            loads[n.source.name,n.source.pin] = n.sinks[0]
        else:
            return None
    if not clock:
        return None
    slots, required = [], set()
    for gate in sorted(gates, key=lambda k:(physical.cell_origins[k].x,k)):
        keys = ("ABCD" if kinds[gate] in _PAIR_GATES else
                "ASB" if kinds[gate] in ("MUX","NMUX") else "AB")
        group = []
        for key in keys:
            driver = drivers.get((gate,key))
            if driver is None:
                return None
            if driver.name in registers and driver.pin == "Q":
                group.append(driver.name)
            elif driver.name.startswith("port:"):
                group.append(None)
            else:
                return None
        out = loads.get((gate,"Y"))
        if out is None or out.name not in registers or out.pin != "D":
            return None
        group.append(out.name)
        members = {k for k in group if k is not None}
        if required & members or len(members) != sum(k is not None for k in group):
            return None
        required.update(members)
        slots.append((gate, group))
    # Adjacent words may be divided between leaves. Extra register taps
    # still get their own D/Q wires and a matched clock terminal.
    for reg in sorted(registers-required, key=lambda k:(physical.cell_origins[k].x,k)):
        slots.append((None, (reg,)))
    return slots,clock


def facing_row(physical, clocks):
    """Rotate each private gate by half a turn, with its input order preserved."""
    layout = _lanes(physical,clocks)
    if layout is None:
        return None
    slots,clock = layout
    # Two four-step approaches, two isolated terminal diodes. With the
    # three-step climb the adjacent clock can cross at its normal landing.
    distance = 10
    base = physical.origin
    origins, poses, midpoints = {}, {}, []
    x = 0
    for gate, group in slots:
        if gate is not None:
            poses[gate] = "north-register"
        for reg in group:
            if reg is not None:
                origins[reg] = base.offset(dx=x)
            x += 6
        # A four-input product spans five DFF lanes. Its middle clock
        # contact is clear of the data approaches and halves the long arm.
        if gate is not None and len(group) == 5:
            midpoints.append(x - 3 * len(group) - 1)
        midpoints.append(x-4)
    placed = replace(physical,packed_cells=True, folded_registers=True, cell_poses=poses)
    front = distance
    x = 0
    for gate, group in slots:
        if gate is not None:
            t = placed.cell_template(gate)
            origins[gate] = base.offset(x+4,3,distance+t.depth-1)
            front = max(front,distance+t.depth-1)
        x += 6*len(group)
    if origins.keys() != physical.cell_origins.keys():
        raise ValueError("facing row changed the register or gate inventory")
    placed = replace(placed,cell_origins=origins,cell_stride=6)
    def pin(end):
        offset = placed.cell_template(end.name).pins[end.pin]
        return origins[end.name].offset(offset.x,offset.y,offset.z)
    ports = {}
    for n in placed.nets:
        if n is clock:
            continue
        a,b = n.source,n.sinks[0]
        if a.name.startswith("port:"):
            a,b = b,a
        if b.name.startswith("port:"):
            p = pin(a)
            if a.name in poses:
                p = p.offset(dx=-4)
            ports[b.pos] = Vec3(p.x,base.y+1,base.z+front)
    roof = max(op.pos.y for name,p in origins.items() for op in placed.cell_template(name).emitter(p,name))
    center = min(midpoints,key=lambda c:abs(2*c-x))
    # The rear OR line of a wide gate can occupy the group's center.
    # Lift the clock entrance above it by one supported wiring layer.
    contact = base.offset(center, roof-base.y, front)
    if any(op.pos.y == roof and abs(op.pos.x-contact.x) + abs(op.pos.z-contact.z) <= 1
           for name, p in origins.items()
           for op in placed.cell_template(name).emitter(p, name)):
        roof += 2
        contact = contact.offset(dy=2)
    ports[clock.source.pos] = contact
    def port_group(bank):
        return {name:tuple(ports[p] for p in ps) for name,ps in bank.items()}
    def move(endpoint):
        if endpoint.name in origins:
            return replace(endpoint,pos=pin(endpoint))
        return replace(endpoint,pos=ports[endpoint.pos])
    if set(ports) != {p for bank in (physical.input_ports,physical.output_ports) for ps in bank.values() for p in ps}:
        return None
    placed = replace(placed, input_ports=port_group(physical.input_ports), output_ports=port_group(physical.output_ports),
                     nets=tuple(replace(n,source=move(n.source),sinks=tuple(map(move,n.sinks))) for n in placed.nets))
    positions = [p.pos for n in placed.nets for p in (n.source,*n.sinks)]
    if len(set(positions)) != len(positions):
        raise ValueError("facing gates cannot share contacts")
    gate_positions = {item.pos for name,p in origins.items()
                      for item in placed.cell_template(name).emitter(p, name)}
    if any(p in gate_positions or p.offset(dy=-1) in gate_positions for p in ports.values()):
        raise ValueError("register row contact enters a cell body")
    native = list(placed._iter_local_placements("local-tile"))
    reservations = _PrefixReservations(positions,native)
    reservations.heads.update(op.pos.offset(dy=2) for op in native
                               if op.block.name == "minecraft:redstone_wire" and "up" in dict(op.block.properties).values())
    direct, pending = {}, []
    for n in placed.nets:
        a,b = n.source,n.sinks[0]
        if n.bit in clocks or a.pos.x != b.pos.x:
            pending.append(n)
            continue
        if not _reserve(n, a.pos, b.pos, reservations, native=True):
            raise ValueError("blocked register-to-gate connection")
        direct.update(_direct_escapes(a.pos,b.pos))
    access = {pin.pos: ("north",) for n in pending for pin in (n.source, *n.sinks)
              if pin.name not in origins or pin.name in poses}
    row = plan_existing_layout(replace(placed, nets=tuple(pending)),branch_y=roof+6,trunk_y=roof+10,
                  obstacles=(),access=access,dense_columns=True,reservations=reservations)
    return replace(row,physical=placed,escapes={**row.escapes,**direct})
