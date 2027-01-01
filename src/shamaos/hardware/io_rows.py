"""Tighten wiring in a private, previously routed I/O chip.

Split out the original pin domains only after both families of staircase
and trunk have cleared each other. At every level restore the same absolute
south face before rejoining the parent. The final replay and path checks
in processor_refresh are mandatory before publishing a placement.
"""
from __future__ import annotations

from dataclasses import replace

from ..model import Vec3
from . import bounded_facade as facade, interior_rows, io_compaction, nested_tracks
from .deferred_translation import _move_owned, _Trial, finish_parent
from .leaf_trunks import _channels
from .local_router import ClockCapacityError
from .partition_placement import PlacementError
from .processor_array import _preserves_links
from .processor_channels import _isolate


LAYOUTS = {
    "u_input": "centered-ports",
    "u_input_capture": "centered-ports",
    "u_shell_logic": "connector-stack",
    "u_display_bridge": "display-bank",
}


def _visit(ctx, node, fit):
    if not node.children:
        return node
    children = tuple(_visit(ctx, child, fit) for child in node.children)
    return fit(ctx, interior_rows._refresh(ctx, node, children))


def interiors(ctx, root):
    """Reclaim single-face clearance inside logic-only child rows."""
    result = _visit(ctx, root, interior_rows._shorten)
    io_compaction._check_inventories(ctx, result, facade._match_subtree(ctx, result))
    return result


def _combined(node):
    """Make the isolation and timing checks cover internal and exposed wires."""
    if (node.modules.keys() & node.facade_modules.keys()
            or node.shared_contacts.keys() & node.facade_contacts.keys()):
        raise PlacementError("ambiguous I/O routing domain")
    return replace(node, modules={**node.modules, **node.facade_modules}, facade_modules={},
                   shared_contacts={**node.shared_contacts, **node.facade_contacts}, facade_contacts={})


def _split(node, combined):
    return replace(node, modules={k:combined.modules[k] for k in node.modules},
                   facade_modules={k:combined.modules[k] for k in node.facade_modules},
                   packing=combined.packing, bounds=combined.bounds, unique_blocks=combined.unique_blocks)


def _limit(node, front, rear):
    """Bound a flat cut by direct stair lengths and both trunk landings."""
    limit = front-rear-6
    for tile in (*node.modules.values(), *node.facade_modules.values()):
        phy = tile.physical
        if phy.cell_origins or phy.constant_high or phy.north_constant_high:
            return 0
        for net in phy.nets:
            ends = net.source, *net.sinks
            if net.bit not in tile.tracks:
                if len(net.sinks) != 1:
                    return 0
                a,b = sorted((e.pos for e in ends), key=lambda p:p.z)
                if a.x != b.x or a.z == b.z:
                    return 0
                if b.z > rear >= a.z:
                    height = abs(b.y-a.y)
                    needed = max(6, 4+height+2*max(0, (height-1)//10))
                    limit = min(limit, b.z-a.z-needed)
                continue
            for end in ends:
                p = end.pos
                if p.z <= rear:
                    continue
                arm = tile.escapes[p]
                if (arm.escape_x is not None or arm.wall_lead_z is not None or
                        arm.early_rise or arm.branch_direction != -1):
                    return 0
                free = arm.escape_z-tile.track_z(net.bit)-(14 if net.bit in tile.lower_bits else 12)
                spare = p.z-arm.escape_z-3 if p.z == front else 0
                limit = min(limit, free+spare)
    return min(60, limit)


def _trial(ctx, original, node, rear, distance, advance):
    """Try a cut using private clock overrides. Commit only a checked union."""
    def shift(p):
        return p.offset(dz=-distance) if p.z > rear else p

    def positions(table):
        return {key:shift(p) for key,p in table.items()}

    def contacts(table):
        return {key:dict(r, position=shift(r["position"])) for key,r in table.items()}

    def modules(table):
        result = {}
        for key,tile in table.items():
            moved = interior_rows._slide(tile, node.bounds.max.z, distance, cut=rear, advance=advance)
            result[key] = replace(moved, overrides=dict(moved.overrides),
                                  clock_delays=dict(moved.clock_delays),
                                  _balanced_positions=dict(moved._balanced_positions))
        return result

    # A failed clock match must never leave modified child overrides behind.
    children = tuple(_Trial(c, (), Vec3(0, 0, -distance if c.bounds.max.z > rear else 0))
                     for c in node.children)
    changed = replace(node, children=children, modules=modules(node.modules),
                      facade_modules=modules(node.facade_modules), ports=positions(node.ports),
                      exposed_ports=positions(node.exposed_ports), terminals=positions(node.terminals),
                      shared_contacts=contacts(node.shared_contacts), facade_contacts=contacts(node.facade_contacts))
    facade._match_subtree(ctx, changed)
    complete = _combined(changed)
    if not _preserves_links(_combined(original), complete):
        raise PlacementError("slower I/O handoff")
    tested = _isolate(ctx, complete)
    if (tested.unique_blocks >= original.unique_blocks or
            tested.bounds.max != original.bounds.max.offset(dz=-distance)):
        raise PlacementError("I/O cut changed a lane or saved no blocks")
    return replace(changed, bounds=tested.bounds, unique_blocks=tested.unique_blocks)


def _cut(ctx, node, *, interior=False, advance=False):
    if not node.children or not node.exposed_ports:
        return node
    faces = sorted({c.bounds.max.z for c in node.children})
    front = node.bounds.max.z
    if interior:
        # The second cut crosses a bank of rigid port leaves, never a cell.
        if len(faces) != 2:
            return node
        rear = faces[0]
        bank = [c for c in node.children if c.bounds.max.z > rear]
        if any(c.children or not c.exposed_ports or c.facade_modules or
               any(t.physical.cell_origins for t in c.modules.values()) for c in bank):
            return node
        room = min(c.bounds.min.z for c in bank)-rear-4
    else:
        rear = faces[-1]
        room = front-rear
    options = [node]
    if advance:
        combined = _combined(node)
        try:
            packed = interior_rows._ramps(ctx, combined, rear, mixed=True)
            if packed is not combined:
                options.insert(0, _split(node, packed))
        except ValueError:
            pass
    for shape in options:
        cap = min(room, _limit(shape, front, rear))
        if advance:
            # Search coarse fractions on long runs, then individual blocks
            # near the two six-block bends where the clearance is tight.
            steps = (cap, 3*cap//4, 2*cap//3, cap//2, cap//3, min(12,cap),
                     *(min(d,cap) for d in range(10,-1,-1)))
        else:
            steps = (cap, 2*cap//3, cap//2, cap//3, min(4,cap), min(2,cap), 1)
        for distance in dict.fromkeys(steps):
            if distance > cap or distance < 0 or (not distance and shape is node):
                continue
            try:
                trial = _trial(ctx, node, shape, rear, distance, advance)
            except (ValueError, PlacementError, ClockCapacityError):
                continue
            result = finish_parent(trial)
            _move_owned(result, Vec3(0, 0, distance), {})
            # Packing stores the original router inputs, not a substitute
            # for the measured extents or actual face-to-contact distances.
            return result
    return node


def _nest(ctx, node):
    """Shorten neighboring runs across port groups. Keep matched rows fixed."""
    combined = _combined(node)
    if len({t.branch_y for t in combined.modules.values()}) != 1:
        return node
    runs = {}
    for key,tile in combined.modules.items():
        if not tile.tracks:
            continue
        channel = _channels(tile)
        egress = key[0] == "egress"
        if not channel and (not egress or tile.lower_bits):
            return node
        clocks = ctx.clock_port_entities if egress else ctx.clock_signals
        for net in tile.physical.nets:
            bit = net.bit
            if bit not in tile.tracks:
                continue
            ends = [tile.escapes[p.pos] for p in (net.source, *net.sinks)]
            if any(e.branch_direction != -1 for e in ends):
                return node
            lower = bit in tile.lower_bits
            cap = channel[0] if lower else min(e.escape_z for e in ends)-12
            clock = bit in tile.clock_delays or bit in clocks
            runs[key,bit] = tile.track_z(bit), cap, tuple(e.branch_x for e in ends), lower, clock
    try:
        rows = nested_tracks._order(runs, hold=True)
        if not rows or sum(z-runs[key][0] for key,z in rows.items()) < 20:
            return node
        trial = nested_tracks._materialize(ctx, combined, runs, rows)
    except (PlacementError, ValueError, ClockCapacityError):
        return node
    if trial.unique_blocks >= node.unique_blocks or trial.bounds.max != node.bounds.max:
        return node
    return _split(node, trial)


def connect(ctx, root):
    """Tighten pin approaches and the gap in front of a centered port bank."""
    mixed = root.packing.get("horizontal_layout") != "centered-ports"

    def fit(ctx, node):
        if not node.exposed_ports:
            return node
        for tile in (*node.modules.values(), *node.facade_modules.values()):
            phy = tile.physical
            if phy.cell_origins or phy.constant_high or phy.north_constant_high:
                return node
        result = _cut(ctx, node, advance=mixed)
        return _nest(ctx, result) if mixed else result

    result = _visit(ctx, root, fit)
    if not mixed:
        result = _cut(ctx, result, interior=True)
        from .io_fringe import fit as inset
        result = inset(ctx, result)
    io_compaction._check_inventories(ctx, result, facade._match_subtree(ctx, result))
    return result
