"""Direct physical packing for wide mapped circuits with many repeated groups."""
from __future__ import annotations

from collections import Counter

from shamaos.hardware import bounded_facade as facade, partition_placement as place
from shamaos.hardware.local_router import ClockCapacityError
from shamaos.hardware.deferred_translation import trial_children, finish_parent


def dense_row(ctx, cid, ceiling):
    """Try real register/gate shapes once, retaining the standard row on failure."""
    cluster = ctx.clusters[cid]
    if not cluster["cell_ids"] or cid == ctx.plan["root_cluster"]:
        return None
    # Broad gate rows and control broadcasts often need a second block
    # between circuits for the individual input escapes.
    for fold, single in ((True,True),(True,False),(False,False)):
        try:
            leaf = place._place_leaf(ctx,cid,ctx.finalize_tracks,
                compact_cell_pitch=True, group_port_nets=True, low_profile=True,
                dense_leaf=True, packed_cells=True, single_gap=single,
                folded_gates=fold, folded_registers=fold)
        except ValueError:
            # The ordinary exhaustive row search still gets the original
            # child when these initial orientations cannot escape.
            continue
        pins = sorted((*leaf.ports.values(),*leaf.terminals.values()))
        if leaf.bounds.max.y > ceiling or any(p.z!=leaf.bounds.max.z for p in pins):
            continue
        # The next tier also needs space for an outward stair. Narrow
        # gates can accept a pitch of two locally, but a parent whose
        # direct handoff is obstructed may need its third column back.
        if any(b.x-a.x<3 and b.y==a.y for a,b in zip(pins,pins[1:])):
            continue
        leaf.packing.update(low_profile=True,dense_leaf=True,packed_cells=True,
                            gate_gap=1 if single else 2,stacked_rows=True)
        result = facade.EgressCluster(**vars(leaf),exposed_ports=dict(leaf.ports))
        return result
    return None


def _stack_order(ctx,cid,children):
    from shamaos.hardware.logic_compaction import _contacts
    index = {c.cluster_id:c for c in children}
    contacts = _contacts(ctx,cid,index)
    if not contacts:
        return children
    count = Counter(key for group in contacts for key,*_ in group)
    # Raise the most active contacts. Width breaks ties in favour of
    # keeping the wider circuit underneath when two tiers can share a face.
    return tuple(sorted(children,key=lambda c:(count[c.cluster_id]+len(c.exposed_ports),
                                               -c.bounds.size.x,c.cluster_id)))


def straight_ports(ctx,cid,children,ceiling):
    """Expose contiguous groups without a second bank of long X/Z trunks.

    A port-only subtree has no DFFs or internal logic. Keep children on
    the same face. With separate X columns each isolated data bit can run
    straight out, while clocks and any shared pin keep real routed trees.
    """
    from shamaos.hardware.io_compaction import _port_group
    if (cid not in ctx.port_ancestors or len(children)<2
            or any(_port_group(ctx,c.cluster_id) is None for c in children)):
        return None
    ready = trial_children(ctx,cid,children)
    height = ceiling-ctx.route_height(cid)
    try:
        packed,info = place._pack_children(ready,minimum_y=ctx.minimum_y,maximum_y=height,
            horizontal_layout="row",horizontal_gap=4,vertical_gap=384,align_south=True)
    except place.PlacementError:
        return None
    for mode in ("levels","direct"):
        for apron in (14,24,48,96):
            packing = dict(info,straight_ports=True)
            try:
                node = facade._connect_attempt(ctx,cid,packed,ceiling,packing,apron,dense=mode)
                if node.bounds.max.z!=max(x.bounds.max.z for x in packed)+apron:
                    continue
                facade._match_subtree(ctx,node)
                node.packing.update(export_apron=apron,export_apron_attempts=[],
                    original_io_egress_ports=len(node.exposed_ports))
                return finish_parent(node)
            except facade._NoLevelRun:
                break
            except (place.PlacementError,ClockCapacityError):
                continue
    return None


def dense_parent(ctx,cid,children,ceiling):
    """Fold whole groups at two-block vertical clearance and match their clocks."""
    strip = straight_ports(ctx,cid,children,ceiling)
    if strip is not None:
        return strip
    ready = trial_children(ctx,cid,children)
    order = _stack_order(ctx,cid,ready)
    banked = ctx.prefix_options(cid).get("prefix_banks",1)>1
    height = ceiling-ctx.route_height(cid)
    trials = ("row","compact") if banked else ("compact","row")
    seen = set()
    for layout in trials:
        try:
            packed,details = place._pack_children(order,minimum_y=ctx.minimum_y,maximum_y=height,
                horizontal_layout=layout,horizontal_gap=4,vertical_gap=2,align_south=True,row_gap=128)
        except place.PlacementError:
            continue
        signature = tuple((p.cluster_id,p.bounds.min) for p in packed)
        if signature in seen:
            continue
        seen.add(signature)
        padding = 0
        for _ in range(3):
            try:
                node = facade._connect_parent(ctx,cid,packed,ceiling,dict(details),clock_padding=padding)
                facade._match_subtree(ctx,node)
                node.packing.update(stacked_rows=True, clock_padding_blocks=padding)
                return finish_parent(node)
            except ClockCapacityError as exc:
                padding += 32*max(1,(exc.remaining_delay+95)//96)
            except place.PlacementError:
                break
    return None
