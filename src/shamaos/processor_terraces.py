"""Build an optional processor candidate for a new motherboard placement.

The recipes describe existing groups by their mapped cluster IDs. They require
an audited compact processor using those exact groups. A candidate has new
port coordinates and a new timing graph. Re-route the motherboard and assess
the complete timing before selecting either chip. The fixed-pin refresh path
and the default circuit library are independent of this operation.
"""
from __future__ import annotations

from dataclasses import replace

from . import placement_restart as restart
from .bounded_system import BoundedPartition
from .hardware.partition_placement import PlacementError
from .hardware.pin_array import PATTERNS
from .hardware.route_timing import iter_route_delays
from .hardware.tiered_processor import Band, assemble
from .port_shelf import _preserves_timing, _timing
from .processor_refresh import _measure


def cpu_plan():
    """Bring low operand groups under high ones on both right-hand tiles."""
    # Reuse the six original four-leaf orders with one free air layer above
    # each roof. This releases fourteen vertical blocks across the two stacks.
    tiny = {
        95:(92, 91, 94, 93), 100:(98, 96, 97, 99), 105:(103, 104, 101, 102),
        41:(37, 40, 39, 38), 51:(50, 48, 47, 49), 56:(54, 55, 53, 52),
    }
    plan = {k:Band(((seq,),), 245, 77, close=True) for k,seq in tiny.items()}
    plan.update({
        111:Band((((95, 100), (105, 110)),), 255, 110, close=True),
        57:Band((((41, 46), (51, 56)),), 255, 110, close=True),
        154:Band((((148, 143), (153, 138)),), 255, 116),
        112:Band((((90,), (57, 111), (36,)),), 265, 172, stagger=((57, 740),),
                 top_align=True, nest=True),
        197:Band((((196,), (175,), (133, 154)),), 265, 158, stagger=((133, 740),),
                 top_align=True, nest=True),
        368:Band((((282,), (112,)), ((367,), (197,))), 275, 145, gap=56,
                 top_align=True, stagger=()),
    })
    return plan, replace(PATTERNS["u_cpu"], front=36, apron=34)


def gpu_plan():
    """Fold one graphics tile into a second tier and keep the channel order."""
    plan = {
        317:Band((((316, 311, 306, 301),),), 255, 180),
        339:Band((((338,), (296,), (275,), (317,)),), 265, 88, top_align=True),
        254:Band((((211,), (253, 190), (232,)),), 265, 152, stagger=((253, 650),), top_align=True),
        340:Band((((169,), (254,)), ((84,), (339,))), 275, 152, gap=72,
                 top_align=True, stagger=()),
    }
    return plan, replace(PATTERNS["u_gpu"], front=35, apron=34)


def _inventory(part):
    groups = {c.cluster_id:frozenset(c.exposed_ports)
              for c in part.placed.children if c.exposed_ports}
    banks = [{port:len(pins) for port,pins in bank.items()}
             for bank in (part.input_ports, part.output_ports)]
    arcs = tuple((r.bit, r.source.entity, r.source.pin, r.sink.entity, r.sink.pin, r.is_clock)
                 for r in iter_route_delays(part.plan, part.placed))
    return groups, banks, arcs, part.native_cell_counts()


def _eligible(before, after):
    if not _preserves_timing(before, after) or before["constant_outputs"] != after["constant_outputs"]:
        return False
    for family in ("input_to_register", "register_to_output", "input_to_output"):
        a,b = ({(r["port"], r["index"]) for r in profile[family]} for profile in (before, after))
        if a != b:
            return False
    return True


def candidate(ctx, graph, placed, ceiling, name):
    """Consume an independent, verified input and check the resulting chip."""
    if name not in ("u_cpu", "u_gpu") or ceiling != 287 or ctx.minimum_y != -60:
        raise PlacementError("processor recipe requires its matched compact machine")
    recipe, pattern = cpu_plan() if name == "u_cpu" else gpu_plan()
    part = BoundedPartition(graph, ctx.plan, placed, ctx.minimum_y-1, ceiling)
    part.audit()
    restart._verify_subtree(ctx, placed, placed.cluster_id, ceiling)
    before = _timing(ctx.plan, placed, name)
    clocks = part.input_clock_loads()
    inventory = _inventory(part)
    old = _measure(part)
    size = part.bounds.size

    shape = assemble(ctx, placed, ceiling, recipe, pattern, fold=False)
    if name == "u_gpu":
        from .hardware.tiered_rails import rebank
        shape = rebank(ctx, shape)
    replay = BoundedPartition(graph, ctx.plan, shape, ctx.minimum_y-1, ceiling)
    replay.audit()
    restart._verify_subtree(ctx, shape, shape.cluster_id, ceiling)
    if _inventory(replay) != inventory:
        raise PlacementError("processor candidate changed a directed endpoint, native cell or port")
    new = _measure(replay)
    if (new[0] >= old[0] or new[1] > old[1] or new[2] > old[2] or
            any(getattr(shape.bounds.size, k) > getattr(size, k) for k in "xyz")):
        raise PlacementError("processor candidate missed its footprint budget")
    after = _timing(ctx.plan, shape, name)
    loads = replay.input_clock_loads()
    if (not _eligible(before, after) or loads.keys() != clocks.keys()
            or any(loads[k][0] > delay or loads[k][1] != count for k,(delay,count) in clocks.items())):
        raise PlacementError("processor candidate lost a clock load or local timing margin")
    return shape
