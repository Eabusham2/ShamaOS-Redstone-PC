"""Orient arithmetic and control cells before routing the complete leaf.

Work in local X coordinates. One-hot rows, carry chains and mux groups
often have complementary orientations even when their order is fixed.
"""
from collections import defaultdict
from dataclasses import replace

from .logic import equivalent_inputs, normalize_cell_type


def chain_order(physical, order):
    """Keep single-destination datapaths consecutive, including carry chains."""
    after, prior = {}, {}
    for net in physical.nets:
        if len(net.sinks) != 1:
            continue
        a, b = net.source.name, net.sinks[0].name
        if (a == b or a not in physical.cell_types or b not in physical.cell_types
                or net.sinks[0].pin == "C" and physical.cell_template(b).edge_triggered):
            continue
        if a not in after and b not in prior:
            after[a], prior[b] = b, a
    result = {}
    for name in [n for n in order if n not in prior] + list(order):
        while name is not None and name not in result:
            result[name] = None
            name = after.get(name)
    return tuple(result)


def orient_row(physical, order, *, gap, clock_bits=()):
    """Try mirrored bodies and legal permutations of equal-polarity inputs.

    Score only internal pins. Public contacts will get their own column
    assignment later. Never change the signal ID, fanout or pin labels.
    """
    if not physical.packed_cells or physical.cell_poses:
        return physical
    origin, template, xs = {}, {}, {}
    cursor = 0
    for name in order:
        t = template[name] = physical.cell_template(name)
        origin[name] = cursor
        xs[name] = {pin: cursor + p.x for pin, p in t.pins.items()}
        cursor += t.width + gap

    links = defaultdict(list)
    for net in physical.nets:
        if net.bit in clock_bits:
            continue
        ends = [(ep.name, ep.pin) for ep in (net.source, *net.sinks) if ep.name in xs]
        if len(ends) < 2:
            continue
        for name in sorted({cell for cell, _ in ends}):
            local = [pin for cell, pin in ends if cell == name]
            others = [(cell, pin) for cell, pin in ends if cell != name]
            if others:
                links[name].append((local, others, len(net.sinks) == 1))

    poses = {}
    for walk in (order, reversed(order)):
        for name in walk:
            t = template[name]
            kind = normalize_cell_type(t.cell_type)
            if (not links[name] or t.edge_triggered or "Y" not in t.pins or
                    kind in ("CLOCK_OR", "CLOCK_GUARD", "WRITE_GUARD")):
                continue
            spans, targets = [], {}
            for local, others, single in links[name]:
                remote = [xs[cell][pin] for cell, pin in others]
                low, high = min(remote), max(remote)
                spans.append((local, low, high, single))
                for pin in local:
                    targets[pin] = low + high

            def cost(positions):
                wire = 0
                for local, low, high, single in spans:
                    for pin in local:
                        low, high = min(low, positions[pin]), max(high, positions[pin])
                    # Only adjacent one-to-one data signals can turn in
                    # front of both cells and avoid two raised branches.
                    direct = single and 2 <= high - low <= 4
                    wire += high - low - (20 if direct else 0)
                return wire

            labels = sorted(t.pins.keys() - {"Y"})
            best = cost(xs[name])
            for reflected in (False, True):
                px = {key: origin[name] + (t.width - 1 - p.x if reflected else p.x)
                      for key, p in t.pins.items()}
                names = dict(zip(labels, labels))
                for group in equivalent_inputs(kind):
                    # Place boundary-only inputs in the middle, leaving
                    # the edges free for short internal feedback paths.
                    mid = 2 * origin[name] + t.width - 1
                    pins = sorted(group, key=lambda k: (targets.get(k, mid), k))
                    names.update(zip(pins, sorted(group, key=px.get), strict=True))
                choice = {key: px[names.get(key, key)] for key in t.pins}
                score = cost(choice)
                if score < best:
                    best = score
                    xs[name] = choice
                    poses[name] = ("M" if reflected else "F") + "".join(names[k] for k in labels)

    if not poses:
        return physical
    changed = replace(physical, cell_poses=poses)
    pins = {}
    for name in poses:
        base = physical.cell_origins[name]
        target = changed.cell_template(name)
        for key, src in template[name].pins.items():
            dst = target.pins[key]
            pins[base.offset(src.x, src.y, src.z)] = base.offset(dst.x, dst.y, dst.z)

    def move(endpoint):
        if endpoint.name not in poses:
            return endpoint
        return replace(endpoint, pos=pins[endpoint.pos])

    return replace(changed,
        nets=tuple(replace(net, source=move(net.source), sinks=tuple(map(move, net.sinks)))
                   for net in physical.nets),
        constant_high=tuple(pins.get(p, p) for p in physical.constant_high))
