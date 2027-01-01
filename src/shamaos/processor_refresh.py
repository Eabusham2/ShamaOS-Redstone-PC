"""Compile shorter handoffs into a private prewired processor or I/O placement.

Input and output use existing bounded placement receipts. The caller chooses
a fresh destination and can pass the returned pins to circuit_library.export_chip.
No synthesis or change to the physical cell or template formats is involved.
"""
from __future__ import annotations

from array import array
from pathlib import Path

from . import bounded_checkpoint as cp, placement_restart as restart
from .bounded_system import BoundedPartition
from .geometry_archive import ChunkedWriter
from .hardware import io_rows, nested_tracks, processor_gap, stair_handoffs, terminal_handoffs
from .hardware.deferred_translation import _move_owned
from .hardware.local_router import ClockCapacityError
from .hardware.partition_placement import PlacementError
from .hardware.route_timing import iter_route_delays
from .model import Vec3
from .placement_footprint import ChunkFootprint
from .port_shelf import _preserves_projections, _preserves_timing, _timing


def _measure(part):
    mask = ChunkFootprint()
    part.add_footprint(mask)
    report = mask.report()
    chunks = report["occupied_horizontal_chunks"]
    empty = report["chunk_width"]*report["chunk_depth"]-chunks
    return part.placed.unique_blocks, chunks, empty


def _route(ctx, root, name):
    if name in io_rows.LAYOUTS:
        root = io_rows.interiors(ctx, root)
    candidate = terminal_handoffs.shift_handoffs(ctx, root)
    candidate = stair_handoffs.reflect(ctx, candidate)
    candidate = stair_handoffs.lift(ctx, candidate)
    candidate = nested_tracks.nest(ctx, candidate)
    if name in io_rows.LAYOUTS:
        return io_rows.connect(ctx, candidate)
    result = processor_gap.close(ctx, candidate)
    if result.bounds.min.z:
        _move_owned(result, Vec3(0, 0, -result.bounds.min.z), {})
    return result


def optimize(ctx, graph, root, ceiling, name, *, fold_channels=False):
    """Consume one audited private placement. Check all paths in mapped order."""
    if type(fold_channels) is not bool or (fold_channels and name not in ("u_cpu", "u_gpu")):
        raise ValueError("channel folding requires a CPU or GPU")
    if name in io_rows.LAYOUTS:
        if root.packing.get("horizontal_layout") != io_rows.LAYOUTS[name]:
            raise PlacementError("expected a complete fitted I/O placement")
    elif name not in ("u_cpu", "u_gpu") or not root.packing.get("interior_rows"):
        raise PlacementError("expected a complete processor with fitted interior rows")
    if root.cluster_id != ctx.plan["root_cluster"] or not ctx.compact_routes or not ctx.low_profile:
        raise PlacementError("expected a complete compact placement")
    placed = BoundedPartition(graph, ctx.plan, root, ctx.minimum_y-1, ceiling)
    placed.audit()
    old = _measure(placed)
    bounds = root.bounds
    pins = dict(root.exposed_ports)
    native = placed.native_cell_counts()
    clocks = placed.input_clock_loads()
    before = _timing(ctx.plan, root, name)
    # Both iterators traverse the same graph in its original mapped sink
    # order. Record complete path times across the two halves
    # of a movable contact.
    budget = array("Q", (a.ticks for a in iter_route_delays(ctx.plan, root)))
    if fold_channels:
        from .hardware.crossing_channels import compact
        candidate = compact(ctx, root)
    else:
        candidate = _route(ctx, root, name)
    replay = BoundedPartition(graph, ctx.plan, candidate, ctx.minimum_y-1, ceiling)
    replay.audit()
    restart._verify_subtree(ctx, candidate, candidate.cluster_id, ceiling)
    delta = candidate.bounds.max.z-bounds.max.z
    if ((name in io_rows.LAYOUTS and delta) or replay.native_cell_counts() != native or
            candidate.exposed_ports != {k:p.offset(dz=delta) for k,p in pins.items()}):
        raise PlacementError("processor refresh moved an external lane or replaced a cell")
    new = _measure(replay)
    if (new[0] >= old[0] or new[1] > old[1] or new[2] > old[2] or
            any(getattr(candidate.bounds.size, axis) > getattr(bounds.size, axis) for axis in "xyz")):
        raise PlacementError("processor refresh failed its footprint comparison")
    for earlier, path in zip(budget, iter_route_delays(ctx.plan, candidate), strict=True):
        if path.ticks > earlier:
            raise PlacementError(f"processor refresh lengthened mapped signal {path.bit}")
    after = _timing(ctx.plan, candidate, name)
    arrivals = replay.input_clock_loads()
    if (not _preserves_timing(before, after) or not _preserves_projections(before, after)
            or clocks.keys() != arrivals.keys() or any(arrivals[k][1] != count or arrivals[k][0] > delay
                                                     for k,(delay,count) in clocks.items())):
        raise PlacementError("processor refresh lost a clock load or timing margin")
    # A faster signal can shorten a storage window. Recheck the same
    # device-specific constraints as the original port placement.
    if name == "u_display_bridge":
        from .hardware.bridge_stack import check_bridge_timing
        check_bridge_timing(after)
    elif name == "u_shell_logic":
        from .hardware.logic_stack import check_logic_timing
        check_logic_timing(before, after)
    return candidate


def refresh(pins, name, destination, *, reserve_bytes=8 << 30, fold_channels=False, tiered=False, planar=False):
    """Return the same chip inputs with the geometry and digest replaced."""
    if type(planar) is not bool or (planar and (tiered or fold_channels or name not in ("u_cpu", "u_gpu"))):
        raise ValueError("planar buses require a separate CPU or GPU refresh")
    if type(tiered) is not bool or (tiered and (fold_channels or name not in ("u_cpu", "u_gpu", "u_input"))):
        raise ValueError("tiered placement needs a separate CPU or GPU refresh or a matched input FIFO")
    if (name not in ("u_cpu", "u_gpu", *io_rows.LAYOUTS) or pins.get("top") != "shama_"+name[2:]):
        raise ValueError("refresh requires a matching CPU or GPU, input, capture, bridge or shell receipt")
    output = Path(destination).resolve()
    if output.exists() or output in {Path(pins[k]).resolve() for k in ("mapped", "graph_plan", "artifact")}:
        raise ValueError("processor refresh needs a new destination")
    with cp.serial_lease():
        cp.verify_loaded_sources()
        cp.verify_producer(pins["emitter_source_sha256"])
        source = {**cp.BOOT_SOURCES, str(pins["mapped"]):pins["mapped_sha256"],
                  str(pins["graph_plan"]):pins["graph_plan_sha256"],
                  str(pins["artifact"]):pins["expected_sha256"]}
        cp.verify_files(source)
        graph, plan = restart.load_plan(pins["mapped"], pins["mapped_sha256"], pins["top"],
                                        pins["graph_plan"], pins["graph_plan_sha256"])
        path = Path(pins["artifact"])
        root = restart._read(path, pins["expected_sha256"], cp.geometry_reader(path.stat().st_size, path))
        floor, roof = pins["surface_y"], pins["maximum_y"]
        ctx = restart._routing_context(plan, floor, roof, low_profile=True, dense_logic=True,
                                       compact_io=True, compact_wiring=True, clock_only_padding=True,
                                       group_port_nets=True)
        ctx.native_layout = ctx.stacked_rows = True
        try:
            if planar:
                from .processor_buses import candidate
                result = candidate(ctx, graph, root, roof, name)
            elif tiered and name=="u_input":
                from .fifo_rows import candidate
                result = candidate(ctx,graph,root,roof,name,mapped=pins["mapped"])
            elif tiered:
                from .processor_terraces import candidate
                result = candidate(ctx, graph, root, roof, name)
            else:
                result = optimize(ctx, graph, root, roof, name, fold_channels=fold_channels)
        except ClockCapacityError as error:
            raise PlacementError("processor refresh could not match the clock") from error
        cp.verify_files(source)
        restart._publish(output, lambda stream: ChunkedWriter(stream, protocol=5).dump(result), reserve_bytes)
        cp.verify_files(source)
    return dict(pins, artifact=output, expected_sha256=cp.sha(output))
