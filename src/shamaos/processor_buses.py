"""Reuse the gate-front plane of an already verified processor."""
from __future__ import annotations

from . import placement_restart
from .bounded_system import BoundedPartition
from .hardware import bounded_facade, hold_budget, io_compaction, planar_buses
from .hardware.partition_placement import PlacementError
from .hardware.route_timing import iter_route_delays
from .hardware.tiered_processor import check_interfaces
from .port_shelf import _preserves_projections, _preserves_timing, _timing
from .processor_refresh import _measure


def _paths(ctx, root):
    for p in iter_route_delays(ctx.plan, root):
        yield (p.bit, p.source, p.sink, p.is_clock), p.ticks


def candidate(ctx, graph, root, ceiling, name):
    """Keep every original pin, mapped arc, native device and clock load."""
    if (name not in ("u_cpu", "u_gpu") or root.cluster_id != ctx.plan["root_cluster"]
            or not ctx.low_profile or not ctx.compact_routes):
        raise PlacementError("planar bus placement needs a complete compact processor")
    part = BoundedPartition(graph, ctx.plan, root, ctx.minimum_y-1, ceiling)
    part.audit()
    placement_restart._verify_subtree(ctx, root, root.cluster_id, ceiling)
    before = _timing(ctx.plan, root, name)
    inventory = part.native_cell_counts()
    clocks = part.input_clock_loads()
    pins = root.exposed_ports.copy()
    old = _measure(part)
    limits = hold_budget.deadlines(graph, ctx.plan, root)
    paths = tuple(_paths(ctx, root))

    trial = planar_buses.optimize(ctx, root, limits)
    io_compaction._check_inventories(ctx, trial, bounded_facade._match_subtree(ctx, trial))
    result = BoundedPartition(graph, ctx.plan, trial, ctx.minimum_y-1, ceiling)
    result.audit()
    placement_restart._verify_subtree(ctx, trial, trial.cluster_id, ceiling)
    check_interfaces(trial)
    new = _measure(result)
    if trial.bounds != root.bounds or new[0] >= old[0] or new[1] > old[1]:
        raise PlacementError("processor buses changed the envelope or missed the wiring target")
    if (trial.exposed_ports != pins or inventory != result.native_cell_counts()
            or result.input_clock_loads() != clocks):
        raise PlacementError("processor buses moved a port, clock or native device")
    for (a,x),(b,y) in zip(paths, _paths(ctx, trial), strict=True):
        if a != b or y > x:
            raise PlacementError("processor bus changed a directed endpoint or increased a delay")
    after = _timing(ctx.plan, trial, name)
    if not _preserves_timing(before, after) or not _preserves_projections(before, after):
        raise PlacementError("processor bus lost timing or hold margin")
    return trial
