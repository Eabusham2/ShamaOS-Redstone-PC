"""Expose clock and meter registers in one south-facing shell row."""
from dataclasses import replace
from ..model import Vec3
from ..synthesis import _assign_tracks


def receipt_row(netlist):
    """Keep the tapped owner intact. Fit the other registers to narrow lanes."""
    if (netlist.top != "shama_soc" or not netlist.cell_types
            or set(netlist.cell_types.values()) != {"DFF", "DFF_CLOCK_RECEIPT"}
            or netlist.cell_poses or netlist.packed_cells or netlist.folded_registers):
        return netlist
    packed = replace(netlist, narrow_registers=True)
    names = sorted(netlist.cell_types)
    widths = [packed.cell_template(name).width + 3 for name in names]
    low = min(p.x for p in netlist.cell_origins.values())
    high = max(p.x+netlist.cell_template(name).width for name,p in netlist.cell_origins.items())
    x = (low + high - sum(widths) + 3)//2
    # Keep the previous external strips fixed. Both provisional placement
    # and the final STEP return path need to see the same native contacts.
    left = max((p.x for pins in netlist.input_ports.values() for p in pins),default=x-4)
    right = min((p.x for pins in netlist.output_ports.values() for p in pins),default=x+sum(widths)+4)
    if x < left+4 or x+sum(widths)>right:
        return netlist
    moved = {}
    bases = {}
    for name, width in zip(names,widths,strict=True):
        cell = packed.cell_template(name)
        old = netlist.cell_template(name)
        base = bases[name] = Vec3(x,netlist.origin.y,netlist.origin.z)
        for key, pin in cell.pins.items():
            before = old.pins[key]
            pos = netlist.cell_origins[name].offset(before.x,before.y,before.z)
            moved[pos] = base.offset(pin.x,pin.y,pin.z)
        x += width

    def swap(end):
        if end.name not in bases:
            return end
        return replace(end, pos=moved[end.pos])

    # A constant high requires a separate redstone block adjoining its
    # unique pin. The production registers all have real routed sources.
    if any(t in moved for t in netlist.constant_high):
        return netlist
    wires = tuple(replace(net, source=swap(net.source), sinks=tuple(map(swap,net.sinks)))
                  for net in netlist.nets)
    tracks = _assign_tracks([(net.min_x, net.max_x, net.bit) for net in wires])
    return replace(packed, cell_origins=bases,
                   nets=tuple(replace(net, track=tracks[net.bit]) for net in wires))


def native_access(physical):
    result = {}
    if (physical.top == "shama_soc" and physical.narrow_registers
            and set(physical.cell_types.values()) == {"DFF", "DFF_CLOCK_RECEIPT"}):
        for name,base in physical.cell_origins.items():
            for pin in physical.cell_template(name).pins.values():
                result[base.offset(pin.x,pin.y,pin.z)] = ("south",)
    return result
