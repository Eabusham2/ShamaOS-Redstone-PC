"""Reserve actual original-I/O delivery paths while placing every ancestor.

Original mapped cells, leaf ports and graph boundary routes keep their existing
audit identities. Additional, separately audited wire-only facade domains carry
each original pin to a real outer South contact. Placement retains the graph
and physical audits; native execution remains a separate acceptance gate.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from collections import defaultdict
from copy import deepcopy
from functools import partial

from .packed_parent_union import PackedParentUnion
from shamaos.hardware import partition_placement as base
from shamaos.hardware.local_router import ClockCapacityError, LocalTile, shorten_data_branches
from shamaos.hardware.memory import DUST, SUPPORT
from shamaos.hardware.partition_planner import Graph, audit_plan
from shamaos.model import Vec3
from shamaos.synthesis import Endpoint, PhysicalNetlist, RoutedNet


@dataclass
class EgressCluster(base.PlacedCluster):
    facade_modules: dict[tuple[str, int, int], LocalTile] = field(default_factory=dict)
    exposed_ports: dict[int, Vec3] = field(default_factory=dict)
    facade_contacts: dict[tuple[int, int], dict] = field(default_factory=dict)

    def iter_placements(self):
        yield from super().iter_placements()
        for tile in self.facade_modules.values():
            yield from tile.iter_placements()

    def translated(self, delta: Vec3):
        original = super().translated(delta)
        move = lambda point: point.offset(delta.x, delta.y, delta.z)
        return replace(original,
            facade_modules={key: base.translate_tile(tile, delta) for key, tile in self.facade_modules.items()},
            exposed_ports={entity: move(point) for entity, point in self.exposed_ports.items()},
            facade_contacts={key: dict(record, position=move(record["position"]))
                             for key, record in self.facade_contacts.items()})

    def all_facade_modules(self):
        result = {}
        for child in self.children:
            child_modules = child.all_facade_modules()
            if result.keys() & child_modules.keys():
                raise base.PlacementError("a facade module appears in multiple child hierarchies")
            result.update(child_modules)
        if result.keys() & self.facade_modules.keys():
            raise base.PlacementError("a facade parent duplicates a child module")
        result.update(self.facade_modules)
        return result


class _Context(base._Context):
    def __init__(self, plan, surface_y, maximum_y):
        super().__init__(plan, surface_y, maximum_y)
        self.front_io_row = False
        self.compact_routes = False
        self.clock_only_padding = False
        self.low_profile = False
        self.dense_logic = False
        self.finalize_tracks = None
        self.clock_sinks_by_leaf = defaultdict(lambda: defaultdict(list))
        self.clock_signals = {}
        self.clock_links_by_cluster = defaultdict(list)
        for signal in plan["signals"]:
            for sink in signal["sinks"]:
                entity = self.entities[sink["entity"]]
                if (sink["pin"] == "C" and entity["kind"] == "cell"
                        and base.template_for(entity["cell_type"]).edge_triggered):
                    self.clock_sinks_by_leaf[plan["entity_leaf"][sink["entity"]]][signal["bit"]].append(sink)
                    self.clock_signals[signal["bit"]] = signal
        # Graph routes use signal bits. Original-I/O routes instead use the
        # port entity ID, which can alias an unrelated data bit.
        self.clock_port_entities = {end["entity"] for signal in self.clock_signals.values()
            for end in (signal["source"], *signal["sinks"]) if self.entities[end["entity"]]["kind"] == "port"}
        for signal in self.clock_signals.values():
            for record in signal["boundary_links"]:
                link = self.links[record["id"]]
                for end in ("source", "sink"):
                    self.clock_links_by_cluster[link[end]["cluster"]].append(link)
        allocation = plan.get("prefix_allocation")
        if allocation is not None and not allocation["facade"]:
            raise base.PlacementError("original-I/O placement needs prefix banks that count its actual facade terminals")
        self.port_ancestors = set()
        for entity in plan["entities"]:
            if entity["kind"] != "port":
                continue
            ancestor = self.clusters[plan["entity_leaf"][entity["id"]]]["parent"]
            while ancestor is not None:
                self.port_ancestors.add(ancestor)
                ancestor = self.clusters[ancestor]["parent"]

    def route_height(self, cluster_id):
        if not self.domains[cluster_id] and cluster_id not in self.port_ancestors:
            return 0
        return 12 if self.low_profile else 18

def _front_io_row(context, children):
    """Arrange port-only leaves along the south face of the one logic child."""
    ports = [child for child in children if not child.children and child.exposed_ports
             and not any(tile.physical.cell_types for tile in child.modules.values())]
    logic = [child for child in children if child not in ports]
    if len(logic) != 1 or not ports:
        return None
    core = logic[0].translated(Vec3(-logic[0].bounds.min.x,
        context.minimum_y - logic[0].bounds.min.y, -logic[0].bounds.min.z))
    # Each child has its own clear south stair corridor. All final north-facing
    # exports sit beyond this row, at the same X span as the core's bus pins.
    front = core.bounds.max.z + 64 + max(child.bounds.size.z for child in ports)
    # Keep the I/O leaves outside the exit columns of the core's boundary
    # bus. Lower pins may need many more southward lanes than the initial
    # clearance while their neighbors rise through the branch plane.
    x = max((point.x for point in core.terminals.values()
             if point.z == core.bounds.max.z), default=core.bounds.min.x) + 64
    packed = [core]
    for child in ports:
        packed.append(child.translated(Vec3(x - child.bounds.min.x,
            context.minimum_y - child.bounds.min.y, front - child.bounds.max.z)))
        x += ((child.bounds.size.x + 16 + 15) // 16) * 16
    return tuple(packed)


def _match_subtree(context, placed):
    """Check only the real local clock sinks and their incident hierarchy links."""
    sinks, links, pending = defaultdict(list), defaultdict(dict), [placed]
    while pending:
        cluster = pending.pop()
        pending.extend(cluster.children)
        for bit, endpoints in context.clock_sinks_by_leaf.get(cluster.cluster_id, {}).items():
            sinks[bit].extend(endpoints)
        for link in context.clock_links_by_cluster[cluster.cluster_id]:
            links[link["bit"]][link["id"]] = link
    signals = [dict(context.clock_signals[bit], sinks=endpoints, boundary_links=list(links[bit].values()))
               for bit, endpoints in sinks.items()]
    return base._balance_clock_modules(dict(context.plan, signals=signals), placed.all_modules(),
        subtree=True, entities=context.entities)


def _check_parent_clock_capacity(context, cluster_id, children, parent_modules):
    """Reject insufficient real branches before streaming their literal volume.

    Matching runs on private copies of the override inventories. A rejected
    route/apron must never change an already accepted child's clock plan.
    Accepted candidates still pass the full literal union and final matcher.
    """
    modules = dict(parent_modules)
    sinks, links, pending = defaultdict(list), defaultdict(dict), list(children)
    cluster_ids = [cluster_id]
    while pending:
        cluster = pending.pop()
        pending.extend(cluster.children)
        if modules.keys() & cluster.modules.keys():
            raise base.PlacementError("a physical module occurs more than once in the hierarchy")
        modules.update(cluster.modules)
        cluster_ids.append(cluster.cluster_id)
    for cid in cluster_ids:
        for bit, endpoints in context.clock_sinks_by_leaf.get(cid, {}).items():
            sinks[bit].extend(endpoints)
        for link in context.clock_links_by_cluster[cid]:
            links[link["bit"]][link["id"]] = link
    if not sinks:
        return {}
    signals = [dict(context.clock_signals[bit], sinks=endpoints, boundary_links=list(links[bit].values()))
               for bit, endpoints in sinks.items()]
    copies = {key: replace(tile, overrides=dict(tile.overrides),
        clock_delays=deepcopy(tile.clock_delays), _balanced_positions=deepcopy(tile._balanced_positions))
        for key, tile in modules.items()}
    return base._balance_partition_clock_modules(dict(context.plan, signals=signals), copies,
        subtree=True, entities=context.entities)


def _parent(context, cluster_id, children, maximum_y):
    attempts, seen = [], set()
    banked = context.prefix_options(cluster_id).get("prefix_banks", 1) > 1
    if context.front_io_row and not banked and cluster_id == context.plan["root_cluster"]:
        front_row = _front_io_row(context, children)
        if front_row is not None:
            packing = {"horizontal_layout": "front-io-row", "io_row_clearance": 64}
            try:
                return _connect_parent(context, cluster_id, front_row, maximum_y, packing)
            except (base.PlacementError, ClockCapacityError) as error:
                attempts.append({"horizontal_layout": "front-io-row", "error": str(error)})
    # Facades may need a clear corridor from every child's south face.
    # Fall back to one row with no vertical stacking when the dense options
    # leave a face buried behind another child.
    layouts = (("row", 16, 384, None),) if banked else (
        (("compact", 16, 4, 192), ("two-rows", 16, 384, 192), ("row", 16, 4, None), ("row", 64, 384, None))
        if context.compact_routes else (("compact", 16, 4, None), ("row", 16, 4, None), ("row", 64, 384, None)))
    if not banked and context.compact_routes:
        port_only = all(getattr(child, "exposed_ports", None) for child in children) and not any(
            tile.physical.cell_types for child in children for tile in child.all_modules().values())
        if port_only:
            # Keep dense original-port groups in flat rows before adding depth.
            layouts = (("row", 16, 384, None), ("row", 64, 384, None),
                       ("two-rows", 16, 384, 2048), ("compact", 16, 4, 192))
        elif max(child.bounds.size.x for child in children) >= 1024:
            # A 192-block courtyard can expand tiny circuits. Prefer it only
            # for wide logic children while retaining their compact fallback.
            layouts = (("two-rows", 16, 384, 192), *(item for item in layouts if item[0] != "two-rows"))
    if banked and context.compact_routes:
        # A second row shortens trunks between wide children. Its courtyard
        # gives the rear contacts space to rise above the front child's roof.
        layouts = (("two-rows", 16, 384, 512), *layouts)
    for layout, horizontal_gap, vertical_gap, row_gap in layouts:
        try:
            packed, packing = base._pack_children(children, minimum_y=context.minimum_y,
                maximum_y=maximum_y - context.route_height(cluster_id), horizontal_layout=layout,
                horizontal_gap=horizontal_gap, vertical_gap=vertical_gap,
                align_south=banked or context.compact_routes, row_gap=row_gap)
        except base.PlacementError as error:
            attempts.append({"horizontal_layout": layout, "error": str(error)})
            continue
        if banked and layout == "two-rows":
            # Keep the original row when adding the courtyard costs more in Z
            # than the second row saves in X. Only translated bounds are needed.
            width = max(c.bounds.max.x for c in packed) - min(c.bounds.min.x for c in packed) + 1
            depth = max(c.bounds.max.z for c in packed) - min(c.bounds.min.z for c in packed) + 1
            row_width = sum(((c.bounds.size.x + horizontal_gap + 15) // 16) * 16 for c in children[:-1])
            row_width += children[-1].bounds.size.x
            if width + depth >= row_width + max(c.bounds.size.z for c in children):
                continue
        packing["horizontal_gap"] = horizontal_gap
        signature = tuple((child.cluster_id, child.bounds) for child in packed)
        if signature in seen:
            continue
        seen.add(signature)
        padding, shortfalls = 0, {}
        while True:
            try:
                result = _connect_parent(context, cluster_id, packed, maximum_y, dict(packing), clock_padding=padding)
                if context.compact_routes:
                    _match_subtree(context, result)
                result.packing["rejected_layouts"] = attempts
                if padding:
                    result.packing["clock_padding_blocks"] = padding
                return result
            except ValueError as error:
                attempts.append({"horizontal_layout": layout, "clock_padding_blocks": padding, "error": str(error)})
                if not context.compact_routes or not isinstance(error, ClockCapacityError):
                    break
                identity = (error.tile, error.bit, error.sink.name, error.sink.pin)
                previous = shortfalls.get(identity)
                if previous is not None and error.remaining_delay >= previous:
                    break
                shortfalls[identity] = error.remaining_delay
                # An added private flat position offers at least three delay
                # ticks after its ordinary repeater cost. Reserve actual wire
                # in 32-block groups, then recheck every clock and literal gate.
                padding += 32 * max(1, (error.remaining_delay + 95) // 96)
    raise base.PlacementError(f"cluster {cluster_id} has no routed packing with original-I/O egress: {attempts}")


def _connect_parent(context, cluster_id, children, maximum_y, packing, *, clock_padding=0):
    if getattr(context, "dense_logic", False) and context.compact_routes and context.low_profile:
        for mode in ("levels", "direct", "columns"):
            try:
                return _route_apron(context, cluster_id, children, maximum_y, dict(packing),
                                     clock_padding, dense=mode)
            except base.PlacementError as error:
                # A straight handoff can obstruct a crossing stair. Keep
                # both the nearby columns and the ordinary row as backups.
                packing[mode + "_rejection"] = str(error)
    return _route_apron(context, cluster_id, children, maximum_y, packing, clock_padding)


class _NoLevelRun(base.PlacementError):
    """This parent has no lower single-destination handoffs."""


class _BuriedContacts(base.PlacementError):
    """A measured stair passes the parent face before any trunk is emitted."""

    def __init__(self, front, south):
        super().__init__(f"wires reach Z {south} beyond contacts at {front}")
        self.front, self.south = front, south


def _route_apron(context, cluster_id, children, maximum_y, packing, clock_padding, *, dense=False):
    child_ids = {child.cluster_id for child in children}
    external = [link for link in context.links_by_cluster[cluster_id]
                if (link["source"]["cluster"] == cluster_id and link["sink"]["cluster"] not in child_ids)
                or (link["sink"]["cluster"] == cluster_id and link["source"]["cluster"] not in child_ids)]
    port_count = sum(len(child.exposed_ports) for child in children)
    apron = 6 * (len(external) + len(children) + port_count + 1) + 16
    banked = context.prefix_options(cluster_id).get("prefix_banks", 1) > 1
    if banked:
        apron = max(apron, 6 * sum(context.prefix_parents[cluster_id]["terminal_counts"]) + 64)
    if packing.get("horizontal_layout") == "front-io-row":
        # The I/O leaves and exterior contacts occupy distinct rows. Their
        # opposing stairs are checked by the shared escape allocator below.
        apron = max(96, apron)
    conservative_apron = apron
    if context.compact_routes:
        # Exterior pins span X. Reserve their actual stair height first;
        # the shared escape and literal-volume guards decide if it suffices.
        height = max(child.bounds.max.y for child in children) - context.minimum_y
        front = max(child.bounds.max.z for child in children)
        common_row = all(child.bounds.min.y == context.minimum_y and child.bounds.max.z == front for child in children)
        required = max(32, 2 * height + 32) if common_row else max(192, height + 64)
        if getattr(context, "low_profile", False):
            # Exterior contacts now stay up next to the routing planes.
            # Let the actual stair reservations dictate additional width.
            required = 24 if common_row else 48
            if dense:
                # Aligned tiers need only the two six-block approaches
                # plus isolation. The normal escape audit widens the row
                # if a real stair does not fit this first attempt.
                required = (12 if common_row else 14) if dense == "levels" else (18 if common_row else 24)
        if dense and len(external) >= 128 and not common_row:
            # A large stack with a front port on every lane needs several
            # stair rows. Start near its measured depth per tier rather
            # than repeatedly burying the entire facade. Keep enough room
            # for direct data extensions, which end at 512 blocks.
            required = max(required, min(288, (len(external)+port_count)*3//4))
        apron = min(apron, required)
    attempts = []
    remaining = 8
    alternate = None
    while remaining:
        # If measured landings have just overrun the strip, use their
        # actual extent once more before losing every direct handoff.
        measured = dense == "levels" and attempts and "actual_maximum_z" in attempts[-1]
        if dense and len(attempts) >= (5 if measured else 3):
            raise base.PlacementError(f"compact front row obstructed: {attempts[-1]}")
        try:
            attempt = packing if alternate is None else dict(packing)
            placed = _connect_attempt(context, cluster_id, children, maximum_y, attempt, apron,
                                      clock_padding, dense=dense)
        except _BuriedContacts as error:
            # Keep the same recovery contract as a failed full envelope
            # check. No invalid attempt can provide a placement receipt.
            front, south = error.front, error.south
            placed = None
        except _NoLevelRun:
            raise
        except base.PlacementError as error:
            if alternate is not None:
                apron, alternate = alternate, None
                continue
            if apron >= conservative_apron:
                raise
            attempts.append({"apron": apron, "error": str(error)})
            apron = min(conservative_apron, 2 * apron)
            continue
        remaining -= 1
        if placed is not None:
            own = [point for tile in (*placed.modules.values(), *placed.facade_modules.values())
                   for ports in (tile.physical.input_ports, tile.physical.output_ports)
                   for points in ports.values() for point in points]
            south = placed.bounds.max.z
            if not own or all(point.z == south for point in own):
                placed.packing.update(export_apron=apron, export_apron_attempts=attempts,
                                      original_io_egress_ports=port_count)
                return placed
            front = min(point.z for point in own)
            if any(point.z != front for point in own):
                raise base.PlacementError("original-I/O and graph exports lost their common South face")
        if alternate is not None:
            apron, alternate = alternate, None
            continue
        attempts.append({"apron": apron, "export_z": front, "actual_maximum_z": south})
        if getattr(context, "low_profile", False) and apron < conservative_apron:
            margin = 12 if dense == "levels" else 8
            reach = south - max(child.bounds.max.z for child in children)
            if dense == "levels" and len(external) >= 128 and reach > apron:
                # Include clearance on both faces after a measured overrun.
                # Overlapping north and south stairs can otherwise creep
                # forward by a single lane on every retry.
                margin = max(margin, min(64, (reach-apron)//2+16))
            standard = min(conservative_apron, max(apron, reach) + margin)
            # On a shallow overrun (up to two approach pairs), try
            # just one extra landing. Deeper stair banks or a rejected
            # trial still receive the standard two-approach reserve.
            if (dense == "levels" and not banked and len(attempts) == 1
                    and 0 < reach-apron <= 2*margin and reach+3 < standard):
                alternate = standard
                apron = reach+3
            else:
                apron = standard
            remaining = 8
        elif apron < conservative_apron:
            apron, remaining = conservative_apron, 8
        else:
            apron += south - front + 4
    raise base.PlacementError(f"original-I/O facade remained buried after eight measured attempts: {attempts}")


def _pad_clock_tracks(context, keys, tiles, padding):
    """Preserve uniform clock geometry while keeping data at its original Z."""
    padded, mixed = [], []
    for key, tile in zip(keys, tiles, strict=True):
        clocks = context.clock_port_entities if key[0] == "egress" else context.clock_signals
        if not any(bit in clocks for bit in tile.tracks):
            padded.append(tile)
            continue
        # The origin moves north. Compensate only the data indices so all
        # tracks remain nonnegative, including mixed clock/data domains.
        tracks = {bit: index if bit in clocks else index + padding // 4
                  for bit, index in tile.tracks.items()}
        candidate = replace(tile, track_base_z=tile.track_base_z - padding, tracks=tracks)
        if any(bit not in clocks for bit in tracks):
            mixed.append((candidate, clocks))
        padded.append(candidate)
    return tuple(padded), mixed


def _check_clock_data_isolation(tile, clocks, minimum_y, maximum_y):
    """Check the two groups within a mixed domain as independent wires."""
    # Routes include their endpoints. The complete tile, including all port
    # stubs, still goes through the ordinary inter-domain and child checks.
    isolation = PackedParentUnion()
    for is_clock in (True, False):
        nets = tuple(net for net in tile.physical.nets if (net.bit in clocks) == is_clock)
        routes = replace(tile.physical, nets=nets, input_ports={}, output_ports={})
        isolation.add_tile(replace(tile, physical=routes))
    isolation.finish(minimum_y=minimum_y, maximum_y=maximum_y)


def _connect_attempt(context, cluster_id, children, maximum_y, packing, apron, clock_padding=0, *, dense=False):
    child_by_id = {child.cluster_id: child for child in children}
    boxes = [child.bounds for child in children]
    roof = max(box.max.y for box in boxes)
    raised = getattr(context, "low_profile", False)
    # The exterior strip lies in front of the complete child boxes.
    # Its contacts can therefore sit level with the roof. Keep the six
    # blocks from each exterior tap to the branch plane and four more
    # for the crossing. The standard route retains its original reserve.
    branch_y = roof + (6 if dense else 8 if raised else 14)
    terminal_y = branch_y - 6 if raised else context.minimum_y + 1
    pitch = 4 if raised else 8
    if raised:
        packing.update(raised_contact_y=terminal_y, route_height=branch_y+4-roof)
    front_z = max(box.max.z for box in boxes) + apron
    links = context.links_by_cluster[cluster_id]
    external = []
    for link in links:
        own, other = ("source", "sink") if link["source"]["cluster"] == cluster_id else ("sink", "source")
        if link[other]["cluster"] not in child_by_id:
            external.append((link, own))
    child_terminals = {name: point for child in children for name, point in child.terminals.items()}
    child_ports = {entity: (child, point) for child in children for entity, point in child.exposed_ports.items()}
    if len(child_ports) != sum(len(child.exposed_ports) for child in children):
        raise base.PlacementError("different children claim the same original I/O entity")
    export_x, levels, stair_sides = {}, {}, None
    if context.compact_routes:
        connected = defaultdict(list)
        for link in links:
            for end in ("source", "sink"):
                if link[end]["cluster"] in child_by_id:
                    connected[link["bit"]].append(child_terminals[link[end]["terminal_id"]])
        requests = []
        for link, end in external:
            xs = sorted(p.x for p in connected[link["bit"]])
            if not xs:
                raise base.PlacementError("an exterior graph contact has no connected child terminal")
            median = (xs[(len(xs)-1)//2] + xs[len(xs)//2]) // 2
            requests.append((median, link[end]["terminal_id"]))
        requests.extend((point.x, entity) for entity, (_, point) in child_ports.items())
        if dense:
            from .parent_density import export_columns
            if dense == "levels":
                from .parent_density import level_exports
                inward = None
                if packing.get("inward_stairs"):
                    inward = min(b.min.x for b in boxes), max(b.max.x for b in boxes)
                levels, stair_sides = level_exports(connected, external, child_ports,
                    front_z-apron, branch_y, context.clock_signals, context.clock_port_entities,
                    inset=bool(packing.get("clock_port_inset")), inward=inward)
                if not levels or all(p.y == terminal_y for p in levels.values()):
                    raise _NoLevelRun("no lower data lanes to extend")
                packing["level_exports"] = len(levels)
            export_x = export_columns(requests)
            requests = []
        occupied = set()
        for target, identity in sorted(requests, key=lambda request: (request[0], str(request[1]))):
            origin = ((target + pitch//2) // pitch) * pitch
            candidate = origin
            distance = 0
            while candidate in occupied:
                distance += 1
                candidate = origin + pitch * ((distance + 1)//2) * (1 if distance % 2 else -1)
            occupied.add(candidate)
            export_x[identity] = candidate
    external_points = {link[end]["terminal_id"]: Vec3(export_x.get(link[end]["terminal_id"], 8 * index),
        terminal_y, front_z) for index, (link, end) in enumerate(external)}
    for name, point in levels.items():
        if name in external_points:
            external_points[name] = point.offset(dz=apron)
    access, endpoint_bounds, physicals, keys = {}, {}, [], []
    own_terminals, shared = {}, {}

    for domain in context.domains[cluster_id]:
        inputs, outputs, nets = {}, {}, []

        def endpoint(link, end, source):
            own = link[end]
            other = link["sink" if end == "source" else "source"]
            name = own["terminal_id"]
            if other["cluster"] in child_by_id:
                point = child_terminals[other["terminal_id"]]
                access[point] = ("south",)
                endpoint_bounds[point] = child_by_id[other["cluster"]].bounds
                shared[link["id"]] = {"position": point, "bit": link["bit"],
                    "source_terminal": link["source"]["terminal_id"], "sink_terminal": link["sink"]["terminal_id"],
                    "child_cluster": other["cluster"], "parent_cluster": cluster_id,
                    "child_access": "north", "parent_access": "south"}
            else:
                point = external_points[name]
                (inputs if source else outputs)[name] = (point,)
                access[point] = ("north",)
            own_terminals[name] = point
            return Endpoint(f"boundary:{name}", name, point, source)

        for segment in domain["segments"]:
            signal = context.signals[segment["net"]]
            signal_links = [context.links[link["id"]] for link in signal["boundary_links"]]
            incoming = [link for link in signal_links if link["sink"]["domain"] == domain["id"]]
            outgoing = [link for link in signal_links if link["source"]["domain"] == domain["id"]]
            if len(incoming) != 1 or not outgoing:
                raise base.PlacementError("graph domain lost its exact directed source or sinks")
            nets.append(RoutedNet(signal["bit"], endpoint(incoming[0], "sink", True),
                                  tuple(endpoint(link, "source", False) for link in outgoing), 0))
        if sum(1 + len(net.sinks) for net in nets) != domain["terminal_count"]:
            raise base.PlacementError("graph domain changed its planned terminal count")
        physicals.append(PhysicalNetlist(f"domain-{domain['id']}", Vec3(0, context.minimum_y, front_z),
            {}, {}, inputs, outputs, tuple(nets), (), minimum_build_y=context.minimum_y))
        keys.append(("domain", domain["id"]))

    exposed = {entity: Vec3(export_x.get(entity, 8 * (len(external) + index)), terminal_y, front_z)
               for index, entity in enumerate(sorted(child_ports))}
    exposed.update({k:p.offset(dz=apron) for k,p in levels.items() if k in exposed})
    port_limit = context.plan["budgets"]["routing_terminals_per_domain"] // 2
    if child_ports and port_limit < 1:
        raise base.PlacementError("facade domains need room for both ends of an original I/O bit")
    facade_shared = {}
    port_ids = sorted(child_ports)
    for group, offset in enumerate(range(0, len(port_ids), max(1, port_limit))):
        inputs, outputs, nets = {}, {}, []
        for entity in port_ids[offset:offset + port_limit]:
            child, contact = child_ports[entity]
            outer = exposed[entity]
            inward = context.entities[entity]["direction"] == "input"
            name = f"original-io:{entity}"
            (inputs if inward else outputs)[name] = (outer,)
            exterior_endpoint = Endpoint(f"facade:{name}", name, outer, inward)
            child_endpoint = Endpoint(f"facade-child:{child.cluster_id}:{name}", name, contact, not inward)
            source, sink = (exterior_endpoint, child_endpoint) if inward else (child_endpoint, exterior_endpoint)
            nets.append(RoutedNet(entity, source, (sink,), 0))
            access[outer], access[contact] = ("north",), ("south",)
            endpoint_bounds[contact] = child.bounds
            facade_shared[cluster_id, entity] = {"position": contact, "entity": entity,
                "child_cluster": child.cluster_id, "parent_cluster": cluster_id,
                "direction": context.entities[entity]["direction"], "child_access": "north", "parent_access": "south"}
        physicals.append(PhysicalNetlist(f"original-io-{cluster_id}-{group}", Vec3(0, context.minimum_y, front_z),
            {}, {}, inputs, outputs, tuple(nets), (), minimum_build_y=context.minimum_y))
        keys.append(("egress", cluster_id, group))

    try:
        tiles = base.plan_bounded_domains(physicals, branch_y=branch_y, trunk_y=branch_y + 4,
            obstacles=(block for physical in physicals for block in physical._iter_local_placements("domain-native")),
            access=access, endpoint_bounds=endpoint_bounds, obstacle_bounds=boxes,
            max_domain_terminals=context.plan["budgets"]["routing_terminals_per_domain"],
            compact_prefixes=context.compact_routes, tiered_prefixes=raised, dense_prefixes=bool(dense),
            direct_runs=dense in ("levels","direct"), stair_sides=stair_sides,
            # Small adapters have only one or two logic levels. Their
            # sloping shortcuts save access rows. In deep processors
            # and mailbox arrays the same ramp can seal an entire tier.
            protect_levels=context.plan.get("summary",{}).get("hierarchy_depth",0)>2
                or getattr(context,"stacked_rows",False),
            clock_bits=context.clock_signals, clock_port_entities=context.clock_port_entities,
            **context.prefix_options(cluster_id))
    except ValueError as error:
        raise base.PlacementError(f"cluster {cluster_id}, shared graph/facade escape prefixes: {error}") from error
    if context.compact_routes and (external_points or exposed):
        # Trunk packing can change which way a landing turns. It cannot
        # remove the escape itself. All successful candidates still run
        # timing, terminal and full literal-union validation below.
        south = max((e.escape_z for t in tiles for e in t.escapes.values()
                     if e.branch_direction), default=front_z)
        if south > front_z:
            raise _BuriedContacts(front_z, south)
    if dense:
        packing.update(dense_prefixes=True, direct_data_runs=sum(
            len(tile.physical.nets) - len(tile.tracks) for tile in tiles))
    if context.finalize_tracks is not None:
        options = context.prefix_options(cluster_id)
        if context.compact_routes and options.get("prefix_banks", 1) > 1:
            assigned, loads = options["planned_bank_allocation"]
            previous_north = None
            for bank in range(len(loads)):
                group = [tile for tile, owner in zip(tiles, assigned, strict=True) if owner == bank]
                context.finalize_tracks(group, maximum_z=previous_north)
                if dense and not clock_padding:
                    from .internal_routes import pack_bank
                    tighter = pack_bank(group,context.clock_signals,context.clock_port_entities,
                                        maximum_z=previous_north)
                    if tighter is not group:
                        packed = iter(tighter)
                        tiles = tuple(next(packed) if owner==bank else tile
                                      for tile,owner in zip(tiles,assigned,strict=True))
                        group = tighter
                if any(tile.tracks for tile in group):
                    previous_north = min(tile.track_base_z for tile in group if tile.tracks) - 8
        else:
            context.finalize_tracks(tiles)
        if dense and not clock_padding and options.get("prefix_banks", 1) == 1:
            from .parent_density import interior_tracks
            from .internal_routes import pack_bank
            tiles, packing["interior_data_tracks"] = interior_tracks(
                tiles, access, boxes, endpoint_bounds, context.clock_signals, context.clock_port_entities)
            tiles = pack_bank(tiles,context.clock_signals,context.clock_port_entities)
    expected_shared = {record["position"]: DUST for record in (*shared.values(), *facade_shared.values())}
    expected_shared.update({point.offset(dy=-1): SUPPORT for point in tuple(expected_shared)})

    def checked_union(candidate, mixed=()):
        if context.compact_routes:
            _check_parent_clock_capacity(context, cluster_id, children,
                {key: tile for key, tile in zip(keys, candidate, strict=True) if key[0] == "domain"})
        for tile, clocks in mixed:
            _check_clock_data_isolation(tile, clocks, context.minimum_y, maximum_y)
        parent_union = PackedParentUnion(boxes, expected_shared)
        for tile in candidate:
            parent_union.add_tile(tile)
        return parent_union.finish(minimum_y=context.minimum_y, maximum_y=maximum_y)

    union = None
    if clock_padding > 0 and context.compact_routes and context.clock_only_padding and clock_padding % 4 == 0:
        try:
            candidate, mixed = _pad_clock_tracks(context, keys, tiles, clock_padding)
            union = checked_union(candidate, mixed)
        except base.PlacementError:
            # A moved clock can collide with a stationary data track. The
            # original tiles are untouched and must pass the same checks.
            pass
        else:
            tiles = candidate
    if union is None:
        if clock_padding:
            for tile in tiles:
                tile.track_base_z -= clock_padding
        union = checked_union(tiles)
    modules, facade_modules = {}, {}
    for key, tile in zip(keys, tiles, strict=True):
        (facade_modules if key[0] == "egress" else modules)[key] = tile
    bounds = union.bounds
    contacts = {name: record for child in children for name, record in child.shared_contacts.items()}
    contacts.update(shared)
    all_facade_contacts = {key: record for child in children for key, record in child.facade_contacts.items()}
    all_facade_contacts.update(facade_shared)
    return EgressCluster(cluster_id, bounds, children, modules, {**child_terminals, **own_terminals},
        {entity: point for child in children for entity, point in child.ports.items()},
        sum(child.unique_blocks for child in children) + union.unique_blocks - union.child_duplicates,
        contacts, packing, facade_modules, exposed, all_facade_contacts)


def place_egress_subtree(graph: Graph, plan: dict, cluster_id: int, *, surface_y=-61,
                         maximum_y=319, progress=None, front_io_row=False,
                         local_data_tracks=False, compact_routes=False, clock_only_padding=False) -> EgressCluster:
    """Emit one complete planned subtree in its own frame with all ancestor headroom.

    With clock_only_padding, compact parent retries keep data tracks in place
    if the resulting routes pass isolation. Data delays can change. The returned
    geometry precedes enclosing delivery and whole-partition clock matching.
    """
    if type(clock_only_padding) is not bool:
        raise ValueError("clock_only_padding must be a boolean")
    audit_plan(graph, plan)
    if not -64 <= surface_y < maximum_y <= 319:
        raise base.PlacementError("invalid above-grass facade height limits")
    context = _Context(plan, surface_y, maximum_y)
    if type(cluster_id) is not int or cluster_id not in context.clusters:
        raise base.PlacementError("requested subtree is absent from the complete graph")
    context.front_io_row = front_io_row
    context.compact_routes = compact_routes
    context.clock_only_padding = clock_only_padding
    if local_data_tracks:
        context.finalize_tracks = partial(shorten_data_branches,
            clock_bits=set(context.clock_signals), clock_port_entities=context.clock_port_entities)

    def visit(cluster_id, limit):
        cluster = context.clusters[cluster_id]
        if cluster["children"]:
            children = tuple(visit(child, limit - context.route_height(cluster_id)) for child in cluster["children"])
            result = _parent(context, cluster_id, children, limit)
        else:
            original = base._leaf(context, cluster_id, finalize_tracks=context.finalize_tracks)
            result = EgressCluster(**vars(original), exposed_ports=dict(original.ports))
            if result.bounds.max.y > limit:
                raise base.PlacementError("original I/O egress leaves insufficient reserved leaf height")
        if progress:
            progress(result)
        return result

    ancestor = context.clusters[cluster_id]["parent"]
    while ancestor is not None:
        maximum_y -= context.route_height(ancestor)
        ancestor = context.clusters[ancestor]["parent"]
    return visit(cluster_id, maximum_y)


def place_with_egress(graph: Graph, plan: dict, *, surface_y=-61, maximum_y=319,
                      balance_clocks=True, progress=None, front_io_row=False,
                      local_data_tracks=False, compact_routes=False, clock_only_padding=False) -> EgressCluster:
    rejection = None
    try:
        placed = place_egress_subtree(graph, plan, plan["root_cluster"], surface_y=surface_y, maximum_y=maximum_y,
            progress=progress, front_io_row=front_io_row, local_data_tracks=local_data_tracks,
            compact_routes=compact_routes, clock_only_padding=clock_only_padding)
    except base.PlacementError as error:
        if not compact_routes:
            raise
        rejection = str(error)
    if rejection is None:
        # Invalid graph, pin and facade audits must never select a fallback.
        base.audit_placement(graph, plan, placed)
        audit_egress(graph, placed)
        if balance_clocks:
            try:
                base.balance_partition_clocks(plan, placed)
            except ValueError as error:
                if not compact_routes or "private branch capacity" not in str(error):
                    raise
                rejection = str(error)
        if rejection is None:
            return placed
    # Drop the first geometry before rebuilding, including its clock overrides.
    placed = None
    placed = place_with_egress(graph, plan, surface_y=surface_y, maximum_y=maximum_y,
        balance_clocks=balance_clocks, progress=progress, front_io_row=front_io_row,
        local_data_tracks=local_data_tracks, clock_only_padding=clock_only_padding)
    placed.packing["compact_route_rejection"] = rejection
    return placed


def audit_egress(graph: Graph, placed: EgressCluster) -> dict:
    entities = {entity["id"]: entity for entity in graph.entities if entity["kind"] == "port"}
    expected_contacts, module_count, links = {}, 0, 0

    def visit(cluster):
        nonlocal module_count, links
        if not isinstance(cluster, EgressCluster):
            raise base.PlacementError("original-I/O facade lost a child implementation")
        if not cluster.children:
            if cluster.exposed_ports != cluster.ports or cluster.facade_modules or cluster.facade_contacts:
                raise base.PlacementError("facade leaf relocated or invented an original mapped pin")
            return
        child_ports = {entity: (child, point) for child in cluster.children for entity, point in child.exposed_ports.items()}
        if set(cluster.exposed_ports) != set(child_ports):
            raise base.PlacementError("facade lost or invented an exterior original port")
        expected_keys = {("egress", cluster.cluster_id, group) for group in range(len(cluster.facade_modules))}
        if (any(type(key) is not tuple or len(key) != 3 or key[0] != "egress"
                or any(type(value) is not int for value in key[1:]) for key in cluster.facade_modules)
                or set(cluster.facade_modules) != expected_keys):
            raise base.PlacementError("facade module keys must retain exact ancestor and contiguous group identities")
        actual = {}
        for key, tile in cluster.facade_modules.items():
            module_count += 1
            if key[:2] != ("egress", cluster.cluster_id) or tile.physical.cell_types or tile.physical.cell_origins:
                raise base.PlacementError("a facade module changed ownership or introduced logic cells")
            if tile.physical.constant_high or tile.physical.north_constant_high:
                raise base.PlacementError("a facade module substituted a constant for an original signal")
            if not tile.physical.nets:
                raise base.PlacementError("a facade module has no actual original-port delivery path")
            expected_inputs, expected_outputs = {}, {}
            for net in tile.physical.nets:
                entity = net.bit
                if entity in actual or entity not in child_ports or len(net.sinks) != 1:
                    raise base.PlacementError("facade wires duplicate, drop or invent an original I/O bit")
                child, contact = child_ports[entity]
                outer = cluster.exposed_ports[entity]
                if outer.z != cluster.bounds.max.z:
                    raise base.PlacementError("an exported original I/O contact remains buried")
                inward = entities[entity]["direction"] == "input"
                source, sink = (outer, contact) if inward else (contact, outer)
                name = f"original-io:{entity}"
                exterior_endpoint = Endpoint(f"facade:{name}", name, outer, inward)
                child_endpoint = Endpoint(f"facade-child:{child.cluster_id}:{name}", name, contact, not inward)
                expected_source, expected_sink = (exterior_endpoint, child_endpoint) if inward else (child_endpoint, exterior_endpoint)
                if net.source != expected_source or net.sinks != (expected_sink,):
                    raise base.PlacementError("facade reverses, renames or disconnects an original signal")
                (expected_inputs if inward else expected_outputs)[name] = (outer,)
                for point, north in ((outer, True), (contact, False)):
                    escape = tile.escapes.get(point)
                    if escape is None or escape.escape_x is not None or escape.wall_lead_z is not None or (escape.escape_z < point.z) != north:
                        raise base.PlacementError("facade uses the wrong original-I/O contact face")
                expected_contacts[cluster.cluster_id, entity] = {"position": contact, "entity": entity,
                    "child_cluster": child.cluster_id, "parent_cluster": cluster.cluster_id,
                    "direction": entities[entity]["direction"], "child_access": "north", "parent_access": "south"}
                actual[entity] = tile
                links += 1
            if tile.physical.input_ports != expected_inputs or tile.physical.output_ports != expected_outputs:
                raise base.PlacementError("facade physical port inventory changed")
        if set(actual) != set(child_ports):
            raise base.PlacementError("a facade omitted an entire original-port delivery path")
        for child in cluster.children:
            visit(child)

    visit(placed)
    if set(placed.exposed_ports) != set(entities) or placed.facade_contacts != expected_contacts:
        raise base.PlacementError("facade original-port or handoff inventory is incomplete")
    return {"status": "original-io-facade-structure-passed-runtime-unverified", "original_port_bits": len(entities),
            "facade_modules": module_count, "directed_handoffs": links, "runtime_verified": False,
            "electrical_route_isolation_verified": False,
            "scope": "Directed endpoint/contact conservation only; fresh placement isolation guards or replayed runtime remain separate evidence",
            "base_clock_matching_scope": "Original mapped input pin to registers; facade input delivery adds an uncounted common prefix and requires exterior runtime timing"}
