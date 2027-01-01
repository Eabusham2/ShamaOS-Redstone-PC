"""Connect a second, shorter memory bus underneath the processor wiring."""
from __future__ import annotations

from dataclasses import dataclass, replace

from .bounded_system import logic_interfaces, merge_interfaces, planned_bounds
from .hardware.bus_timing import match_bus_routes, shell_offsets
from .hardware.device_columns import device_columns, facing_device_routes, _reach
from .hardware.device_rows import tighten_device_rows
from .hardware.external_router import folded_memory_stairs
from .hardware.fabric_routes import FabricRoutes
from .hardware.local_banks import NAMES, adapter_ports
from .placement_footprint import ChunkFootprint


@dataclass(frozen=True)
class JoinedRoutes:
    """Two electrically separate sets of matched routes, one device inventory."""
    nets: tuple
    exterior: FabricRoutes
    local: FabricRoutes

    def __post_init__(self):
        paths = (*self.exterior.nets,*self.local.nets)
        if (len(self.nets)!=len(paths) or len({n.name for n in self.nets})!=len(paths)
                or {n.name:n for n in self.nets}!={n.name:n for n in paths}
                or not self.exterior.bus_timing.keys().isdisjoint(self.local.bus_timing)
                or not self.exterior.escapes.keys().isdisjoint(self.local.escapes)):
            raise ValueError("a local device bus lost a contact or changed a net")

    @property
    def bus_timing(self):
        return self.exterior.bus_timing | self.local.bus_timing

    def iter_placements(self):
        yield from self.exterior.iter_placements()
        yield from self.local.iter_placements()

    def iter_delays(self):
        from collections import defaultdict
        paths = defaultdict(list)
        for network in (self.exterior,self.local):
            for path in network.iter_delays():
                paths[path.name].append(path)
        for n in self.nets:
            yield from paths.pop(n.name,())
        if paths:
            raise ValueError("unclaimed device delays")

    def add_footprint(self, mask):
        self.exterior.add_footprint(mask)
        self.local.add_footprint(mask)

    def report(self):
        a,b = self.exterior.report(),self.local.report()
        result = dict(a,router_model="matched-exterior-and-local-memory",
                      bus_timing=self.bus_timing,local_memory=b)
        for name in ("nets","endpoint_uses","unique_endpoints","west_wall_exits",
                     "tracks","direct_device_columns","reused_tracks","guaranteed_unique_branch_wires",
                     "emitted_route_placements","minimum_emitted_route_placements"):
            result[name] = a[name]+b[name]
        for name in ("track_z_bounds","route_x_bounds","route_y_bounds","route_z_bounds"):
            result[name] = [min(a[name][0],b[name][0]),max(a[name][1],b[name][1])]
        if b["maximum_single_net_repeater_ticks"] > a["maximum_single_net_repeater_ticks"]:
            for name in ("maximum_single_net_repeater_ticks",
                         "maximum_single_net_delay_lower_bound_redstone_ticks","delay_lower_bound_net"):
                result[name] = b[name]
        mask = ChunkFootprint()
        self.add_footprint(mask)
        footprint = mask.report()
        result["minimum_route_chunks"] = result["exact_chunk_count"] = footprint["occupied_horizontal_chunks"]
        result["occupied_regions"] = footprint["occupied_regions"]
        result["minimum_route_region_bytes"] = footprint["minimum_anvil_bytes"]
        return result


def seat(logic):
    """Translate logic once. Every previously checked upper landing must move with it."""
    from .system_compaction import _shift_logic
    from .bounded_checkpoint import move_box

    local = logic.shell.local_banks
    delta = local.offset
    moved = _shift_logic(logic,delta)
    placed = moved.shell.wiring.routes.escapes
    from .hardware.graphics_socket import move_exit
    for e in (*local.leads,*local.queue_leads):
        p = e.endpoint.offset(delta.x,0,delta.z)
        if placed.get(p)!=move_exit(e,delta):
            raise ValueError("upper memory connection moved independently of its bus")
    if move_box(local.keepout,delta) not in moved.shell.routing.obstacle_bounds:
        raise ValueError("missing reserved memory volume")
    return moved


def local_offsets(logic):
    """A socket is a shared dust block. No additional shell repeaters precede it."""
    groups = adapter_ports(dict(logic.partitions),getattr(logic.shell.local_banks,"names",NAMES))
    contacts = {p for ports in groups for pins in ports.values() for p in pins}
    if contacts!={n.source for n in logic.shell.local_banks.routes.nets}:
        raise ValueError("local memory taps do not coincide with the actual adapter")
    return dict.fromkeys(contacts,0)


def connect(prepared):
    """Match exterior and embedded buses without moving the processors a second time."""
    logic = prepared.logic
    banks = logic.shell.local_banks
    lower = banks.routes
    local_offsets(logic)
    bounds = planned_bounds(logic)
    face = logic_interfaces(logic,bounds)
    slots = device_columns(prepared.device_geometry,logic.shell.input_ports,logic.shell.output_ports)
    if slots.keys()!=face.access.keys() or any(p.x+_reach(p.y)!=x for p,x in slots.items()):
        raise ValueError("the graphics and control strip no longer faces the operator")
    local_pins = set(lower.escapes)
    outside = {p:d for p,d in prepared.routing.access.items() if p not in local_pins}
    regular = replace(prepared.routing,access={p:d for p,d in outside.items() if p not in face.access})
    if min(p.z for p in regular.access)<=bounds.max.z+3:
        raise ValueError("an exterior device enters the local processor volume")
    routing = merge_interfaces(regular,face)
    other = tuple(n for n in prepared.nets if n.source not in local_pins)
    turns = folded_memory_stairs(routing.access,315,bounds.max.z)
    upper = facing_device_routes(other,routing,set(face.access),folded=turns,
                                 compact_controls=prepared.device_geometry.processor_flash)
    offsets = shell_offsets(logic.shell.wiring.tile,dict(logic.partitions))
    upper = match_bus_routes(upper,offsets,obstacles=routing.obstacles,
                              obstacle_bounds=routing.obstacle_bounds)
    upper = tighten_device_rows(upper,routing)
    routes = JoinedRoutes(prepared.nets,upper,lower)
    return replace(prepared,fabric_routes=routes,metadata=dict(prepared.metadata,
        external_wiring=routes.report(),folded_memory_stairs=len(turns),device_clearance_blocks=16))
