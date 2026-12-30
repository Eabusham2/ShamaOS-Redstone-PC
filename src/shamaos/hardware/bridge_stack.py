"""Fold the guarded display bridge using its original mapped cells.

Arrange the four decoder and handshake leaves in two columns. Keep the
storage groups rigid, then route the small port group at the top left.
Only the two south-facing connector rows use pitch two.
The caller owns a fresh private tree and checks the completed placement.
"""
from __future__ import annotations

from contextlib import nullcontext
from itertools import combinations

from . import bounded_facade as facade
from .deferred_translation import finish_parent, trial_children
from .io_compaction import _check_inventories
from .logic_compaction import _check_clocks, _positions
from .parent_density import bridge_columns
from .partition_placement import PlacementError
from ..model import Vec3


# Six blocks from the terminals to the branch, four to the crossover.
_ROUTING_HEIGHT = 10
_INPUTS = dict(clk=1, rst=1, pixel_valid=1, pixel_row=8, pixel_column=4, pixel_data=32, row_ready=1)
_OUTPUTS = dict(pixel_ready=1, pixel_drained=1, row_data=320, row_index=8, row_commit=1, row_select=180)


def _check_ports(ctx):
    actual = [(e["port_name"],e["port_index"],e["direction"])
              for e in ctx.plan["entities"] if e["kind"]=="port"]
    expected = {(name,i,direction) for direction,widths in (("input",_INPUTS),("output",_OUTPUTS))
                for name,width in widths.items() for i in range(width)}
    if len(actual)!=len(expected) or set(actual)!=expected:
        raise PlacementError("expected the complete guarded display bridge")


def check_bridge_timing(report):
    """Screen the local tower and lock projection before routing the shell.

    The definitive check still needs the complete board's harness delays.
    Register-to-output paths start at the matched edge and include clock-to-Q.
    """
    from ..display_timing import _margins
    expected = {(name,i) for name,width in _OUTPUTS.items() for i in range(width)}
    bounds = {}
    for path in report["register_to_output"]:
        key = path["port"], path["index"]
        if (key in bounds or path["clock"]!={"port":"clk","index":0}
                or path["mixed_clocks"] or path["generated_clock"]
                or not 0<=path["min_ticks"]<=path["max_ticks"]):
            raise PlacementError("ambiguous display register launch")
        bounds[key] = path["min_ticks"], path["max_ticks"]
    if bounds.keys()!=expected:
        raise PlacementError("missing display register launch")

    def delays(name):
        return [bounds[name,i] for i in range(_OUTPUTS[name])]

    phase = _margins(delays("row_data"),delays("row_select"),report["minimum_clock_period_ticks"])
    if not phase["phase_ok"]:
        raise PlacementError("unsafe local display lock timing")


def _by_registers(children, counts):
    """Match banks by actual DFF count across cluster renumbering."""
    result = {}
    for child in children:
        n = sum(kind=="DFF" for tile in child.all_modules().values()
                for kind in tile.physical.cell_types.values())
        if n in result:
            raise PlacementError("ambiguous display register bank")
        result[n] = child
    if result.keys()!=set(counts):
        raise PlacementError("unexpected display storage layout")
    return result


def _join(ctx, parent, parts, positions, roof, apron, *, ports):
    cid = parent.cluster_id
    trials = {p.cluster_id:p for p in trial_children(ctx,cid,parts)}
    if (positions is None or len(trials)!=len(parts) or trials.keys()!=positions.keys()
            or trials.keys()!=set(ctx.clusters[cid]["children"])):
        raise PlacementError("display bank does not fit its reserved levels")
    moved = []
    for key, point in positions.items():
        child = trials[key]
        base = child.bounds.min
        delta = Vec3(point.x-base.x, ctx.minimum_y+point.y-base.y, point.z-base.z)
        moved.append(child.translated(delta))
    if any(a.bounds.intersects(b.bounds) for a,b in combinations(moved,2)):
        raise PlacementError("display bank envelopes overlap")
    info = dict(horizontal_layout="display-bank",export_apron=apron,
                inward_stairs=True,display_export_pitch=2 if ports else 3)
    # Preserve the ordinary pin pitch in the decoder and every other
    # placement. No source or emitter state is modified by this scope.
    with bridge_columns(moved) if ports else nullcontext():
        trial = facade._connect_attempt(ctx,cid,tuple(moved),roof,info,apron,dense="levels")
    if trial.bounds.max.z!=max(c.bounds.max.z for c in moved)+apron:
        raise PlacementError("display connector row is buried")
    clocks = facade._match_subtree(ctx,trial)
    _check_clocks(ctx,cid,clocks)
    if cid==ctx.plan["root_cluster"]:
        _check_inventories(ctx,trial,clocks)
    return trial


def _row(ctx, parent, columns, roof, apron, *, ports=False):
    groups = tuple(c for column in columns for c in column)
    stacks = tuple(tuple(c.cluster_id for c in column) for column in columns)
    sizes = {p.cluster_id:p.bounds.size for p in groups}
    positions = _positions((stacks,),sizes,0,roof-ctx.minimum_y+1-_ROUTING_HEIGHT)
    return finish_parent(_join(ctx,parent,groups,positions,roof,apron,ports=ports))


def bridge_stack(ctx, root, ceiling):
    """Try the guarded 320-column, 180-row bridge without altering its ABI."""
    _check_ports(ctx)
    if root.cluster_id!=ctx.plan["root_cluster"] or not ctx.low_profile or not ctx.compact_routes:
        raise PlacementError("expected a compact display placement")
    original = _by_registers(root.children,(0,331))
    feeder,core = original[0],original[331]
    if feeder.children or len(feeder.exposed_ports)!=14 or len(core.exposed_ports)!=545:
        raise PlacementError("unexpected display contact groups")
    banks = _by_registers(core.children,(120,110,11,90))
    controls = banks[11]
    # The two address banks have no registers. They have different
    # numbers of public pins because they drive different guard groups.
    leaves = {len(c.exposed_ports):c for c in controls.children}
    if len(controls.children)!=4 or leaves.keys()!={10,13,48,60}:
        raise PlacementError("unexpected display decoder groups")
    limit = min(ceiling,ctx.minimum_y+299)
    # Each apron leaves room for the bank's stair turns, including
    # repeater padding for the 331 clock loads. The facade rejects
    # buried runs and checks every handoff against its neighbors.
    paired = _row(ctx,controls,((leaves[13],leaves[48]),(leaves[60],leaves[10])),
                  limit-2*_ROUTING_HEIGHT,27)
    body = _row(ctx,core,((banks[120],banks[110],paired,banks[90]),),
                limit-_ROUTING_HEIGHT,78,ports=True)
    body_size, strip = body.bounds.size, feeder.bounds.size
    if body_size.y<strip.y or body_size.z<strip.z:
        raise PlacementError("display control strip exceeds storage bank")
    positions = {body.cluster_id:Vec3(0,0,0),
                 feeder.cluster_id:Vec3(-strip.x-4,body_size.y-strip.y,body_size.z-strip.z)}
    return _join(ctx,root,(feeder,body),positions,limit,24,ports=True)
