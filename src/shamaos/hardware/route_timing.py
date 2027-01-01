"""Read the repeater settings on directed routes in an audited placement.

One tick here is one redstone repeater tick. Dust and shared contacts add zero.
These sums exclude logic inside cells and connections beyond the exposed ports.
They cannot verify electrical connectivity, pulse propagation, setup, hold or
native clock skew. No clock matching or other geometry changes are performed.
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Iterator
from dataclasses import dataclass
from functools import lru_cache
from operator import attrgetter, index

from .local_router import LocalTile, _axis_ticks, _trunk_gaps
from .logic import template_for
from .memory import SUPPORT
from .packed_parent_union import _AxisWire, _endpoint_inventory
from .partition_placement import PlacedCluster, PlacementError
from .partition_planner import Endpoint as MappedEndpoint
from ..model import BlockState, Vec3
from ..synthesis import Endpoint, RoutedNet


@dataclass(frozen=True, slots=True)
class LocalDelay:
    """A physical endpoint pair in one leaf, routing domain or facade module."""

    bit: int
    source: Endpoint
    sink: Endpoint
    source_ticks: int
    trunk_ticks: int
    sink_ticks: int

    @property
    def ticks(self) -> int:
        return self.source_ticks + self.trunk_ticks + self.sink_ticks


@dataclass(frozen=True, slots=True)
class RouteDelay:
    """An original mapped pin pair, with exterior port delivery kept separate."""

    bit: int
    source: MappedEndpoint
    sink: MappedEndpoint
    is_clock: bool
    mapped_ticks: int
    input_ticks: int
    output_ticks: int

    @property
    def ticks(self) -> int:
        return self.input_ticks + self.mapped_ticks + self.output_ticks


def _ticks(block: BlockState) -> int:
    if block.name == "minecraft:redstone_wire":
        return 0
    if block.name == "minecraft:repeater":
        delay = dict(block.properties).get("delay")
        if delay in ("1", "2", "3", "4"):
            return int(delay)
    raise PlacementError(f"unsupported route block or repeater delay: {block}")


# Sort by the two fixed coordinates first, then by distance along the line.
_ORDER = {"x": attrgetter("z", "y", "x"), "z": attrgetter("x", "y", "z")}


class _TileTiming:
    """Index only the sparse overrides. Never expand flat runs into blocks."""

    def __init__(self, tile: LocalTile):
        self.tile = tile
        self.lines = {}
        if tile.overrides:
            for axis, key in _ORDER.items():
                self.lines[axis] = sorted(tile.overrides, key=key)

    def _changes(self, axis: str, start: Vec3, lo: int, hi: int):
        if not self.lines or lo > hi:
            return
        points, key = self.lines[axis], _ORDER[axis]
        fixed, y, _ = key(start)
        first = bisect_left(points, (fixed, y, lo), key=key)
        last = bisect_right(points, (fixed, y, hi), key=key)
        for i in range(first, last):
            point = points[i]
            state = self.tile.overrides[point]
            if state is not None:
                yield getattr(point, axis), _ticks(state)

    def _flat(self, wire: _AxisWire) -> int:
        start, end, length, step, first, last, _ = wire.parameters()
        index(start)
        index(end)
        if first > last:
            return 0
        delay = _axis_ticks(length, first, last)
        if self.lines:
            lo, hi = sorted((start + first * step, start + last * step))
            for coordinate, ticks in self._changes(wire.axis, wire.start, lo, hi):
                n = (coordinate - start) * step
                delay += ticks - _axis_ticks(length, n, n)
        return delay

    def _endpoint(self, net: RoutedNet, endpoint: Endpoint) -> tuple[Vec3, int]:
        trunk, operations = self.tile._endpoint_operations(net, endpoint, _endpoint_inventory)
        ticks = 0
        for op in operations:
            if isinstance(op, _AxisWire):
                ticks += self._flat(op)
            elif op.block != SUPPORT:
                # Stair plateau placement depends on both rise and signal direction.
                state = self.tile.overrides.get(op.pos) if self.lines else None
                ticks += _ticks(op.block if state is None else state)
        return trunk, ticks

    def _trunk(self, source: Vec3, taps: tuple[Vec3, ...]) -> dict[int, int]:
        delays = {source.x: 0}
        for previous, tap, step, first, count, extra in _trunk_gaps(source, taps):
            ticks = count + extra
            if self.lines:
                lo, hi = sorted((previous, tap))
                for x, replacement in self._changes("x", source, lo + 1, hi - 1):
                    regular = (x - first) % 10 == 0
                    refresh = extra and x == tap - step
                    ticks += replacement - int(regular or refresh)
                # The terminal stairs already include their own taps. A path
                # going *past* a modified intermediate tap must include it too.
                if previous != source.x:
                    state = self.tile.overrides.get(Vec3(previous, source.y, source.z))
                    if state is not None:
                        ticks += _ticks(state)
            delays[tap] = delays[previous] + ticks
        return delays

    def delays(self, net: RoutedNet) -> Iterator[LocalDelay]:
        if net.bit not in self.tile.tracks:
            axis = self.tile.long_direct_axis(net)
            if axis is not None:
                yield LocalDelay(net.bit,net.source,net.sinks[0],0,self._flat(axis),0)
                return
            if len(net.sinks) > 1:
                arms = self.tile.direct_arms(net)
                for sink in net.sinks:
                    ticks = sum(_ticks(op.block) for op in arms[sink] if op.block != SUPPORT)
                    yield LocalDelay(net.bit, net.source, sink, 0, ticks, 0)
                return
            ticks = sum(_ticks(self.tile.overrides.get(op.pos, op.block))
                        for op in self.tile.direct_run(net) if op.block != SUPPORT)
            yield LocalDelay(net.bit, net.source, net.sinks[0], 0, ticks, 0)
            return
        source, source_ticks = self._endpoint(net, net.source)
        sinks = [self._endpoint(net, sink) for sink in net.sinks]
        trunk = self._trunk(source, tuple(tap for tap, _ in sinks))
        if net.bit in getattr(self.tile,"long_bits",()):
            from .data_runs import savings
            arms = [self.tile.escapes[p.pos] for p in (net.source,*net.sinks)]
            branches,across,_ = savings(arms,source.z,net.bit in self.tile.lower_bits)
            source_ticks -= branches[0]
            sinks = [(p,t-b) for (p,t),b in zip(sinks,branches[1:],strict=True)]
            trunk = {x:value-across[x] for x,value in trunk.items()}
        for sink, (tap, sink_ticks) in zip(net.sinks, sinks, strict=True):
            yield LocalDelay(net.bit, net.source, sink, source_ticks, trunk[tap.x], sink_ticks)


def iter_net_delays(tile: LocalTile, net: RoutedNet) -> Iterator[LocalDelay]:
    """Yield one delay per physical sink, including all intervening trunk taps."""
    yield from _TileTiming(tile).delays(net)


def delay_reader(tile: LocalTile):
    """Index the current repeater programming once for a read-only route pass.

    A shell can have thousands of nets and millions of programmed positions.
    Discard the reader before moving a track or changing any repeater.
    """
    return _TileTiming(tile).delays


def _facade_delays(placed, entities):
    # Walk from the leaf outwards, reversing input paths only for this walk.
    # The facade net bit is a port entity ID, which can alias any mapped net.
    positions = dict(placed.ports)
    ticks = dict.fromkeys(positions, 0)

    def visit(cluster):
        for child in cluster.children:
            visit(child)
        for tile in cluster.facade_modules.values():
            timing = _TileTiming(tile)
            for net in tile.physical.nets:
                entity = net.bit
                if entity not in positions or len(net.sinks) != 1:
                    raise PlacementError("facade route requires a single original port and sink")
                inner, outer = net.source, net.sinks[0]
                if entities[entity]["direction"] == "input":
                    inner, outer = outer, inner
                if inner.pos != positions[entity] or outer.pos != cluster.exposed_ports[entity]:
                    raise PlacementError(f"disconnected or reversed facade route for port {entity}")
                route, = timing.delays(net)
                ticks[entity] += route.ticks
                positions[entity] = outer.pos

    visit(placed)
    if positions != placed.exposed_ports:
        raise PlacementError("facade routes do not reach the original exterior ports")
    return ticks


def _boundary(end, terminals, source):
    name = end["terminal_id"]
    if end["domain"] is None:
        key = ("leaf", end["cluster"])
        label = f"port:{name}[0]"
    else:
        key = ("domain", end["domain"])
        label = f"boundary:{name}"
    return key, Endpoint(label, name, terminals[name], source)


def _mapped_pin(plan, placed, modules, end, source):
    entity_id, pin = end["entity"], end["pin"]
    entity = plan["entities"][entity_id]
    key = ("leaf", plan["entity_leaf"][entity_id])
    if entity["kind"] == "port":
        if (pin, end["index"]) != (entity["port_name"], entity["port_index"]):
            raise PlacementError("mapped route changed the original port index or pin")
        name = f"entity{entity_id}"
        return key, Endpoint(f"port:{name}[0]", name, placed.ports[entity_id], source)
    if end["index"] != 0:
        raise PlacementError("mapped cell pins must be scalar")
    origin = modules[key].physical.cell_origins[entity["name"]]
    offset = modules[key].physical.cell_template(entity["name"]).pins[pin]
    point = origin.offset(offset.x, offset.y, offset.z)
    return key, Endpoint(entity["name"], pin, point, source)


def _signal_ticks(plan, placed, modules, module, signal):
    """Follow the directed tree once and recover arrivals in mapped sink order."""
    bit = signal["bit"]
    targets = {_mapped_pin(plan, placed, modules, end, False): None for end in signal["sinks"]}
    links = {link["source"]["terminal_id"]: link for link in signal["boundary_links"]}
    if len(targets) != len(signal["sinks"]) or len(links) != len(signal["boundary_links"]):
        raise PlacementError(f"duplicate mapped sink or boundary on signal {bit}")
    pending = [(*_mapped_pin(plan, placed, modules, signal["source"], True), 0)]
    while pending:
        key, source, elapsed = pending.pop()
        timing, nets = module(key)
        net = nets.get(bit)
        if net is None or net.source != source:
            raise PlacementError(f"missing or disconnected source for signal {bit} in {key}")
        for route in timing.delays(net):
            ticks = elapsed + route.ticks
            target = (key, route.sink)
            if target in targets:
                if targets[target] is not None:
                    raise PlacementError(f"signal {bit} reaches a mapped sink twice")
                targets[target] = ticks
                continue
            link = links.pop(route.sink.pin, None)
            if link is None or target != _boundary(link["source"], placed.terminals, False):
                raise PlacementError(f"unknown or repeated boundary for signal {bit} in {key}")
            destination, driver = _boundary(link["sink"], placed.terminals, True)
            if driver.pos != route.sink.pos:
                raise PlacementError(f"disconnected boundary for signal {bit} in {key}")
            pending.append((destination, driver, ticks))
    if links or None in targets.values():
        raise PlacementError(f"signal {bit} did not reach every original sink and boundary")
    return targets.values()


def iter_route_delays(plan: dict, placed: PlacedCluster, *,
                      include_facade: bool = True, clock_inputs_only: bool = False) -> Iterator[RouteDelay]:
    """Stream routed signal uses in plan order from a complete, audited hierarchy.

    Supply the plan and placement that passed audit_placement (and audit_egress
    for exterior delivery). With include_facade, use the actual outer terminals
    when present. A plain PlacedCluster starts/ends at its original mapped pins.
    Constant ties and unused ports have no mapped source-to-sink wire. Memory
    holds module references, port totals, a bounded tile cache and one signal.
    """
    if plan.get("direct_capture") is True:
        from .capture_matrix import _MatrixRoutes
        if type(placed) is not _MatrixRoutes:
            raise PlacementError("capture route timing requires the bound matrix")
        yield from placed.iter_route_delays(plan,clock_inputs_only=clock_inputs_only)
        return
    if placed.cluster_id != plan["root_cluster"] or not plan["summary"]["all_signal_records_retained"]:
        raise PlacementError("route timing requires a complete root and retained signal plan")
    modules = placed.all_modules()
    entities = plan["entities"]
    ports = (_facade_delays(placed, entities)
             if include_facade and hasattr(placed, "facade_modules") else {})

    @lru_cache(maxsize=32)
    def module(key):
        tile = modules[key]
        nets = {net.bit: net for net in tile.physical.nets}
        if len(nets) != len(tile.physical.nets):
            raise PlacementError(f"duplicate physical net in {key}")
        return _TileTiming(tile), nets

    for signal in plan["signals"]:
        if clock_inputs_only and (entities[signal["source"]["entity"]]["kind"] != "port"
                                  or not any(sink["pin"] == "C" for sink in signal["sinks"])):
            continue
        source = MappedEndpoint(**signal["source"])
        arrivals = _signal_ticks(plan, placed, modules, module, signal)
        for record, ticks in zip(signal["sinks"], arrivals, strict=True):
            sink = MappedEndpoint(**record)
            entity = entities[sink.entity]
            clock = (entity["kind"] == "cell" and sink.pin == "C"
                     and template_for(entity["cell_type"]).edge_triggered)
            if clock_inputs_only and not clock:
                continue
            yield RouteDelay(signal["bit"], source, sink, clock, ticks,
                             ports.get(source.entity, 0), ports.get(sink.entity, 0))


def input_clock_loads(plan, placed):
    """Measure each original clock pin through its facade to all directly driven C pins."""
    loads = {}
    for route in iter_route_delays(plan, placed, clock_inputs_only=True):
        key = route.source.pin, route.source.index
        expected, count = loads.get(key, (route.ticks, 0))
        if expected != route.ticks:
            raise PlacementError(f"clock pin {key} has unequal routed arrivals {expected} and {route.ticks}")
        loads[key] = expected, count + 1
    return loads
