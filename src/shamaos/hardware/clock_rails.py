"""Repeat compact redstone gate rows around timing-matched X crossbars.

Keep all local pin leads at cell height. Each conductor climbs only the
three blocks needed to cross another row, leaving a full block between
independent parallel arms. The return path has its own isolated diode.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

from .logic import template_for, _pose_block
from .memory import DUST, SUPPORT, repeater
from . import counter_publication as pub
from ..model import Vec3

DX = {1: "east", -1: "west"}
DZ = {1: "south", -1: "north"}


def move(q, x=0, y=0, z=0):
    return q[0] + x, q[1] + y, q[2] + z


def consecutive(path, d):
    a, b, c = path[d - 1 : d + 2]
    return a[1] == b[1] == c[1] and a[0] + c[0] == 2 * b[0] and a[2] + c[2] == 2 * b[2]


def head(a, b):
    if a[0] != b[0]:
        return DX[b[0] - a[0]]
    return DZ[b[2] - a[2]]


@lru_cache(None)
def diode(direction, delay=1):
    return repeater(direction, delay=delay)


@dataclass
class Leg:
    """One pin approach, including a diode-free landing before each stair."""

    path: list
    legal: list
    must: list

    @property
    def low(self):
        return len(self.must)

    @property
    def high(self):
        return 4 * len(self.legal)

    def program(self, board, delay, driver):
        if not self.low <= delay <= self.high:
            raise ValueError((delay, self.low, self.high))
        used = set(self.must)
        more = max(0, (delay + 3) // 4 - self.low)
        if more:
            free = [p for p in self.legal if p not in used]
            used.update(free[i * len(free) // more] for i in range(more))
        extra = delay - len(used)
        states = {}
        for i in sorted(used):
            a, b = self.path[i : i + 2]
            states[i] = diode(head(a, b) if driver else head(b, a), 1 + min(3, extra))
            extra = max(0, extra - 3)
        from .routing import _wire_for_point

        pts = [Vec3(*p) for p in self.path]
        for i in range(1, len(pts) - 1):
            board.put(self.path[i], states[i] if i in states else _wire_for_point(pts, i))


def stretch(path):
    legal = [p for p in range(1, len(path) - 1) if consecutive(path, p)]
    if not legal:
        raise ValueError("no repeater window")
    # Give each device and each end of a three-step climb a dedicated
    # refreshed signal. A diode before a diagonal would cut off the next step.
    must = [legal[0]]
    for prev, next in zip(legal, legal[1:]):
        if next > must[-1] + 15:
            if prev <= must[-1]:
                raise ValueError(("unrestored ramp", must[-1], next))
            must.append(prev)
    if must[-1] != legal[-1]:
        must.append(legal[-1])
    return Leg(path, legal, must)


def trunk(xs):
    root = xs[0]
    table = {}
    costs = {root: 0}
    reserved = set(xs)
    for sign in (-1, 1):
        end = max((x - root) * sign for x in xs)
        last = 0
        n = 0
        for i in range(1, end + 1):
            x = root + i * sign
            if x in reserved:
                costs[x] = n
            elif i - last >= 8 and i < end:
                table[x] = diode(DX[sign])
                last = i
                n += 1
    return table, [costs[x] for x in xs[1:]]


class Board:
    """Temporary sparse geometry with a separately verifiable directed pin graph."""

    def __init__(self):
        self.blocks = {}
        self.native = set()
        self.contacts = {}
        self.templates = {}
        self.proof = {}
        self.tracks = {}
        self.optional = set()

    def put(self, pt, b=DUST):
        for q, k in ((pt, b), (move(pt, y=-1), SUPPORT)):
            if q in self.blocks:
                raise ValueError(("conflict", q, self.blocks[q], k))
            self.blocks[q] = k

    def contact(self, name, pt):
        if name in self.contacts:
            raise ValueError(name)
        self.contacts[name] = pt
        self.put(pt)

    def gate(self, name, kind, x, y, z, north=False, mirror=False):
        orient = (not mirror) if north else mirror
        turns = 2 if north else 0
        cell = template_for(kind, packed=True, folded=True)

        def point(p):
            return (
                x + ((cell.width - 1 - p.x) if mirror else p.x),
                y + p.y - 1,
                z + (-p.z if north else p.z),
            )

        self.templates[name] = (kind, x, y, z, north, mirror)
        for pin, q in cell.pins.items():
            self.contacts[name + "." + pin] = point(q)
        for op in cell.emitter(Vec3(0, 0, 0), "clock"):
            pos = point(op.pos)
            if pos in self.blocks:
                raise ValueError((name, pos, "gate collision"))
            self.blocks[pos] = _pose_block(op.block, orient, turns)
            self.native.add(pos)
        return cell.width

    def route(self, labels, arms, trunk_y, z, program, table):
        for i, (label, leg, delay) in enumerate(zip(labels, arms, program, strict=True)):
            leg.program(self, delay, i == 0)
        xs = [a.path[-1][0] for a in arms]
        for x in range(min(xs), max(xs) + 1):
            self.put((x, trunk_y, z), table.get(x, DUST))
        self.tracks[labels[0]] = (z, program)

    def check(self):
        """Recover every driven receiver from the emitted dust and oriented diodes."""

        def address(p):
            return pub._key(*p)

        pins = {address(p): k for k, p in self.contacts.items()}
        if len(pins) != len(self.contacts):
            raise ValueError("coincident physical clock contacts")
        pinonly = set(self.contacts.values())
        pinonly.update(move(p, y=-1) for p in self.contacts.values())
        palette = {SUPPORT: 0, DUST: 1}
        block = {
            address(p): palette.setdefault(v, len(palette))
            for p, v in self.blocks.items()
            if p not in self.native or p in pinonly
        }
        table = [
            (pub._DIRECTIONS[dict(b.properties)["facing"]], int(dict(b.properties)["delay"]))
            if b.name == "minecraft:repeater"
            else (0, 0)
            if b.name == DUST.name
            else None
            for b in palette
        ]
        network = block, table, 0
        used = set()
        longest = 0
        for key, targets in self.proof.items():
            try:
                hits, sites, run = pub._walk(network, address(self.contacts[key]), pins)
            except ValueError as exc:
                raise ValueError(f"invalid physical clock branch from {key}") from exc
            reach = {pins[k]: delay for k, delay in hits.items()}
            if reach != targets:
                raise ValueError((key, targets, reach, self.tracks.get(key)))
            if not used.isdisjoint(sites) and not set(sites).intersection(used) <= pins.keys():
                raise ValueError((key, "shared line"))
            used.update(sites)
            longest = max(longest, run)
        err = set(block) - used - {p - pub._Y for p in used}
        for key in self.optional:
            pos = address(self.contacts[key])
            err.discard(pos)
            err.discard(pos - pub._Y)
        if err:
            raise ValueError(("loose blocks", len(err), [pins[k] for k in pins if k in err], len(block)))
        return len(used), longest


def along(start, z):
    x, y, z0 = start
    sign = 1 if z > z0 else -1
    return [(x, y, a) for a in range(z0, z + sign, sign)]


def arm(points, y, z):
    x, deck, first = points[-1]
    sign = 1 if z > first else -1
    h = y - deck
    if not 0 < h < 6:
        raise ValueError("invalid height for a local crossover")
    if abs(z - first) < h + 3:
        raise ValueError(("short", points[-1], y, z))
    base = points[:-1] + along(points[-1], z - sign * h)
    return stretch(base + [(x, deck + i, z - sign * (h - i)) for i in range(1, h + 1)])


def design(labels, xs, paths, ticks, base_y, zs, occupied):
    """Select the nearest usable crossbar and program each private lead.

    After subtracting the trunk delay to tap i, the remaining delay is
    shared by the source and receiver i. Intersect all allowed intervals
    for the *same* source delay before committing any blocks. A row can be
    reused when no other conductor comes within a block in X.
    """
    if len(set(xs)) != len(labels) or len(paths) != len(labels) or len(labels) != len(ticks) + 1:
        raise ValueError("an isolated gate lane needs one arm per physical contact")
    table, cost = trunk(xs)
    a, b = min(xs), max(xs)
    for z in zs:
        if any(x <= b + 1 and a <= w + 1 and abs(z - k) < 3 for k, x, w in occupied):
            continue
        legs = [arm(p, base_y, z) for p in paths]
        caps = [t - c for t, c in zip(ticks, cost, strict=True)]
        low = max(legs[0].low, max(v - leg.high for v, leg in zip(caps, legs[1:], strict=True)))
        high = min(legs[0].high, min(v - leg.low for v, leg in zip(caps, legs[1:], strict=True)))
        if low <= high:
            delay = min(high, max(low, min(caps) // 2))
            plan = [delay] + [v - delay for v in caps]
            occupied.append((z, a, b))
            return (labels, legs, base_y, z, plan, table)
    raise ValueError(("cannot fit", labels, xs, cost, ticks, paths[0][0], base_y))
