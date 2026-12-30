"""Use both sides of the branch plane inside already matched logic groups.

Only the portions north of every cell face, direct turn and port stair
are eligible. Gate bodies, clock programming and terminal coordinates
within the group are unchanged. LocalTile uses three blocks of vertical
separation on either side and one additional flat step on the lower tap.
"""
from __future__ import annotations

from dataclasses import replace

from ..model import Vec3
from .device_rows import _sweep
from .internal_routes import _project
from .route_timing import delay_reader


def _channels(tile):
    """Return an X interval and last safe northbound landing for each trunk."""
    parent = tile.physical.top.startswith("domain-") and not tile.physical.cell_origins
    if not parent and (not tile.physical.top.startswith("leaf-") or not tile.physical.cell_origins):
        return None
    if tile.trunk_y-tile.branch_y!=4 or tile.row_pitch!=4 or not tile.escapes:
        return None
    if not parent:
        # A redstone torch strongly powers the block above it, which can
        # drive dust on the next block. Check the real template heights,
        # including the bodies that extend behind their front contacts.
        floor = tile.branch_y-3
        if any(p.pos.y>floor-3 for p in tile.physical._iter_local_placements("height-check")):
            return None
    # The closest direct cell turn can extend two blocks in front of a
    # face. Protect that dust and an additional air block above each riser.
    front = min(p.z for p in tile.escapes)
    front = min(front,min((p.z for p in tile.physical.cell_origins.values()),default=front))
    limit = front-9
    intervals = {}
    columns = []
    for net in tile.physical.nets:
        if net.bit not in tile.tracks:
            continue
        arms = [tile.escapes[pin.pos] for pin in (net.source,*net.sinks)]
        if any(arm.branch_direction!=-1 or arm.escape_x is not None or arm.wall_lead_z is not None
               for arm in arms):
            return None
        xs = [arm.branch_x for arm in arms]
        columns.extend(xs)
        end = min(a.escape_z for a in arms)
        limit = min(limit,end-14)
        intervals[net.bit] = min(xs),max(xs),end-12,len(xs)
    columns.sort()
    if any(b-a<2 for a,b in zip(columns,columns[1:])) or intervals.keys()!=tile.tracks.keys():
        return None
    return limit,intervals


def verify_lower_rows(tile):
    """Validate a replayed selection independently of the ordering heuristic."""
    if type(tile.lower_bits) is not frozenset or any(type(b) is not int for b in tile.lower_bits):
        raise ValueError("invalid lower wire inventory")
    if not tile.lower_bits:
        return
    paths = _channels(tile)
    if paths is None or not tile.lower_bits <= tile.row_offsets.keys():
        raise ValueError("retained components cannot import a lower system trunk")
    limit,spans = paths
    if not tile.lower_bits <= spans.keys() or tile.lower_bits & (tile._balanced_positions.keys() | tile.clock_delays.keys()):
        raise ValueError("invalid lower wire or programmed clock")
    for net in tile.physical.nets:
        if net.bit in tile.lower_bits and any(end.pin=="C" and end.name in tile.physical.cell_types
            and tile.physical.cell_template(end.name).edge_triggered for end in net.sinks):
            raise ValueError("register clock cannot use the lower data plane")
    levels = {False: {}, True: {}}
    for bit,(a,b,ceiling,_) in spans.items():
        lower = bit in tile.lower_bits
        pitch = 4 if lower else 3
        z = tile.track_z(bit)
        if z > (limit if lower else ceiling):
            raise ValueError("retained wire enters an approach or gate")
        rows = levels[lower]
        for level in range(z-pitch+1,z+pitch):
            if any(a<=right+2 and left<=b+2 for left,right in rows.get(level,())):
                raise ValueError("retained parallel trunks lack electrical clearance")
        rows.setdefault(z,[]).append((a,b))


def _move(tile, clocks, channels, *, fanout, freeze_upper=False):
    limit,spans = channels
    fixed = set(clocks) | tile._balanced_positions.keys() | tile.clock_delays.keys()
    lower = set()
    old = {bit:tile.track_z(bit) for bit in spans}
    changes = dict(tile.row_offsets)
    rows = {}
    def priority(k):
        return (old[k]-limit)*(spans[k][3] if fanout else 1),k

    for bit in sorted(spans,key=priority):
        if bit in fixed or old[bit]>=limit:
            continue
        left,right,_,_ = spans[bit]
        for z in range(limit,old[bit],-4):
            if all(right+3<=a or b+3<=left for a,b in rows.get(z,())):
                rows.setdefault(z,[]).append((left,right))
                lower.add(bit)
                changes[bit] = changes.get(bit,0)+z-old[bit]
                break
    if not lower:
        return tile
    # Move remaining upper wires only within their original order. A
    # matched clock holds its exact old row, including all branch overrides.
    upper = [k for k in spans if k not in lower]
    def ceiling(i,end):
        bit = upper[i]
        cap = old[bit] if bit in fixed else spans[bit][2]
        return cap if end is None else min(cap,end)
    if upper and not freeze_upper:
        assigned = _sweep([spans[k][:2] for k in upper],[old[k] for k in upper],ceiling,pitch=3,separation=3)
        for k,z in zip(upper,assigned,strict=True):
            if z>old[k]:
                changes[k] = changes.get(k,0)+z-old[k]
    trial = replace(tile,row_offsets=changes,lower_bits=frozenset(lower))
    verify_lower_rows(trial)
    before,after = delay_reader(tile),delay_reader(trial)
    for net in tile.physical.nets:
        if net.bit in old and old[net.bit]!=trial.track_z(net.bit):
            for a,b in zip(before(net),after(net),strict=True):
                if (a.source,a.sink)!=(b.source,b.sink):
                    raise ValueError("lower layer lost its original sink")
                if b.ticks>a.ticks:
                    return tile
    return trial if _project((trial,))<=_project((tile,)) else tile


def lower_leaf(tile, clocks):
    if tile.lower_bits or len(tile.tracks)<2:
        return tile
    channels = _channels(tile)
    if channels is None:
        return tile
    first = _move(tile,clocks,channels,fanout=False)
    if not any(s[3]>2 and k not in clocks for k,s in channels[1].items()):
        return first
    second = _move(tile,clocks,channels,fanout=True)
    if first.row_offsets==second.row_offsets and first.lower_bits==second.lower_bits:
        return first
    def rank(result):
        saved = sum((result.track_z(k)-tile.track_z(k))*s[3] for k,s in channels[1].items())
        return _project((result,)),-saved
    return min((first,second),key=rank)


def _lower_parent(context, node):
    """Keep sibling planes and the exposed facade in their checked positions."""
    if not node.children or not node.modules or node.packing.get("clock_padding_blocks"):
        return node,0
    if context.prefix_options(node.cluster_id).get("prefix_banks",1)>1:
        return node,0
    all_tiles = (*node.modules.values(),*node.facade_modules.values())
    points = [p for tile in all_tiles for p in tile.escapes]
    if not points or any(t.lower_bits for t in all_tiles):
        return node,0
    # Stay clear of every direct turn and high approach in sibling domains.
    north = min(min(points,key=lambda p:p.z).z-9,
                min(e.escape_z for t in all_tiles for e in t.escapes.values())-14)
    roof = max(child.bounds.max.y for child in node.children)
    columns = sorted(e.branch_x for t in all_tiles for e in t.escapes.values() if e.branch_direction)
    if any(b-a<2 for a,b in zip(columns,columns[1:])):
        return node,0
    # Different domains can share a row on the original upper plane.
    # Only one takes the new plane. Keep the best reduction in wire length.
    best, winner, count = 0,node,0
    for key,tile in node.modules.items():
        if len(tile.tracks)<2 or tile.branch_y<roof+6:
            continue
        group = _channels(tile)
        if group is None:
            continue
        cutoff,spans = group
        candidate = _move(tile,context.clock_signals,(min(cutoff,north),spans),
                          fanout=True,freeze_upper=True)
        saved = sum((candidate.track_z(bit)-tile.track_z(bit))*values[3]
                    for bit,values in spans.items())
        if saved>best:
            winner = replace(node, modules={**node.modules,key:candidate})
            best,count = saved,len(candidate.lower_bits)
    return winner,count


def lower_group(context,node):
    """Recount only a bounded, fully connected group after clock matching."""
    from .logic_compaction import _better_group, _refresh_envelope
    from .partition_placement import PlacementError

    if (not getattr(context,"native_layout",False) or node.unique_blocks>=1_000_000
            or not context.compact_routes):
        return node

    changed = 0
    def visit(child):
        nonlocal changed
        modules = child.modules
        if not child.children:
            key = ("leaf",child.cluster_id)
            original = modules.get(key)
            if original is not None:
                trial = lower_leaf(original,context.clock_signals)
                if trial is not original:
                    changed += len(trial.lower_bits)
                    modules = {**modules,key:trial}
        # _refresh_envelope updates every descendant's bounds. Never pass
        # it a child record owned by the fallback or another candidate.
        return replace(child,modules=modules,children=tuple(visit(c) for c in child.children),
                       packing=dict(child.packing))

    trial = visit(node)
    trial, parent_count = _lower_parent(context,trial)
    changed += parent_count
    if not changed:
        return node
    try:
        _refresh_envelope(context,trial)
    except PlacementError:
        return node
    if any(getattr(trial.bounds.size,k)>getattr(node.bounds.size,k) for k in "xyz"):
        return node
    # A shortened row can leave the first chunk almost empty. Compare
    # the original pin frame and the original north edge on equal terms.
    gap = node.bounds.min.z-trial.bounds.min.z
    if gap:
        from .io_compaction import _measure
        flush = trial.translated(Vec3(0,0,gap))
        if _measure(flush)<_measure(trial):
            trial = flush
    if not _better_group(context,node,trial):
        return node
    trial.packing.update(lower_data_trunks=changed,prior_group_blocks=node.unique_blocks)
    if parent_count:
        trial.packing["lower_parent_trunks"] = parent_count
    return trial


def close_leaf_buses(context, node):
    """Use free space after the last clock match, even if an early refit lost.

    Existing upper and lower data wires keep their exact positions unless
    replaced by a complete shorter bus. Clock contacts and repeater delays
    remain fixed. Compare the union with all surrounding wires attached.
    """
    from .leaf_bridges import rewire
    from .logic_compaction import _better_group, _refresh_envelope
    from .partition_placement import PlacementError

    if not getattr(context, "native_layout", False) or node.unique_blocks >= 1_000_000:
        return node
    changes = 0

    def visit(child):
        nonlocal changes
        modules, packing = child.modules, dict(child.packing)
        if not child.children:
            key = ("leaf", child.cluster_id)
            if key in modules:
                result = rewire(modules[key], context.clock_signals, fixed=True)
                if result:
                    tile, count = result
                    changes += count
                    packing["raised_buses"] = packing.get("raised_buses", 0) + count
                    modules = {**modules, key:tile}
        return replace(child, modules=modules, packing=packing, children=tuple(visit(c) for c in child.children))

    try:
        trial = visit(node)
        if not changes:
            return node
        _refresh_envelope(context,trial)
    except PlacementError:
        return node
    return trial if _better_group(context, node, trial) else node
