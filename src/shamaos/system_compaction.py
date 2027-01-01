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
    from .hardware.register_leads import RegisterShellTile
    if type(old.tile) is RegisterShellTile:
        tile = RegisterShellTile(**vars(tile),long_bits=old.tile.long_bits)
    loads = {move(p): load for p, load in old.loads.items()}
    if check_clock_arrivals(tile, loads, step="step" in old.timing) != old.timing:
        raise ValueError("wire delays changed when aligning the machine")
    routes = replace(old.routes, nets=tuple(_shift_net(n, move) for n in old.routes.nets),
        track_zs=tuple(z + offset.z for z in old.routes.track_zs), escapes=dict(tile.escapes),
        bounds=move_box(old.routes.bounds, offset) if old.routes.bounds else None)
    resources = routes.report()
    for key in ("interior_trunks", "bundled_rows", "shortened_clock_trunks","height_bus_reflow","through_rows",
                "data_runs"):
        if key in old.resources:
            resources[key] = old.resources[key]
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


def _minimum_gap(north):
    """Four empty blocks and a distinct chunk row on the logic side."""
    return max(5, north % 16 + 1)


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
    facing = (getattr(prepared.device_geometry,"memory_across",False)
              and getattr(logic.shell,"source",{}).get("facing_device_strip",False))
    if facing:
        from .hardware.device_columns import _reach, device_columns, facing_device_routes
        slots = device_columns(prepared.device_geometry,logic.input_ports,logic.output_ports)
        offsets = {slots[p]-p.x-_reach(p.y) for p in pins}
        if len(offsets) != 1 or (adjustment is not None and adjustment.x not in offsets):
            raise ValueError("external pin strip lost its alignment with the device columns")
        dx, = offsets
    else:
        dx = _alignment(prepared.nets, pins) if adjustment is None else adjustment.x
    # Keep the north-facing approach as a measured reference. The
    # alignment pass can turn low storage stairs back alongside the banks.
    minimum = _minimum_gap(zmin)
    gap = 16 if adjustment is None else zmin-bounds.max.z-adjustment.z
    if not facing and adjustment is None and getattr(prepared.device_geometry, "memory_across", False):
        from .layout import memory_approach
        gap = memory_approach(prepared.device_geometry)
    if gap < minimum or (adjustment is not None and adjustment.y):
        raise ValueError("a chunk alignment must retain device clearance and the protected grass plane")
    from .hardware.external_router import folded_memory_stairs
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
        turns = folded_memory_stairs(merged.access,315,box.max.z)
        try:
            if facing:
                routes = facing_device_routes(nets,merged,set(shifted.access),folded=turns)
            else:
                routes = plan_fabric_routes(nets, access=merged.access, obstacles=merged.obstacles,
                    endpoint_bounds=merged.endpoint_bounds, obstacle_bounds=merged.obstacle_bounds,
                    minimum_y=merged.minimum_y, branch_y=315, trunk_y=319, compact_walls=True, short_landings=True,
                    folded=turns)
        except ValueError as exc:
            if (adjustment is not None or "cannot isolate physical endpoint" not in str(exc)
                    or (facing and gap >= 64)
                    or gap >= 6*len(merged.access) + 512):
                raise
            minimum = gap + 1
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
                  "device_clearance_blocks": gap, "device_approach_slack": gap-minimum,
                  "folded_memory_stairs":len(turns),
                  "external_wiring": routes.report()})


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
                scope="Fixed devices only. This subtotal excludes logic, private banks and connecting wires.")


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
    report = dict(components=components, logic=logic, computer=total.report(),
                scope="Connected circuit X/Z columns. Excludes terrain, spawn platform and save metadata.",
                runtime_verified=False)
    if "device_clearance_blocks" in getattr(prepared, "metadata", {}):
        report["device_clearance_blocks"] = prepared.metadata["device_clearance_blocks"]
        report["folded_memory_stairs"] = prepared.metadata.get("folded_memory_stairs",0)
    if comparison := getattr(prepared.logic.shell, "source", {}).get("layout_comparison"):
        report["layout_comparison"] = comparison
    return report


def _paired_masks(original, shifted, delta):
    """Project both placements in one pass through each large gate archive."""
    return _alignment_masks(original, [(shifted, delta)])


def _alignment_masks(original, trials):
    from .placement_footprint import ChunkFootprint, component_projections

    results = tuple({} for _ in range(1+len(trials)))
    groups = [p.partitions for p,_ in trials]
    for (name,a), *others in zip(original.partitions,*groups,strict=True):
        for (other,b), (_,delta) in zip(others,trials,strict=True):
            if name!=other or a.top!=b.top or move_box(a.bounds,delta)!=b.bounds:
                raise ValueError("alignment changed an internal circuit")
        projections = component_projections([a, *(b for _,b in others)])
        for target, (mask, dx, dz) in zip(results, projections, strict=True):
            if dx or dz:
                target[name] = ChunkFootprint()
                target[name].merge(mask, dx=dx, dz=dz)
            else:
                target[name] = mask
    return results


def _shorter_devices(prepared):
    """Reprogram the complete device buses after shortening their routes."""
    from .hardware.compact_links import shorter_links
    from .hardware.bus_timing import match_bus_routes, shell_offsets
    from .system_build import check_device_connections
    from .worldio import WorldWriteError

    if getattr(prepared, "device_geometry", None) is None:
        return None
    current = prepared.fabric_routes
    if current.nets != prepared.nets:
        raise ValueError("device route inventory changed before compaction")
    if current.track_spacing != 4 or current.delay_limits:
        return None
    logic = prepared.logic
    routing = merge_interfaces(prepared.routing, logic_interfaces(logic, planned_bounds(logic)))
    # A changed path must never inherit a repeater setting computed on
    # another length. Only the original contact and track geometry survives.
    raw = replace(current, extra_ticks={}, bus_timing={})
    trial = shorter_links(raw, routing)
    if trial is raw:
        return None
    offsets = shell_offsets(logic.shell.wiring.tile, dict(logic.partitions))
    try:
        trial = match_bus_routes(trial, offsets, obstacles=routing.obstacles,
                                 obstacle_bounds=routing.obstacle_bounds)
    except (ValueError, WorldWriteError):
        return None
    if trial.bus_timing.keys() != current.bus_timing.keys():
        raise ValueError("device compaction changed the bus groups")
    for name, before in current.bus_timing.items():
        after = trial.bus_timing[name]
        if any(before[k] != after[k] for k in ("paths", "direct_shell_paths")):
            raise ValueError(f"device compaction changed contacts on {name}")
        if after["matched_ticks"] > before["matched_ticks"]:
            return None
    summary = trial.report()
    previous = prepared.metadata["external_wiring"]
    if (summary["emitted_route_placements"] >= previous["emitted_route_placements"]
            or summary["maximum_single_net_repeater_ticks"] > previous["maximum_single_net_repeater_ticks"]):
        return None
    candidate = replace(prepared, fabric_routes=trial,
                        metadata={**prepared.metadata, "external_wiring": summary})
    if check_device_connections(candidate) != prepared.metadata["device_connections"]:
        raise ValueError("device compaction changed physical pins")
    return candidate


def _score(pair):
    system, report = pair
    totals = report["computer"]
    return (totals["occupied_horizontal_chunks"], system.metadata["external_wiring"]["emitted_route_placements"],
            totals["chunk_width"] * totals["chunk_depth"])


def _device_options(prepared, geometry, masks=None):
    from .hardware.device_rows import tighten_device_rows
    from .placement_footprint import ChunkFootprint
    from .system_build import check_device_connections
    compact = _shorter_devices(prepared)
    matched = (getattr(prepared,"device_geometry",None) is not None
               and prepared.fabric_routes.bus_timing and prepared.fabric_routes.track_spacing == 4)
    if compact is None and not matched:
        return ((prepared, machine_footprint(prepared, geometry, component_masks=masks)),)
    if masks is None:
        masks = {}
        for name, part in prepared.logic.partitions:
            mask = masks[name] = ChunkFootprint()
            mask.add_component(part)
    original = prepared, machine_footprint(prepared, geometry, component_masks=masks)
    choices = [original]
    trials = []

    def compare(candidate):
        new = candidate, machine_footprint(candidate, geometry, component_masks=masks)
        before, after = _score(choices[0]), _score(new)
        previous = choices[0][0].metadata["external_wiring"]["exact_chunk_count"]
        current = candidate.metadata["external_wiring"]["exact_chunk_count"]
        comparison = dict(original_wires=before[1], trial_wires=after[1],
                          original_occupied=before[0], trial_occupied=after[0],
                          original_wire_chunks=previous, trial_wire_chunks=current,
                          track_pitch=candidate.fabric_routes.track_spacing)
        trials.append(comparison)
        if current <= previous and after[1] < before[1] and after[0] <= before[0] and after[2] <= before[2]:
            new[1]["device_wire_comparison"] = dict(comparison, selected=True, trials=trials)
            choices.insert(0,new)

    if compact is not None:
        compare(compact)
    if matched:
        current = choices[0][0]
        logic = current.logic
        routing = merge_interfaces(current.routing, logic_interfaces(logic, planned_bounds(logic)))
        packed = tighten_device_rows(current.fabric_routes,routing)
        if packed is not current.fabric_routes:
            new = replace(current, fabric_routes=packed,
                          metadata={**current.metadata, "external_wiring":packed.report()})
            if check_device_connections(new) != prepared.metadata["device_connections"]:
                raise ValueError("packing the device buses changed the pins")
            compare(new)
    if trials:
        original[1]["device_wire_comparison"] = dict(trials[0], selected=False, trials=trials)
    return tuple(choices)


def _chunk_alignments(prepared, geometry):
    """Return the smallest improvement first and keep the baseline projection."""
    from .size_floor import clock_shift
    from .worldio import WorldWriteError
    from .system_build import check_device_connections
    if getattr(getattr(prepared.logic,"shell",None),"local_banks",None) is not None:
        # The bank positions and both sets of controller ramps were
        # matched in one frame. Only whole-board moves preserve them.
        return ((prepared,machine_footprint(prepared,geometry)),)
    clock = dict(prepared.logic.partitions).get("u_clock_control")
    if clock is None or getattr(getattr(prepared,"fabric_routes",None),"direct",()):
        # These ordered exits coincide at the two ends of each column.
        # A horizontal phase shift of the logic alone would break them.
        return _device_options(prepared, geometry)
    dx,dz = (clock_shift(clock.translation,tall_clock=True) if getattr(clock,"tall_clock",False)
             else clock_shift(clock.translation, compact_clock=True,narrow_clock=True)
             if getattr(clock,"narrow_clock",False) else clock_shift(clock.translation, compact_clock=True)
             if getattr(clock,"compact_clock",False) else clock_shift(clock.translation))
    slack = prepared.metadata.get("device_approach_slack", 0)
    # A move of 16 blocks preserves the clock's chunk coverage. Prefer
    # its nearest copy toward the devices, and also try closing the full
    # unused gap without changing the median X alignment.
    near = dz + 16*((slack-dz)//16)
    aligned_gap = max(0,prepared.metadata.get("device_clearance_blocks",0)-16)
    offsets = [Vec3(dx,0,near),Vec3(0,0,slack)]
    if (aligned_gap and aligned_gap <= slack and
            getattr(getattr(prepared,"device_geometry",None),"memory_across",False)):
        offsets.append(Vec3(0,0,aligned_gap))
    shifts = dict.fromkeys((*offsets,Vec3(dx,0,dz)))
    shifted = []
    baseline_wires = prepared.metadata["external_wiring"]["emitted_route_placements"]
    for delta in shifts:
        if delta == Vec3(0,0,0) or (delta.z == dz and near != dz and any(d.z == near for _,d in shifted)):
            continue
        try:
            candidate = align_devices(prepared,adjustment=delta)
        except (ValueError,WorldWriteError):
            # An obstructed stair or a branch without delay capacity can
            # invalidate this offset. The connected baseline stays available.
            continue
        if candidate.metadata["external_wiring"]["emitted_route_placements"] > baseline_wires:
            continue
        if check_device_connections(candidate)!=prepared.metadata["device_connections"]:
            raise ValueError("alignment changed the external signal inventory")
        shifted.append((candidate,delta))
    if not shifted:
        return _device_options(prepared, geometry)
    if len(shifted) == 1:
        masks = _paired_masks(prepared.logic, shifted[0][0].logic, shifted[0][1])
    else:
        masks = _alignment_masks(prepared.logic, [(p.logic,d) for p,d in shifted])
    original = _device_options(prepared, geometry, masks[0])
    before = _score(original[0])
    allowed, comparisons = [], []
    for (candidate,delta), projection in zip(shifted, masks[1:], strict=True):
        for pair in _device_options(candidate, geometry, projection):
            after = _score(pair)
            comparison = dict(shift=[delta.x,delta.z], original_occupied=before[0], trial_occupied=after[0],
                              original_wires=before[1], trial_wires=after[1])
            comparisons.append(comparison)
            if after < before and after[1] <= before[1] and after[2] <= before[2]:
                pair[1]["alignment_comparison"] = dict(comparison, selected=True)
                allowed.append(pair)
    for _, report in original:
        report["alignment_comparison"] = dict(comparisons[0], selected=False, trials=comparisons)
    return (*sorted(allowed, key=_score), *original)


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
    while fallback and failures and all(f.startswith("memory-") or f == "display-latches" for f in failures):
        selected, report = fallback.pop(0)
        comparison = report.get("alignment_comparison", report.get("device_wire_comparison"))
        comparison.setdefault("trial_timing_violations", []).extend(failures)
        timing = machine_timing(selected, geometry=geometry)
        failures = timing["static_violations"]
    return selected, report, timing
