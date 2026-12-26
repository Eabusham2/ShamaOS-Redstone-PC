"""Locate the finished logic next to the physical screen, console and banks."""
from __future__ import annotations

from dataclasses import replace
from statistics import median_low

from .bounded_checkpoint import move_box, move_contract
from .bounded_system import logic_interfaces, merge_interfaces, planned_bounds
from .hardware.fabric_routes import plan_fabric_routes
from .hardware.partition_placement import translate_tile
from .hardware.shell_clock import check_clock_arrivals
from .model import Vec3
from .worldio import validate_position


def _shift_net(net, move):
    return replace(net, source=move(net.source), sinks=tuple(move(p) for p in net.sinks))


def _shift_logic(logic, offset):
    """One rigid movement preserves all existing branch lengths and polarities."""
    if offset.y:
        raise ValueError("a final logic alignment cannot change the grass plane")
    move = lambda p: p.offset(offset.x, 0, offset.z)
    old = logic.shell.wiring
    tile = translate_tile(old.tile, offset)
    loads = {move(p): load for p, load in old.loads.items()}
    if check_clock_arrivals(tile, loads, step="step" in old.timing) != old.timing:
        raise ValueError("wire delays changed when aligning the machine")
    routes = replace(old.routes, nets=tuple(_shift_net(n, move) for n in old.routes.nets),
        track_zs=tuple(z + offset.z for z in old.routes.track_zs), escapes=dict(tile.escapes),
        bounds=move_box(old.routes.bounds, offset) if old.routes.bounds else None)
    resources = routes.report()
    for field in ("maximum_single_net_repeater_ticks", "maximum_single_net_delay_lower_bound_redstone_ticks",
                  "delay_lower_bound_net"):
        resources[field] = old.resources[field]
    wiring = replace(old, routes=routes, tile=tile, loads=loads, resources=resources)
    shell = replace(logic.shell, physical=tile.physical, wiring=wiring,
                    routing=move_contract(logic.shell.routing, offset))
    moved = tuple((name, part.translated(offset)) for name, part in logic.partitions)
    return replace(logic, shell=shell, partitions=moved)


def _alignment(nets, pins):
    # For each net, X span is constant while one set of pins fits inside the
    # other. The sum of distances to these intervals is minimized at a median
    # of their ends. This also handles multi-bank fanout and reversed buses.
    boundaries = []
    for net in nets:
        points = (net.source, *net.sinks)
        local = [p.x for p in points if p in pins]
        stationary = [p.x for p in points if p not in pins]
        if local and stationary:
            boundaries.extend((min(stationary) - min(local), max(stationary) - max(local)))
    return median_low(boundaries) if boundaries else 0


def align_devices(prepared, *, adjustment=None):
    """Choose the nearest routable south-facing corridor after binding every pin."""
    logic = prepared.logic
    bounds = planned_bounds(logic)
    contract = logic_interfaces(logic, bounds)
    pins = set(contract.access)
    regular = replace(prepared.routing, access={p: modes for p, modes in prepared.routing.access.items()
                                                if p not in pins})
    zmin = min([b.min.z for b in regular.obstacle_bounds]
               + [block.pos.z for block in regular.obstacles]
               + [point.z for point in regular.access])
    dx = _alignment(prepared.nets, pins) if adjustment is None else adjustment.x
    # Reserve enough room to run the real stair search, including the
    # backwards-facing pins on the display. Short clearances are tried first.
    gap = 16 if adjustment is None else zmin-bounds.max.z-adjustment.z
    if gap < 16 or (adjustment is not None and adjustment.y):
        raise ValueError("a chunk alignment may not reduce device clearance or move above grass")
    while True:
        offset = Vec3(dx, 0, zmin - gap - bounds.max.z)
        shifted = move_contract(contract, offset)
        box, = shifted.obstacle_bounds
        validate_position(box.min)
        validate_position(box.max)
        merged = merge_interfaces(regular, shifted)
        def move(p):
            return p.offset(offset.x, 0, offset.z) if p in pins else p
        nets = tuple(_shift_net(net, move) for net in prepared.nets)
        try:
            routes = plan_fabric_routes(nets, access=merged.access, obstacles=merged.obstacles,
                endpoint_bounds=merged.endpoint_bounds, obstacle_bounds=merged.obstacle_bounds,
                minimum_y=merged.minimum_y, branch_y=315, trunk_y=319, compact_walls=True, short_landings=True)
        except ValueError as exc:
            if (adjustment is not None or "cannot isolate physical endpoint" not in str(exc)
                    or gap >= 6*len(merged.access) + 512):
                raise
            gap *= 2
            continue
        break
    moved = _shift_logic(logic, offset)
    if planned_bounds(moved) != box or logic_interfaces(moved, box) != shifted:
        raise ValueError("logic alignment changed an exterior contact or component envelope")
    access = {**regular.access, **shifted.access}
    from .hardware.bus_timing import match_bus_routes, shell_offsets
    routes = match_bus_routes(routes, shell_offsets(moved.shell.wiring.tile, dict(moved.partitions)),
                              obstacles=merged.obstacles, obstacle_bounds=merged.obstacle_bounds)
    return replace(prepared, logic=moved, routing=replace(regular, access=access),
        nets=nets, fabric_routes=routes,
        metadata={**prepared.metadata, "logic": moved.manifest(),
                  "device_clearance_blocks": gap, "external_wiring": routes.report()})


def _devices(geometry):
    from .physical_resources import regular_fabric_resources
    from .placement_footprint import ChunkFootprint
    devices = {}
    regular_fabric_resources(geometry, footprints=devices)
    for name, chunks in devices.items():
        local = ChunkFootprint()
        for x, z in chunks:
            local.point(16*x, 16*z)
        yield name, local


def device_footprint(geometry):
    """Fixed hardware can be counted before there is any logic placement."""
    from .placement_footprint import ChunkFootprint
    fixed = ChunkFootprint()
    components = {}
    for name, local in _devices(geometry):
        fixed.merge_x(local)
        components[name] = local.report()
    return dict(components=components, devices=fixed.report(), computer=None,
                scope="Fixed devices only. Logic, internal storage and connecting wires await routing.")


def machine_footprint(prepared, geometry, *, component_masks=None):
    """Project the connected PC at its final offsets before creating the save."""
    from .hardware.interfaces import iter_constant_high
    from .placement_footprint import ChunkFootprint
    if prepared.fabric_routes is None or prepared.logic.shell.wiring is None:
        raise ValueError("machine projection requires complete routed logic and device links")
    total = ChunkFootprint()
    components = {}
    def add(name, local):
        if name in components:
            raise ValueError(f"duplicate component in machine projection: {name}")
        components[name] = local.report()
        total.merge_x(local)
    for name, part in prepared.logic.partitions:
        if component_masks is None:
            local = ChunkFootprint()
            local.add_component(part)
        else:
            local = component_masks[name]
        add(name, local)
    shell = ChunkFootprint()
    shell.add_tile(prepared.logic.shell.wiring.tile)
    add("shell", shell)
    logic = total.report()
    for name, local in _devices(geometry):
        add(name, local)
    links = ChunkFootprint()
    prepared.fabric_routes.add_footprint(links)
    for p in iter_constant_high(prepared.constant_high):
        links.point(p.pos.x, p.pos.z)
    add("system_interconnect", links)
    return dict(components=components, logic=logic, computer=total.report(),
                scope="Connected circuit X/Z columns. Excludes terrain, spawn platform and save metadata.",
                runtime_verified=False)


def _paired_masks(original, shifted, delta):
    """Project both placements in one pass through each large gate archive."""
    from .bounded_checkpoint import FileBackedPartition
    from .placement_footprint import ChunkFootprint

    class Pair(ChunkFootprint):
        def point(self,x,z):
            super().point(x,z)
            second.point(x+delta.x,z+delta.z)

        def horizontal(self,z,start,end):
            super().horizontal(z,start,end)
            second.horizontal(z+delta.z,start+delta.x,end+delta.x)

        def vertical(self,x,start,end):
            super().vertical(x,start,end)
            second.vertical(x+delta.x,start+delta.z,end+delta.z)

    before,after = {},{}
    for (name,a),(other,b) in zip(original.partitions,shifted.partitions,strict=True):
        if name!=other or a.top!=b.top or move_box(a.bounds,delta)!=b.bounds:
            raise ValueError("alignment changed an internal circuit")
        second = after[name] = ChunkFootprint()
        if isinstance(a,FileBackedPartition):
            if a._proof is not b._proof:
                raise ValueError("alignment replaced a sealed circuit")
            both = Pair()
            a.add_footprint(both)
            first = ChunkFootprint()
            first.regions = both.regions
        else:
            # Banks and packed templates use chunk-level formulas which
            # must see the actual offset before their coordinates are rounded.
            first = ChunkFootprint()
            first.add_component(a)
            second.add_component(b)
        before[name] = first
    return before,after


def _chunk_alignments(prepared, geometry):
    """Return the smallest improvement first and keep the baseline projection."""
    from .size_floor import clock_shift
    from .worldio import WorldWriteError
    from .system_build import check_device_connections
    clock = dict(prepared.logic.partitions).get("u_clock_control")
    if clock is None:
        return ((prepared, machine_footprint(prepared, geometry)),)
    dx,dz = clock_shift(clock.translation)
    if not dx and not dz:
        return ((prepared, machine_footprint(prepared, geometry)),)
    delta = Vec3(dx,0,dz)
    try:
        candidate = align_devices(prepared,adjustment=delta)
    except (ValueError,WorldWriteError):
        # Keep the already connected placement on an obstructed stair,
        # inadequate timing capacity or an unavailable world-border margin.
        return ((prepared, machine_footprint(prepared, geometry)),)
    baseline_wires = prepared.metadata["external_wiring"]["emitted_route_placements"]
    candidate_wires = candidate.metadata["external_wiring"]["emitted_route_placements"]
    if candidate_wires>baseline_wires:
        return ((prepared, machine_footprint(prepared, geometry)),)
    if check_device_connections(candidate)!=prepared.metadata["device_connections"]:
        raise ValueError("alignment changed the external signal inventory")
    masks = _paired_masks(prepared.logic,candidate.logic,delta)
    original = machine_footprint(prepared,geometry,component_masks=masks[0])
    alternative = machine_footprint(candidate,geometry,component_masks=masks[1])
    def score(report,wires):
        totals = report["computer"]
        return (totals["occupied_horizontal_chunks"],wires,totals["chunk_width"]*totals["chunk_depth"])
    before,after = score(original,baseline_wires),score(alternative,candidate_wires)
    comparison = dict(shift=[dx,dz],
        original_occupied=before[0],trial_occupied=after[0],original_wires=before[1],trial_wires=after[1])
    original["alignment_comparison"] = dict(comparison, selected=False)
    if after >= before:
        return ((prepared, original),)
    alternative["alignment_comparison"] = dict(comparison, selected=True)
    return (candidate, alternative), (prepared, original)


def choose_chunk_alignment(prepared, geometry):
    """Compare footprints without qualifying external device timing."""
    return _chunk_alignments(prepared, geometry)[0]


def choose_timed_alignment(prepared, geometry):
    """A shorter layout must still meet the actual device timing limits."""
    from .machine_timing import machine_timing

    (selected, report), *fallback = _chunk_alignments(prepared, geometry)
    timing = machine_timing(selected, geometry=geometry)
    failures = timing["static_violations"]
    # A rigid move only changes the wiring to fixed devices. It cannot
    # repair an internal register violation or a broken timing analysis.
    if fallback and failures and all(f.startswith("memory-") or f == "display-latches" for f in failures):
        selected, report = fallback[0]
        report["alignment_comparison"]["trial_timing_violations"] = failures
        timing = machine_timing(selected, geometry=geometry)
    return selected, report, timing
