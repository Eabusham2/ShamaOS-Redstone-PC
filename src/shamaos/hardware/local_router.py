"""Bounded gate routing and optional short handoffs for the machine generator.

Native cells are unchanged. Connected cells share a small placement domain,
endpoint escape allocation restarts in each tile, and electrically separated
intervals really share trunk tracks. A bounded hierarchy can stack tiles and
route their boundary terminals on a parent tier. Clock leaves can spend spare
private branch positions on delay matching without changing the footprint.

Repeater sums are planning data, not timing closure. The scheduled Minecraft
engine tests exercise complete register transfers, clock skew and setup/hold
margins for the tested circuits. Neither this API nor those small proofs imply
that the entire mapped SoC is routed or supports a faster production clock.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field, replace
from itertools import chain
from operator import index
from typing import Iterable, Iterator, Mapping, Sequence

from .external_router import _Escape, _PrefixReservations, _endpoint_path, _plan_escapes, _trunk, _wire_z
from .logic import template_for
from .memory import DUST, SUPPORT, repeater
from .routing import iter_stair
from ..model import BlockState, Box, Placement, Vec3
from ..synthesis import Endpoint, PhysicalNetlist, RoutedNet, _assign_tracks


class ClockCapacityError(ValueError):
    def __init__(self, tile: str, bit: int, sink: Endpoint, remaining_delay: int):
        self.tile, self.bit, self.sink = tile, bit, sink
        self.remaining_delay = remaining_delay
        super().__init__(f"clock leaf {sink.name} needs {remaining_delay} additional delay ticks beyond its private branch capacity")


def _trunk_gaps(source: Vec3, sinks: tuple[Vec3, ...]) -> Iterator[tuple[int, int, int, int, int, bool]]:
    """Describe _trunk's repeaters between consecutive taps, outward on each side.

    Each gap gives the previous X, tap X, direction, first regular X, regular
    count and whether to add a separate repeater one block before the tap.
    """
    if any(p.y != source.y or p.z != source.z for p in sinks):
        raise ValueError("trunk points must share Y/Z")
    xs = {source.x, *(p.x for p in sinks)}
    # Preserve the integer bounds required by _trunk's range(lo, hi + 1).
    index(min(xs))
    index(max(xs))
    for step in (1, -1):
        previous = source.x
        first = source.x + step
        taps = (x for x in xs if (x - source.x) * step > 0)
        for tap in sorted(taps, reverse=step < 0):
            count = max(0, ((tap - first) * step + 9) // 10)
            following = first + count * 10 * step
            # A sink refresh is an overlay. It cannot replace tap dust or
            # count a regular repeater twice, and never resets the spacing.
            extra = tap - step != previous and tap - step != following - 10 * step
            yield previous, tap, step, first, count, extra
            # _trunk skips each tap that lands directly on the regular phase.
            first = following + step if following == tap else following
            previous = tap


def _clock_trunk_delays(source: Vec3, sinks: tuple[Vec3, ...]) -> dict[int, int]:
    """Count the one-tick repeaters from the source to each tap, including non-clock taps."""
    delays = {p.x: 0 for p in (source, *sinks)}
    for previous, tap, _, _, count, extra in _trunk_gaps(source, sinks):
        delays[tap] = delays[previous] + count + extra
    return delays


def _axis_ticks(length: int, first: int, last: int) -> int:
    """Count _wire_x/_wire_z's one-tick repeaters in an inclusive index range."""
    first, last = max(first, 1), min(last, length - 1)
    if first > last:
        return 0
    ticks = last // 10 - (first - 1) // 10
    if first == 1:
        ticks += 1
    # The final refresh may coincide with either the first or a periodic one.
    if last == length - 1 and last != 1 and last % 10:
        ticks += 1
    return ticks


def _clock_axis(wire, branch_y: int, lo: int, hi: int) -> tuple[int, int]:
    """Count all ticks and the spare ticks strictly inside the private Z range."""
    start, end, length, step, first, last, _ = wire.parameters()
    # _wire_x and _wire_z require both range bounds to be integers.
    index(start)
    index(end)
    ticks = _axis_ticks(length, first, last)
    if wire.start.y != branch_y:
        return ticks, 0
    if wire.axis == "z":
        # Translate the open world interval into indices in emission order.
        left, right = sorted(((lo - start) * step, (hi - start) * step))
        first, last = max(first, left + 1), min(last, right - 1)
    elif not lo < wire.start.z < hi:
        return ticks, 0
    if first > last:
        return ticks, 0
    return ticks, 4 * (last - first + 1) - _axis_ticks(length, first, last)


def _clock_block(p: Placement, branch_y: int, lo: int, hi: int) -> tuple[int, int]:
    private = p.pos.y == branch_y and lo < p.pos.z < hi
    if p.block.name == "minecraft:repeater":
        current = int(dict(p.block.properties)["delay"])
        return current, 4 - current if private else 0
    return 0, 4 if private and p.block == DUST else 0


def connected_order(physical: PhysicalNetlist) -> list[str]:
    """Deterministic small-tile affinity order, ignoring global fanout nets."""
    adjacency={name:defaultdict(float) for name in physical.cell_types}
    for net in physical.nets:
        source=net.source.name
        sinks=[sink.name for sink in net.sinks if sink.name in adjacency]
        if source not in adjacency or len(sinks)>8:
            continue
        for sink in sinks:
            if source!=sink:
                adjacency[source][sink]+=1/max(1,len(sinks))
                adjacency[sink][source]+=1/max(1,len(sinks))
    remaining=set(adjacency);order=[]
    while remaining:
        recent=order[-8:]
        chosen=min(remaining,key=lambda name:(
            -sum(adjacency[name].get(other,0)/(len(recent)-index)
                 for index,other in enumerate(recent)),
            -sum(adjacency[name].values()),name))
        order.append(chosen);remaining.remove(chosen)
    return order


def data_order(physical: PhysicalNetlist, initial: list[str]) -> list[str]:
    """Group each short data cone, putting a driver's Q or Y near pin A."""
    if len(initial) < 3:
        return initial
    templates = {name: physical.cell_template(name) for name in initial}
    inputs = {name: [] for name in initial}
    outputs = set()
    sources = set()
    spans = []
    for net in physical.nets:
        a = net.source
        if a.name not in templates:
            continue
        ends = [(a.name, templates[a.name].pins[a.pin].x)]
        for b in net.sinks:
            if b.name not in templates:
                outputs.add(a.name)
            elif b.name != a.name and not (b.pin == "C" and templates[b.name].edge_triggered):
                x = templates[b.name].pins[b.pin].x
                inputs[b.name].append((x, a.name))
                sources.add(a.name)
                ends.append((b.name, x))
        if len(ends) > 1:
            spans.append(ends)
    if not spans:
        return initial
    for row in inputs.values():
        row.sort()
    roots = [n for n in initial if n in outputs or n not in sources]

    def visit(roots, right_first):
        # Iterative postorder also handles register feedback without
        # following the same register or reconverging gate twice.
        result, seen = [], set()
        for root in (*roots, *initial):
            stack = [(root, False)]
            while stack:
                n, emit = stack.pop()
                if emit:
                    result.append(n)
                elif n not in seen:
                    seen.add(n)
                    stack.append((n, True))
                    stack.extend((source, False) for _, source in
                                 (inputs[n] if right_first else reversed(inputs[n])))
        return result

    def cost(order):
        # Rank a bounded set of walks before routing one alternative.
        # Near handoffs can skip both stairs. Count the other spans and
        # the maximum number of trunks passing any one gate boundary.
        offset, index, x = {}, {}, 0
        for i, n in enumerate(order):
            offset[n] = x
            index[n] = i
            x += templates[n].width + 2
        loads = [0]*len(order)
        run = overall = worst = 0
        for ends in spans:
            points = [offset[n]+pin for n, pin in ends]
            width = max(points) - min(points)
            if len(ends) == 2 and width <= 4:
                continue
            ids = [index[n] for n,pin in ends]
            loads[min(ids)] += 1
            loads[max(ids)] -= 1
            overall += width + 18
            worst = max(worst, width)
        peak = 0
        for amount in loads:
            run += amount
            peak = max(peak, run)
        return overall + 2*worst + 24*peak

    candidates = [initial, initial[::-1]]
    for sequence in (roots, roots[::-1]):
        for right in (True, False):
            candidates.append(visit(sequence, right))
    # A wide reduction returns from its center. Keep the supplying
    # cones in pin order, with half on either side of that return.
    # Sending every input in from the west stacks unnecessary tracks.
    if any(len(pins) >= 5 for pins in inputs.values()):
        for sequence in (roots, roots[::-1]):
            wave = visit(sequence, False)
            for n in initial:
                if len(inputs[n]) < 5 or "Y" not in templates[n].pins:
                    continue
                center = templates[n].pins["Y"].x
                left = {src for pin,src in inputs[n] if pin < center}
                right = {src for pin,src in inputs[n] if pin > center}
                if not left or not right or left & right:
                    continue
                west = max(wave.index(src) for src in left)
                east = min(wave.index(src) for src in right)
                if west < east:
                    wave.remove(n)
                    wave.insert(min(wave.index(src) for src in right), n)
            candidates.append(wave)
    return min(candidates, key=cost)


def frontier_order(physical: PhysicalNetlist, initial: list[str]) -> list[str]:
    """Find a low-congestion walk of a bounded native row.

    Each multi-drop net occupies one track at a cut until its final local
    endpoint is placed. A boundary input can drive several gates and must
    be counted as well. Keep sixteen alternate prefixes, merging those that
    placed the same gates. This estimate only selects a routing trial.
    """
    count = len(initial)
    if count > 64 or count < 3:
        return initial
    index = {name: i for i, name in enumerate(initial)}
    touches = [0] * count
    incident = [[] for _ in initial]
    adjacent = [0] * count
    turns = set()
    for number, net in enumerate(physical.nets):
        cells = {index[end.name] for end in (net.source, *net.sinks) if end.name in index}
        if len(cells) < 2:
            continue
        signal = 1 << number
        members = sum(1 << i for i in cells)
        for i in cells:
            touches[i] |= signal
            incident[i].append((signal, members))
            if len(cells) <= 8:
                adjacent[i] |= members
        if len(cells) == 2 and len(net.sinks) == 1:
            driver, sink = net.source, net.sinks[0]
            left = physical.cell_template(driver.name)
            right = physical.cell_template(sink.name)
            # Count one clear column between gates. Pins at most four
            # blocks apart can sometimes avoid both stairs.
            if left.width - left.pins[driver.pin].x + right.pins[sink.pin].x <= 3:
                turns.add((index[driver.name], index[sink.name]))

    if not any(adjacent):
        return initial
    full = (1 << count) - 1
    prefixes = [(0, 0, (), 0, 0, 0)]
    for _ in range(count):
        following = {}
        for peak, cost, row, neighbors, placed, active in prefixes:
            pending = neighbors & ~placed or full ^ placed
            while pending:
                bit = pending & -pending
                i = bit.bit_length() - 1
                pending -= bit
                occupied = placed | bit
                opened = active | touches[i]
                for signal, members in incident[i]:
                    if not members & ~occupied:
                        opened &= ~signal
                load = opened.bit_count()
                # Penalize a crowded cut quadratically. Favor a local turn
                # by roughly the length of the two omitted approaches.
                score = cost + load * (load + 8)
                if row and (row[-1], i) in turns:
                    score -= 15
                entry = (max(peak, load), score, row + (i,),
                         neighbors | adjacent[i], occupied, opened)
                if occupied not in following or entry < following[occupied]:
                    following[occupied] = entry
        prefixes = sorted(following.values(), key=lambda entry: (entry[1] + 45 * entry[0], entry))[:16]
    return [initial[i] for i in prefixes[0][2]]


def _direct_escapes(a, b, *, cells=False):
    if a.z == b.z:
        return {p: _Escape(p, p.z + (2 if cells else -2), q.x, branch_direction=0)
                for p, q in ((a, b), (b, a))}
    return {p: _Escape(p, q.z, p.x, branch_direction=0) for p, q in ((a, b), (b, a))}


def _direct_blocks(net: RoutedNet, *, cells=False) -> Iterator[Placement]:
    """Drive facing data terminals along Z, with a diode next to each tap.

    Start the stair at the outer contact so the flat part stays low by
    the child, leaving room above it for adjacent rising signal wires.
    Two level steps at each end preserve ordinary shared dust and put each
    diode on a flat run. The stair refreshes every twelve steps or sooner.
    """
    (sink,) = net.sinks
    component = f"local-tile:net-{net.bit}"
    a, b = net.source.pos, sink.pos
    if a.z == b.z:
        # Turn in front of adjacent gates or behind adjacent ports. The
        # three to five dust positions between the diodes need no refresh.
        if a.y != b.y or abs(a.x-b.x) not in ((2, 3, 4) if cells else (3,)):
            raise ValueError("short turns require adjacent equal-height pins")
        dz = 2 if cells else -2
        left, right = a.offset(dz=dz), b.offset(dz=dz)
        # Adjacent synchronizer stages still have a 12-tick capture
        # aperture. Q arrives after seven ticks. Spend the missing three
        # on the existing first diode so a two-diode turn covers all five
        # data ticks. The two lanes and their supports stay unchanged.
        register_handoff = cells and net.source.pin == "Q" and sink.pin == "D"
        for p in _wire_z(a, left, signal_forward=True, component=component, include_end=False):
            if register_handoff and p.block.name=="minecraft:repeater":
                p = replace(p, block=repeater("south",delay=4))
            yield p
        for x in range(min(a.x, b.x), max(a.x, b.x) + 1):
            p = Vec3(x, left.y, left.z)
            yield Placement(p.offset(dy=-1), SUPPORT, component)
            yield Placement(p, DUST, component)
        yield from _wire_z(right, b, signal_forward=True, component=component, include_start=False)
        return
    north, south = sorted((net.source.pos, sink.pos), key=lambda p: p.z)
    if north.x != south.x or south.z - north.z < 6 or (south.z-north.z > 512 and north.y!=south.y):
        raise ValueError("direct data contacts require a clear aligned Z run")
    forward = net.source.pos == north
    if south.z-north.z > 512:
        yield from _wire_z(north,south,signal_forward=forward,component=component)
        return
    start, end = north.offset(dz=2), south.offset(dz=-2)
    yield from _wire_z(north, start, signal_forward=forward, component=component, include_end=False)
    yield from iter_stair(end, start, axis="z", signal_forward=not forward, component=component)
    yield from _wire_z(end, south, signal_forward=forward, component=component, include_start=False)


@dataclass
class LocalTile:
    physical: PhysicalNetlist
    escapes: dict[Vec3, _Escape]
    tracks: dict[int,int]
    track_base_z: int
    branch_y: int
    trunk_y: int
    overrides: dict[Vec3, BlockState] = field(default_factory=dict)
    clock_delays: dict[int, dict] = field(default_factory=dict)
    _balanced_positions: dict[int, set[Vec3]] = field(default_factory=dict, repr=False)

    # Final southward moves are in blocks. Keeping the original track
    # indices and moving only data preserves all programmed clock sites.
    row_offsets: dict[int,int] = field(default_factory=dict)

    # Lower rows have a flat landing at the X trunk. A bounded parent
    # must leave three levels above its tallest enclosed child.
    lower_bits: frozenset[int] = frozenset()

    @property
    def row_pitch(self):
        # The external shell can start on the finer grid. Local banks
        # can instead shorten a few independent branches after matching.
        return 3 if self.physical.track_pitch == 3 else 4

    def track_z(self, bit):
        return self.track_base_z + self.row_pitch * self.tracks[bit] + self.row_offsets.get(bit,0)

    def track_y(self, bit):
        if bit not in self.lower_bits:
            return self.trunk_y
        # At a six-block branch height, dropping four places dust two
        # above a gate. A torch can strongly power the intervening support.
        local = self.physical.top.startswith(("domain-","leaf-"))
        return self.branch_y - (3 if local else 4)

    def turn_length(self, bit):
        return 1+self.branch_y-self.track_y(bit) if bit in self.lower_bits else 4

    def direct_arms(self, net):
        """Only the repeater run between this driver and the named sink."""
        from .leaf_bridges import bridge_arms, is_bridge
        from .register_pair import paired_arms
        if is_bridge(self, net):
            return bridge_arms(self, net)
        return paired_arms(self, net)

    def long_direct_axis(self, net):
        """Only long, exactly horizontal handoffs use periodic Z refresh."""
        if net.bit in self.tracks or len(net.sinks)!=1:
            return None
        a,b = net.source.pos,net.sinks[0].pos
        if a.x!=b.x or a.y!=b.y or abs(a.z-b.z)<=512:
            return None
        if any(self.escapes.get(p)!=e for p,e in _direct_escapes(a,b).items()):
            raise ValueError("missing or inconsistent direct data escapes")
        from .packed_parent_union import _AxisWire
        north,south = (a,b) if a.z<b.z else (b,a)
        return _AxisWire(north,south,"z",north==a,f"local-tile:net-{net.bit}")

    def direct_run(self, net: RoutedNet) -> Iterator[Placement]:
        """Replay the trackless run or fanout from the ordinary escape table."""
        source = self.escapes.get(net.source.pos)
        if (source is not None and source.branch_x == net.source.pos.x and net.sinks
                and source.escape_z != net.sinks[0].pos.z):
            from .leaf_bridges import bridge_blocks, is_bridge
            if is_bridge(self, net):
                return bridge_blocks(self, net)
        if (source is not None and source.escape_z == net.source.pos.z and not source.branch_direction):
            from .register_pair import paired_arms
            return chain.from_iterable(paired_arms(self, net).values())
        if net.bit in self.tracks or len(net.sinks) != 1:
            raise ValueError("direct data routes need a single trackless sink")
        a, b = net.source.pos, net.sinks[0].pos
        cells = net.source.name in self.physical.cell_types and net.sinks[0].name in self.physical.cell_types
        if any(self.escapes.get(p) != e for p, e in _direct_escapes(a, b, cells=cells).items()):
            raise ValueError("missing or inconsistent direct data escapes")
        return _direct_blocks(net, cells=cells)

    def _endpoint_operations(self, net: RoutedNet, endpoint: Endpoint, path):
        if net.bit not in self.tracks:
            raise ValueError("a direct data wire has no private clock branch")
        track_z=self.track_z(net.bit)
        escape=self.escapes[endpoint.pos]
        source=endpoint==net.source
        lowered = net.bit in self.lower_bits
        branch=Vec3(escape.branch_x,self.branch_y,track_z-self.turn_length(net.bit)*escape.branch_direction)
        trunk=Vec3(escape.branch_x,self.track_y(net.bit),track_z)
        component = f"local-tile:net-{net.bit}"
        blocks = path(endpoint.pos, escape.escape_z, escape.branch_x,
            self.branch_y, branch.z, source=source, component=component,
            escape_x=escape.escape_x, wall_lead_z=escape.wall_lead_z, branch_direction=escape.branch_direction,
            early_rise=escape.early_rise)
        # A downward turn needs one flat dust block at its bottom before
        # joining the X trunk. Build both stairs from the high end.
        start, end = (branch, trunk) if source or lowered else (trunk, branch)
        return trunk, chain(blocks, iter_stair(start, end, axis="z", signal_forward=source or not lowered,
                                              component=component))

    def _iter_endpoint_route(self, net: RoutedNet, endpoint: Endpoint) -> tuple[Vec3, Iterator[Placement]]:
        return self._endpoint_operations(net, endpoint, _endpoint_path)

    def _clock_endpoint(self, net: RoutedNet, endpoint: Endpoint) -> tuple[Vec3, int, int]:
        """Summarize flat runs in constant time while checking each actual stair."""
        # The inventory module imports partition_placement, which uses LocalTile.
        from .packed_parent_union import _AxisWire, _endpoint_inventory

        trunk, operations = self._endpoint_operations(net, endpoint, _endpoint_inventory)
        escape = self.escapes[endpoint.pos]
        lo, hi = sorted((trunk.z - 4*escape.branch_direction, escape.escape_z + 6*escape.branch_direction))
        delay = capacity = 0
        for operation in operations:
            if isinstance(operation, _AxisWire):
                current, extra = _clock_axis(operation, self.branch_y, lo, hi)
            else:
                current, extra = _clock_block(operation, self.branch_y, lo, hi)
            delay += current
            capacity += extra
        return trunk, delay, capacity

    def endpoint_route(self, net: RoutedNet, endpoint: Endpoint) -> tuple[Vec3, list[Placement]]:
        trunk, blocks = self._iter_endpoint_route(net, endpoint)
        return trunk, list(blocks)

    def balance_clock_routes(self) -> None:
        """Spend spare branch dust positions on delay, with no footprint growth.

        Only each clock leaf's private flat branch is modified. Shared trunk
        and source delays remain unchanged. A capacity shortfall fails rather
        than claiming matching. Actual scheduled-engine evidence is still
        required because repeater sums alone are not a hold-time proof.
        """
        for net in self.physical.nets:
            clocks=[sink for sink in net.sinks if sink.pin=="C"
                    and sink.name in self.physical.cell_types
                    and template_for(self.physical.cell_types[sink.name]).edge_triggered]
            if not clocks:continue
            self.balance_net(net.bit,{sink.pos:0 for sink in clocks})

    def balance_net(self, bit: int, leaf_tail_delays: Mapping[Vec3, int]) -> None:
        """Balance a clock including each child tile's planned repeater tail.

        Matching is transactional and may be repeated for the same net. If a
        private branch has insufficient delay capacity, retain the old plan
        and reject the new one instead of silently leaving a partial match.
        """
        net=next((net for net in self.physical.nets if net.bit==bit),None)
        if net is None:
            raise ValueError(f"unknown clock net {bit}")
        if not leaf_tail_delays or not set(leaf_tail_delays).issubset(s.pos for s in net.sinks):
            raise ValueError("clock tails must identify existing sink terminals")
        if any(not isinstance(delay,int) or delay<0 for delay in leaf_tail_delays.values()):
            raise ValueError("clock tail delays must be nonnegative integer ticks")

        # Check every route, including non-clock taps, before testing capacity.
        source_trunk, source_delay, _ = self._clock_endpoint(net, net.source)
        trunks = {}
        arrivals = {}
        capacities = {}
        for sink in net.sinks:
            trunk, delay, capacity = self._clock_endpoint(net, sink)
            trunks[sink] = trunk
            if sink.pos not in leaf_tail_delays:
                continue
            arrivals[sink] = source_delay + delay + leaf_tail_delays[sink.pos]
            capacities[sink] = capacity
        trunk_delays = _clock_trunk_delays(source_trunk, tuple(trunks.values()))
        for sink in arrivals:
            arrivals[sink] += trunk_delays[trunks[sink].x]
        target = max(arrivals.values())
        # Fail in leaf order before allocating potentially large, unusable plans.
        for sink, arrival in arrivals.items():
            shortfall = target - arrival - capacities[sink]
            if shortfall > 0:
                raise ClockCapacityError(self.physical.top, bit, sink, shortfall)

        # Replay only branches needing padding, in net order. Stop as soon as
        # the required prefix has been spent, staging the overrides until commit.
        updates = {}
        for sink, arrival in arrivals.items():
            remaining = target - arrival
            if not remaining:
                continue
            trunk, blocks = self._iter_endpoint_route(net, sink)
            for pos, current, capacity in self._clock_branch(sink, trunk, blocks):
                if capacity:
                    extra = min(capacity, remaining)
                    updates[pos] = repeater("south", delay=current + extra)
                    remaining -= extra
                    if not remaining:
                        break
            if remaining:
                raise ClockCapacityError(self.physical.top, bit, sink, remaining)
        for point in self._balanced_positions.get(bit,()):
            self.overrides.pop(point,None)
        self.overrides.update(updates)
        self._balanced_positions[bit]=set(updates)
        self.clock_delays[net.bit]={"unbalanced_repeater_delay":{s.name:d for s,d in arrivals.items()},
                                    "balanced_repeater_delay":target}

    def _clock_branch(self, sink: Endpoint, trunk: Vec3,
                      blocks: Iterable[Placement]) -> Iterator[tuple[Vec3, int, int]]:
        """Yield existing ticks and spare ticks in literal endpoint order."""
        escape = self.escapes[sink.pos]
        lo, hi = sorted((trunk.z - 4*escape.branch_direction, escape.escape_z + 6*escape.branch_direction))
        for p in blocks:
            current, extra = _clock_block(p, self.branch_y, lo, hi)
            if current or extra:
                yield p.pos, current, extra

    def iter_routes(self) -> Iterator[Placement]:
        for net in self.physical.nets:
            if net.bit not in self.tracks:
                yield from self.direct_run(net)
                continue
            comp=f"local-tile:net-{net.bit}"
            source_trunk, blocks = self._iter_endpoint_route(net, net.source)
            yield from blocks
            sink_trunks=[]
            for endpoint in net.sinks:
                trunk, blocks = self._iter_endpoint_route(net,endpoint)
                yield from blocks
                sink_trunks.append(trunk)
            yield from _trunk(source_trunk,tuple(sink_trunks),component=comp)

    def iter_placements(self) -> Iterator[Placement]:
        yield from self.physical._iter_local_placements("local-tile")
        for p in self.iter_routes():
            block = self.overrides.get(p.pos)
            yield p if block is None else replace(p, block=block)

    def report(self, placements: Sequence[Placement] | None = None) -> dict:
        if placements is None:
            placements=list(self.iter_placements())
        points={p.pos for p in placements}
        lower={axis:min(getattr(p,axis) for p in points) for axis in ("x","y","z")}
        upper={axis:max(getattr(p,axis) for p in points) for axis in ("x","y","z")}
        counts=defaultdict(int)
        for bit in self.tracks: counts[self.track_z(bit)]+=1
        return {"scope":"one bounded experimental tile, not complete machine routing",
                "cells":len(self.physical.cell_types),"nets":len(self.physical.nets),
                "tracks":len(counts),"reused_tracks":sum(n>1 for n in counts.values()),
                "placements":len(placements),"unique_blocks":len(points),
                "occupied_chunks":len({(p.x//16,p.z//16) for p in points}),
                "bounds":{"min":lower,"max":upper},
                "branch_y":self.branch_y,"trunk_y":self.trunk_y,
                "clock_delay_matching":self.clock_delays,
                "clock_repeater_overrides":len(self.overrides)}


@dataclass
class _TrackSpan:
    tile: LocalTile
    bit: int
    left: int
    right: int
    z: int
    south_limit: int
    terminals: int
    fixed: bool


def shorten_data_branches(tiles: Sequence[LocalTile], clock_bits, clock_port_entities, *, maximum_z=None):
    """Move data trunks closer to their own landings on the existing plane.

    Columns and escape prefixes stay fixed. Each crossing still has four
    blocks of vertical separation. Overlapping X intervals need four blocks
    of Z separation, exactly as in the original interval-colored router.
    Clock trunks and one real northernmost trunk retain the complete
    geometry envelope used by enclosing routers.
    """
    spans = []
    for tile in tiles:
        if tile.row_offsets or tile.row_pitch != 4:
            raise ValueError("the four-block routing pass must precede final track packing")
        if tile.overrides or tile.clock_delays or tile._balanced_positions:
            raise ValueError("data branches must be shortened before clock matching")
        clocks = clock_port_entities if tile.physical.top.startswith("original-io-") else clock_bits
        for net in tile.physical.nets:
            if net.bit not in tile.tracks:
                if net.bit in clocks:
                    raise ValueError("a clock requires a dedicated routing track")
                continue
            endpoints = [tile.escapes[e.pos] for e in (net.source, *net.sinks)]
            columns = [escape.branch_x for escape in endpoints]
            z = tile.track_base_z + 4 * tile.tracks[net.bit]
            south_limit = min(escape.escape_z for escape in endpoints) - 16
            if maximum_z is not None:
                south_limit = min(south_limit, maximum_z)
            spans.append(_TrackSpan(tile, net.bit, min(columns), max(columns), z,
                                    south_limit, len(endpoints), net.bit in clocks))
    if not spans:
        return
    north = min(spans, key=lambda span: (span.z, not span.fixed, span.terminals))
    north.fixed = True
    # Reserve every original route up front. An unrouted signal can always
    # keep its previous slot. Wider fanouts gain most from a shorter branch.
    for span in sorted(spans, key=lambda s: -s.terminals * (s.south_limit - s.z)):
        if span.fixed:
            continue
        conflicts = {other.z + delta for other in spans if other is not span
                     and other.left <= span.right + 2 and span.left <= other.right + 2
                     for delta in range(-3, 4)}
        candidate = span.z + 4 * ((span.south_limit - span.z) // 4)
        while candidate > span.z and candidate in conflicts:
            candidate -= 4
        if candidate > span.z:
            span.z = candidate
            span.tile.tracks[span.bit] = (candidate - span.tile.track_base_z) // 4


def compact_tile(physical: PhysicalNetlist, *, max_cells: int = 64, compact_cell_pitch: bool = False,
                 group_port_nets: bool = False, low_profile: bool = False, front_clearance=None,
                 dense_leaf: bool = False, clock_bits=(), cell_order=None,
                 single_gap=False, compact_contacts=False, register_pairs=False) -> LocalTile:
    """Plan a bounded native row. With per-cell spacing, cell_stride is its maximum pitch."""
    if max_cells<1:
        raise ValueError("tile cell budget must be positive")
    if type(dense_leaf) is not bool or (dense_leaf and not (low_profile and compact_cell_pitch)):
        raise ValueError("dense leaves require compact low-profile cells")
    if (type(single_gap) is not bool or type(compact_contacts) is not bool
            or (single_gap and not (dense_leaf and physical.packed_cells))
            or (compact_contacts and not single_gap)):
        raise ValueError("one-column gaps require packed gate rows")
    if len(physical.cell_types)>max_cells:
        raise ValueError("experimental tile exceeds its bounded cell budget")
    if any(endpoint.name.startswith("macro:") for net in physical.nets
           for endpoint in (net.source,*net.sinks)):
        raise ValueError("compact_tile accepts native cells; use stack_tiles for boundary routing")
    order = connected_order(physical) if cell_order is None else list(cell_order)
    if len(order) != len(physical.cell_types) or set(order) != physical.cell_types.keys():
        raise ValueError("a gate row must contain every native cell exactly once")
    owners = {}
    if register_pairs:
        if not single_gap:
            raise ValueError("register feedback needs a packed one-column gap")
        from .register_pair import arrange
        physical, order, owners = arrange(physical, order, clock_bits, register_pairs)
    origin = physical.origin
    dense = low_profile and (physical.packed_cells or any(physical.cell_template(name).width in (7,9) for name in order))
    all_storage = dense and all(physical.cell_template(name).edge_triggered for name in order)
    # Packed templates include both edge pins in their declared width.
    # A spare column between boxes leaves every such pair two apart.
    compact_registers = dense_leaf and all_storage
    gap = 1 if single_gap else 2 if dense_leaf else 3 if low_profile else 8
    register_front = 20 if compact_registers else 28
    front = front_clearance or (register_front if all_storage else 20 if low_profile else 48)
    pitches = {name: physical.cell_template(name).width + gap for name in physical.cell_types}
    stride = max(pitches.values(), default=32)
    if not compact_cell_pitch:
        stride = max(32, stride)
    new_origins = {}
    x = 8 if low_profile else 32
    for name in order:
        if name in owners:
            # The selector occupies the open middle of its DFF's return.
            reg, dx = owners[name]
            new_origins[name] = new_origins[reg].offset(dx=dx)
            continue
        new_origins[name] = origin.offset(x)
        x += pitches[name] if compact_cell_pitch else stride
    positions={}
    for name,new in new_origins.items():
        old=physical.cell_origins[name]
        for offset in physical.cell_template(name).pins.values():
            positions[old.offset(offset.x,offset.y,offset.z)]=new.offset(offset.x,offset.y,offset.z)
    pin_cells=defaultdict(list)
    for net in physical.nets:
        for endpoint in (net.source,*net.sinks):
            if endpoint.name in new_origins:
                old,new=physical.cell_origins[endpoint.name],new_origins[endpoint.name]
                positions[endpoint.pos]=endpoint.pos.offset(new.x-old.x,new.y-old.y,new.z-old.z)
        for endpoint in (net.source,*net.sinks):
            if endpoint.name.startswith("port:"):
                pin_cells[endpoint.pos].extend(positions[e.pos].x for e in (net.source,*net.sinks)
                                              if e.name in new_origins)
    if owners:
        registers = {reg for reg, _ in owners.values()}
        for net in physical.nets:
            if net.source.name in registers and net.source.pin == "Q":
                for pin in net.sinks:
                    if pin.name.startswith("port:"):
                        pin_cells[pin.pos] = [positions[net.source.pos].x]
    # Boundary terminals stay in one clear front strip. Choose the nearest
    # free four-block slot to their connected cells instead of one remote I/O
    # apron, while preserving every named bus and bit index.
    used=set()
    all_ports=[p for group in (physical.input_ports,physical.output_ports)
               for pins in group.values() for p in pins]
    if group_port_nets and not order:
        # An I/O-only leaf normally places inputs then outputs in one
        # physical strip. Put each driver beside its sinks so independent
        # pairs can share a trunk track. Bus indices and constants keep
        # their original names and order in the returned netlist.
        connected = (end.pos for net in physical.nets for end in (net.source, *net.sinks))
        pins = dict.fromkeys(chain(connected, all_ports))
        if pins.keys() != set(all_ports):
            raise ValueError("I/O-only leaf contains an undeclared contact")
        # A port-only row has no gates sharing its landing columns. Three
        # blocks is the router's minimum independent column pitch. Each
        # complete interface and all external pins retain their bus order.
        port_pitch = 3 if dense_leaf else 4
        positions.update({p: origin.offset(port_pitch*i, 1, front) for i, p in enumerate(pins)})
        all_ports = []
    if dense_leaf and order:
        from .parent_density import export_columns
        requests = []
        for pin in all_ports:
            xs = sorted(pin_cells[pin])
            requests.append((xs[len(xs)//2] if xs else origin.x, pin))
        columns = export_columns(requests, pitch=2 if compact_contacts else 3)
        positions.update({p: Vec3(x,origin.y+1,origin.z+front) for p,x in columns.items()})
        all_ports = []
    for pin in dict.fromkeys(all_ports):
        xs=sorted(pin_cells[pin]);target=xs[len(xs)//2] if xs else origin.x
        target=origin.x+4*max(0,round((target-origin.x)/4))
        candidates=(target+4*offset for distance in range(len(all_ports)+1)
                    for offset in ([0] if not distance else [-distance,distance]))
        x=next(x for x in candidates if x>=origin.x and x not in used)
        used.add(x);positions[pin]=Vec3(x,origin.y+1,origin.z+front)
    move=lambda endpoint:replace(endpoint,pos=positions[endpoint.pos])
    updated=replace(physical,cell_origins=new_origins,cell_stride=stride,
        input_ports={name:tuple(positions[p] for p in pins) for name,pins in physical.input_ports.items()},
        output_ports={name:tuple(positions[p] for p in pins) for name,pins in physical.output_ports.items()},
        nets=tuple(replace(net,source=move(net.source),sinks=tuple(map(move,net.sinks))) for net in physical.nets),
        constant_high=tuple(positions.get(p,p) for p in physical.constant_high),
        north_constant_high=tuple(positions.get(p,p) for p in physical.north_constant_high))
    native=list(updated._iter_local_placements("local-tile"))
    roof=max((p.pos.y for p in native),default=origin.y+1)
    # Dense leaves keep the four-block cross-plane rise. The lower
    # landing is two blocks above the highest component instead of four.
    branch_y=roof+(6 if dense_leaf else 8 if low_profile else 14);trunk_y=branch_y+4
    if trunk_y>319:
        raise ValueError("tile-local planes exceed world build height")
    if compact_cell_pitch and not updated.nets:
        return LocalTile(updated, {}, {}, 0, branch_y, trunk_y)
    access={p:("north",) for p in positions.values() if p.z==origin.z+front}
    if dense_leaf and order:
        from .parent_density import gate_handoffs
        if register_pairs:
            from .register_pair import reserve_pairs
            direct, remaining = reserve_pairs(updated, native, clock_bits)
        else:
            direct, remaining = gate_handoffs(updated, native, clock_bits)
        if direct:
            if not remaining:
                if not register_pairs and front > 6 and access and all(p in direct for p in access):
                    # Every exporting wire is flat. Strip the now-unused
                    # stair corridor and replay all native contact checks.
                    return compact_tile(physical, max_cells=max_cells, compact_cell_pitch=True,
                        group_port_nets=group_port_nets, low_profile=True, dense_leaf=True,
                        clock_bits=clock_bits, front_clearance=6, cell_order=cell_order,
                        single_gap=single_gap, compact_contacts=compact_contacts)
                return LocalTile(updated, direct, {}, 0, branch_y, trunk_y)
            tile = plan_existing_layout(replace(updated, nets=remaining), branch_y=branch_y,
                trunk_y=trunk_y, obstacles=native, access=access, dense_columns=True)
            return replace(tile, physical=updated, escapes={**tile.escapes, **direct})
    if dense_leaf and group_port_nets and not order:
        direct, remaining = {}, []
        for net in updated.nets:
            if len(net.sinks) != 1 or net.bit in clock_bits:
                remaining.append(net)
                continue
            a, b = net.source.pos, net.sinks[0].pos
            if a in direct or b in direct or abs(a.x-b.x) != 3:
                raise ValueError("adjacent port turns require exclusive pairs")
            native.extend(_direct_blocks(net))
            direct.update(_direct_escapes(a, b))
        if not remaining:
            return LocalTile(updated, direct, {}, 0, branch_y, trunk_y)
        if direct:
            tile = plan_existing_layout(replace(updated, nets=tuple(remaining)), branch_y=branch_y,
                trunk_y=trunk_y, obstacles=native, access=access, dense_columns=True)
            return replace(tile, physical=updated, escapes={**tile.escapes, **direct})
    try:
        return plan_existing_layout(updated,branch_y=branch_y,trunk_y=trunk_y,
                                    obstacles=native,access=access, dense_columns=dense)
    except ValueError as error:
        # Shift the two opposing faces out of phase with the six-block
        # stair lanes before adding a whole pair of access corridors.
        if dense_leaf or not dense or front >= 48 or "cannot isolate physical endpoint" not in str(error):
            raise
        new_front = 28 if front == 20 else front+12
        return compact_tile(physical, max_cells=max_cells, compact_cell_pitch=compact_cell_pitch,
                            group_port_nets=group_port_nets, low_profile=low_profile, front_clearance=new_front,
                            cell_order=cell_order)


def plan_existing_layout(physical: PhysicalNetlist, *, branch_y: int, trunk_y: int,
                         obstacles: Iterable[Placement], access: Mapping[Vec3,tuple[str,...]],
                         endpoint_bounds: Mapping[Vec3,Box] | None = None,
                         obstacle_bounds: Iterable[Box] = (),
                         reserved_branch_x: Iterable[int] = (),
                         maximum_track_z: int | None = None, dense_columns: bool = False,
                         reservations=None) -> LocalTile:
    """Route a bounded native or macro layout without global endpoint lanes."""
    if trunk_y-branch_y!=4 or not physical.minimum_build_y+4<=branch_y<trunk_y<=319:
        raise ValueError("local routing needs four separated planes within build height")
    if not physical.nets:
        raise ValueError("local routing needs at least one connected net")
    if len({net.bit for net in physical.nets})!=len(physical.nets):
        raise ValueError("net identifiers must be unique within a tile")
    points=[e.pos for net in physical.nets for e in (net.source,*net.sinks)]
    columns = None
    close_columns = dense_columns and physical.packed_cells and bool(physical.cell_types)
    if dense_columns:
        # Preserve an empty block between independent landings. A short
        # overshoot can then decay in the spaces between following pins
        # instead of forcing every later stair another four blocks east.
        if close_columns:
            access = {p:access.get(p, ("south",)) for p in points}
        pitch = 2 if close_columns else 3
        columns, last = {}, None
        for point in sorted(points):
            rise = abs(branch_y - 4 - point.y)
            # Two steps of a packed pin's rise lie on the incoming Z leg.
            run = max(2, rise-2) if close_columns else rise
            landing = point.x + run + 2*max(0, (run+9)//10 - 1)
            last = columns[point] = landing if last is None else max(landing, last+pitch)
    escapes=_plan_escapes(points,branch_y,obstacles,access=access,minimum_y=physical.minimum_build_y,
        endpoint_bounds=endpoint_bounds,obstacle_bounds=obstacle_bounds,
        reserved_branch_x=reserved_branch_x, branch_columns=columns, half_pitch=dense_columns,
        close_columns=close_columns, reservations=reservations)
    return _tile_from_escapes(physical,escapes,branch_y=branch_y,trunk_y=trunk_y,
                              maximum_track_z=maximum_track_z)


def _tile_from_escapes(physical: PhysicalNetlist, escapes: Mapping[Vec3,_Escape], *,
                       branch_y: int, trunk_y: int,
                       maximum_track_z: int | None = None) -> LocalTile:
    intervals=[]
    for net in physical.nets:
        xs=[escapes[e.pos].branch_x for e in (net.source,*net.sinks)]
        intervals.append((min(xs),max(xs),net.bit))
    tracks=_assign_tracks(intervals)
    # Every transition approaches from south, so all tracks lie north of all
    # endpoint landing turns. No arbitrary 4096-block apron is used.
    track_count=max(tracks.values(),default=-1)+1
    last_track=min(e.escape_z for e in escapes.values())-16
    if maximum_track_z is not None:
        # A sibling's complete track band stays south of this bounded router.
        # This changes only placement, never the set of nets or terminals.
        last_track=min(last_track,maximum_track_z)
    track_base_z=last_track-4*max(0,track_count-1)
    return LocalTile(physical,dict(escapes),tracks,track_base_z,branch_y,trunk_y)


DEFAULT_SHARED_TERMINALS = 4096


def _local_prefix_columns(points, access, branch_y, *, tiered=False):
    """Choose separate nearby columns and reuse approach lanes for disjoint stairs."""
    columns, runs = {}, {}
    last = None
    def nominal(point):
        rise = abs(branch_y - 4 - point.y)
        return point.x + rise + 2 * max(0, (rise + 9) // 10 - 1)

    # On staggered tiers the shortest landing of a low pin can be far
    # beyond its upper neighbors. Sort by landing to avoid dragging the
    # whole column bank along with that pin.
    ordered = sorted(points, key=lambda p: (nominal(p), p)) if tiered else sorted(points)
    for point in ordered:
        rise = abs(branch_y - 4 - point.y)
        stair_run = rise + 2 * max(0, (rise + 9) // 10 - 1)
        column = ((point.x + stair_run + 3) // 4) * 4
        if last is not None:
            column = max(column, last + 4)
        columns[point] = column
        last = column
    if tiered:
        # Rising stairs can cross in projection while remaining isolated
        # in Y. Let the exact wire and headroom checks allocate their lanes.
        return columns, runs
    rows = defaultdict(list)
    for point in points:
        rows[access[point], point.z].append(point)
    for row in rows.values():
        spans = [(point.x, columns[point], i) for i, point in enumerate(row)]
        runs.update({row[i]: 6 * (lane + 1) for i, lane in _assign_tracks(spans).items()})
    return columns, runs


def plan_bounded_domains(physicals: Sequence[PhysicalNetlist], *, branch_y: int, trunk_y: int,
                         obstacles: Iterable[Placement], access: Mapping[Vec3,tuple[str,...]],
                         endpoint_bounds: Mapping[Vec3,Box] | None = None,
                         obstacle_bounds: Iterable[Box] = (),
                         max_domain_terminals: int = 256,
                         max_shared_terminals: int = DEFAULT_SHARED_TERMINALS,
                         north_lane_limit: int | None = None,
                         prefix_banks: int = 1, planned_bank_allocation=None,
                         compact_prefixes: bool = False, tiered_prefixes: bool = False,
                         dense_prefixes: bool = False, direct_runs: bool = True, stair_sides=None,
                         protect_levels: bool = True,
                         clock_bits=(), clock_port_entities=()) -> tuple[LocalTile,...]:
    """Allocate parent escape prefixes in height order, then route bounded domains.

    Prefix scheduling must respect *all* higher terminals before any lower one:
    a low terminal in an earlier domain can otherwise wall off a later domain.
    Each router retains its own bounded netlist. Compact banks use distinct
    trunk bands and can share a track across disjoint horizontal wire spans.
    Very large parents explicitly require a banked placement with real delivery
    paths; raising their vertical tier count cannot make them fit safely.
    """
    physicals=tuple(physicals)
    if not physicals:
        return ()
    if any(type(value) is not int or value < 1 for value in (max_domain_terminals, max_shared_terminals)):
        raise ValueError("domain and shared prefix budgets must be positive")
    if type(prefix_banks) is not int or prefix_banks < 1:
        raise ValueError("a bounded parent needs a positive number of physical prefix banks")
    if prefix_banks > 1 and max_shared_terminals > DEFAULT_SHARED_TERMINALS:
        raise ValueError("each physical prefix bank is limited to 4096 actual terminals")
    minimum_y=max(physical.minimum_build_y for physical in physicals)
    if trunk_y-branch_y!=4 or not minimum_y+4<=branch_y<trunk_y<=319:
        raise ValueError("bounded domains need four separated routing planes within build height")
    points=[];owned=[];seen=set()
    for physical in physicals:
        if not physical.nets or len({net.bit for net in physical.nets})!=len(physical.nets):
            raise ValueError("every bounded domain needs nonempty unique signal identifiers")
        terminals=[endpoint.pos for net in physical.nets for endpoint in (net.source,*net.sinks)]
        if len(terminals)>max_domain_terminals:
            raise ValueError("bounded domain exceeds its explicit terminal budget")
        if len(set(terminals))!=len(terminals) or seen.intersection(terminals):
            raise ValueError("bounded domains cannot alias distinct physical terminals")
        seen.update(terminals);points.extend(terminals);owned.append(terminals)
        if len(points)>prefix_banks*max_shared_terminals:
            raise ValueError("parent prefix allocation exceeds its budget; explicit horizontal domain banks and delivery paths are required")
    bank_ids, bank_loads = [0] * len(physicals), [len(points)]
    if len(points) > max_shared_terminals:
        from .partition_cuts import pack_prefix_domains
        bank_ids, bank_loads = pack_prefix_domains([len(terminals) for terminals in owned],
                                                 max_shared_terminals, prefix_banks)
    if planned_bank_allocation is not None and (bank_ids, bank_loads) != planned_bank_allocation:
        raise ValueError("physical graph and facade terminals disagree with their planned prefix banks")
    horizontal_contacts = (access is not None and len({point.y for point in points}) == 1
                           and all(access.get(point) in (("north",), ("south",)) for point in points))
    common_rows = horizontal_contacts and all(
        len({p.z for p in points if access[p] == (face,)}) <= 1 for face in ("north", "south"))
    # Local stair lanes are colored per physical row. One shared reservation
    # below still checks every row against every other row and child envelope.
    tiered = tiered_prefixes and access is not None and all(
        access.get(p) in (("north",), ("south",)) and p.y <= branch_y - 4 for p in points)
    local_columns = compact_prefixes and (horizontal_contacts or tiered)
    if dense_prefixes and not (local_columns and tiered):
        raise ValueError("dense parent routes need tiered North/South contacts")
    direct = {}
    if len(bank_loads) > 1 and not (common_rows or local_columns):
        raise ValueError("horizontal prefix banks need explicit common-height North/South contact rows")
    if dense_prefixes:
        from .parent_density import parent_escapes
        escapes, direct = parent_escapes(physicals, access, tuple(obstacle_bounds), branch_y,
            _PrefixReservations(points, obstacles), clock_bits, clock_port_entities, minimum_y,
            endpoint_bounds, north_lane_limit, bank_ids, direct_runs, stair_sides,
            protect_levels=protect_levels)
    elif len(bank_loads) > 1 or local_columns:
        modes = {point: access[point] for point in points}
        boxes = tuple(obstacle_bounds)
        reservations = _PrefixReservations(points, obstacles)
        if local_columns:
            columns, delivery_runs = _local_prefix_columns(points, access, branch_y, tiered=tiered)
        else:
            vertical = abs(branch_y - 4 - points[0].y)
            stair_run = vertical + 2 * max(0, (vertical + 9) // 10 - 1)
            start_x = max([point.x for point in points] + [box.max.x for box in boxes]) + stair_run + 8
            delivery_runs = {}
            for mode in (("north",), ("south",)):
                for index, point in enumerate(sorted(point for point in points if modes[point] == mode)):
                    delivery_runs[point] = 6 * (index + 1)
        escapes = {}
        for bank in range(len(bank_loads)):
            terminals = sorted(point for i, group in enumerate(owned) if bank_ids[i] == bank for point in group)
            if not local_columns:
                columns = {point: start_x + 4 * index for index, point in enumerate(terminals)}
                start_x += 4 * len(terminals) + 8
            escapes.update(_plan_escapes(terminals, branch_y, access=access, minimum_y=minimum_y,
                endpoint_bounds=endpoint_bounds, obstacle_bounds=boxes,
                north_lane_limit=max(128, len(terminals)) if north_lane_limit is None else north_lane_limit,
                reservations=reservations, branch_columns=columns, delivery_runs=delivery_runs))
    else:
        # A bounded parent can contain more than 128 independent North-facing
        # exports. Give them enough lanes while preserving the global router defaults.
        north_budget = max(128, len(points)) if north_lane_limit is None else north_lane_limit
        escapes = _plan_escapes(points, branch_y, obstacles, access=access, minimum_y=minimum_y,
            endpoint_bounds=endpoint_bounds, obstacle_bounds=obstacle_bounds,
            north_lane_limit=north_budget)
    # Local X columns can interleave across banks. Reserve distinct trunk Z
    # bands and allow disjoint X intervals to reuse tracks within each bank.
    tiles = [None] * len(physicals)
    maximum_z = None
    for bank in range(len(bank_loads)):
        indices = [i for i in range(len(physicals)) if bank_ids[i] == bank]
        if local_columns:
            intervals, identities = [], []
            landing_z = min((escapes[p].escape_z for i in indices for p in owned[i] if p not in direct),
                            default=None)
            for i in indices:
                for net in physicals[i].nets:
                    if net.source.pos in direct:
                        continue
                    xs = [escapes[e.pos].branch_x for e in (net.source, *net.sinks)]
                    intervals.append((min(xs), max(xs), len(identities)))
                    identities.append((i, net.bit))
            tracks = {identities[key]: track for key, track in _assign_tracks(intervals).items()}
            # An entirely direct bank consumes no upper track or separation
            # band. It still counts against the original terminal budget.
            base_z = 0 if maximum_z is None else maximum_z + 8
            if landing_z is not None:
                last_z = landing_z - 16 if maximum_z is None else min(landing_z - 16, maximum_z)
                base_z = last_z - 4 * max(tracks.values())
                maximum_z = base_z - 8
            for i in indices:
                tile_tracks = {net.bit: tracks[i, net.bit] for net in physicals[i].nets
                               if net.source.pos not in direct}
                tiles[i] = LocalTile(physicals[i], {p: escapes[p] for p in owned[i]},
                                     tile_tracks, base_z, branch_y, trunk_y)
        else:
            maximum_z = None
            for i in indices:
                tile = _tile_from_escapes(physicals[i], {p: escapes[p] for p in owned[i]},
                                          branch_y=branch_y, trunk_y=trunk_y, maximum_track_z=maximum_z)
                tiles[i] = tile
                maximum_z = tile.track_base_z - 8
    return tuple(tiles)


@dataclass
class TileHierarchy:
    """Bounded child tiles and their routed upper boundary tier."""

    children: tuple[LocalTile,...]
    parent: LocalTile
    conservation: dict = field(default_factory=dict)

    def iter_placements(self) -> Iterator[Placement]:
        for child in self.children:
            yield from child.iter_placements()
        yield from self.parent.iter_placements()

    def report(self) -> dict:
        placements=list(self.iter_placements())
        return {
            "scope":"bounded experimental stacked tiles and one parent tier; not full-machine routing",
            "children":[child.report() for child in self.children],
            "parent":self.parent.report(),
            "total_placements":len(placements),
            "unique_blocks":len({p.pos for p in placements}),
            "occupied_chunks":len({(p.pos.x//16,p.pos.z//16) for p in placements}),
            "structural_conservation":self.conservation,
        }


def audit_hierarchy(original: PhysicalNetlist, hierarchy: TileHierarchy) -> dict:
    """Resolve boundary links back to every original driver and sink identity.

    This proves structural preservation, including clock leaves and constants.
    It does not claim collision, electrical or timing closure for the geometry.
    """
    children=hierarchy.children
    owners={}
    for index,child in enumerate(children):
        for name,kind in child.physical.cell_types.items():
            if name in owners or original.cell_types.get(name)!=kind:
                raise ValueError("hierarchy duplicated, replaced or invented a native cell")
            owners[name]=index
    if set(owners)!=set(original.cell_types):
        raise ValueError("hierarchy dropped a native cell")
    root=hierarchy.parent.physical
    for before,after in ((original.input_ports,root.input_ports),(original.output_ports,root.output_ports)):
        if {name:len(pins) for name,pins in before.items()}!={name:len(pins) for name,pins in after.items()}:
            raise ValueError("hierarchy changed an original port or bus width")
    root_positions={old:new for old_group,new_group in ((original.input_ports,root.input_ports),
                                                       (original.output_ports,root.output_ports))
                    for name,pins in old_group.items() for old,new in zip(pins,new_group[name])}
    child_nets=[{net.bit:net for net in child.physical.nets} for child in children]
    parent_nets={net.bit:net for net in root.nets}
    terminal_sources={pins[0]:(index,name) for index,child in enumerate(children)
                      for name,pins in child.physical.output_ports.items()}
    resolved={}

    def driver(bit: int, tile: int | None, pending: frozenset = frozenset()) -> tuple[str,str]:
        key=(tile,bit)
        if key in resolved:
            return resolved[key]
        if key in pending:
            raise ValueError("hierarchy boundary contains a driver cycle")
        nets=parent_nets if tile is None else child_nets[tile]
        if bit not in nets:
            raise ValueError("hierarchy boundary has no driver")
        source=nets[bit].source
        if source.name in owners:
            child=children[owners[source.name]].physical
            pin=template_for(child.cell_types[source.name]).pins[source.pin]
            if tile!=owners[source.name] or source.pos!=child.cell_origins[source.name].offset(pin.x,pin.y,pin.z):
                raise ValueError("hierarchy native driver terminal is misplaced")
            result=(source.name,source.pin)
        elif tile is not None:
            pin=children[tile].physical.input_ports.get(f"n{bit}")
            parent=parent_nets.get(bit)
            if pin!=(source.pos,) or parent is None or not any(sink.pos==source.pos for sink in parent.sinks):
                raise ValueError("hierarchy child input is disconnected")
            result=driver(bit,None,pending|{key})
        elif source.name.startswith("macro:"):
            binding=terminal_sources.get(source.pos)
            if binding is None or binding[1]!=f"n{bit}":
                raise ValueError("hierarchy parent has the wrong child output")
            result=driver(bit,binding[0],pending|{key})
        else:
            result=(source.name,source.pin)
            expected=next((net.source for net in original.nets if net.bit==bit),None)
            if expected is None or result!=(expected.name,expected.pin) or root_positions.get(expected.pos)!=source.pos:
                raise ValueError("hierarchy changed an original input terminal")
        resolved[key]=result
        return result

    actual=[]
    for index,child in enumerate(children):
        for net in child.physical.nets:
            for sink in net.sinks:
                if sink.name in owners:
                    pin=template_for(child.physical.cell_types[sink.name]).pins[sink.pin]
                    if owners[sink.name]!=index or sink.pos!=child.physical.cell_origins[sink.name].offset(pin.x,pin.y,pin.z):
                        raise ValueError("hierarchy native sink terminal is misplaced")
                    actual.append((net.bit,*driver(net.bit,index),sink.name,sink.pin))
    root_outputs={pos for pins in root.output_ports.values() for pos in pins}
    for net in root.nets:
        for sink in net.sinks:
            if sink.pos in root_outputs:
                actual.append((net.bit,*driver(net.bit,None),sink.name,sink.pin))
    expected=[(net.bit,net.source.name,net.source.pin,sink.name,sink.pin)
              for net in original.nets for sink in net.sinks]
    if sorted(actual)!=sorted(expected):
        raise ValueError("hierarchy changed or dropped an original signal sink")
    constants=[]
    for pos in original.constant_high:
        if pos in root_positions:
            constants.append(root_positions[pos])
        else:
            found=False
            for name,base in original.cell_origins.items():
                for pin in template_for(original.cell_types[name]).pins.values():
                    if pos==base.offset(pin.x,pin.y,pin.z):
                        child=children[owners[name]].physical
                        constants.append(child.cell_origins[name].offset(pin.x,pin.y,pin.z));found=True;break
                if found:break
            if not found:
                raise ValueError("hierarchy cannot identify a constant terminal")
    actual_constants=[*root.constant_high,*(point for child in children for point in child.physical.constant_high)]
    if sorted(constants)!=sorted(actual_constants):
        raise ValueError("hierarchy changed or dropped a constant terminal")
    return {"cells":len(owners),"signal_sink_uses":len(expected),"constant_one_terminals":len(constants),
            "clock_leaf_uses":sum(sink.pin=="C" and sink.name in original.cell_types and
                                  template_for(original.cell_types[sink.name]).edge_triggered
                                  for net in original.nets for sink in net.sinks),
            "original_port_bits":sum(len(pins) for ports in (original.input_ports,original.output_ports)
                                     for pins in ports.values()),
            "scope":"driver/sink, cell, port and constant conservation; timing and geometry require separate checks"}


def _placement_bounds(placements: Sequence[Placement]) -> Box:
    return Box(
        Vec3(*(min(getattr(p.pos,axis) for p in placements) for axis in ("x","y","z"))),
        Vec3(*(max(getattr(p.pos,axis) for p in placements) for axis in ("x","y","z"))),
    )


def stack_tiles(physical: PhysicalNetlist, groups: Sequence[Iterable[str]], *,
                layer_pitch: int = 24, max_cells: int = 64,
                max_boundary_terminals: int = 256) -> TileHierarchy:
    """Route an explicit, exhaustive cell partition on stacked local tiers.

    This intentionally accepts already selected small groups. It does not run
    a full-chip partitioner or imply that arbitrarily many stacked tiers fit.
    Every crossing net gets boundary terminals; native cells, constants, bus
    indices and all parent I/O remain part of the emitted circuit.
    """
    groups=tuple(frozenset(group) for group in groups)
    owned={name:index for index,group in enumerate(groups) for name in group}
    if not groups or any(not group for group in groups):
        raise ValueError("tile groups must be nonempty")
    if sum(map(len,groups))!=len(owned) or set(owned)!=set(physical.cell_types):
        raise ValueError("tile groups must partition every native cell exactly once")
    if any(len(group)>max_cells for group in groups):
        raise ValueError("experimental tile exceeds its bounded cell budget")
    if max_boundary_terminals<1:
        raise ValueError("tile boundary budget must be positive")
    if layer_pitch<22:
        raise ValueError("stacked local tiers require at least 22 blocks of vertical pitch")
    if any(e.name.startswith("macro:") for net in physical.nets for e in (net.source,*net.sinks)):
        raise ValueError("stack_tiles requires a native-cell netlist")
    # Reject impossible tall stacks before allocating any escape geometry.
    if physical.origin.y+(len(groups)-1)*layer_pitch+37>319:
        raise ValueError("stacked child and parent tiers exceed world build height")
    for net in physical.nets:
        clock_groups={owned[sink.name] for sink in net.sinks
                      if sink.name in owned and sink.pin=="C"
                      and template_for(physical.cell_types[sink.name]).edge_triggered}
        source_group=owned.get(net.source.name)
        if source_group in clock_groups and len(clock_groups)>1:
            raise ValueError("internally generated clock has local and cross-tile leaves; global clock closure is required")

    children=[]
    for index,members in enumerate(groups):
        incoming={};outgoing={};nets=[]
        origin=physical.origin.offset(dy=layer_pitch*index)
        for net in physical.nets:
            source_inside=net.source.name in members
            local_sinks=[sink for sink in net.sinks if sink.name in members]
            outside_sinks=[sink for sink in net.sinks if sink.name not in members]
            if not source_inside and not local_sinks:
                continue
            source=net.source
            if not source_inside:
                # Temporary distinct terminals are immediately repositioned by
                # compact_tile; they never become emitted remote aprons.
                position=Vec3(10000+8*net.bit,origin.y+1,20000)
                incoming[f"n{net.bit}"]=(position,)
                source=Endpoint(f"port:n{net.bit}[0]",f"n{net.bit}",position,True)
            if source_inside and outside_sinks:
                position=Vec3(10000+8*net.bit,origin.y+1,20004)
                outgoing[f"n{net.bit}"]=(position,)
                local_sinks.append(Endpoint(f"port:n{net.bit}[0]",f"n{net.bit}",position,False))
            if local_sinks:
                nets.append(RoutedNet(net.bit,source,tuple(local_sinks),0))
        cell_points={physical.cell_origins[name].offset(p.x,p.y,p.z)
                     for name in members for p in template_for(physical.cell_types[name]).pins.values()}
        child_physical=PhysicalNetlist(
            top=f"{physical.top}-tile{index}",origin=origin,
            cell_origins={name:physical.cell_origins[name] for name in sorted(members)},
            cell_types={name:physical.cell_types[name] for name in sorted(members)},
            input_ports=incoming,output_ports=outgoing,nets=tuple(nets),
            constant_high=tuple(p for p in physical.constant_high if p in cell_points),
            north_constant_high=tuple(p for p in physical.north_constant_high if p in cell_points),
            minimum_build_y=physical.minimum_build_y,
        )
        if len(incoming)+len(outgoing)>max_boundary_terminals:
            raise ValueError("child tile exceeds its boundary terminal budget")
        child=compact_tile(child_physical,max_cells=max_cells)
        child.balance_clock_routes()
        children.append(child)

    child_blocks=[];boxes=[];endpoint_bounds={};access={}
    for child in children:
        blocks=list(child.iter_placements());child_blocks.extend(blocks)
        bounds=_placement_bounds(blocks);boxes.append(bounds)
        for ports in (child.physical.input_ports,child.physical.output_ports):
            for pins in ports.values():
                for pin in pins:
                    access[pin]=("south",);endpoint_bounds[pin]=bounds
    terminal_count=sum(len(pins) for ports in (physical.input_ports,physical.output_ports)
                       for pins in ports.values())
    parent_terminals=terminal_count+sum(len(child.physical.input_ports)+len(child.physical.output_ports)
                                        for child in children)
    if parent_terminals>max_boundary_terminals:
        raise ValueError("parent tier exceeds its boundary terminal budget")
    # A fixed 120-block apron admits the two-register demonstration but can
    # trap larger parent interfaces between already allocated escape stairs
    # and the child envelopes. Reserve one six-block escape lane per root
    # terminal, based on the actual children, while keeping this tier bounded.
    root_port_z=max(physical.origin.z+120,
                    max(bounds.max.z for bounds in boxes)+6*(terminal_count+len(children)+1)+16)

    def root_ports(original: Mapping[str,tuple[Vec3,...]], first_slot: int):
        ports={};slot=first_slot
        for name,pins in original.items():
            ports[name]=tuple(Vec3(physical.origin.x+8*(slot+index),physical.origin.y+1,root_port_z)
                              for index in range(len(pins)))
            slot+=len(pins)
        return ports

    inputs=root_ports(physical.input_ports,0)
    outputs=root_ports(physical.output_ports,max(16,sum(map(len,inputs.values()))+1))
    root_positions={old:new for old_group,new_group in ((physical.input_ports,inputs),(physical.output_ports,outputs))
                    for name,old_pins in old_group.items() for old,new in zip(old_pins,new_group[name])}
    nets=[]
    for net in physical.nets:
        source=net.source
        if source.name in owned:
            group=owned[source.name];child=children[group]
            if f"n{net.bit}" not in child.physical.output_ports:
                continue
            source=Endpoint(f"macro:tile{group}",f"n{net.bit}",child.physical.output_ports[f"n{net.bit}"][0],True)
        else:
            source=replace(source,pos=root_positions[source.pos])
        sinks=[Endpoint(f"macro:tile{index}",f"n{net.bit}",child.physical.input_ports[f"n{net.bit}"][0],False)
               for index,child in enumerate(children) if f"n{net.bit}" in child.physical.input_ports]
        sinks.extend(replace(sink,pos=root_positions[sink.pos]) for sink in net.sinks if sink.pos in root_positions)
        if sinks:
            nets.append(RoutedNet(net.bit,source,tuple(sinks),0))
    parent_physical=PhysicalNetlist(
        top=f"{physical.top}-boundary",origin=physical.origin,cell_origins={},cell_types={},
        input_ports=inputs,output_ports=outputs,nets=tuple(nets),
        constant_high=tuple(root_positions[p] for p in physical.constant_high if p in root_positions),
        north_constant_high=tuple(root_positions[p] for p in physical.north_constant_high if p in root_positions),
        minimum_build_y=physical.minimum_build_y,
    )
    for ports in (inputs,outputs):
        for pins in ports.values():
            for pin in pins:
                access[pin]=("north",)
    roof=max(bounds.max.y for bounds in boxes)
    parent=plan_existing_layout(
        parent_physical,branch_y=roof+14,trunk_y=roof+18,
        obstacles=[*child_blocks,*parent_physical._iter_local_placements("tile-boundary")],
        access=access,endpoint_bounds=endpoint_bounds,obstacle_bounds=boxes,
    )
    for net in parent_physical.nets:
        tails={child.physical.input_ports[f"n{net.bit}"][0]:child.clock_delays[net.bit]["balanced_repeater_delay"]
               for child in children if net.bit in child.clock_delays and f"n{net.bit}" in child.physical.input_ports}
        if tails:
            parent.balance_net(net.bit,tails)
    hierarchy=TileHierarchy(tuple(children),parent)
    hierarchy.conservation=audit_hierarchy(physical,hierarchy)
    return hierarchy
