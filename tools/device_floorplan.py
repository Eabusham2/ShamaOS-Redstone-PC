"""Isolated connector fixture. No processor placement, mapped gates or world files."""
from __future__ import annotations

from dataclasses import dataclass

from shamaos import system_build as system
from shamaos.bounded_system import (
    BoundedShell, BoundedSystemLogic, _front_ports, logic_interfaces, merge_interfaces, planned_bounds,
)
from shamaos.compact_placement import packed_front
from shamaos.hardware.device_columns import device_columns
from shamaos.hardware.device_rows import tighten_device_rows
from shamaos.hardware.fabric_routes import _wire_length
from shamaos.hardware.interfaces import RoutingInterfaces, system_routing_interfaces
from shamaos.hardware.shell_clock import wire_shell
from shamaos.model import Box, Vec3
from shamaos.placement_footprint import ChunkFootprint
from shamaos.synthesis import PhysicalNetlist
from shamaos.system_compaction import align_devices


@dataclass(frozen=True)
class _Envelope:
    """A solid obstacle occupies the space reserved for the unbuilt logic."""
    bounds: Box

    def translated(self, offset):
        def move(point):
            return point.offset(offset.x,offset.y,offset.z)
        return _Envelope(Box(move(self.bounds.min),move(self.bounds.max)))

    def manifest(self):
        return dict(cell_count=0,net_count=0,routing_tracks=0,scope="keepout only")


def port_positions(ports):
    """Use the declared vector order, including debug lamps and constant bits."""
    i = 0
    signals = []
    for direction in ("input","output"):
        bank = {}
        for k,v in sorted(ports.items()):
            if v["direction"] == direction:
                bank[k] = tuple(Vec3(4*(i+j),-59,0) for j in range(len(v["bits"])))
                i += len(bank[k])
        signals.append(bank)
    return tuple(signals)


def isolated_interface(geometry, ports, *, contact_y, width, depth):
    """Bind real device contacts to a movable bank of pins above an empty netlist."""
    g = geometry
    ins,outs = port_positions(ports)
    slots = device_columns(g,ins,outs)
    board = PhysicalNetlist("interface_probe",Vec3(0,-60,0),{}, {},ins,outs,(),(),track_pitch=3,
                            routing_branch_y=contact_y+6,routing_trunk_y=contact_y+10,
                            minimum_build_y=g.minimum_build_y)
    placed = _front_ports(board,0,front_y=contact_y,columns=packed_front(board,device_slots=slots))
    contract = RoutingInterfaces({},(),{},(),g.minimum_build_y)
    wiring = wire_shell(placed,contract,{},maximum_y=319,compact_links=True)
    shell = BoundedShell(placed,contract,dict(facing_device_strip=True),319,None,wiring)
    xs = [p.x for bank in (placed.input_ports,placed.output_ports) for vector in bank.values() for p in vector]
    west = (min(xs)+max(xs))//2-width*8
    box = Box(Vec3(west,g.minimum_build_y,1-depth*16),Vec3(west+width*16-1,contact_y+10,-1))
    logic = BoundedSystemLogic(shell,(("logic_keepout",_Envelope(box)),))
    nets,clock,high,data = system._device_netlist(g,logic.input_ports,logic.output_ports)
    devices = system_routing_interfaces(g,logic.input_ports,logic.output_ports,clock_origin=clock,
                                        constant_high=high)
    initial = system.PreparedSystem(logic,nets,clock,high,data,devices,device_geometry=g)
    aligned = align_devices(initial)
    binding = system.check_device_connections(aligned)
    routing = merge_interfaces(aligned.routing,logic_interfaces(aligned.logic,planned_bounds(aligned.logic)))
    routes = aligned.fabric_routes
    trial = tighten_device_rows(routes,routing)
    return aligned, binding, trial


def measure_devices(geometry,ports,footprints,*,contact_y,width,depth):
    """Measure the fixture's actual route union separately from the fixed bodies."""
    _, _, summary = routed_fixture(geometry,ports,footprints,contact_y=contact_y,width=width,depth=depth)
    return summary


def routed_fixture(geometry,ports,footprints,*,contact_y,width,depth):
    """Expose the actual winning wires and ports to the isolated controller audit."""
    aligned,binding,trial = isolated_interface(geometry,ports,contact_y=contact_y,width=width,depth=depth)
    def cost(routes):
        mask = ChunkFootprint()
        routes.add_footprint(mask)
        wire = mask.report()
        for points in footprints.values():
            for x,z in points:
                mask.point(16*x,16*z)
        regular = set().union(*footprints.values())
        return dict(x=wire["chunk_width"],z=wire["chunk_depth"],occupied=wire["occupied_horizontal_chunks"],
                    extra=mask.report()["occupied_horizontal_chunks"]-len(regular),steps=_wire_length(routes))
    prior = aligned.fabric_routes
    before,after = cost(prior),cost(trial)
    choose = (after["occupied"]<=before["occupied"] and after["steps"]<before["steps"]
              and after["extra"]<=before["extra"] and after["x"]*after["z"]<=before["x"]*before["z"])
    winner = trial if choose else prior
    summary = winner.report()
    return winner, aligned.logic, {
        "scope":"Routed regular devices against a solid placeholder with zero shell offsets.",
        "connections":binding, "endpoints":len(winner.escapes), "direct_columns":len(winner.direct),
        "matched_groups":len(winner.bus_timing), "track_pitch":winner.track_spacing,
        "approach_blocks":aligned.metadata["device_clearance_blocks"],
        "folded_memory_stairs":aligned.metadata["folded_memory_stairs"],
        "contact_y":contact_y, "keepout_chunks":[width,depth],
        "receiver_paths":sum(len(net.sinks) for net in winner.nets),
        "emitted_route_placements":summary["emitted_route_placements"],
        "maximum_wire_ticks":summary["maximum_single_net_repeater_ticks"],
        "reference":before, "selected":after if choose else before,
        "full_logic_present":False, "native_timing_verified":False,
    }
