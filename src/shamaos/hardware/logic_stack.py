"""Place the registered connector below the processor output wires.

The original mapped gates stay in their own leaves. Compress the wide
fallback leaves, interleave short gate rows, and rematch the shared clock
over both the original ports and the inter-group connections.
"""
from __future__ import annotations

from dataclasses import replace
from itertools import combinations, permutations

from . import bounded_facade as facade, middle_wires
from .deferred_translation import trial_children, finish_parent
from .io_compaction import _check_inventories
from .leaf_trunks import verify_lower_rows
from .local_router import ClockCapacityError, frontier_order
from .logic_compaction import _contacts, _score, _check_clocks
from .partition_placement import PlacementError, _place_leaf
from .track_compaction import clock_row_moves
from ..model import Vec3


def _banks(ctx, root):
    """Recognize the complete interface and its clocked banks by function."""
    if root.cluster_id != ctx.plan["root_cluster"] or not ctx.low_profile or not ctx.compact_routes:
        raise PlacementError("expected a compact connecting-logic root")
    expected = {(direction, name, i) for direction,name,width in (
        ("input", "shell_in", 225), ("output", "shell_out", 188)) for i in range(width)}
    pins = [(e["direction"], e["port_name"], e["port_index"]) for e in ctx.plan["entities"]
            if e["kind"]=="port"]
    if len(pins)!=len(expected) or set(pins)!=expected:
        raise PlacementError("incomplete connecting-logic interface")
    banks = {}
    for child in root.children:
        registers = sum(t.physical.cell_template(name).edge_triggered for t in child.all_modules().values()
                        for name in t.physical.cell_types)
        if registers in banks:
            raise PlacementError("ambiguous connecting-logic banks")
        banks[registers] = child
    if ({k:(len(c.children),len(c.exposed_ports)) for k,c in banks.items()} !=
            {0:(0,46),57:(2,26),105:(4,170),190:(4,171)}):
        raise PlacementError("unexpected registered connecting-logic layout")
    return banks


def _short_leaf(ctx, node, small):
    """Refit the wide output strips and the deep control row.

    Keep the other cells in their original layouts. In particular, folding
    every wide row can consume the shortest register feedback margin.
    """
    if (small and node.bounds.size.x<640) or (not small and node.bounds.size.z<180):
        return node
    key = node.cluster_id
    ph = node.modules["leaf",key].physical
    order = sorted(ph.cell_origins,key=lambda k:ph.cell_origins[k].x)
    if not small:
        active = replace(ph,narrow_registers=True,narrow_gates=True,narrow_drivers=True,
                         packed_cells=True,folded_registers=True,folded_gates=True)
        order = frontier_order(active,order)
    trial = _place_leaf(ctx,key,ctx.finalize_tracks,compact_cell_pitch=True,group_port_nets=True,
            low_profile=True,dense_leaf=True,packed_cells=True,cell_order=order,single_gap=False,
            folded_gates=True,folded_registers=True,contact_clearance=44 if small else 32)
    contacts = sorted((*trial.ports.values(),*trial.terminals.values()))
    if (trial.unique_blocks>=node.unique_blocks or trial.bounds.size.y>node.bounds.size.y
            or any(a.y==b.y and b.x-a.x<3 for a,b in zip(contacts,contacts[1:]))):
        return node
    return facade.EgressCluster(**vars(trial),exposed_ports=dict(trial.ports))


def _tiers(sizes, rows, alignment=0):
    """Align all south faces. Leave four columns laterally and two levels vertically."""
    widths = [sum(sizes[k].x+4 for k in row)-4 for row in rows]
    width = max(widths)
    depth = max(s.z for s in sizes.values())
    y, placed = 0, {}
    for row,span in zip(rows,widths,strict=True):
        x = (width-span)*alignment//2
        for k in row:
            placed[k] = Vec3(x,y,depth-sizes[k].z)
            x += sizes[k].x+4
        y += max(sizes[k].y for k in row)+2
    return placed,width,y-2


def _interleave(ctx, cid, parts):
    """Share a tier where two narrow rows fit alongside one another."""
    links = _contacts(ctx,cid,parts)
    if links is None or len(parts)!=4:
        raise PlacementError("need four gate rows with accessible terminals")
    sizes = {k:c.bounds.size for k,c in parts.items()}
    choices = []
    for a,b,c,d in permutations(parts):
        for i in range(3):
            rows = [(c,),(d,)]
            rows.insert(i,(a,b))
            for align in (0,1,2):
                poses,width,height = _tiers(sizes,rows,align)
                cost,span,_ = _score(poses,sizes,links,rise_offset=4)
                choices.append(((width,span,height,cost,tuple(rows),align),poses))
    return min(choices,key=lambda p:p[0])[1]


def _join(ctx, cid, parts, poses, ceiling, apron):
    if poses.keys()!=parts.keys() or poses.keys()!=set(ctx.clusters[cid]["children"]):
        raise PlacementError("connecting-logic placement changed the circuit inventory")
    moved = []
    for key,p in poses.items():
        child = parts[key]
        base = child.bounds.min
        moved.append(child.translated(Vec3(p.x-base.x,ctx.minimum_y+p.y-base.y,p.z-base.z)))
    if any(a.bounds.intersects(b.bounds) for a,b in combinations(moved,2)):
        raise PlacementError("overlapping connecting-logic bands")
    info = dict(horizontal_layout="connector-stack",child_order=list(poses),export_apron=apron)
    trial = facade._connect_attempt(ctx,cid,tuple(moved),ceiling,info,apron,dense="levels")
    if trial.bounds.max.z!=max(c.bounds.max.z for c in moved)+apron:
        raise PlacementError("buried connecting-logic contacts")
    clocks = facade._match_subtree(ctx,trial)
    _check_clocks(ctx,cid,clocks)
    if cid==ctx.plan["root_cluster"]:
        _check_inventories(ctx,trial,clocks)
    return trial


def rematch(ctx,node):
    """Reclaim the clock corridor with the full facade in the overlap test."""
    steps = clock_row_moves(node.modules | node.facade_modules,ctx.clock_signals,ctx.clock_port_entities)
    if not steps:
        return node
    trial = node.translated(Vec3(0,0,0))
    changed = set()
    tiles = trial.modules | trial.facade_modules
    for key,b,clock,delta in steps:
        tile = tiles[key]
        if clock:
            changed.add(key)
            tile.tracks[b] += delta//tile.row_pitch
            for point in tile._balanced_positions.pop(b):
                del tile.overrides[point]
            del tile.clock_delays[b]
        else:
            tile.row_offsets[b] = tile.row_offsets.get(b,0)+delta
    try:
        clocks = facade._match_subtree(ctx,trial)
        for key in changed:
            facade._check_clock_data_isolation(tiles[key],ctx.clock_signals,ctx.minimum_y,node.bounds.max.y)
        for tile in tiles.values():
            verify_lower_rows(tile)
        trial = middle_wires._recount(ctx,trial)
    except (PlacementError,ClockCapacityError):
        return node
    _check_clocks(ctx,node.cluster_id,clocks)
    return trial if middle_wires._fits(node,trial) else node


def _row(ctx,node,ceiling,small,share):
    cid = node.cluster_id
    leaves = tuple(_short_leaf(ctx,c,small) for c in node.children)
    if not share and all(a is b for a,b in zip(leaves,node.children,strict=True)):
        return node
    parts = {c.cluster_id:c for c in trial_children(ctx,cid,leaves)}
    if share:
        poses = _interleave(ctx,cid,parts)
    else:
        poses,_,_ = _tiers({k:c.bounds.size for k,c in parts.items()},[(k,)for k in parts])
    # The 58-contact controller needs two extra six-block stair lanes.
    apron = 48 if len(node.ports)==58 else 36
    return finish_parent(_join(ctx,cid,parts,poses,ceiling,apron))


def _body(ctx,node,ceiling,registers):
    widest = sorted(node.children,key=lambda c:-c.bounds.size.x)[:2] if registers!=57 else []
    share = {c.cluster_id for c in widest}
    children = tuple(_row(ctx,c,ceiling-10,registers==57,c.cluster_id in share) for c in node.children)
    cid = node.cluster_id
    parts = {c.cluster_id:c for c in trial_children(ctx,cid,children)}
    poses,_,_ = _tiers({k:c.bounds.size for k,c in parts.items()},[(k,)for k in parts])
    apron = {57:30,105:84,190:108}[registers]
    trial = finish_parent(_join(ctx,cid,parts,poses,ceiling,apron))
    return rematch(ctx,middle_wires.fold_frame(ctx,trial))


def logic_stack(ctx,root,ceiling):
    """Keep the narrow pin bank below the output bank at the same south face."""
    banks = _banks(ctx,root)
    limit = min(ceiling,200)
    groups = [_body(ctx,banks[n],limit-10,n) for n in (105,190,57)]
    feeder = banks[0]
    parts = {c.cluster_id:c for c in trial_children(ctx,root.cluster_id,(feeder,*groups))}
    sizes = {k:c.bounds.size for k,c in parts.items()}
    width = sum(c.bounds.size.x+4 for c in groups)-4
    depth = max(c.bounds.size.z for c in groups)
    height = max(c.bounds.size.y for c in groups)
    edge = groups[-1].bounds.size
    pin = feeder.bounds.size
    if pin.x>edge.x or pin.z>depth or edge.y+pin.y+2>height:
        raise PlacementError("insufficient space below connector bank")
    poses = {feeder.cluster_id:Vec3(width-edge.x+(edge.x-pin.x)//2,0,depth-pin.z)}
    x = 0
    for c in groups:
        size = sizes[c.cluster_id]
        poses[c.cluster_id] = Vec3(x,height-size.y if c is groups[-1] else 0,depth-size.z)
        x += size.x+4
    return _join(ctx,root.cluster_id,parts,poses,limit,36)

def check_logic_timing(previous, updated):
    """Do not let a shorter internal path hide a slower interface class."""
    if updated["registers"]!=352 or len(updated["domains"])!=1:
        raise PlacementError("connecting-logic clock inventory changed")
    domain, = updated["domains"]
    if (domain["clock"]!={"port":"shell_in", "index":67} or domain["clock_skew_ticks"]
            or domain["max_clock_ticks"]>previous["domains"][0]["max_clock_ticks"]):
        raise PlacementError("connecting-logic clock moved outside the matched range")
    for group in ("input_to_output", "input_to_register", "register_to_output"):
        old,new = previous[group],updated[group]
        labels = lambda rows: sorted((p["port"],p["index"]) for p in rows)
        if labels(old)!=labels(new) or max(p["max_ticks"] for p in new)>max(p["max_ticks"] for p in old):
            raise PlacementError("connecting-logic transfer inventory changed or became slower")
