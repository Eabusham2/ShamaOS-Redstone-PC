"""Opt-in complete bounded partitions through the existing mapped top shell.

The default system backend remains unchanged. A bounded partition has no
flat ``nets`` or routing-plane compatibility view: the old resource preflight
must not mistake its hierarchy for one enormous flat routing domain.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
import hashlib
import json
from pathlib import Path
from typing import Mapping

from .hardware.local_router import DEFAULT_SHARED_TERMINALS
from .hardware.bounded_facade import EgressCluster, audit_egress
from .hardware.bounded_interfaces import facade_port_vectors, facade_routing_interfaces
from .literal_union import literal_union
from shamaos.hardware.external_router import ExternalNet, iter_external_router
from shamaos.hardware.interfaces import RoutingInterfaces
from shamaos.hardware.logic import template_for
from shamaos.hardware.memory import DUST, SUPPORT
from shamaos.hardware.partition_placement import audit_placement, balance_partition_clocks
from shamaos.hardware.partition_planner import Graph, audit_plan, build_plan, load_mapped_module
from shamaos.model import Box, Placement, Vec3
from shamaos.synthesis import MacroInstance, PhysicalNetlist, build_physical_netlist, _expand_sequential_cells
from shamaos.worldio import validate_position


SHELL_BRANCH_CLEARANCE = 14


def _sha(path):
    with Path(path).open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def _contains(box, point):
    return all(getattr(box.min, axis) <= getattr(point, axis) <= getattr(box.max, axis) for axis in "xyz")


def _verify_planned_clock_matching(plan, placed):
    """Reject missing or changed matching without changing accepted geometry.

    Clones share the immutable route/physical descriptions; only their small
    matching dictionaries are rebuilt. This compares the actual override
    inventory against the existing deterministic matcher. It does not prove
    scheduled-engine timing or include the facade's exterior common prefix.
    """
    def fresh(cluster):
        return replace(cluster,
            modules={key: replace(tile, overrides={}, clock_delays={}, _balanced_positions={})
                     for key, tile in cluster.modules.items()},
            children=tuple(fresh(child) for child in cluster.children))

    replay = fresh(placed)
    report = balance_partition_clocks(plan, replay)
    expected = replay.all_modules()
    for key, tile in placed.all_modules().items():
        other = expected[key]
        if (tile.overrides != other.overrides or tile.clock_delays != other.clock_delays
                or tile._balanced_positions != other._balanced_positions):
            raise ValueError("bounded partition lacks the exact planned clock matching on its physical routes")
    if any(tile.overrides or tile.clock_delays or tile._balanced_positions
           for tile in placed.all_facade_modules().values()):
        raise ValueError("bounded facade has unsupported route or clock overrides")
    return report


def merge_interfaces(*contracts: RoutingInterfaces) -> RoutingInterfaces:
    """Retain every actual keepout and reject conflicting endpoint ownership."""
    if not contracts:
        raise ValueError("at least one physical routing contract is required")
    access, owners, states = {}, {}, {}
    boxes = []
    for contract in contracts:
        for point, faces in contract.access.items():
            if point in access and access[point] != faces:
                raise ValueError("shared endpoint has incompatible access faces")
            access[point] = faces
        for point, owner in contract.endpoint_bounds.items():
            if point in owners and owners[point] != owner:
                raise ValueError("shared endpoint has incompatible component owners")
            owners[point] = owner
        for block in contract.obstacles:
            if block.pos in states and states[block.pos].block != block.block:
                raise ValueError("routing contracts contain conflicting literal obstacles")
            states[block.pos] = block
        boxes.extend(box for box in contract.obstacle_bounds if box not in boxes)
    return RoutingInterfaces(access, tuple(states.values()), owners, tuple(boxes),
                             max(contract.minimum_y for contract in contracts))


@dataclass(frozen=True)
class BoundedPartition:
    graph: Graph
    plan: dict
    placed: EgressCluster
    surface_y: int
    maximum_y: int

    @classmethod
    def from_placed(cls, mapped: Path, top: str, plan: dict, placed: EgressCluster, *,
                    origin: Vec3 | None = None, surface_y=-61, maximum_y=285):
        graph = Graph.read(mapped, top)
        if type(placed) is not EgressCluster:
            raise ValueError("a complete original-I/O facade implementation is required")
        if origin is not None:
            old = placed.bounds.min
            placed = placed.translated(Vec3(origin.x-old.x, origin.y-old.y, origin.z-old.z))
        result = cls(graph, plan, placed, surface_y, maximum_y)
        result.audit()
        return result

    def audit(self):
        if _sha(self.graph.source["path"]) != self.graph.source["container_sha256"]:
            raise ValueError("bounded partition mapped source changed")
        audit_plan(self.graph, self.plan)
        audit_placement(self.graph, self.plan, self.placed)
        audit_egress(self.graph, self.placed)
        _verify_planned_clock_matching(self.plan, self.placed)
        if not -64 <= self.surface_y < self.placed.bounds.min.y <= self.placed.bounds.max.y <= self.maximum_y <= 319:
            raise ValueError("bounded partition leaves its above-grass routing envelope")
        validate_position(self.placed.bounds.min)
        validate_position(self.placed.bounds.max)
        facade_routing_interfaces(self.graph, self.placed)

    @property
    def top(self): return self.graph.source["top"]

    def input_clock_loads(self):
        from .hardware.route_timing import input_clock_loads
        return input_clock_loads(self.plan, self.placed)
    @property
    def origin(self): return self.placed.bounds.min
    @property
    def bounds(self): return self.placed.bounds
    @property
    def input_ports(self): return facade_port_vectors(self.graph, self.placed)[0]
    @property
    def output_ports(self): return facade_port_vectors(self.graph, self.placed)[1]
    @property
    def cell_origins(self):
        return {name: point for tile in self.placed.all_modules().values() for name, point in tile.physical.cell_origins.items()}
    @property
    def cell_types(self):
        return {name: kind for tile in self.placed.all_modules().values() for name, kind in tile.physical.cell_types.items()}

    def translated(self, offset: Vec3):
        return replace(self, placed=self.placed.translated(offset))

    def routing_interfaces(self):
        # A raised tier changes its local floor, not the common grass datum.
        return replace(facade_routing_interfaces(self.graph, self.placed), minimum_y=self.surface_y + 1)

    def add_footprint(self, footprint):
        footprint.add_cluster(self.placed)

    def native_cell_counts(self):
        from collections import Counter
        from .resource_accounting import native_cell_inventory
        return native_cell_inventory(Counter(
            tile.physical.cell_variant(name) for tile in self.placed.all_modules().values()
            for name in tile.physical.cell_types))

    def manifest(self):
        modules = (*self.placed.all_modules().values(), *self.placed.all_facade_modules().values())
        return {"top": self.top, "cell_count": self.graph.cell_count,
                "net_count": sum(len(tile.physical.nets) for tile in modules),
                "mapped_signal_count": len(self.graph.signals),
                "routing_tracks": sum(len(set(tile.tracks.values())) for tile in modules),
                "strategy": "complete-bounded-original-io-facade", "bounds": asdict(self.bounds),
                "original_mapped_source": self.graph.source,
                "input_ports": {name: [asdict(p) for p in pins] for name, pins in self.input_ports.items()},
                "output_ports": {name: [asdict(p) for p in pins] for name, pins in self.output_ports.items()},
                "native_modules": len(self.placed.all_modules()),
                "facade_modules": len(self.placed.all_facade_modules()),
                "original_port_bits": len(self.placed.ports),
                "cache_layout_policy": self.placed.packing.get("cache_layout_policy"),
                "planned_clock_matching_scope": "Exact original-input/generated-source-to-register matching is required; exterior facade prefix and runtime timing remain unverified",
                "complete_machine_runtime_verified": False, "electrical_route_isolation_verified": False}

    def iter_placements(self, *, component=None):
        self.audit()
        component = component or f"bounded-{self.top}"
        for block in self.placed.iter_placements():
            if not _contains(self.bounds, block.pos) or not self.surface_y < block.pos.y <= self.maximum_y:
                raise ValueError("bounded emitted block leaves the declared above-grass envelope")
            validate_position(block.pos)
            yield replace(block, component=f"{component}:{block.component}")


def _strict_shell(path, top, partitions):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result: raise ValueError("mapped shell repeats a JSON field")
            result[key] = value
        return result
    raw = json.loads(Path(path).read_text(), object_pairs_hook=unique)
    module = raw["modules"][top]
    _expand_sequential_cells(module)
    if top == "shama_soc" and "u_clock_control" in partitions and "u_cpu" in partitions:
        from .system_build import verify_flash_bus
        verify_flash_bus(module)
        if "u_registers" in partitions:
            from .register_links import verify_register_links
            verify_register_links(module)
    if top == "shama_soc" and any(k in partitions for k in ("u_call_stack", "u_data_stack")):
        from .stack_links import verify_stack_links
        verify_stack_links(module, full="u_gpu" in partitions)
    if top == "shama_soc" and "u_input_capture" in partitions:
        from .input_schedule import verify_panel_links
        from .memory_timing import verify_memory_links
        from .display_timing import verify_display_links
        verify_panel_links(module)
        verify_memory_links(module)
        verify_display_links(module)
    if top == "shama_soc" and "u_clock_control" in partitions:
        cells = module.get("cells", {})
        control = cells.get("u_clock_control", {}).get("connections", {})
        register = cells.get("bus_owner_receipt", {})
        pins = register.get("connections", {})
        nets = module.get("netnames", {})
        owner_bits = nets.get("bus_owner", {}).get("bits", [])
        next_bits = nets.get("bus_owner_next", {}).get("bits", [])
        cpu_clock = cells.get("u_cpu", {}).get("connections", {}).get("clk")
        if (register.get("type") != "DFF_CLOCK_RECEIPT" or register.get("parameters")
                or len(owner_bits) != 3
                or len(next_bits) != 3 or pins.get("D") != next_bits[:1]
                or pins.get("Q") != owner_bits[:1] or pins.get("D") == pins.get("Q")
                or pins.get("C") != cpu_clock
                or pins.get("C") != control.get("core_clk")
                or pins.get("Y") != nets.get("core_clk_received", {}).get("bits")
                or pins.get("C") == pins.get("Y")):
            raise ValueError("shell must return its core clock from the actual bus-owner register")
        issue = control.get("step_issue_ticket")
        delivered = control.get("step_delivered_ticket")
        vectors = (control.get("core_clk"), pins.get("Y"), issue, delivered)
        if (any(not isinstance(bits, list) or len(bits) != 1
                or type(bits[0]) is not int or bits[0] < 0 for bits in vectors)
                or len({bits[0] for bits in vectors}) != 4):
            raise ValueError("shell clock and STEP ticket identities must be distinct connected wires")
        receipts = [cell for cell in cells.values()
                    if cell.get("type") == "DFF"
                    and cell.get("connections", {}).get("Q") == delivered]
        if (len(receipts) != 1 or receipts[0].get("parameters")
                or receipts[0]["connections"] != {"C": pins["Y"], "D": issue, "Q": delivered}):
            raise ValueError("shell must sample its STEP ticket at the actual bus-owner clock receipt")
        initial = nets.get("step_delivered_ticket", {})
        if initial.get("bits") != delivered or initial.get("attributes", {}).get("init") != "0":
            raise ValueError("shell STEP receipt must start in its native zero state")
        for net in nets.values():
            if delivered[0] in net.get("bits", ()) and "init" in net.get("attributes", {}):
                bits, states = net["bits"], net["attributes"]["init"]
                if (not isinstance(states, str) or len(states) != len(bits)
                        or any(state != "0" for bit, state in zip(bits, reversed(states))
                               if bit == delivered[0])):
                    raise ValueError("shell STEP receipt has inconsistent native initialization")
    claimed = set()
    for name, cell in module.get("cells", {}).items():
        key = name.lstrip("\\")
        part = partitions.get(key)
        connections = cell["connections"]
        if part is not None:
            if key in claimed or cell["type"].lstrip("\\") != part.top:
                raise ValueError("shell macro identity or module type differs from its bounded partition")
            if hasattr(part, "mapped_parameters") and cell.get("parameters", {}) != part.mapped_parameters:
                raise ValueError("shell macro parameters differ from its complete physical implementation")
            claimed.add(key)
            expected = {**{pin: ("input", len(bits)) for pin, bits in part.input_ports.items()},
                        **{pin: ("output", len(bits)) for pin, bits in part.output_ports.items()}}
        else:
            template = template_for(cell["type"].upper())
            expected = {pin: ("output" if pin in ("Q", "Y") else "input", 1) for pin in template.pins}
        if set(connections) != set(expected):
            raise ValueError("mapped shell omits or invents a physical cell/macro port")
        for pin, bits in connections.items():
            direction, width = expected[pin]
            if len(bits) != width or cell.get("port_directions", {}).get(pin, direction) != direction:
                raise ValueError("mapped shell port width or direction differs from the complete implementation")
            _bits(bits, driving=direction == "output")
    if claimed != set(partitions):
        raise ValueError("bounded implementations must match every shell macro exactly once")
    for port in module.get("ports", {}).values():
        if port["direction"] not in ("input", "output"):
            raise ValueError("mapped shell has an unsupported port direction")
        _bits(port["bits"], driving=port["direction"] == "input")
    return module


def _bits(bits, *, driving):
    if not isinstance(bits, list) or not bits:
        raise ValueError("mapped bus must retain its nonempty original bit vector")
    for bit in bits:
        if type(bit) is int and bit >= 0: continue
        if bit in ("0", "1") and not driving: continue
        raise ValueError("mapped shell has an unknown or constant-valued driving bit")


def _front_ports(physical, front_z, *, front_y=None, columns=None):
    from collections import Counter
    moved = {p: Vec3(p.x if columns is None else columns[p], p.y if front_y is None else front_y, front_z)
             for ports in (physical.input_ports, physical.output_ports)
             for pins in ports.values() for p in pins}
    endpoint = lambda end: replace(end, pos=moved[end.pos]) if end.name.startswith("port:") else end
    # A macro can occupy the provisional X/Z of an exterior port. Only
    # port ties follow that port to the front, even when two ties coincide
    # in this temporary coordinate system.
    remaining = Counter(physical.north_constant_high)
    def move_tie(point):
        if remaining[point]:
            remaining[point] -= 1
            return moved[point]
        return point
    return replace(physical,
        input_ports={name: tuple(moved[p] for p in pins) for name, pins in physical.input_ports.items()},
        output_ports={name: tuple(moved[p] for p in pins) for name, pins in physical.output_ports.items()},
        constant_high=tuple(move_tie(p) for p in physical.constant_high),
        north_constant_high=tuple(moved[p] for p in physical.north_constant_high),
        nets=tuple(replace(net, source=endpoint(net.source), sinks=tuple(endpoint(sink) for sink in net.sinks)) for net in physical.nets))


@dataclass(frozen=True)
class BoundedShell:
    physical: PhysicalNetlist
    routing: RoutingInterfaces
    source: dict
    maximum_y: int
    track_base_z: int | None
    wiring: object | None = None
    local_banks: object | None = None

    @property
    def input_ports(self): return self.physical.input_ports
    @property
    def output_ports(self): return self.physical.output_ports

    def manifest(self):
        report = self.physical.manifest()
        report.update(strategy="mapped-shell-with-complete-bounded-component-keepouts",
                      source=self.source, track_base_z=self.track_base_z,
                      complete_machine_runtime_verified=False)
        if self.wiring is not None:
            report.update(routing_tracks=self.wiring.resources["tracks"],
                          shell_clock_matching=self.wiring.timing,
                          input_acknowledgment=self.wiring.acknowledgment,
                          min_route_z=self.wiring.resources["track_z_bounds"][0] if self.physical.nets else None,
                          max_route_z=self.wiring.resources["track_z_bounds"][1] if self.physical.nets else None)
        return report

    def iter_placements(self, *, component="bounded-shell"):
        if _sha(self.source["path"]) != self.source["sha256"]:
            raise ValueError("mapped shell source changed after binding")
        for block in self.physical._iter_local_placements(component):
            validate_position(block.pos)
            if not self.physical.minimum_build_y <= block.pos.y <= self.maximum_y:
                raise ValueError("shell native block leaves the above-grass envelope")
            yield block
        if self.wiring is not None:
            if self.wiring.tile.physical is not self.physical:
                raise ValueError("shell wiring no longer belongs to its physical ports")
            yield from self.wiring.iter_placements(f"{component}:routes")
            return
        nets = tuple(ExternalNet(f"shell-bit-{net.bit}", net.source.pos, tuple(p.pos for p in net.sinks)) for net in self.physical.nets)
        yield from iter_external_router(nets, component=f"{component}:routes",
            branch_y=self.physical.routing_branch_y, trunk_y=self.physical.routing_trunk_y,
            track_spacing=self.physical.track_pitch, minimum_y=self.physical.minimum_build_y,
            maximum_y=self.maximum_y, access=self.routing.access, obstacles=self.routing.obstacles,
            endpoint_bounds=self.routing.endpoint_bounds, obstacle_bounds=self.routing.obstacle_bounds,
            track_base_z=self.track_base_z)


@dataclass(frozen=True)
class BoundedSystemLogic:
    shell: BoundedShell
    partitions: tuple[tuple[str, BoundedPartition], ...]

    def _ports(self, output):
        public = self.shell.output_ports if output else self.shell.input_ports
        if self.shell.local_banks is None:
            return public
        from .hardware.local_banks import NAMES, adapter_ports
        local = adapter_ports(dict(self.partitions),getattr(self.shell.local_banks,"names",NAMES))[int(output)]
        if not public.keys().isdisjoint(local):
            raise ValueError("local and exterior contacts have the same name")
        return public | local

    @property
    def input_ports(self): return self._ports(False)
    @property
    def output_ports(self): return self._ports(True)

    def manifest(self):
        parts = {name: part.manifest() for name, part in self.partitions}
        shell = self.shell.manifest()
        return {"top": shell["top"], "strategy": "experimental-bounded-partitions-and-mapped-shell",
                "cell_count": shell["cell_count"] + sum(p["cell_count"] for p in parts.values()),
                "net_count": shell["net_count"] + sum(p["net_count"] for p in parts.values()),
                "routing_tracks": shell["routing_tracks"] + sum(p["routing_tracks"] for p in parts.values()),
                "shell": shell, "partitions": parts,
                "input_ports": {k:[vars(p) for p in v] for k,v in self.input_ports.items()},
                "output_ports": {k:[vars(p) for p in v] for k,v in self.output_ports.items()},
                "complete_machine_runtime_verified": False, "complete_machine_release_eligible": False,
                "resource_scope": "Bounded resource preflight retains regular/global lower bounds and requires the exact emitted child-and-shell union; there is no substitute flat routing plane"}

    def iter_placements(self, *, component="shama-soc"):
        for name, part in self.partitions:
            yield from part.iter_placements(component=f"{component}:partition:{name}")
        yield from self.shell.iter_placements(component=f"{component}:shell")


def prepare_bounded_logic(shell_mapped, *, shell_top, partitions: Mapping[str, BoundedPartition],
                          shell_origin: Vec3, branch_y=300, trunk_y=304,
                          maximum_y=319, track_base_z=None, front_clearance=96, compact_routes=False,
                          compact_links=False, close_tracks=False, device_geometry=None, from_east=False,
                          west_front=False, column_center=None, column_pitch=3, height_buses=False):
    """Return the same ports/manifest/emitter seam consumed by system_build.

    All child artifacts must already be fully placed. Their original mapped
    bus vectors bind directly into the existing MacroInstance implementation.
    Only the shell's original top terminals move into a clear exterior strip;
    every associated endpoint and constant tie moves with the same vector.
    """
    partitions = dict(partitions)
    if getattr(device_geometry,"register_panel",False):
        from .hardware.register_panel import with_register_panel
        if height_buses!="central-rows" or "u_registers" not in partitions:
            raise ValueError("local register lamps require the shared physical file and central controller")
        partitions["u_registers"] = with_register_panel(partitions["u_registers"])
    if not partitions or any(not name or name.startswith("\\") for name in partitions):
        raise ValueError("canonical complete shell partition bindings are required")
    if front_clearance < 16:
        raise ValueError("the shell exterior strip requires explicit clearance")
    if compact_routes and (track_base_z is not None or trunk_y != branch_y + 4):
        raise ValueError("compact shell routing uses automatic tracks and four-block planes")
    if type(close_tracks) is not bool or close_tracks and not (compact_links and compact_routes):
        raise ValueError("close tracks require compact automatic shell wiring")
    if type(west_front) is not bool or west_front and (not compact_links or device_geometry is None):
        raise ValueError("west strip needs actual compact device slots")
    if type(from_east) is not bool or (from_east and not close_tracks):
        raise ValueError("alternate trunk order requires close tracks")
    for part in partitions.values(): part.audit()
    if len({part.surface_y for part in partitions.values()}) != 1:
        raise ValueError("complete system partitions must share one protected grass surface")
    minimum = max(part.surface_y + 1 for part in partitions.values())
    required_branch_y = max(p.bounds.max.y for p in partitions.values()) + SHELL_BRANCH_CLEARANCE
    if shell_origin.y < minimum or not required_branch_y <= branch_y < trunk_y <= maximum_y:
        raise ValueError("shell routing planes do not clear every bounded partition above grass")
    boxes = [part.bounds for part in partitions.values()]
    from .hardware.stack_bank import StackBank
    from .hardware.command_banks import QueueBank
    from .hardware.clock_control import ClockControlPartition
    from .bounded_checkpoint import FileBackedPartition
    from .hardware.contours import isolated
    members = tuple(partitions.values())
    for i,first in enumerate(members):
        for second in members[i+1:]:
            if any(type(p) is FileBackedPartition and p.use_contours for p in (first, second)):
                if not isolated(getattr(first, "collision_boxes", (first.bounds,)),
                                getattr(second, "collision_boxes", (second.bounds,))):
                    raise ValueError("interlocked partition clearance lost")
            elif type(first) is type(second) and type(first) in (StackBank,QueueBank):
                if not first.isolated_from(second):
                    raise ValueError("private bank decoder or storage isolation lost")
            elif type(first) is ClockControlPartition or type(second) is ClockControlPartition:
                control,other = (first,second) if type(first) is ClockControlPartition else (second,first)
                if any(box.intersects(other.bounds) for box in control.collision_boxes):
                    raise ValueError("component enters the protected clock planes or control contacts")
            elif first.bounds.intersects(second.bounds):
                raise ValueError("complete bounded partition envelopes overlap")
    source = {"path": str(Path(shell_mapped).resolve()), "sha256": _sha(shell_mapped), "top": shell_top}
    _strict_shell(shell_mapped, shell_top, partitions)
    macros = {name: MacroInstance(name, part.top, part) for name, part in partitions.items()}
    physical = build_physical_netlist(shell_mapped, top=shell_top, origin=shell_origin,
        macro_instances=macros, routing_branch_y=branch_y, routing_trunk_y=trunk_y, minimum_build_y=minimum)
    from .hardware.receipt_row import receipt_row, native_access as receipt_access
    if compact_routes:
        physical = receipt_row(physical)
    if close_tracks:
        physical = replace(physical, track_pitch=3)
    paired = height_buses in ("parallel-rows","central-rows")
    graphics = paired or height_buses in ("graphics-row","direct-rows")
    docked = graphics or height_buses in ("local-banks","processor-ram","processor-storage")
    banks = None
    if docked:
        from .hardware.local_banks import connect_at_adapter,local_stores
        if ((height_buses!="local-banks")!=getattr(device_geometry,"processor_ram",False)
                or (graphics or height_buses=="processor-storage")!=getattr(device_geometry,"processor_flash",False)
                or graphics!=getattr(device_geometry,"graphics_socket",False)):
            raise ValueError("processor storage placement differs from its connector group")
        physical = connect_at_adapter(physical,partitions,local_stores(device_geometry))
        if getattr(device_geometry,"register_panel",False):
            from .hardware.register_panel import bind_register_panel
            physical = bind_register_panel(physical,partitions["u_registers"],partitions["u_cpu"])
            source["local_register_lamps"] = len(partitions["u_registers"].panel_lamps)
    local = tuple(physical._iter_local_placements("shell-native"))
    edge = max([*(box.max.z for box in boxes), *(block.pos.z for block in local)])
    contracts = [p.routing_interfaces() for p in partitions.values()]
    unbound = physical
    wiring = None
    gap = front_clearance
    if "u_registers" in partitions and height_buses!="tiers" and not docked:
        # The staggered bottom taps and 512 debug outputs have known
        # minimum column spans. Start beyond the nearest landing. Other
        # obstacles can still force a longer route and an audited retry.
        file = partitions["u_registers"]
        gap = max(gap, file.south_landing + 12 - edge)
    columns = None
    if compact_links:
        from .compact_placement import packed_front
        slots = None
        if device_geometry is not None:
            from .hardware.device_columns import device_columns
            slots = device_columns(device_geometry,unbound.input_ports,unbound.output_ports)
            source["facing_device_strip"] = True
        columns = packed_front(unbound, pitch=physical.track_pitch, device_slots=slots, west=west_front)
        if height_buses=="tiers" or docked:
            if not (west_front and slots and close_tracks and column_pitch==2):
                raise ValueError("tiered connectors require aligned external devices")
            # Move every device pin together. The final alignment pass
            # must match all projected slots at the same rigid offset.
            shift = shell_origin.x+506-min(columns.values())
            columns = {p:x+shift for p,x in columns.items()}
        if west_front:
            source["west_front"] = True
            if column_center is not None:
                source["column_center"] = column_center
    while True:
        front = edge + gap
        # A six-block drop gives the stair two rising steps before its
        # four-block turn. Keep device signals aloft instead of descending
        # to grass and immediately climbing to the next wiring layer.
        physical = _front_ports(unbound, front, front_y=branch_y-6 if compact_links else None, columns=columns)
        local = tuple(physical._iter_local_placements("shell-native"))
        if any(_contains(box, block.pos) for box in boxes for block in local):
            raise ValueError("shell native placement intrudes into a complete bounded partition")
        native_access = {p: ("north",) for ports in (physical.input_ports, physical.output_ports)
                         for pins in ports.values() for p in pins}
        native_access.update(receipt_access(physical))
        routing = merge_interfaces(*contracts, RoutingInterfaces(native_access, local, {}, (), minimum))
        if docked:
            from .hardware.local_banks import aligned_banks
            banks = aligned_banks(device_geometry,partitions,physical,branch_y,
                                  pitch=2 if paired else 3)
            routing = replace(routing,obstacle_bounds=(*routing.obstacle_bounds,banks.keepout))
            source["local_storage_signals"] = len(banks.routes.nets)
        if not compact_routes:
            break
        from .hardware.shell_clock import wire_shell
        try:
            wiring = wire_shell(physical, routing, partitions, maximum_y=maximum_y,
                                compact_links=compact_links, from_east=from_east,
                                clock_first=west_front, column_center=column_center, column_pitch=column_pitch,
                                height_buses=("direct-rows" if height_buses=="parallel-rows" else
                                              height_buses if graphics else
                                              "short-tiers" if height_buses in ("processor-ram","processor-storage") else
                                              "tiers" if docked else height_buses),local_banks=banks)
        except ValueError as exc:
            if docked:
                # The two embedded memory columns have a fixed position.
                # Moving only the exterior pins would break that alignment.
                raise
            if "cannot isolate physical endpoint" not in str(exc) or gap >= 6 * len(routing.access) + 32:
                raise
            gap *= 2
            continue
        if wiring.routes.bounds is None or wiring.routes.bounds.max.z <= front:
            break
        if height_buses=="central-rows":
            # Only the low legs of the folded control wires can run
            # underneath the outward-facing pins. Check the complete
            # stepped volume again after the final route refinement.
            from .hardware.low_wires import forward_level
            forward_level(wiring.routes,front,branch_y-6)
            break
        # Only the original shell ports may be on the final south face.
        # Move that strip past the measured southward stair, then reroute.
        if docked or gap >= 6 * len(routing.access) + 32:
            raise ValueError("shell escape paths bury the system contacts")
        gap = max(gap + 16, wiring.routes.bounds.max.z - edge + 4)
    if _sha(shell_mapped) != source["sha256"]:
        raise ValueError("mapped shell changed while binding complete partitions")
    if compact_routes:
        source["front_clearance_blocks"] = gap
        source["raised_device_ports"] = compact_links
        if column_pitch != 3:
            source["column_pitch"] = column_pitch
        if height_buses:
            source["height_buses"] = height_buses
        if from_east:
            source["east_sweep"] = True
        if close_tracks:
            source["shell_track_pitch"] = physical.track_pitch
    return BoundedSystemLogic(BoundedShell(physical, routing, source, maximum_y, track_base_z, wiring,banks),
                              tuple(partitions.items()))


@dataclass(frozen=True)
class MeasuredBoundedLogic:
    logic: BoundedSystemLogic
    geometry: dict
    routing: RoutingInterfaces

    @property
    def shell(self): return self.logic.shell
    @property
    def partitions(self): return self.logic.partitions
    @property
    def input_ports(self): return self.logic.input_ports
    @property
    def output_ports(self): return self.logic.output_ports

    def manifest(self):
        result = {**self.logic.manifest(), "exact_logic_geometry": self.geometry,
                  "global_routing_keepout": self.geometry["bounds"]}
        if len(self.routing.obstacle_bounds)>1:
            result["global_routing_volumes"] = [asdict(b) for b in self.routing.obstacle_bounds]
        return result

    def iter_placements(self, *, component="shama-soc"):
        yield from self.logic.iter_placements(component=component)


def measure_logic(logic: BoundedSystemLogic, *, temporary_parent=None) -> MeasuredBoundedLogic:
    """Measure every emitted block before exposing a whole-component keepout.

    This is the exact geometry input needed by global interfaces/resource
    accounting. It does not certify route isolation, clock/data timing or boot.
    """
    geometry = literal_union(logic.iter_placements(), temporary_parent=temporary_parent,
                             packed=logic.shell.wiring is not None)
    bounds = Box(Vec3(**geometry["bounds"]["min"]), Vec3(**geometry["bounds"]["max"]))
    routing = logic_interfaces(logic, bounds)
    geometry.update(complete_machine_runtime_verified=False, electrical_route_isolation_verified=False,
                    complete_machine_release_eligible=False)
    return MeasuredBoundedLogic(logic, geometry, routing)


def logic_interfaces(logic, bounds):
    """Bind only the actual outward pins on the complete south face."""
    face = logic.shell if getattr(logic.shell,"local_banks",None) else logic
    pins = tuple(p for ports in (face.input_ports, face.output_ports) for values in ports.values() for p in values)
    boxes = (bounds,)
    if (pins and getattr(logic.shell,"local_banks",None) and
            logic.shell.source.get("height_buses")=="central-rows" and pins[0].z<bounds.max.z):
        from .hardware.low_wires import volumes
        boxes = volumes(logic,bounds,pins[0].z,min(p.y for p in pins))
    if len(set(pins)) != len(pins) or any(p.z != boxes[0].max.z for p in pins):
        raise ValueError("the complete shell's original I/O strip is buried or aliased")
    obstacles = tuple(block for p in pins for block in (Placement(p.offset(dy=-1), SUPPORT, "system-original-io"), Placement(p, DUST, "system-original-io")))
    return RoutingInterfaces(dict.fromkeys(pins, ("south",)), obstacles, dict.fromkeys(pins,boxes[0]),
                             boxes, logic.shell.physical.minimum_build_y)


def planned_bounds(logic):
    """Envelope for routing before the independent literal union checks it."""
    boxes = [part.bounds for _, part in logic.partitions]
    if logic.shell.wiring.routes.bounds is not None:
        boxes.append(logic.shell.wiring.routes.bounds)
    native = logic.shell.physical._iter_local_placements("shell-envelope")
    low = [min(getattr(b.min, axis) for b in boxes) for axis in "xyz"]
    high = [max(getattr(b.max, axis) for b in boxes) for axis in "xyz"]
    for block in native:
        for i, axis in enumerate("xyz"):
            v = getattr(block.pos, axis)
            low[i] = min(low[i], v)
            high[i] = max(high[i], v)
    return Box(Vec3(*low), Vec3(*high))


@dataclass(frozen=True)
class StartupPartition(BoundedPartition):
    """Keep the generated reset-request receiver inside its measured aperture."""

    @property
    def expected_native_geometry_sha256(self):
        return STARTUP_NATIVE_GEOMETRY_SHA256

    def audit(self):
        super().audit()
        if self.native_geometry_fingerprint() != self.expected_native_geometry_sha256:
            raise ValueError("startup routing differs from the measured native geometry; requalification is required")

    def native_geometry_fingerprint(self):
        """Bind all native states and semantic pins, independent of translation.

        Use the raw routed cluster below this partition's iterator so checking
        the exact delay override cannot recurse through audit(). A logical
        graph alone cannot establish that a new placer has the same timing.
        """
        module, _ = load_mapped_module(self.graph.source["path"], self.top)
        points = {f"{direction}/{name}": point
                  for direction, ports in (("input", self.input_ports), ("output", self.output_ports))
                  for name, (point,) in ports.items()}
        for role in ("clock_hold", "divided_clock_active", "reset_pulse_request", "reset_pulse_received"):
            bits = module["netnames"][role]["bits"]
            name, = (name for name, cell in module["cells"].items()
                     if template_for(cell["type"]).cell_type == "DFF"
                     and cell["connections"]["Q"] == bits)
            anchor = self.cell_origins[name]
            for pin, offset in template_for(self.cell_types[name]).pins.items():
                points[f"register/{role}/{pin}"] = anchor.offset(offset.x, offset.y, offset.z)
        states = {}
        for block in self._apply_timing_overrides(self.placed.iter_placements()):
            if states.setdefault(block.pos, block.block) != block.block:
                raise ValueError("conflicting startup native block states")
        return startup_geometry_fingerprint(states, points)

    def timing_overrides(self):
        return (self.request_clock_repeater(),)

    def _apply_timing_overrides(self, blocks):
        changes = self.timing_overrides()
        by_position = {pos: (old, new) for pos, old, new in changes}
        if len(by_position) != len(changes):
            raise ValueError("startup private delays overlap")
        seen = set()
        for block in blocks:
            if block.pos in by_position:
                old, new = by_position[block.pos]
                if block.block != old or block.pos in seen:
                    raise ValueError("unexpected or repeated startup private delay state")
                seen.add(block.pos)
                block = replace(block, block=new)
            yield block
        if seen != set(by_position):
            raise ValueError("startup private delays must each modify exactly one existing repeater")

    def request_clock_repeater(self):
        module, _ = load_mapped_module(self.graph.source["path"], self.top)
        request = module["netnames"]["reset_pulse_request"]["bits"]
        cell, = (name for name, item in module["cells"].items()
                 if template_for(item["type"]).cell_type == "DFF"
                 and item["connections"]["Q"] == request)
        if module["cells"][cell]["connections"]["C"] != module["ports"]["clk"]["bits"]:
            raise ValueError("the reset request no longer samples the raw clock")
        return self.exclusive_receiver_delay(cell, "C")

    def exclusive_receiver_delay(self, cell, pin):
        tile, = (t for t in self.placed.all_modules().values() if cell in t.physical.cell_types)
        net, sink = next((net, sink) for net in tile.physical.nets for sink in net.sinks
                         if (sink.name, sink.pin) == (cell, pin))
        lo, hi = sorted((tile.track_base_z + 4 * tile.tracks[net.bit] + 4,
                         tile.escapes[sink.pos].escape_z - 6))
        for segment in tile.endpoint_route(net, sink)[1]:
            pos = segment.pos
            old = tile.overrides.get(pos, segment.block)
            if (lo < pos.z < hi and pos.y == tile.branch_y and old.name == "minecraft:repeater"
                    and dict(old.properties)["delay"] == "1"):
                # Branch sources, trunks and other exit paths must keep their exact geometry.
                owners = [(path.bit, end) for path in tile.physical.nets for end in (path.source, *path.sinks)
                          if any(p.pos == pos for p in tile.endpoint_route(path, end)[1])]
                if owners != [(net.bit, sink)]:
                    raise ValueError("startup skew requires an exclusive existing receiver branch")
                from .model import BlockState
                return pos, old, BlockState.of(old.name, **(dict(old.properties) | {"delay": "4"}))
        raise ValueError("the startup receiver branch lacks its measured delay capacity")

    def iter_placements(self, *, component=None):
        yield from self._apply_timing_overrides(super().iter_placements(component=component))

    def manifest(self):
        pos, old, new = self.request_clock_repeater()
        return {**super().manifest(),
                "startup_native_geometry_sha256": self.native_geometry_fingerprint(),
                "planned_clock_matching_scope": "Original matching plus one measured private receiver delay; only the retained local geometry is qualified. External clock/reset delivery remains unverified.",
                "startup_private_clock_delay": {
            "signal": "clk", "receiver": "reset_pulse_request", "pin": "C",
            "position": asdict(pos), "before": dict(old.properties), "after": dict(new.properties)}}


# The complete corrected 29-cell island in the retained native timing and
# save/reopen proofs. A new geometry needs fresh electrical qualification.
STARTUP_NATIVE_GEOMETRY_SHA256 = "2d81c1c1723f8357dcc77ebdab58f0374a1255eb69ca1e05c958c62b8fd9c997"


def startup_geometry_fingerprint(states, points, *, schema="shama-startup-native-geometry-v1"):
    origin = Vec3(min(p.x for p in states), min(p.y for p in states), min(p.z for p in states))
    relative = lambda p: (p.x-origin.x, p.y-origin.y, p.z-origin.z)
    palette = sorted({(state.name, state.properties) for state in states.values()})
    indices = {value: i for i, value in enumerate(palette)}
    blocks = sorted((*relative(p), indices[(state.name, state.properties)]) for p, state in states.items())
    body = {"schema": schema, "palette": palette, "blocks": blocks,
            "points": {name: relative(point) for name, point in points.items()}}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class StepPartition(BoundedPartition):
    """Preserve the measured ticket storage, clock selector and receiver."""

    def native_geometry_fingerprint(self):
        module, _ = load_mapped_module(self.graph.source["path"], self.top)
        points = {name: p for name, (p,) in (self.input_ports | self.output_ports).items()}
        for role, name in _step_registers(module).items():
            for pin, offset in template_for("DFF").pins.items():
                points[f"{role}/{pin}"] = self.cell_origins[name].offset(offset.x, offset.y, offset.z)
        states = {}
        for block in self.placed.iter_placements():
            if states.setdefault(block.pos, block.block) != block.block:
                raise ValueError("conflicting STEP block states")
        return startup_geometry_fingerprint(states, points, schema="shama-step-native-geometry-v2")

    def audit(self):
        super().audit()
        if self.native_geometry_fingerprint() != STEP_NATIVE_GEOMETRY_SHA256:
            raise ValueError("STEP routing differs from the measured native geometry; requalification is required")

    def manifest(self):
        return {**super().manifest(), "native_geometry_sha256": self.native_geometry_fingerprint(),
                "external_clock_return_verified": False,
                "external_tag_transport_verified": False,
                "step_receipt": "The actual remote tag must reproduce the local issued register sample. Final source/remote C/D/Q transport, pulse shape and timing require qualification on the complete routed shell."}


STEP_NATIVE_GEOMETRY_SHA256 = "8473f19ef769772302a1b1e6cd96e35524715104eb4ea4151ada2285a86b7e31"


def _step_registers(module):
    expected = {**{name: "input" for name in (
        "step_button", "divider_high", "core_clk_issued", "pause_switch",
        "power_switch", "rst", "delivered_ticket")},
        "issue_ticket": "output", "core_gate": "output"}
    ports = module["ports"]
    if ({name: port["direction"] for name, port in ports.items()} != expected
            or any(len(port["bits"]) != 1 or type(port["bits"][0]) is not int
                   or port["bits"][0] < 0 for port in ports.values())
            or len({port["bits"][0] for port in ports.values()}) != 9):
        raise ValueError("STEP requires its nine distinct source/receipt contacts")
    registers = {}
    for role in ("request_ticket", "issued_ticket"):
        net = module.get("netnames", {}).get(role, {})
        bits = net.get("bits")
        matches = [(name, cell) for name, cell in module["cells"].items()
                   if cell["type"] == "DFF" and cell["connections"].get("Q") == bits]
        if (not isinstance(bits, list) or len(bits) != 1
                or type(bits[0]) is not int or bits[0] < 0 or len(matches) != 1
                or net.get("attributes", {}).get("init") != "0"):
            raise ValueError(f"STEP requires its zero-initialized native {role} register")
        register = matches[0][1]
        if (register.get("parameters") or set(register["connections"]) != {"C", "D", "Q"}
                or any(len(wires) != 1 or type(wires[0]) is not int or wires[0] < 0
                       for wires in register["connections"].values())
                or register.get("port_directions", {"C": "input", "D": "input", "Q": "output"})
                != {"C": "input", "D": "input", "Q": "output"}):
            raise ValueError(f"STEP {role} requires an exact scalar native DFF without parameters")
        for alias in module.get("netnames", {}).values():
            if bits[0] in alias.get("bits", ()) and "init" in alias.get("attributes", {}):
                alias_bits, states = alias["bits"], alias["attributes"]["init"]
                if (not isinstance(states, str) or len(states) != len(alias_bits)
                        or any(state != "0" for bit, state in zip(alias_bits, reversed(states))
                               if bit == bits[0])):
                    raise ValueError(f"STEP {role} has inconsistent native initialization")
        registers[role] = matches[0][0]
    issued = module["cells"][registers["issued_ticket"]]["connections"]
    if (issued["C"] != ports["core_clk_issued"]["bits"]
            or issued["D"] != ports["issue_ticket"]["bits"]
            or issued["Q"] == issued["D"]
            or len([c for c in module["cells"].values() if c["type"] == "DFF"]) != 2):
        raise ValueError("STEP must publish the actual source issue register D and sample its actual source clock")
    return registers


def _place_control(mapped, kind, *, surface_y, maximum_y):
    from .hardware.bounded_facade import place_with_egress

    top, partition_type = kind
    graph = Graph.read(mapped, top)
    plan = build_plan(graph, cell_budget=64, boundary_budget=128, domain_budget=128, arity=4)
    placed = place_with_egress(graph, plan, surface_y=surface_y, maximum_y=maximum_y)
    if sum(bool(tile.physical.cell_types) for tile in placed.all_modules().values()) != 1:
        raise ValueError(f"{top} must fit one complete physical domain")
    implementation = partition_type(graph, plan, placed, surface_y, maximum_y)
    implementation.audit()
    return implementation


def place_startup_control(mapped, *, surface_y, maximum_y):
    return _place_control(mapped, ("shama_startup_control", StartupPartition),
                          surface_y=surface_y, maximum_y=maximum_y)


def place_step_control(mapped, *, surface_y, maximum_y):
    return _place_control(mapped, ("shama_step_control", StepPartition),
                          surface_y=surface_y, maximum_y=maximum_y)


def prepare_from_artifacts(partition_artifacts, shell_mapped, *, shell_top="shama_soc",
                           base_origin=Vec3(0, -60, 0), minimum_build_y=-60, options=None):
    """Place complete mapped children; whole-logic measurement happens later.

    The top-level generator must run the conservative resource check before
    calling measure_logic. Native leaf and parent collision checks remain
    mandatory during placement. No graph, port or route is truncated to fit.
    """
    from .hardware.bounded_facade import place_with_egress

    defaults = {"cell_budget": 64, "boundary_budget": 128, "domain_budget": 128,
                "arity": 4, "maximum_partition_y": 285, "component_gap": 128,
                "cache_compaction": 1, "local_data_tracks": 1, "compact_shell": 0,
                "shell_branch_y": 300, "shell_trunk_y": 304,
                "shell_front_clearance": 96, "shell_track_base_z": None}
    options = dict(options or {})
    if set(options) - defaults.keys():
        raise ValueError(f"unknown bounded logic options: {sorted(set(options) - defaults.keys())}")
    settings = {**defaults, **options}
    for name, value in settings.items():
        if name == "shell_track_base_z" and value is None: continue
        if type(value) is not int:
            raise ValueError(f"bounded logic option {name} must be an exact integer")
    if settings["component_gap"] < 16 or settings["maximum_partition_y"] > 285:
        raise ValueError("bounded components need separation and reserved shell/global routing height")
    if settings["cache_compaction"] not in (0, 1):
        raise ValueError("bounded cache_compaction must be zero or one")
    if settings["local_data_tracks"] not in (0, 1):
        raise ValueError("bounded local_data_tracks must be zero or one")
    if settings["compact_shell"] not in (0, 1):
        raise ValueError("bounded compact_shell must be zero or one")
    # Give the packer the usable roof before it chooses whether to stack children.
    partition_roof = min(settings["maximum_partition_y"], settings["shell_branch_y"] - SHELL_BRANCH_CLEARANCE)
    if minimum_build_y < -63 or partition_roof <= minimum_build_y:
        raise ValueError("bounded logic has no above-grass placement envelope")
    artifacts = tuple(partition_artifacts)
    names = [name for name, _, _ in artifacts]
    if not names or len(set(names)) != len(names):
        raise ValueError("complete shell partition instance names must be unique")

    partitions = {}
    right = base_origin.x - 1024
    front = base_origin.z - 1024
    for name, top, path in artifacts:
        if top in ("shama_clock_control", "shama_raw_counter", "shama_counter_release"):
            from .hardware.clock_control import place_clock_control
            from .hardware.raw_counter import place_raw_counter, place_counter_release
            from .system_build import clock_control_artifacts

            kwargs = dict(surface_y=minimum_build_y-1, maximum_y=partition_roof)
            if top == "shama_clock_control":
                part = place_clock_control(path, clock_control_artifacts(path), **kwargs)
            else:
                factory = place_raw_counter if top == "shama_raw_counter" else place_counter_release
                part = factory(path, **kwargs)
            offset = Vec3(right-part.bounds.max.x, minimum_build_y-part.bounds.min.y,
                          front-part.bounds.max.z)
            part = part.translated(offset)
            part.audit()
            partitions[name] = part
            right = part.bounds.min.x - settings["component_gap"]
            continue
        graph = Graph.read(path, top)
        from .hardware.cache_layout import cache_policy, place_compact_cache
        policy = cache_policy(graph) if name == "u_cache" and settings["cache_compaction"] else None
        implementation = BoundedPartition
        control_factory = {("u_startup", "shama_startup_control"): place_startup_control,
                           ("u_step", "shama_step_control"): place_step_control}.get((name, top))
        if control_factory is not None:
            control = control_factory(path, surface_y=minimum_build_y-1,
                                      maximum_y=partition_roof)
            graph, plan, placed = control.graph, control.plan, control.placed
            implementation = type(control)
        elif policy is not None:
            if (settings["cell_budget"], settings["boundary_budget"], settings["arity"]) != (64, 128, 4):
                raise ValueError("compact cache policy requires cell/boundary/arity 64/128/4; use cache_compaction=0 for a different unverified layout")
            plan, placed = place_compact_cache(graph, surface_y=minimum_build_y-1,
                                               maximum_y=partition_roof)
        else:
            plan = build_plan(graph, cell_budget=settings["cell_budget"], boundary_budget=settings["boundary_budget"],
                              domain_budget=settings["domain_budget"], arity=settings["arity"],
                              shared_prefix_budget=DEFAULT_SHARED_TERMINALS, prefix_banks=None,
                              ports_at_root=True, facade=True)
            placed = place_with_egress(graph, plan, surface_y=minimum_build_y-1,
                maximum_y=partition_roof, local_data_tracks=bool(settings["local_data_tracks"]),
                compact_routes=True)
        offset = Vec3(right-placed.bounds.max.x, minimum_build_y-placed.bounds.min.y, front-placed.bounds.max.z)
        part = implementation(graph, plan, placed.translated(offset), minimum_build_y-1, partition_roof)
        part.audit()
        partitions[name] = part
        right = part.bounds.min.x - settings["component_gap"]

    # A metadata-only provisional shell determines the space needed by its
    # native cells/ports. Place it to the west of the complete child district,
    # without assuming fixed-size 260,000-block partition slots.
    _strict_shell(shell_mapped, shell_top, partitions)
    provisional = build_physical_netlist(shell_mapped, top=shell_top,
        origin=Vec3(0, minimum_build_y, front), minimum_build_y=minimum_build_y,
        macro_instances={name: MacroInstance(name, part.top, part) for name, part in partitions.items()})
    width = int(provisional.manifest()["max_x"])
    if settings["compact_shell"]:
        width = max(width, max((p.x for pins in provisional.input_ports.values() for p in pins), default=0))
    shell_origin = Vec3(right-width, minimum_build_y, front)
    if settings["compact_shell"]:
        from .shell_placement import plan_shell_placement
        selected = plan_shell_placement(partitions, provisional=provisional, shell_origin=shell_origin,
                                        component_gap=settings["component_gap"])
        partitions, shell_origin = selected.partitions, selected.shell_origin
    return prepare_bounded_logic(shell_mapped, shell_top=shell_top, partitions=partitions,
        shell_origin=shell_origin, branch_y=settings["shell_branch_y"], trunk_y=settings["shell_trunk_y"],
        track_base_z=settings["shell_track_base_z"], front_clearance=settings["shell_front_clearance"])
