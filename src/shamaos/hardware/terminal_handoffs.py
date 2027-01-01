"""Remove backtracking at the shared terminals of bounded processor domains.

Each candidate keeps the gate netlist, original I/O strips and domain tree.
Moving a graph handoff requires both ends of the shared contact, any straight
passes between them, and the corresponding stair and trunk taps. The selector
checks cumulative repeater time across the entire handoff at every receiver.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import replace

from .external_router import _climb_headroom, _escape_points
from .leaf_trunks import verify_lower_rows
from .middle_wires import _recount
from .partition_placement import PlacementError
from .processor_channels import _isolate
from .route_timing import delay_reader


def _profile(tile, e):
    if e.escape_x is not None or e.wall_lead_z is not None or e.early_rise or e.branch_direction not in (-1, 1):
        raise PlacementError("expected an ordinary private stair")
    path = _escape_points(e.endpoint, e.escape_z, e.branch_x, tile.branch_y,
                          branch_direction=e.branch_direction)
    return set(path), _climb_headroom(path), e.branch_x


class _Route:
    def __init__(self, group, key, tile, net):
        self.group, self.key, self.tile, self.net = group, key, tile, net
        self.pins = (net.source, *net.sinks)
        self.eg = [tile.escapes[p.pos] for p in self.pins]
        self.direct = net.bit not in tile.tracks

    def shape(self, i, offset=0):
        if self.direct:
            a, b = sorted(p.pos.z for p in self.pins)
            p = self.pins[i].pos
            return {p.offset(dz=z-p.z) for z in range(a, b+1)}, set(), None
        e = self.eg[i]
        return _profile(self.tile, replace(e, branch_x=e.branch_x+offset))

    def translate(self, i, dx, offset):
        """A straight pass moves rigidly. A stair can turn toward its other side."""
        pins, escapes = [], {}
        for j, (p, e) in enumerate(zip(self.pins, self.eg, strict=True)):
            if self.direct or i == j:
                p = replace(p, pos=p.pos.offset(dx=dx))
                e = replace(e, endpoint=p.pos, branch_x=e.branch_x+dx+offset)
            pins.append(p)
            escapes[p.pos] = e
        return replace(self.net, source=pins[0], sinks=tuple(pins[1:])), escapes

    def savings(self, i, dx, offset):
        net, escapes = self.translate(i, dx, offset)
        old = delay_reader(self.tile)(self.net)
        new = delay_reader(replace(self.tile, escapes=escapes))(net)
        return [a.ticks-b.ticks for a,b in zip(old, new, strict=True)]


class _Lanes:
    """Store one sparse horizontal mask per occupied (Y,Z) row of a connector."""

    def __init__(self, group, branches):
        self.x = group.bounds.min.x-4
        self.width = group.bounds.size.x+8
        self.wires, self.heads = defaultdict(int), defaultdict(int)
        self.cols = 0
        for r in branches:
            for i in range(1 if r.direct else len(r.pins)):
                self.add(r.shape(i), 0)

    def add(self, shape, dx):
        active, heads, column = shape
        if column is not None:
            self.cols |= 1 << (column+dx-self.x)
        for p in active:
            self.wires[p.y,p.z] |= 1 << (p.x+dx-self.x)
        for p in heads:
            self.heads[p.y,p.z] |= 1 << (p.x+dx-self.x)

    def remove(self, shape):
        active, heads, column = shape
        if column is not None:
            self.cols &= ~(1 << (column-self.x))
        for p in active:
            self.wires[p.y,p.z] &= ~(1 << (p.x-self.x))
        for p in heads:
            self.heads[p.y,p.z] &= ~(1 << (p.x-self.x))

    @staticmethod
    def _exclude(taken, mask, offset):
        return mask & ~(taken >> offset if offset >= 0 else taken << -offset)

    def allow(self, shape, low, mask):
        """Each surviving bit j permits an X translation by low+j blocks."""
        active, heads, x = shape
        if x is not None:
            busy = self.cols | (self.cols >> 1) | (self.cols << 1)
            mask = self._exclude(busy, mask, x+low-self.x)
        for p in active:
            if not mask:
                return 0
            x, y, z = p.x+low-self.x, p.y, p.z
            if x < 4:
                mask &= ~((1 << (4-x))-1)
            mask &= (1 << max(0, self.width-4-x))-1
            occupied = self.heads.get((y,z), 0)
            for h in (y-1, y, y+1):
                v = self.wires.get((h,z), 0)
                occupied |= v | (v << 1) | (v >> 1)
                occupied |= self.wires.get((h,z-1), 0) | self.wires.get((h,z+1), 0)
            mask = self._exclude(occupied, mask, x)
        for p in heads:
            if not mask:
                return 0
            mask = self._exclude(self.wires.get((p.y,p.z), 0), mask, p.x+low-self.x)
        return mask


def _collect(node):
    """Only logic-only groups with ordinary staircases and axial passes qualify."""
    branches = []
    if not node.children or node.exposed_ports or node.facade_modules:
        return branches
    for k,t in node.modules.items():
        if t.physical.cell_origins or t.physical.constant_high or t.physical.north_constant_high:
            return []
        for net in t.physical.nets:
            r = _Route(node, k, t, net)
            if r.direct:
                if len(r.pins) != 2 or any(p.pos.x != net.source.pos.x or p.pos.y != net.source.pos.y
                                           for p in r.pins):
                    return []
            elif any(e.escape_x is not None or e.wall_lead_z is not None or e.early_rise
                     or e.branch_direction not in (-1, 1) for e in r.eg):
                return []
            branches.append(r)
    return branches


def _groups(root):
    pending = [root]
    groups = {}
    while pending:
        node = pending.pop()
        pending.extend(node.children)
        if parts := _collect(node):
            groups[node.cluster_id] = parts
    return groups


def _proposals(ctx, groups, threshold):
    """Find movable chains from one driven tap to the next driver's tap."""
    branches = [r for group in groups.values() for r in group]
    inputs = {(r.net.bit, r.net.source.pos):r for r in branches}
    if len(inputs) != len(branches):
        raise PlacementError("ambiguous graph handoff")
    found = []
    for a in branches:
        b = a.net.bit
        if a.direct or b in ctx.clock_signals:
            continue
        for i,p in enumerate(a.pins[1:], 1):
            chain = []
            c = inputs.get((b,p.pos))
            while c is not None and c.direct:
                chain.append((c, 0, 0))
                if len(chain) > len(groups):
                    raise PlacementError("cyclic graph handoff")
                c = inputs.get((b,c.pins[1].pos))
            if c is None:
                continue
            # Stay inside both previously occupied X intervals. Account for
            # the original physical reach of each possible stair reflection.
            sign = 1 if a.eg[0].branch_x > a.eg[i].branch_x else -1
            first = (a.eg[0].branch_x-a.eg[i].branch_x)*sign
            last = max((e.branch_x-c.eg[0].branch_x)*sign for e in c.eg)
            toward = sum((e.branch_x-c.eg[0].branch_x)*sign > 0 for e in c.eg[1:])
            if not toward or last < threshold:
                continue
            for oa in (0, -2*(a.eg[i].branch_x-p.pos.x)):
                for ob in (0, -2*(c.eg[0].branch_x-p.pos.x)):
                    lo = max(10, 10-sign*oa, 10-sign*ob)
                    hi = min(first-2-sign*oa, last-2-sign*ob)
                    if hi < lo or hi < threshold:
                        continue
                    if sign*(oa-ob) < 0 and toward < len(c.eg)-1:
                        continue
                    saving = 2*hi+sign*(oa+ob)
                    if saving >= 2*threshold:
                        route = ((a,i,oa), *chain, (c,0,ob))
                        found.append((saving*toward, b, lo, hi, sign, route))
    return sorted(found, key=lambda item: -item[0])


def _commit(ctx, root, touched, changed):
    """Update the graph inventory, including every inherited terminal table."""
    def visit(node):
        if not node.children:
            return node
        children = tuple(visit(c) for c in node.children)
        modules = dict(node.modules)
        for k,t in node.modules.items():
            if k not in touched:
                continue
            escapes, nets = dict(t.escapes), []
            for net in t.physical.nets:
                if net.bit not in touched[k]:
                    nets.append(net)
                    continue
                replacement, updated = touched[k][net.bit]
                for p in (net.source, *net.sinks):
                    del escapes[p.pos]
                if any(p in escapes for p in updated):
                    raise PlacementError("duplicate translated terminal")
                escapes.update(updated)
                nets.append(replacement)

            def bank(data):
                return {key:(changed[key],) if key in changed else value for key,value in data.items()}

            physical = replace(t.physical, nets=tuple(nets), input_ports=bank(t.physical.input_ports),
                               output_ports=bank(t.physical.output_ports))
            trial = replace(t, physical=physical, escapes=escapes)
            verify_lower_rows(trial)
            modules[k] = trial
        if (all(a is b for a,b in zip(children, node.children, strict=True))
                and all(k not in touched for k in node.modules)):
            return node
        terminals = {k:changed.get(k,p) for k,p in node.terminals.items()}
        contacts = {}
        for k,value in node.shared_contacts.items():
            a,b = value["source_terminal"], value["sink_terminal"]
            if changed.get(a) != changed.get(b):
                raise PlacementError("only one side of a shared contact moved")
            contacts[k] = dict(value, position=changed[a]) if a in changed else value
        trial = replace(node, children=children, modules=modules, terminals=terminals, shared_contacts=contacts)
        return (_recount if node.facade_modules else _isolate)(ctx, trial)
    return visit(root)


def shift_handoffs(ctx, root, *, threshold=100):
    """Admit a move only when it preserves every through-path and other fanout."""
    groups = _groups(root)
    lanes, touched, changed = {}, defaultdict(dict), {}
    for _,b,minimum,distance,sign,route in _proposals(ctx, groups, threshold):
        if any(b in touched.get(r.key, ()) for r,_,_ in route):
            continue
        low = minimum if sign > 0 else -distance
        high = distance if sign > 0 else -minimum
        mask = (1 << (high-low+1))-1
        shapes = []
        for r,i,off in route:
            k = r.group.cluster_id
            if k not in lanes:
                lanes[k] = _Lanes(r.group, groups[k])
            shape = r.shape(i, off)
            mask = lanes[k].allow(shape, low, mask)
            if not mask:
                break
            shapes.append((lanes[k], shape))
        if not mask:
            continue
        a, i, oa = route[0]
        c, _, ob = route[-1]
        # Repeater phase and tap order can disqualify a geometric minimum.
        for _ in range(18):
            if not mask:
                break
            bit = mask.bit_length()-1 if sign > 0 else (mask & -mask).bit_length()-1
            dx = bit+low
            mask ^= 1 << bit
            first = a.savings(i, dx, oa)
            if min(first) < 0:
                continue
            last = c.savings(0, dx, ob)
            if min(last)+first[i-1] < 0 or max(last)+first[i-1] <= 0:
                continue
            for r,j,off in route:
                touched[r.key][b] = r.translate(j, dx, off)
                for n,p in enumerate(r.pins):
                    if n == j or r.direct:
                        if p.pin in changed:
                            raise PlacementError("duplicate moved aperture")
                        changed[p.pin] = p.pos.offset(dx=dx)
            for lane, shape in shapes:
                lane.add(shape, dx)
            break
    lanes.clear()
    return _commit(ctx, root, touched, changed) if changed else root
