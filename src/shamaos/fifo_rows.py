"""Repack the original mapped input FIFO and reattach its complete pin strip.

Consume a private copy of the verified centered input chip. The upper and
lower groups share each other's X extent. All gate rows, their local wires
and all 344 state elements remain from the same source circuit.
"""
from __future__ import annotations

from dataclasses import replace
from hashlib import sha256
from pathlib import Path

from . import direct_tiles, placement_restart
from .bounded_system import BoundedPartition
from .hardware import io_rows, tiered_processor
from .hardware.deferred_translation import finish_parent
from .hardware.input_timing import CORE_STATE_WIDTHS, analyze_input_timing
from .hardware.middle_wires import fold_frame
from .hardware.partition_placement import PlacementError
from .hardware.partition_planner import load_mapped_module
from .machine_timing import period_for
from .port_shelf import _timing, centered_root
from .processor_refresh import _measure
from .processor_terraces import _eligible, _inventory


# Canonical directed pin map, including the declared state bit names.
_MAP = "6f8b4307918719a93c0daf433c2a78c201874e8f3e44893dcc475a25d38147ff"


def _source(graph, path):
    """Reject a changed cut source, swapped matrix inputs or reordered slot bits."""
    top = "shama_input"
    module, record = load_mapped_module(path,top)
    if (graph.source["top"]!=top or record["container_sha256"]!=graph.source["container_sha256"]
            or sha256(direct_tiles._map_bytes(path,top)).hexdigest()!=_MAP):
        raise PlacementError("FIFO row recipe needs the original 16-slot core-ACK circuit")
    return module


def _band(order, ceiling, apron):
    return tiered_processor.Band(((order[:2],order[2:]),),ceiling,apron,top_align=True,close=True)


def _recipe():
    """Retain the two-wide organization and expose the nearest stair from each tier."""
    return {
        69:_band((65,60,61,59),263,32),
        71:_band((69,70,67,68),275,186),
    }


def _layout(ctx, original, ceiling):
    core, = (c for c in original.children if not c.exposed_ports)
    pending = _recipe()
    if core.cluster_id not in pending:
        raise PlacementError("unexpected FIFO logic root")

    def descend(node):
        band = pending.pop(node.cluster_id,None)
        if band is None:
            return node
        children = tuple(descend(c) for c in node.children)
        return tiered_processor.fit(ctx,replace(node,children=children),band)

    body = descend(core)
    if pending:
        raise PlacementError("missing FIFO tier")
    holder = replace(original,children=tuple(body if c is core else c for c in original.children))
    # Keep the complete 92-pin bank in its original order. Rematch the
    # one clock and all incoming and outgoing branches after the move.
    joined = centered_root(ctx,holder,ceiling,clearance=36,apron=56)
    return io_rows.connect(ctx,fold_frame(ctx,finish_parent(joined)))


def _fifo_ok(before, after):
    if not _eligible(before,after):
        return False
    q = after["input_fifo"]
    if (q["registers"]!=sum(CORE_STATE_WIDTHS.values()) or q["capture_bits"]!=26
            or q["acknowledgment_clock"]!="core_clk" or not q["hold_ok"] or not q["setup_ok"]):
        return False
    def paths(report):
        return {(r["port"],r["index"]):r["max_ticks"] for r in report["input_to_register"]
                if r["port"] in ("event_ack","event_ack_data")}
    old,new = paths(before),paths(after)
    return (set(old)==set(new)=={("event_ack",0),*(("event_ack_data",i) for i in range(26))}
            and all(new[k]<=v for k,v in old.items()))


def candidate(ctx, graph, placed, ceiling, name="u_input", *, mapped=None):
    """Return a fully rechecked candidate. The motherboard must route the moved pins."""
    if (name!="u_input" or ceiling!=287 or ctx.minimum_y!=-60 or not ctx.compact_routes
            or not ctx.low_profile or not ctx.native_layout or not ctx.stacked_rows
            or placed.cluster_id!=ctx.plan["root_cluster"] or len(placed.exposed_ports)!=92
            or placed.packing.get("horizontal_layout")!="centered-ports"):
        raise PlacementError("expected the complete compact input FIFO with a centered pin strip")
    path = Path(graph.source["path"] if mapped is None else mapped)
    module = _source(graph,path)
    part = BoundedPartition(graph,ctx.plan,placed,ctx.minimum_y-1,ceiling)
    part.audit()
    placement_restart._verify_subtree(ctx,placed,placed.cluster_id,ceiling)
    native = _inventory(part)
    clocks = part.input_clock_loads()
    before = _timing(ctx.plan,placed,name)
    old = _measure(part)
    size = placed.bounds.size

    shape = _layout(ctx,placed,ceiling)
    result = BoundedPartition(graph,ctx.plan,shape,ctx.minimum_y-1,ceiling)
    result.audit()
    placement_restart._verify_subtree(ctx,shape,shape.cluster_id,ceiling)
    if native!=_inventory(result):
        raise PlacementError("FIFO row placement changed a directed signal, gate or pin")
    tiered_processor.check_interfaces(shape)
    new = _measure(result)
    if (new[0]>=old[0] or new[1]>=old[1] or new[2]>old[2]
            or any(getattr(shape.bounds.size,k)>getattr(size,k) for k in "xyz")):
        raise PlacementError("FIFO row placement missed its footprint budget")
    after = _timing(ctx.plan,shape,name)
    # Resolve every compact FIFO slot, occupancy, capture and history bit
    # independently before accepting the rewired control paths.
    after["input_fifo"] = analyze_input_timing(ctx.plan,shape,module=module,core_ack=True,
                                               period_ticks=period_for(name))
    loads = result.input_clock_loads()
    if (not _fifo_ok(before,after) or clocks.keys()!=loads.keys()
            or any(loads[k][0]>delay or loads[k][1]!=count for k,(delay,count) in clocks.items())):
        raise PlacementError("FIFO row placement lost a timing margin, ACK path or clock load")
    return shape
