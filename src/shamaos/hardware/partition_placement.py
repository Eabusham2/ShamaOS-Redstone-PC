"""Complete-plan placement with bounded native routing domains.

Every native cell, original port and graph boundary keeps its planner identity.
Child routes use the north face of a boundary contact; enclosing routes use its
south face. Ancestor route tiers are reserved before stacking, and extra child
groups move horizontally instead of clipping against the world height limit.

The generator uses these gate rows and hierarchy checks. Literal geometry,
structural conservation and scheduled-engine timing are separate checks.
"""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass, field, replace
from itertools import combinations
from typing import Iterator, Mapping

from .external_router import _nearby_wire_points
from .local_router import LocalTile, compact_tile, plan_bounded_domains
from .logic import FOLDED_TEMPLATES, normalize_cell_type, template_for
from .memory import DUST, SUPPORT
from .partition_planner import Graph, audit_plan
from ..model import BlockState, Box, Placement, Vec3
from ..synthesis import Endpoint, PhysicalNetlist, RoutedNet


class PlacementError(ValueError):
    pass


def _translate(point: Vec3, delta: Vec3) -> Vec3:
    return point.offset(delta.x, delta.y, delta.z)


def _box(points) -> Box:
    points = tuple(points)
    if not points:
        raise PlacementError("an empty physical module has no placeable envelope")
    return Box(Vec3(*(min(getattr(p, axis) for p in points) for axis in ("x", "y", "z"))),
               Vec3(*(max(getattr(p, axis) for p in points) for axis in ("x", "y", "z"))))


def translate_tile(tile: LocalTile, delta: Vec3) -> LocalTile:
    """Translate already planned literal geometry; no state or route is replaced."""
    move = lambda point: _translate(point, delta)
    endpoint = lambda value: replace(value, pos=move(value.pos))
    old = tile.physical
    physical = replace(old, origin=move(old.origin),
        cell_origins={name: move(point) for name, point in old.cell_origins.items()},
        input_ports={name: tuple(map(move, pins)) for name, pins in old.input_ports.items()},
        output_ports={name: tuple(map(move, pins)) for name, pins in old.output_ports.items()},
        nets=tuple(replace(net, source=endpoint(net.source), sinks=tuple(map(endpoint, net.sinks)))
                   for net in old.nets),
        constant_high=tuple(map(move, old.constant_high)),
        north_constant_high=tuple(map(move, old.north_constant_high)))
    escapes = {move(point): replace(value, endpoint=move(value.endpoint), escape_z=value.escape_z+delta.z,
        branch_x=value.branch_x+delta.x, escape_x=None if value.escape_x is None else value.escape_x+delta.x,
        wall_lead_z=None if value.wall_lead_z is None else value.wall_lead_z+delta.z)
        for point, value in tile.escapes.items()}
    return LocalTile(physical, escapes, dict(tile.tracks), tile.track_base_z + delta.z,
        tile.branch_y + delta.y, tile.trunk_y + delta.y,
        {move(point): state for point, state in tile.overrides.items()},
        {bit: dict(record) for bit, record in tile.clock_delays.items()},
        {bit: set(map(move, points)) for bit, points in tile._balanced_positions.items()},
        dict(tile.row_offsets),tile.lower_bits)


@dataclass
class PlacedCluster:
    cluster_id: int
    bounds: Box
    children: tuple[PlacedCluster, ...]
    modules: dict[tuple[str, int], LocalTile]
    terminals: dict[str, Vec3]
    ports: dict[int, Vec3]
    unique_blocks: int
    shared_contacts: dict[str, dict] = field(default_factory=dict)
    packing: dict = field(default_factory=dict)

    def iter_placements(self) -> Iterator[Placement]:
        for child in self.children:
            yield from child.iter_placements()
        for module in self.modules.values():
            yield from module.iter_placements()

    def all_modules(self) -> dict[tuple[str, int], LocalTile]:
        result = {}
        for child in self.children:
            child_modules = child.all_modules()
            if result.keys() & child_modules.keys():
                raise PlacementError("a physical module occurs more than once in the hierarchy")
            result.update(child_modules)
        if result.keys() & self.modules.keys():
            raise PlacementError("a parent duplicates a descendant physical module")
        result.update(self.modules)
        return result

    def translated(self, delta: Vec3) -> PlacedCluster:
        move = lambda point: _translate(point, delta)
        return replace(self,
            bounds=Box(move(self.bounds.min), move(self.bounds.max)),
            children=tuple(child.translated(delta) for child in self.children),
            modules={key: translate_tile(tile, delta) for key, tile in self.modules.items()},
            terminals={name: move(point) for name, point in self.terminals.items()},
            ports={entity: move(point) for entity, point in self.ports.items()},
            shared_contacts={name: dict(record, position=move(record["position"]))
                             for name, record in self.shared_contacts.items()})


class _Context:
    def __init__(self, plan: dict, surface_y: int, maximum_y: int):
        self.plan = plan
        self.compact_routes = False
        self.entities = {record["id"]: record for record in plan["entities"]}
        self.clusters = {record["id"]: record for record in plan["clusters"]}
        self.signals = {record["bit"]: record for record in plan["signals"]}
        self.links = {link["id"]: dict(link, bit=signal["bit"])
                      for signal in plan["signals"] for link in signal["boundary_links"]}
        self.links_by_cluster = defaultdict(list)
        for link in self.links.values():
            for end in ("source", "sink"):
                self.links_by_cluster[link[end]["cluster"]].append(link)
        self.signals_by_leaf = defaultdict(list)
        for signal in plan["signals"]:
            leaves = {plan["entity_leaf"][endpoint["entity"]]
                      for endpoint in (signal["source"], *signal["sinks"])}
            for leaf in leaves:
                self.signals_by_leaf[leaf].append(signal)
        self.constants_by_leaf = defaultdict(list)
        for constant in plan["constants"]:
            self.constants_by_leaf[plan["entity_leaf"][constant["endpoint"]["entity"]]].append(constant)
        self.domains = defaultdict(list)
        for domain in plan["routing_domains"]:
            self.domains[domain["cluster_id"]].append(domain)
        self.minimum_y = surface_y + 1
        self.maximum_y = maximum_y
        self.prefix_parents = {row["cluster_id"]: row for row in plan.get("prefix_allocation", {}).get("parents", ())}

    def prefix_options(self, cluster_id):
        if cluster_id not in self.prefix_parents:
            return {}
        parent = self.prefix_parents[cluster_id]
        by_domain = {domain: bank for bank, domains in enumerate(parent["domain_banks"]) for domain in domains}
        assigned = [by_domain[domain["id"]] for domain in self.domains[cluster_id]] + parent["facade_banks"]
        return {"max_shared_terminals": self.plan["prefix_allocation"]["terminals_per_bank"],
                "prefix_banks": len(parent["terminal_counts"]),
                "planned_bank_allocation": (assigned, parent["terminal_counts"])}

    def route_height(self, cluster_id: int) -> int:
        # Every bounded domain keeps its own tracks and terminal inventory on a
        # common crossing-safe plane pair. A large domain count expands into
        # horizontal track bands rather than consuming impossible Y tiers.
        return 18 if self.domains[cluster_id] else 0


def _literal_states(placements: Iterator[Placement]) -> dict[Vec3, BlockState]:
    states = {}
    for placement in placements:
        previous = states.setdefault(placement.pos, placement.block)
        if previous != placement.block:
            raise PlacementError(f"incompatible blocks at {placement.pos}: {previous} / {placement.block}")
    return states


_LEAF_TILE_PLACEMENTS = LocalTile.iter_placements
_LEAF_TILE_ROUTES = LocalTile.iter_routes


def _leaf_literal_summary(tile: LocalTile) -> tuple[Box, int]:
    """Keep the exact literal envelope/count without a block-position dict."""
    if (type(tile) is LocalTile
            and getattr(tile.iter_placements, "__func__", None) is _LEAF_TILE_PLACEMENTS
            and getattr(tile.iter_routes, "__func__", None) is _LEAF_TILE_ROUTES):
        # Import here: the parent inventory imports this module's error type.
        from .leaf_summary import leaf_summary

        try:
            return leaf_summary(tile)
        except (TypeError, ValueError):
            # The literal validator retains the original error and first
            # collision witness, and handles nonstandard coordinate streams.
            pass
    states = _literal_states(tile.iter_placements())
    return _box(states), len(states)


def _wire_headroom(states: Mapping[Vec3, BlockState]) -> set[Vec3]:
    """Space above a rising dust connection must not acquire another support."""
    # A wire two above would put its support here and block the climb. A support
    # two above with air directly above the lower wire is valid: its own wire is
    # three above. Actual independent-circuit runtime tests cover both cases.
    return {point.offset(dy=1) for point, state in states.items()
            if state.name == "minecraft:redstone_wire" and "up" in dict(state.properties).values()}


def _check_domain_isolation(previous: Mapping[Vec3, BlockState], current: Mapping[Vec3, BlockState]) -> None:
    """Different bounded domains share no wire, contact or climbing headroom."""
    if not previous:
        return
    active = {point for point, state in previous.items() if state != SUPPORT}
    for point, state in current.items():
        if state != SUPPORT and any(near in active for near in _nearby_wire_points(point)):
            raise PlacementError(f"different bounded domains have adjacent active wires at {point}")
        if point in previous and previous[point] != state:
            raise PlacementError(f"parent routing domains collide at {point}")
    if _wire_headroom(previous).intersection(current) or _wire_headroom(current).intersection(previous):
        raise PlacementError("a bounded domain obstructs another domain's climbing headroom")


def _leaf(context: _Context, cluster_id: int, *, finalize_tracks=None) -> PlacedCluster:
    # A tighter row can exhaust a pin's escape corridor or its clock delay space.
    # Retry that same leaf at uniform pitch through all the same routing checks.
    rejection = None
    if getattr(context, "low_profile", False):
        dense = getattr(context, "dense_leaves", False) and getattr(context, "compact_routes", False)
        try:
            tight = _place_leaf(context, cluster_id, finalize_tracks, compact_cell_pitch=True,
                                group_port_nets=getattr(context, "group_port_nets", False),
                                low_profile=True)
        except ValueError as error:
            rejection = str(error)
            if dense:
                # A blocked ordinary stair need not widen a whole gate row.
                # The local handoff may avoid that stair altogether.
                try:
                    result = _place_leaf(context, cluster_id, finalize_tracks, compact_cell_pitch=True,
                        group_port_nets=getattr(context, "group_port_nets", False), low_profile=True,
                        dense_leaf=True)
                except ValueError:
                    # Some high-fanout decoder faces can lose every ordinary
                    # approach. The packed contacts climb earlier, so a two-
                    # block gap can still work even if larger cells cannot.
                    for fold in (True,False):
                        try:
                            compact = _place_leaf(context,cluster_id,finalize_tracks,
                                compact_cell_pitch=True,group_port_nets=getattr(context,"group_port_nets",False),
                                low_profile=True,dense_leaf=True,packed_cells=True,
                                folded_gates=fold,folded_registers=fold)
                        except ValueError:
                            continue
                        if any(p.z!=compact.bounds.max.z for p in
                               (*compact.ports.values(),*compact.terminals.values())):
                            continue
                        compact.packing.update(low_profile=True,dense_leaf=True,
                            packed_cells=True,low_profile_rejection=rejection,early_contact_retry=True)
                        return compact
                    # Opposed banks of taps can consume more than the
                    # usual two extra lanes. Grow only the terminal strip.
                    # Every retry reruns the full obstacle and clock checks.
                    count = len(context.signals_by_leaf[cluster_id])
                    maximum = max(128, 6*count+16)
                    gap = 64
                    while gap <= maximum:
                        try:
                            compact = _place_leaf(context,cluster_id,finalize_tracks,
                                compact_cell_pitch=True,group_port_nets=getattr(context,"group_port_nets",False),
                                dense_leaf=True,packed_cells=True,folded_gates=True,folded_registers=True,
                                low_profile=True,contact_clearance=gap)
                        except ValueError:
                            pass
                        else:
                            if all(p.z==compact.bounds.max.z for p in
                                   (*compact.ports.values(),*compact.terminals.values())):
                                compact.packing.update(low_profile=True,dense_leaf=True,packed_cells=True,
                                    contact_clearance=gap,low_profile_rejection=rejection)
                                return compact
                        if gap==maximum:
                            break
                        gap = min(2*gap,maximum)
                else:
                    result.packing.update(low_profile=True, dense_leaf=True, low_profile_rejection=rejection)
                    return _pack_gate_row(context, cluster_id, finalize_tracks, result)
        else:
            tight.packing["low_profile"] = True
            if dense:
                normal = _dense_leaf(context, cluster_id, finalize_tracks, tight)
                return _pack_gate_row(context, cluster_id, finalize_tracks, normal)
            return tight
    if getattr(context, "group_port_nets", False) and not context.clusters[cluster_id]["cell_ids"]:
        try:
            return _place_leaf(context, cluster_id, finalize_tracks, compact_cell_pitch=False,
                               group_port_nets=True)
        except ValueError as error:
            placed = _place_leaf(context, cluster_id, finalize_tracks, compact_cell_pitch=False)
            placed.packing["ungrouped_port_reason"] = str(error)
            return placed
    if context.compact_routes and len(context.clusters[cluster_id]["cell_ids"]) > 1:
        try:
            return _place_leaf(context, cluster_id, finalize_tracks, compact_cell_pitch=True)
        except ValueError as error:
            rejection = str(error)
    try:
        placed = _place_leaf(context, cluster_id, finalize_tracks, compact_cell_pitch=False)
    except ValueError as error:
        if "cannot isolate physical endpoint" not in str(error):
            raise
        raise PlacementError(f"leaf {cluster_id} exhausted the available contact faces: {error}") from error
    if rejection is not None:
        placed.packing["uniform_cell_pitch_reason"] = rejection
    return placed


def _fold_row(context, cluster_id, finalize_tracks, baseline, *, storage):
    """Try shorter bodies and a pin-aware walk on congested gate rows."""
    from .local_router import frontier_order

    physical = baseline.modules[("leaf", cluster_id)].physical
    kinds = {normalize_cell_type(kind) for kind in physical.cell_types.values()}
    storage = storage and "DFF" in kinds
    data = bool((kinds & FOLDED_TEMPLATES.keys()) - {"DFF"})
    if not (data or storage):
        if getattr(context, "native_layout", False):
            return _face_leaf(context, cluster_id, finalize_tracks, baseline)
        return baseline
    order = sorted(physical.cell_origins, key=lambda name: physical.cell_origins[name].x)
    gap = bool(baseline.packing.get("gate_gap"))
    trials = [(order, True, False)]
    if baseline.packing.get("wider_apron"):
        trials.append((order, True, True))
    # Deflected escape columns can leave a short feedback bank with
    # no legal approach on one side. Reverse its walk before widening.
    if not physical.packed_cells and len(order) > 1:
        trials.append((order[::-1], True, False))
    # A wide shared bus can block a one-column turn. With a shorter
    # body two-column spacing can still beat the original total width.
    if data and 32 <= len(order) <= 64 and baseline.bounds.size.z >= 48:
        shorter = replace(physical, packed_cells=True, folded_gates=True, folded_registers=storage)
        walk = frontier_order(shorter, order)
        if gap and walk != order:
            trials.append((walk, True, False))
        if not gap:
            trials.extend(((walk, False, True), (walk[::-1], True, True)))
            # On a deep row, try returning to the near side without
            # reserving the extra six-block landing strip.
            if baseline.bounds.size.z >= 96:
                trials.append((walk[::-1], False, False))
    best = baseline
    for sequence, tight, wide in trials:
        trial = _dense_leaf(context, cluster_id, finalize_tracks, baseline, packed=True,
                            cell_order=sequence, single_gap=tight, wider_apron=wide,
                            folded_gates=data, folded_registers=storage)
        if trial is baseline or trial.bounds.size.z > baseline.bounds.size.z:
            continue
        if best is not baseline and (trial.unique_blocks >= best.unique_blocks or
                trial.packing["occupied_chunks"] > best.packing["occupied_chunks"]):
            continue
        reversed_row = sequence != order and sequence == order[::-1]
        trial.packing.update(wider_apron=wide, reversed_row=reversed_row,
                             frontier_order=(sequence != order and not reversed_row)
                             or baseline.packing.get("frontier_order", False),
                             reordered=sequence != order or baseline.packing.get("reordered", False))
        best = trial
    if getattr(context, "native_layout", False):
        return _face_leaf(context, cluster_id, finalize_tracks, best, data=data, storage=storage)
    return best


def _face_leaf(context, cluster_id, finalize_tracks, baseline, *, data=False, storage=False):
    """Keep a pin permutation only after comparing actual data and clock wiring."""
    tile = baseline.modules["leaf", cluster_id]
    original = tile.physical
    if len(original.cell_types) < 2:
        return baseline
    order = sorted(original.cell_origins, key=lambda n: original.cell_origins[n].x)
    from .face_layout import chain_order
    best = baseline
    for walk in dict.fromkeys((tuple(order), chain_order(original, order))):
        trial = _dense_leaf(context, cluster_id, finalize_tracks, best, packed=True,
                            cell_order=walk, single_gap=True,
                            wider_apron=baseline.packing.get("wider_apron", False),
                            folded_gates=data or original.folded_gates,
                            folded_registers=storage or original.folded_registers, orient=True)
        if trial is best:
            continue
        trial.packing.update({**best.packing, **trial.packing}, oriented_cells=len(
            trial.modules["leaf", cluster_id].physical.cell_poses))
        best = trial
    if storage and getattr(context, "native_layout", False):
        from .register_pair import pair_trials
        for mode in pair_trials(original, context.clock_signals):
            trial = _dense_leaf(context, cluster_id, finalize_tracks, best, packed=True,
                                cell_order=order, single_gap=True, folded_gates=True,
                                folded_registers=True, register_pairs=mode)
            if trial is not best:
                poses = trial.modules["leaf", cluster_id].physical.cell_poses
                trial.packing.update(register_pairs=sum(v.startswith("return") for v in poses.values()),
                                     register_pair_mode=mode)
                best = trial
                if mode == "feedback":
                    break
    best = _bridge_leaf(context, cluster_id, finalize_tracks, best)
    return _face_registers(context, cluster_id, finalize_tracks, best) if storage else best


def _face_registers(context, cluster_id, finalize_tracks, baseline):
    """Connect a repeated operation above its scalar registers, including the clock."""
    from .register_rows import facing_row

    key = "leaf", cluster_id
    prior = baseline.modules[key].physical
    try:
        tile = facing_row(prior, context.clock_signals)
        if tile is None:
            return baseline
        tile, padding, bounds, blocks = _finish_leaf(context, cluster_id, finalize_tracks, tile, True)
    except ValueError:
        return baseline
    if bounds.max.y > context.maximum_y:
        return baseline
    contacts = tile.physical.input_ports | tile.physical.output_ports
    terminals = {name:contacts[name][0] for name in baseline.terminals}
    ports = {entity:contacts[f"entity{entity}"][0] for entity in baseline.ports}
    packing = dict(north_gates=len(tile.physical.cell_poses))
    if padding:
        packing["clock_padding_blocks"] = padding
    trial = PlacedCluster(cluster_id, bounds, (), {key:tile}, terminals, ports, blocks, packing=packing)
    return _accept_leaf(baseline, trial, key, packed=True, single_gap=False, vertical=True)


def _bridge_leaf(context, cluster_id, finalize_tracks, baseline):
    """Reroute a full row around nearby shared buses before the parent comparison."""
    from .leaf_bridges import rewire
    key = "leaf", cluster_id
    for keep in (False, True):
        try:
            result = rewire(baseline.modules[key], context.clock_signals, keep_prefixes=keep)
            if result is None:
                return baseline
            tile, count = result
            tile, padding, bounds, blocks = _finish_leaf(context, cluster_id, finalize_tracks, tile, True)
        except ValueError:
            continue
        if bounds.size == baseline.bounds.size:
            # No smaller envelope for the enclosing layout. Shorten these
            # wires after clock matching, leaving neighboring branches fixed.
            return baseline
        packing = dict(baseline.packing, raised_buses=count)
        packing.pop("clock_padding_blocks", None)
        if padding:
            packing["clock_padding_blocks"] = padding
        # _refit supplies a fresh egress wrapper after the local trial.
        trial = PlacedCluster(cluster_id, bounds, (), {key:tile}, baseline.terminals.copy(),
                              baseline.ports.copy(), blocks, packing=packing)
        if _accept_leaf(baseline, trial, key, packed=True, single_gap=True) is trial:
            if not baseline.packing.get("gate_gap"):
                trial.packing.pop("gate_gap", None)
            return trial
    return baseline


def _pack_gate_row(context, cluster_id, finalize_tracks, normal):
    """Try tightly spaced cells even if the first regular stair was blocked."""
    if not getattr(context,"dense_logic",False) or not context.clusters[cluster_id]["cell_ids"]:
        return normal
    from .local_router import data_order
    packed = _dense_leaf(context, cluster_id, finalize_tracks, normal, packed=True)
    physical = packed.modules[("leaf", cluster_id)].physical
    order = sorted(physical.cell_origins, key=lambda n: physical.cell_origins[n].x)
    trial = data_order(replace(physical, packed_cells=True), order)
    if trial != order:
        # Compare both walks with the same routed reference. A single
        # misplaced chunk boundary in the unshifted leaf should not veto
        # a shorter row before its stack can translate it.
        alternative = _dense_leaf(context, cluster_id, finalize_tracks, normal,
                                  packed=True, cell_order=trial)
        if packed is normal:
            packed = alternative
        elif alternative is not normal:
            def cost(node):
                size = node.bounds.size
                chunks = node.packing["occupied_chunks"]
                return chunks*size.x*size.z, chunks, node.unique_blocks
            packed = min((packed, alternative), key=cost)
    # Opposite-handed stairs can fit where neither forward walk could.
    if not packed.modules[("leaf",cluster_id)].physical.packed_cells and order[::-1] != trial:
        packed = _dense_leaf(context, cluster_id, finalize_tracks, packed,
                             packed=True, cell_order=order[::-1])
    # Keep the winning walk fixed. Try closing only one column between
    # neighboring bodies, with the existing row as a complete fallback.
    physical = packed.modules[("leaf", cluster_id)].physical
    if len(physical.cell_origins) < 2:
        return packed
    order = sorted(physical.cell_origins, key=lambda name: physical.cell_origins[name].x)
    compact = _dense_leaf(context, cluster_id, finalize_tracks, packed,
                          packed=True, cell_order=order, single_gap=True)
    if not 32 <= len(order) <= 64:
        return compact
    from .local_router import frontier_order

    # Crowded gate and port stairs can meet partway across a twenty-block
    # apron. Give them one extra six-block lane in a tightly packed row.
    # Compare against the best fully routed leaf; a wider total envelope,
    # slower maximum or larger sum of delays still rejects the trial.
    physical = compact.modules[("leaf", cluster_id)].physical
    orders = []
    if compact.bounds.size.z >= 60:
        walk = frontier_order(replace(physical, packed_cells=True), order)
        orders.extend((walk, walk[::-1]))
    if not compact.packing.get("gate_gap") and order not in orders:
        orders.append(order)
    winner = compact
    for walk in orders:
        candidate = _dense_leaf(context, cluster_id, finalize_tracks, compact, packed=True,
                                cell_order=walk, single_gap=True, wider_apron=True)
        if candidate is compact:
            continue
        # A move with many parent contacts needs enough local savings to
        # pay for displacing them. A standalone gate row has no parent.
        if compact.terminals and 100 * candidate.unique_blocks > 95 * compact.unique_blocks:
            continue
        if winner is not compact and candidate.packing["occupied_chunks"] > winner.packing["occupied_chunks"]:
            continue
        if candidate.unique_blocks < winner.unique_blocks:
            winner = candidate
            winner.packing.update(wider_apron=True, frontier_order=walk != order,
                                  reordered=walk != order or compact.packing.get("reordered", False))
    return winner


def _dense_leaf(context: _Context, cluster_id: int, finalize_tracks,
                baseline: PlacedCluster, *, packed=False, cell_order=None,
                single_gap=False, wider_apron=False, folded_gates=False, folded_registers=False,
                orient=False, register_pairs=False) -> PlacedCluster:
    """Bound both longest and total directed delay on a smaller gate row."""
    key = ("leaf", cluster_id)
    old = baseline.modules[key]
    if not old.physical.nets:
        return baseline
    try:
        trial = _place_leaf(context, cluster_id, finalize_tracks, compact_cell_pitch=True,
                           group_port_nets=getattr(context, "group_port_nets", False),
                           low_profile=True, dense_leaf=True, packed_cells=packed,
                           cell_order=cell_order, single_gap=single_gap, wider_apron=wider_apron,
                           folded_gates=folded_gates, folded_registers=folded_registers, orient=orient,
                           register_pairs=register_pairs)
    except ValueError:
        return baseline
    return _accept_leaf(baseline, trial, key, packed=packed, single_gap=single_gap, cell_order=cell_order)


def _accept_leaf(baseline, trial, key, *, packed, single_gap, cell_order=None, vertical=False):
    from ..placement_footprint import ChunkFootprint
    from .route_timing import delay_reader
    old = baseline.modules[key]
    a, b = baseline.bounds.size, trial.bounds.size
    if any(p.z != trial.bounds.max.z for pins in (trial.terminals, trial.ports) for p in pins.values()):
        return baseline
    # A tighter X pitch can afford a deeper stair corridor if both
    # projected area and actual occupied chunks stay within the old cost.
    if (b.x > a.x or (b.y > a.y and not vertical) or b.x*b.z > a.x*a.z or ((not packed or single_gap) and b.z > a.z)
            or trial.unique_blocks >= baseline.unique_blocks):
        return baseline
    new = trial.modules[key]
    footprints = []
    for tile in (old, new):
        fp = ChunkFootprint()
        fp.add_tile(tile)
        footprints.append(fp.report()["occupied_horizontal_chunks"])
    # A stacked child is translated before its actual chunk phase is
    # known. Its fully wired enclosing group still has to beat the old one.
    if footprints[1] > footprints[0] and not (vertical and baseline.terminals):
        return baseline
    before, after = delay_reader(old), delay_reader(new)
    old_max = new_max = added_ticks = 0
    for original, candidate in zip(old.physical.nets, new.physical.nets, strict=True):
        for first, last in zip(before(original), after(candidate), strict=True):
            if (first.bit, first.source.name, first.source.pin, first.sink.name, first.sink.pin) != (
                    last.bit, last.source.name, last.source.pin, last.sink.name, last.sink.pin):
                raise PlacementError("dense leaf changed a signal endpoint")
            old_max = max(old_max, first.ticks)
            new_max = max(new_max, last.ticks)
            added_ticks += last.ticks - first.ticks
    # A shorter trunk can redistribute delay among its taps. The whole
    # component must still meet setup and hold after all clocks are matched.
    if new_max > old_max or added_ticks > 0:
        return baseline
    trial.packing.update(low_profile=True, dense_leaf=True, packed_cells=packed,
                         reordered=baseline.packing.get("reordered", False) if single_gap else cell_order is not None,
                         previous_blocks=baseline.unique_blocks,
                         previous_chunks=footprints[0], occupied_chunks=footprints[1])
    if single_gap:
        trial.packing["gate_gap"] = 1
    return trial


def _place_leaf(context: _Context, cluster_id: int, finalize_tracks, *, compact_cell_pitch: bool,
                group_port_nets: bool = False, low_profile: bool = False,
                dense_leaf: bool = False, packed_cells: bool = False, cell_order=None,
                single_gap=False, wider_apron=False, folded_gates=False, folded_registers=False,
                orient=False, register_pairs=False, contact_clearance=None) -> PlacedCluster:
    cluster = context.clusters[cluster_id]
    if cluster["children"]:
        raise PlacementError("a native leaf cannot own child clusters")
    origin = Vec3(0, context.minimum_y, 0)
    owned = set(cluster["cell_ids"]) | set(cluster["port_ids"])
    cells = {entity: context.entities[entity] for entity in cluster["cell_ids"]}
    origins = {entity["name"]: origin.offset(32 + 32 * index)
               for index, entity in enumerate(cells.values())}
    kinds = {entity["name"]: entity["cell_type"] for entity in cells.values()}
    inputs, outputs, slots, original_ports = {}, {}, {}, {}

    def port(name: str, direction: str) -> Endpoint:
        if name not in slots:
            slots[name] = origin.offset(4 * len(slots), 1, 1000)
            (inputs if direction == "input" else outputs)[name] = (slots[name],)
        return Endpoint(f"port:{name}[0]", name, slots[name], direction == "input")

    for entity_id in cluster["port_ids"]:
        entity = context.entities[entity_id]
        name = f"entity{entity_id}"
        port(name, entity["direction"])
        original_ports[entity_id] = name

    def native(record, source):
        entity = context.entities[record["entity"]]
        if entity["kind"] == "port":
            return port(f"entity{entity['id']}", entity["direction"])
        if record["index"] != 0:
            raise PlacementError("expanded native cell pins must be scalar")
        kind = entity["cell_type"]
        folded = folded_registers if normalize_cell_type(kind) == "DFF" else folded_gates
        offset = template_for(kind, narrow=low_profile, packed=packed_cells, folded=folded).pins[record["pin"]]
        return Endpoint(entity["name"], record["pin"],
                        _translate(origins[entity["name"]], offset), source)

    nets = []
    boundary_names = set()
    for signal in context.signals_by_leaf[cluster_id]:
        local_source = signal["source"]["entity"] in owned
        local_sinks = [sink for sink in signal["sinks"] if sink["entity"] in owned]
        if not local_source and not local_sinks:
            continue
        source = native(signal["source"], True) if local_source else None
        sinks = [native(sink, False) for sink in local_sinks]
        entering = [link for link in signal["boundary_links"] if link["sink"]["cluster"] == cluster_id]
        leaving = [link for link in signal["boundary_links"] if link["source"]["cluster"] == cluster_id]
        if not local_source:
            if len(entering) != 1:
                raise PlacementError("native input is missing its unique directed boundary")
            name = entering[0]["sink"]["terminal_id"]
            source = port(name, "input")
            boundary_names.add(name)
        for link in leaving:
            if not local_source:
                raise PlacementError("a native leaf cannot silently replace an internal router")
            name = link["source"]["terminal_id"]
            sinks.append(port(name, "output"))
            boundary_names.add(name)
        if sinks:
            nets.append(RoutedNet(signal["bit"], source, tuple(sinks), 0))
    constants, north_constants = [], []
    for constant in context.constants_by_leaf[cluster_id]:
        if constant["value"] not in ("0", "1"):
            raise PlacementError("unknown constants cannot be silently grounded")
        if constant["value"] == "1":
            endpoint = native(constant["endpoint"], False)
            constants.append(endpoint.pos)
            if endpoint.name.startswith("port:"):
                north_constants.append(endpoint.pos)
    physical = PhysicalNetlist(f"leaf-{cluster_id}", origin, origins, kinds, inputs, outputs,
        tuple(nets), tuple(constants), minimum_build_y=context.minimum_y,
        north_constant_high=tuple(north_constants), narrow_gates=low_profile, narrow_registers=low_profile,
        narrow_drivers=low_profile, packed_cells=packed_cells,
        folded_gates=folded_gates, folded_registers=folded_registers)
    if orient:
        from .face_layout import orient_row
        physical = orient_row(physical, cell_order, gap=1 if single_gap else 2,
                              clock_bits=context.clock_signals)
        if not physical.cell_poses:
            raise PlacementError("no shorter pin arrangement for this row")
    if nets or compact_cell_pitch:
        options = dict(max_cells=context.plan["budgets"]["native_cells_per_leaf"],
                       compact_cell_pitch=compact_cell_pitch, group_port_nets=group_port_nets,
                       low_profile=low_profile, dense_leaf=dense_leaf, cell_order=cell_order,
                       clock_bits=getattr(context, "clock_signals", ()), single_gap=single_gap,
                       register_pairs=register_pairs,
                       # Keep the wider landings for busier parent crossings.
                       # Sparse faces predominantly extend straight out.
                       compact_contacts=single_gap and (not boundary_names if wider_apron else len(boundary_names) <= 8))
        tile = None
        if contact_clearance is not None:
            tile = compact_tile(physical, **options, front_clearance=contact_clearance)
        elif wider_apron:
            tile = compact_tile(physical, **options, front_clearance=26)
        elif dense_leaf and (single_gap or any(not template_for(kind).edge_triggered for kind in kinds.values())):
            try:
                # Two opposing six-block leads and one empty block on
                # each side. Wider crossings retain their original row.
                short = compact_tile(physical, **options, front_clearance=14)
                if all(e.escape_z <= origin.z+14 for e in short.escapes.values()):
                    tile = short
            except ValueError:
                pass
        if tile is None:
            try:
                tile = compact_tile(physical, **options)
            except ValueError as error:
                if not packed_cells or cell_order is not None or "cannot isolate physical endpoint" not in str(error):
                    raise
                # Leave additional landing rows for the opposing input
                # stairs without spreading the entire gate row apart.
                try:
                    tile = compact_tile(physical, **options, front_clearance=26)
                except ValueError:
                    tile = compact_tile(physical, **options, front_clearance=38)
            # A crowded array can push a stair past the intended face.
            # Measure its last landing before giving it to the next tier.
            if packed_cells and tile.escapes:
                front = max((p.z for bank in (tile.physical.input_ports, tile.physical.output_ports)
                             for pins in bank.values() for p in pins), default=None)
                last = max(e.escape_z for e in tile.escapes.values())
                if front is not None and last > front:
                    tile = compact_tile(physical, **options, front_clearance=last+4-origin.z)
    else:
        # An unused original port or a cell driven exclusively by constants is
        # still physical hardware. It must not disappear merely for lacking a net.
        moved = {point: origin.offset(4 * index, 1, 48)
                 for index, point in enumerate(slots.values())}
        physical = replace(physical, cell_stride=32 if cells else physical.cell_stride,
            input_ports={name: tuple(moved[point] for point in pins) for name, pins in inputs.items()},
            output_ports={name: tuple(moved[point] for point in pins) for name, pins in outputs.items()},
            constant_high=tuple(moved.get(point, point) for point in physical.constant_high),
            north_constant_high=tuple(moved[point] for point in physical.north_constant_high))
        tile = LocalTile(physical, {}, {}, 0, origin.y + 15, origin.y + 19)
    tile, padding, bounds, unique_blocks = _finish_leaf(context, cluster_id, finalize_tracks, tile, dense_leaf)
    terminals = {name: pins[0] for ports in (tile.physical.input_ports, tile.physical.output_ports)
                 for name, pins in ports.items() if name in boundary_names}
    ports = {entity: (tile.physical.input_ports | tile.physical.output_ports)[name][0]
             for entity, name in original_ports.items()}
    # The enclosing level is only allowed to approach the south face.
    # A far escape on a lower gate can bury the chosen terminal strip
    # even when its own local paths were individually legal.
    taps = (*terminals.values(), *ports.values())
    if (getattr(context,"low_profile",False) and taps
            and any(p.z!=bounds.max.z for p in taps)):
        if contact_clearance is not None:
            raise PlacementError("gate contact strip remains behind a rising wire")
        nearest = max(16, bounds.max.z-origin.z+4)
        for gap in dict.fromkeys((nearest,nearest+12,2*nearest)):
            try:
                return _place_leaf(context,cluster_id,finalize_tracks,compact_cell_pitch=compact_cell_pitch,
                    group_port_nets=group_port_nets,low_profile=low_profile,dense_leaf=dense_leaf,
                    packed_cells=packed_cells,cell_order=cell_order,single_gap=single_gap,
                    wider_apron=wider_apron,folded_gates=folded_gates,folded_registers=folded_registers,
                    orient=orient,register_pairs=register_pairs,contact_clearance=gap)
            except ValueError:
                continue
        raise PlacementError("no unobstructed gate contact strip after measuring the stair bank")
    return PlacedCluster(cluster_id, bounds, (), {("leaf", cluster_id): tile},
                         terminals, ports, unique_blocks,
                         packing={"clock_padding_blocks": padding} if padding else {})


def _finish_leaf(context, cluster_id, finalize_tracks, tile, dense_leaf):
    if finalize_tracks is not None:
        finalize_tracks((tile,))
    padding = 0
    if getattr(context, "compact_routes", False):
        while True:
            saved = (dict(tile.overrides), deepcopy(tile.clock_delays), deepcopy(tile._balanced_positions))
            try:
                tile.balance_clock_routes()
                break
            except ValueError as error:
                tile.overrides, tile.clock_delays, tile._balanced_positions = saved
                if "private branch capacity" not in str(error) or padding >= 512:
                    raise PlacementError(f"leaf {cluster_id}, real clock reservation: {error}") from error
                if dense_leaf:
                    from .local_router import ClockCapacityError
                    from .shell_clock import _move_track

                    if not isinstance(error, ClockCapacityError):
                        raise
                    # A shortfall on one clock need not stretch every data
                    # branch. Move just that trunk to a free row and repeat
                    # matching on the actual, newly routed repeater positions.
                    net = next(net for net in tile.physical.nets if net.bit == error.bit)
                    old_row = tile.track_base_z + 4 * tile.tracks[net.bit]
                    _move_track(tile, net, error.remaining_delay)
                    padding += old_row - (tile.track_base_z + 4 * tile.tracks[net.bit])
                    if padding > 512:
                        raise PlacementError(f"leaf {cluster_id} exhausted its clock reserve") from error
                    continue
                # Extend the complete track group before literal geometry is
                # emitted. Padding is real wire and support, never virtual delay.
                tile.track_base_z -= 32
                padding += 32
    if dense_leaf:
        from .internal_routes import pack_bank
        tile, = pack_bank((tile,),context.clock_signals)
    bounds, unique_blocks = _leaf_literal_summary(tile)
    return tile, padding, bounds, unique_blocks


def _pack_children(children: tuple[PlacedCluster, ...], *, minimum_y: int,
                   maximum_y: int, vertical_gap: int = 4, horizontal_gap: int = 16,
                   horizontal_layout: str = "compact", align_south: bool = False,
                   row_gap: int | None = None):
    """Pack every safe vertical grouping, then choose its compact horizontal grid.

    The planner caps child arity, so exhaustive grouping is small. Using actual
    heights avoids wasting the space above short interface-only children.
    """
    if not children:
        raise PlacementError("parent placement needs children")
    if horizontal_layout not in ("compact", "row", "two-rows"):
        raise PlacementError("unknown horizontal child-packing layout")
    capacity = maximum_y - minimum_y + 1
    if any(child.bounds.size.y > capacity for child in children):
        raise PlacementError("child and reserved ancestor routes cannot fit above grass within build height")
    if len(children) > 8:
        raise PlacementError("exhaustive physical packing requires a bounded child arity of at most eight")
    groups = []

    def partition(index, current):
        if index == len(children):
            groups.append(tuple(tuple(stack) for stack in current))
            return
        height = children[index].bounds.size.y
        for stack in current:
            used = sum(children[item].bounds.size.y for item in stack) + vertical_gap * len(stack)
            if used + height <= capacity:
                stack.append(index)
                partition(index + 1, current)
                stack.pop()
        current.append([index])
        partition(index + 1, current)
        current.pop()

    partition(0, [])
    choices = []
    for stacks in groups:
        widths = [max(children[index].bounds.size.x for index in stack) for stack in stacks]
        depths = [max(children[index].bounds.size.z for index in stack) for stack in stacks]
        # The small fixed-arity grids are deterministic; no stochastic floorplan
        # can silently drop a child or claim a vertical tier that does not fit.
        for columns in range(1, len(stacks) + 1):
            if horizontal_layout == "row" and columns != len(stacks):
                continue
            rows = (len(stacks) + columns - 1) // columns
            if horizontal_layout == "two-rows" and rows != 2:
                continue
            column_widths = [max(widths[index] for index in range(column, len(stacks), columns))
                             for column in range(columns)]
            row_depths = [max(depths[row * columns:min(len(stacks), (row + 1) * columns)])
                          for row in range(rows)]
            x_offsets, z_offsets = [0], [0]
            for width in column_widths[:-1]:
                x_offsets.append(x_offsets[-1] + ((width + horizontal_gap + 15) // 16) * 16)
            for depth in row_depths[:-1]:
                z_offsets.append(z_offsets[-1] + ((depth + (horizontal_gap if row_gap is None else row_gap) + 15) // 16) * 16)
            width, depth = x_offsets[-1] + column_widths[-1], z_offsets[-1] + row_depths[-1]
            choices.append(((width * depth, max(width, depth), width + depth, len(stacks), stacks, columns),
                            stacks, columns, x_offsets, z_offsets))
    if not choices:
        raise PlacementError("requested horizontal rows cannot contain the complete child groups")
    _, stacks, columns, x_offsets, z_offsets = min(choices, key=lambda item: item[0])
    result = []
    for stack_index, stack in enumerate(stacks):
        y = minimum_y
        for index in stack:
            child = children[index]
            base = Vec3(x_offsets[stack_index % columns], y, z_offsets[stack_index // columns])
            if align_south:
                row = stack_index // columns
                depth = max(children[item].bounds.size.z for group in stacks[row * columns:(row + 1) * columns]
                            for item in group)
                base = base.offset(dz=depth - child.bounds.size.z)
            result.append(child.translated(Vec3(base.x - child.bounds.min.x,
                base.y - child.bounds.min.y, base.z - child.bounds.min.z)))
            y += child.bounds.size.y + vertical_gap
    for first, second in combinations(result, 2):
        if first.bounds.intersects(second.bounds):
            raise PlacementError("packed child envelopes overlap")
    packing = {"vertical_tiers": max(map(len, stacks)), "horizontal_stacks": len(stacks),
        "horizontal_columns": columns, "horizontal_layout": horizontal_layout,
        "child_heights": [child.bounds.size.y for child in children],
        "stacked_child_ids": [[children[index].cluster_id for index in stack] for stack in stacks],
        "reserved_maximum_child_y": maximum_y, "vertical_gap": vertical_gap}
    if align_south:
        packing["south_aligned"] = True
    if row_gap is not None:
        packing["row_gap"] = row_gap
    return tuple(result), packing


def _parent_with_shorter_south_row(context, cluster_id, children, maximum_y, *, fallback):
    """Opt in to one checked row attempt before the captured facade._parent.

    Compare only the current unstackable wide pair's child envelopes. A shorter
    width-plus-depth does not prove routing, block-count or timing savings.
    The original parent retains every layout and clock-padding fallback.
    """
    if (not context.compact_routes or len(children) != 2
            or context.prefix_options(cluster_id).get("prefix_banks", 1) > 1
            or (context.front_io_row and cluster_id == context.plan["root_cluster"])):
        return fallback(context, cluster_id, children, maximum_y)
    sizes = [child.bounds.size for child in children]
    limit = maximum_y - context.route_height(cluster_id)
    capacity = limit - context.minimum_y + 1
    # The existing preferred wide-child courtyard uses these gaps. Do not
    # change vertical grouping or score a second translated placement tree.
    if (max(size.x for size in sizes) < 1024
            or any(size.y > capacity for size in sizes)
            or sum(size.y for size in sizes) + 384 <= capacity):
        return fallback(context, cluster_id, children, maximum_y)
    row_width = ((sizes[0].x + 16 + 15) // 16) * 16 + sizes[1].x
    row_depth = max(size.z for size in sizes)
    two_row_width = max(size.x for size in sizes)
    two_row_depth = ((sizes[0].z + 192 + 15) // 16) * 16 + sizes[1].z
    if row_width + row_depth >= two_row_width + two_row_depth:
        return fallback(context, cluster_id, children, maximum_y)

    from . import bounded_facade
    from .local_router import ClockCapacityError

    packed = packing = candidate = None
    try:
        packed, packing = _pack_children(children, minimum_y=context.minimum_y,
            maximum_y=limit, vertical_gap=384, horizontal_gap=16,
            horizontal_layout="row", align_south=True)
        packing["horizontal_gap"] = 16
        candidate = bounded_facade._connect_parent(context, cluster_id, packed,
            maximum_y, packing, clock_padding=0)
        bounded_facade._match_subtree(context, candidate)
        candidate.packing["rejected_layouts"] = []
        candidate.packing["shorter_south_row"] = {
            "row_width_plus_depth": row_width + row_depth,
            "two_row_width_plus_depth": two_row_width + two_row_depth,
            "comparison_scope": "child envelopes, not native block count"}
        return candidate
    except (PlacementError, ClockCapacityError):
        pass
    # Leave the exception scope, including its traceback, and release all row
    # clones before the original parent constructs any alternative geometry.
    packed = packing = candidate = None
    return fallback(context, cluster_id, children, maximum_y)


def _parent(context: _Context, cluster_id: int, children: tuple[PlacedCluster, ...],
            maximum_y: int) -> PlacedCluster:
    height = context.route_height(cluster_id)
    attempts, seen = [], set()
    banked = context.prefix_options(cluster_id).get("prefix_banks", 1) > 1
    for layout in (("row",) if banked else ("compact", "row")):
        packed, packing = _pack_children(children, minimum_y=context.minimum_y,
            maximum_y=maximum_y - height, horizontal_layout=layout,
            align_south=banked, vertical_gap=384 if banked else 4)
        signature = tuple((child.cluster_id, child.bounds) for child in packed)
        if signature in seen:
            continue
        seen.add(signature)
        for compact_prefixes in ((True, False) if context.compact_routes else (False,)):
            try:
                placed = _connect_parent(context, cluster_id, packed, maximum_y, packing, compact_prefixes=compact_prefixes)
                placed.packing["rejected_layouts"] = attempts
                return placed
            except PlacementError as error:
                attempts.append({"horizontal_layout": layout, "error": str(error)})
    raise PlacementError(f"cluster {cluster_id} has no routed child packing: {attempts}")


def _connect_parent(context: _Context, cluster_id: int, children: tuple[PlacedCluster, ...],
                    maximum_y: int, packing: dict, *, compact_prefixes=False) -> PlacedCluster:
    child_by_id = {child.cluster_id: child for child in children}
    boxes = [child.bounds for child in children]
    roof = max(box.max.y for box in boxes)
    own_links = context.links_by_cluster[cluster_id]
    external = []
    for link in own_links:
        own, other = (("source", "sink") if link["source"]["cluster"] == cluster_id else ("sink", "source"))
        if link[other]["cluster"] not in child_by_id:
            external.append((link, own))
    # Reserve actual bounded interface space. Every root contact remains on the
    # outer south face, permitting a higher parent to use its opposite face.
    front_z = max(box.max.z for box in boxes) + 6 * (len(external) + len(children) + 1) + 16
    if context.prefix_options(cluster_id).get("prefix_banks", 1) > 1:
        front_z = max(front_z, max(box.max.z for box in boxes)
            + 6 * sum(context.prefix_parents[cluster_id]["terminal_counts"]) + 64)
    if compact_prefixes:
        front = max(box.max.z for box in boxes)
        if all(box.min.y == context.minimum_y and box.max.z == front for box in boxes):
            front_z = min(front_z, front + max(32, 2 * (roof - context.minimum_y) + 32))
    external_points = {}
    for index, (link, end) in enumerate(external):
        external_points[link[end]["terminal_id"]] = Vec3(8 * index, context.minimum_y + 1, front_z)
    modules, parent_states, own_terminals, shared = {}, {}, {}, {}
    child_terminals = {name: point for child in children for name, point in child.terminals.items()}
    physical_domains = []
    access, endpoint_bounds = {}, {}

    for domain in context.domains[cluster_id]:
        inputs, outputs, nets = {}, {}, []

        def endpoint(link, end, source):
            own = link[end]
            other_end = "sink" if end == "source" else "source"
            other = link[other_end]
            name = own["terminal_id"]
            if other["cluster"] in child_by_id:
                point = child_terminals[other["terminal_id"]]
                access[point] = ("south",)
                endpoint_bounds[point] = child_by_id[other["cluster"]].bounds
                shared[link["id"]] = {"position": point, "bit": link["bit"],
                    "source_terminal": link["source"]["terminal_id"],
                    "sink_terminal": link["sink"]["terminal_id"],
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
            links = [context.links[link["id"]] for link in signal["boundary_links"]]
            incoming = [link for link in links if link["sink"]["domain"] == domain["id"]]
            outgoing = [link for link in links if link["source"]["domain"] == domain["id"]]
            if len(incoming) != 1 or not outgoing:
                raise PlacementError("domain segment lost its directed source or sinks")
            source = endpoint(incoming[0], "sink", True)
            sinks = tuple(endpoint(link, "source", False) for link in outgoing)
            nets.append(RoutedNet(signal["bit"], source, sinks, 0))
        terminals = sum(1 + len(net.sinks) for net in nets)
        if terminals != domain["terminal_count"] or terminals > context.plan["budgets"]["routing_terminals_per_domain"]:
            raise PlacementError("domain exceeds or differs from its exact planned terminal budget")
        physical = PhysicalNetlist(f"domain-{domain['id']}", Vec3(0, context.minimum_y, front_z),
            {}, {}, inputs, outputs, tuple(nets), (), minimum_build_y=context.minimum_y)
        physical_domains.append((domain["id"], physical))
    try:
        tiles = plan_bounded_domains([physical for _, physical in physical_domains],
            branch_y=roof + 14, trunk_y=roof + 18,
            obstacles=(block for _, physical in physical_domains
                       for block in physical._iter_local_placements("domain-native")),
            access=access, endpoint_bounds=endpoint_bounds, obstacle_bounds=boxes,
            max_domain_terminals=context.plan["budgets"]["routing_terminals_per_domain"],
            compact_prefixes=compact_prefixes, **context.prefix_options(cluster_id))
    except ValueError as error:
        raise PlacementError(f"cluster {cluster_id}, bounded parent escape prefixes: {error}") from error
    for (domain_id, _), tile in zip(physical_domains, tiles):
        states = _literal_states(tile.iter_placements())
        _check_domain_isolation(parent_states, states)
        for point, state in states.items():
            old = parent_states.setdefault(point, state)
            if old != state:
                raise PlacementError(f"parent routing domains collide at {point}")
        modules[("domain", domain_id)] = tile

    expected_shared = {record["position"]: DUST for record in shared.values()}
    expected_shared.update({point.offset(dy=-1): SUPPORT for point in tuple(expected_shared)})
    duplicates = 0
    for point, state in parent_states.items():
        if any(box.min.x <= point.x <= box.max.x and box.min.y <= point.y <= box.max.y
               and box.min.z <= point.z <= box.max.z for box in boxes):
            if expected_shared.get(point) != state:
                raise PlacementError(f"parent route intrudes into a child envelope at {point}")
            duplicates += 1
    bounds = _box([*(point for box in boxes for point in (box.min, box.max)), *parent_states])
    if bounds.min.y < context.minimum_y or bounds.max.y > maximum_y:
        raise PlacementError("connected hierarchy leaves the declared above-grass height envelope")
    terminals = {**child_terminals, **own_terminals}
    contacts = {name: record for child in children for name, record in child.shared_contacts.items()}
    contacts.update(shared)
    return PlacedCluster(cluster_id, bounds, children, modules, terminals,
        {entity: point for child in children for entity, point in child.ports.items()},
        sum(child.unique_blocks for child in children) + len(parent_states) - duplicates,
        contacts, packing)


def place_partition(graph: Graph, plan: dict, *, surface_y: int = -61,
                    maximum_y: int = 319, balance_clocks: bool = True, compact_routes: bool = False) -> PlacedCluster:
    """Generate a complete bounded hierarchy or fail without dropping hardware."""
    if not plan.get("summary", {}).get("all_signal_records_retained"):
        raise PlacementError("physical placement requires a complete per-signal plan")
    audit_plan(graph, plan)
    if not -64 <= surface_y < maximum_y <= 319:
        raise PlacementError("invalid above-grass world height limits")
    context = _Context(plan, surface_y, maximum_y)
    context.compact_routes = compact_routes

    def visit(cluster_id, limit):
        cluster = context.clusters[cluster_id]
        if not cluster["children"]:
            try:
                leaf = _leaf(context, cluster_id)
            except ValueError as error:
                raise PlacementError(f"native leaf {cluster_id}: {error}") from error
            if leaf.bounds.max.y > limit:
                raise PlacementError("native leaf and reserved ancestor routes exceed build height")
            return leaf
        child_limit = limit - context.route_height(cluster_id)
        children = tuple(visit(child, child_limit) for child in cluster["children"])
        return _parent(context, cluster_id, children, limit)

    placed = visit(plan["root_cluster"], maximum_y)
    audit_placement(graph, plan, placed)
    if balance_clocks:
        balance_partition_clocks(plan, placed)
    return placed


def balance_partition_clocks(plan: dict, placed: PlacedCluster, *, subtree: bool = False) -> dict:
    """Match every planned clock leaf through the directed physical hierarchy.

    Matching consumes real private-branch repeater positions. Insufficient delay
    capacity is an error, and matching remains planning data until real runtime
    verifies every transfer and the too-fast negative control.
    """
    return _balance_clock_modules(plan, placed.all_modules(), subtree=subtree)


def _balance_clock_modules(plan: dict, modules: Mapping, *, subtree: bool = False,
                           entities: Mapping | None = None) -> dict:
    saved = {key: (dict(tile.overrides), deepcopy(tile.clock_delays), deepcopy(tile._balanced_positions))
             for key, tile in modules.items()}
    try:
        return _balance_partition_clock_modules(plan, modules, subtree=subtree, entities=entities)
    except (ValueError, KeyError, StopIteration):
        for key, tile in modules.items():
            tile.overrides, tile.clock_delays, tile._balanced_positions = saved[key]
        raise


def _balance_partition_clocks(plan: dict, placed: PlacedCluster, *, subtree: bool = False) -> dict:
    return _balance_partition_clock_modules(plan, placed.all_modules(), subtree=subtree)


def _balance_partition_clock_modules(plan: dict, modules: Mapping, *, subtree: bool = False,
                                      entities: Mapping | None = None) -> dict:
    if entities is None:
        entities = {entity["id"]: entity for entity in plan["entities"]}
    reports = {}
    for signal in plan["signals"]:
        clock_sinks = [sink for sink in signal["sinks"] if sink["pin"] == "C"
            and entities[sink["entity"]]["kind"] == "cell"
            and template_for(entities[sink["entity"]]["cell_type"]).edge_triggered
            and (not subtree or ("leaf", plan["entity_leaf"][sink["entity"]]) in modules)]
        if not clock_sinks:
            continue
        bit = signal["bit"]
        links = {link["source"]["terminal_id"]: link for link in signal["boundary_links"]}
        key = lambda end: ("leaf", end["cluster"]) if end["domain"] is None else ("domain", end["domain"])
        completed, pending = {}, set()

        def tail(module_key):
            if module_key in completed:
                return completed[module_key]
            if module_key in pending:
                raise PlacementError("clock boundary routes form a cycle")
            pending.add(module_key)
            tile = modules[module_key]
            net = next(net for net in tile.physical.nets if net.bit == bit)
            tails = {}
            for sink in net.sinks:
                if sink.pin in links:
                    destination = key(links[sink.pin]["sink"])
                    if subtree and destination not in modules:
                        continue
                    delay = tail(destination)
                    if delay is not None:
                        tails[sink.pos] = delay
                elif sink.name in tile.physical.cell_types and sink.pin == "C" and template_for(tile.physical.cell_types[sink.name]).edge_triggered:
                    tails[sink.pos] = 0
            if tails:
                tile.balance_net(bit, tails)
                completed[module_key] = tile.clock_delays[bit]["balanced_repeater_delay"]
            else:
                completed[module_key] = None
            pending.remove(module_key)
            return completed[module_key]

        source_leaf = plan["entity_leaf"][signal["source"]["entity"]]
        source = ("leaf", source_leaf)
        if subtree and source not in modules:
            roots = {key(link["sink"]) for link in signal["boundary_links"]
                     if key(link["source"]) not in modules and key(link["sink"]) in modules}
            if len(roots) != 1:
                raise PlacementError("clock subtree has no unique real input boundary")
            source = roots.pop()
        total = tail(source)
        reports[bit] = {"balanced_repeater_delay": total, "clock_leaves": len(clock_sinks),
                        "visited_modules": len(completed), "runtime_verified": False}
    return reports


def audit_placement(graph: Graph, plan: dict, placed: PlacedCluster) -> dict:
    """Independently reconstruct every native endpoint and shared graph contact."""
    from functools import lru_cache

    audit_plan(graph, plan)
    modules = placed.all_modules()
    clusters = plan["clusters"]
    domains = defaultdict(set)
    for domain in plan["routing_domains"]:
        domains[domain["cluster_id"]].add(("domain", domain["id"]))
    visited = set()

    def hierarchy(cluster):
        if cluster.cluster_id in visited or cluster.cluster_id not in range(len(clusters)):
            raise PlacementError("physical hierarchy duplicated or invented a cluster")
        visited.add(cluster.cluster_id)
        expected = clusters[cluster.cluster_id]
        if sorted(child.cluster_id for child in cluster.children) != sorted(expected["children"]):
            raise PlacementError("physical hierarchy changed a complete child group")
        keys = domains[cluster.cluster_id] if expected["children"] else {("leaf", cluster.cluster_id)}
        if set(cluster.modules) != keys:
            raise PlacementError("physical hierarchy omitted or invented a leaf/domain module")
        for child in cluster.children:
            hierarchy(child)

    if placed.cluster_id != plan["root_cluster"]:
        raise PlacementError("physical hierarchy changed its planned root")
    hierarchy(placed)
    if len(visited) != len(clusters):
        raise PlacementError("physical hierarchy omitted a planned cluster")
    del visited, domains
    entities = graph.entities
    entity_leaf = plan["entity_leaf"]
    expected_cells = {entity["name"]: entity["cell_type"] for entity in entities if entity["kind"] == "cell"}
    if len(expected_cells) != graph.cell_count:
        raise PlacementError("native cell identities are not unique")
    total_nets = total_ports = 0
    for tile in modules.values():
        physical = tile.physical
        total_nets += len(physical.nets)
        total_ports += len(physical.input_ports) + len(physical.output_ports)
        if physical.cell_types.keys() != physical.cell_origins.keys():
            raise PlacementError("native cell types and origins have different inventories")
        if len(set(physical.cell_origins.values())) != len(physical.cell_origins):
            raise PlacementError("distinct native cells occupy one physical origin")
        for name, kind in physical.cell_types.items():
            if name not in expected_cells or expected_cells.pop(name) != kind:
                raise PlacementError("physical hierarchy changed or duplicated a native cell")
    if expected_cells:
        raise PlacementError("physical hierarchy changed the complete native cell inventory")
    del expected_cells

    def check_port(physical, incoming, name, point):
        ports = physical.input_ports if incoming else physical.output_ports
        if ports.get(name) != (point,):
            raise PlacementError("physical module changed its exact original/boundary port inventory")

    # audit_plan establishes a tree with unique directed terminal IDs. Each edge
    # exports just its child's end. Exact keyed membership plus cardinality
    # excludes extras without copying the entire terminal and port inventories.
    link_count = plan["summary"]["signal_tree_links"]
    if len(placed.terminals) != 2 * link_count:
        raise PlacementError("physical hierarchy changed the exact boundary-terminal inventory")
    if len(placed.shared_contacts) != link_count:
        raise PlacementError("physical hierarchy is missing a parent-child handoff")
    if len(placed.ports) != len(entities) - graph.cell_count:
        raise PlacementError("physical hierarchy changed an original top-level port bit")
    if total_ports != len(placed.ports) + link_count:
        raise PlacementError("physical module changed its exact original/boundary port inventory")
    for identity, entity in enumerate(entities):
        if entity["id"] != identity:
            raise PlacementError("original graph entity identities are not unique and consecutive")
        if entity["kind"] == "port":
            if identity not in placed.ports:
                raise PlacementError("physical hierarchy changed an original top-level port bit")
            physical = modules[("leaf", entity_leaf[identity])].physical
            check_port(physical, entity["direction"] == "input", f"entity{identity}", placed.ports[identity])

    def native(endpoint, source):
        entity = entities[endpoint.entity]
        if entity["kind"] == "port":
            name = f"entity{endpoint.entity}"
            return Endpoint(f"port:{name}[0]", name, placed.ports[endpoint.entity], source)
        physical = modules[("leaf", entity_leaf[endpoint.entity])].physical
        offset = physical.cell_template(entity["name"]).pins[endpoint.pin]
        return Endpoint(entity["name"], endpoint.pin,
                        _translate(physical.cell_origins[entity["name"]], offset), source)

    def boundary(end, source):
        name = end["terminal_id"]
        owner = f"port:{name}[0]" if end["domain"] is None else f"boundary:{name}"
        return Endpoint(owner, name, placed.terminals[name], source)

    def check_contact(link, bit):
        a, b = link["source"], link["sink"]
        if a["terminal_id"] not in placed.terminals or b["terminal_id"] not in placed.terminals:
            raise PlacementError("physical hierarchy changed the exact boundary-terminal inventory")
        point = placed.terminals[a["terminal_id"]]
        contact = placed.shared_contacts.get(link["id"])
        if contact is None:
            raise PlacementError("physical hierarchy is missing a parent-child handoff")
        if point != placed.terminals[b["terminal_id"]] or contact["position"] != point or contact["bit"] != bit:
            raise PlacementError("a boundary handoff moved or changed signal identity")
        if (contact["source_terminal"], contact["sink_terminal"]) != (a["terminal_id"], b["terminal_id"]):
            raise PlacementError("shared-contact metadata changed its directed terminal identities")
        child, parent = (a, b) if clusters[a["cluster"]]["parent"] == b["cluster"] else (b, a)
        if (contact["child_cluster"], contact["parent_cluster"]) != (child["cluster"], parent["cluster"]):
            raise PlacementError("shared contact changed its owning child/parent cluster")
        if (contact["child_access"], contact["parent_access"]) != ("north", "south"):
            raise PlacementError("a shared boundary lacks distinct internal and enclosing faces")
        for end in (a, b):
            key = ("leaf", end["cluster"]) if end["domain"] is None else ("domain", end["domain"])
            tile = modules[key]
            if end is child:
                check_port(tile.physical, end is b, end["terminal_id"], point)
            escape = tile.escapes.get(point)
            if (escape is None or escape.escape_x is not None or escape.wall_lead_z is not None
                    or (escape.escape_z < point.z) != (end is child)):
                raise PlacementError("actual boundary route uses the wrong shared-contact face")

    # Only cache references to existing routed nets for a bounded number of
    # modules. Cache eviction cannot affect which keys have to be checked.
    @lru_cache(maxsize=128)
    def actual_nets(key):
        nets = modules[key].physical.nets
        by_bit = {net.bit: net for net in nets}
        if len(by_bit) != len(nets):
            raise PlacementError("physical module repeats a local signal identifier")
        return by_bit

    def endpoint_key(endpoint):
        return endpoint.name, endpoint.pin, endpoint.pos, endpoint.is_source

    def check_net(key, bit, source, sinks):
        net = actual_nets(key).get(bit)
        if net is None:
            raise PlacementError("physical module dropped or invented a complete signal")
        if net.source != source or sorted(map(endpoint_key, net.sinks)) != sorted(map(endpoint_key, sinks)):
            raise PlacementError("physical module changed a native or boundary pin connection")

    def check_signal(record):
        bit = record["bit"]
        signal = graph.signals[bit]
        source_leaf = entity_leaf[signal.source.entity]
        local = defaultdict(list)
        for sink in signal.sinks:
            local[entity_leaf[sink.entity]].append(sink)
        local.setdefault(source_leaf, [])
        # Index the links once even when a global clock reaches every leaf.
        # Hold references for this bit only, expanding one module's pins at a time.
        incoming, outgoing = {}, defaultdict(list)
        for link in record["boundary_links"]:
            check_contact(link, bit)
            a, b = link["source"], link["sink"]
            if b["cluster"] in incoming:
                raise PlacementError("physical domain has no exact directed driver/sink inventory")
            incoming[b["cluster"]] = b
            outgoing[a["cluster"]].append(a)

        checked = 0
        for leaf, pins in local.items():
            source = native(signal.source, True) if leaf == source_leaf else boundary(incoming[leaf], True)
            sinks = [native(sink, False) for sink in pins]
            sinks.extend(boundary(end, False) for end in outgoing.get(leaf, ()))
            if sinks:
                check_net(("leaf", leaf), bit, source, sinks)
                checked += 1
        for cluster, domain, _, _ in record["domain_segments"]:
            if cluster not in incoming or cluster not in outgoing:
                raise PlacementError("physical domain has no exact directed driver/sink inventory")
            check_net(("domain", domain), bit, boundary(incoming[cluster], True),
                      (boundary(end, False) for end in outgoing[cluster]))
            checked += 1
        return checked

    # audit_plan guarantees one record per bit and one segment per traversed
    # internal cluster. Each distinct (module, bit) is thus checked once, so
    # the total also catches invented nets in modules with no expected signals.
    if sum(check_signal(record) for record in plan["signals"]) != total_nets:
        raise PlacementError("physical module dropped or invented a complete signal")
    actual_nets.cache_clear()

    expected_constants = defaultdict(list)
    expected_north = defaultdict(list)
    for value, endpoint in graph.constants:
        if value == "1":
            point = native(endpoint, False).pos
            key = ("leaf", entity_leaf[endpoint.entity])
            expected_constants[key].append(point)
            if entities[endpoint.entity]["kind"] == "port":
                expected_north[key].append(point)
    for key, tile in modules.items():
        if (sorted(tile.physical.constant_high) != sorted(expected_constants.get(key, ()))
                or sorted(tile.physical.north_constant_high) != sorted(expected_north.get(key, ()))):
            raise PlacementError("physical hierarchy changed a constant tie or its access face")
    del expected_constants, expected_north, modules

    # Check coincident positions before collapsing same-bit contacts. With
    # the complete index, one direction of each symmetric wire pair suffices.
    occupied = {}
    for record in placed.shared_contacts.values():
        point, bit = record["position"], record["bit"]
        if occupied.setdefault(point, bit) != bit:
            raise PlacementError("unrelated shared contacts have unintended electrical adjacency")
    origin = Vec3(0, 0, 0)
    offsets = tuple(delta for delta in _nearby_wire_points(origin) if delta > origin)
    for point, bit in occupied.items():
        for delta in offsets:
            if occupied.get(_translate(point, delta), bit) != bit:
                raise PlacementError("unrelated shared contacts have unintended electrical adjacency")
    return {"native_cells": graph.cell_count, "original_port_bits": len(placed.ports),
            "shared_contacts": link_count, "native_sink_uses": sum(len(signal.sinks) for signal in graph.signals.values()),
            "clock_leaf_uses": plan["summary"]["clock_leaf_uses"],
            "constant_terminals": len(graph.constants), "status": "structural-contacts-passed",
            "runtime_verified": False}
