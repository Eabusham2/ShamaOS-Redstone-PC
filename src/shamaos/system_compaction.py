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


def align_devices(prepared):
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
    dx = _alignment(prepared.nets, pins)
    # Reserve enough room to run the real stair search, including the
    # backwards-facing pins on the display. Short clearances are tried first.
    gap = 16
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
            if "cannot isolate physical endpoint" not in str(exc) or gap >= 6*len(merged.access) + 512:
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


def machine_footprint(prepared, geometry):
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
        local = ChunkFootprint()
        local.add_component(part)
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
