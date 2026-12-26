"""Physical level extension between a raw sample and the slow input reader.

Each bit has its own delay line and return bus. Successive lines cascade
up four blocks at the short end. A second press before release merges with
the first level, so the downstream acquisition and queue remain necessary.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from functools import cached_property
from typing import Iterator

from ..model import Box, Placement, Vec3
from ..worldio import validate_position
from .interfaces import RoutingInterfaces
from .logic import emit_buf
from .memory import DUST, SUPPORT, repeater
from .pulse import iter_pulse_stretcher, pulse_ports
from .routing import iter_stair


SAMPLES = 26
PITCH = 4
RAW_HIGH = 35
MARGIN = 24 + 2 * RAW_HIGH  # receiver aperture plus one raw clock for skew


@dataclass(frozen=True)
class _Lane:
    output: tuple[str, int]
    start: Vec3
    taps: tuple[int, ...]

    @property
    def pins(self):
        bottom = pulse_ports(self.start, quarter_turns=3)
        top = pulse_ports(self.start.offset(dy=PITCH * (len(self.taps) - 1)), quarter_turns=3)
        return bottom[0], top[1]

    @property
    def leading(self):
        # The first tap crosses one isolator and the final return diode.
        # Each stair between lines has two more one-tick repeaters.
        return 2 * len(self.taps) + 2 * (len(self.taps) - 1)

    @property
    def extension(self):
        # Four ticks per tap and one additional return repeater at X=-9,
        # -19, ... . Each new copy is 4 or 5 ticks behind its predecessor.
        return sum(4 * count + count // 5 for count in self.taps)


def _split(taps, lines):
    n, extra = divmod(taps, lines)
    return (n + 1,) * extra + (n,) * (lines - extra)


def _bridge(base: Vec3, component: str) -> Iterator[Placement]:
    """Connect the lower output (+2,1,-3) to the upper input (0,5,0)."""
    # The preceding line terminates in a fresh repeater and one dust.
    # The next two diodes are at X=4 on the outward leg and X=9 on the
    # return. The longest run between them is 12 blocks, including turns.
    yield from emit_buf(base.offset(3, 0, -3), component)
    yield from iter_stair(base.offset(7, 1, -3), base.offset(11, 5, -3),
                          axis="x", signal_forward=True, component=component)
    for z in (-2, -1, 0):
        yield Placement(base.offset(11, 4, z), SUPPORT, component)
        yield Placement(base.offset(11, 5, z), DUST, component)
    for x in range(10, 0, -1):
        yield Placement(base.offset(x, 4, 0), SUPPORT, component)
        yield Placement(base.offset(x, 5, 0), repeater("west") if x == 9 else DUST, component)


@dataclass(frozen=True)
class InputPulseBank:
    """Twenty-six independent capture levels and a longer reset level."""

    origin: Vec3
    period_ticks: int
    surface_y: int
    maximum_y: int
    sample_lines: int
    reset_lines: int
    top = "shama_input_pulse_bank"

    def __post_init__(self):
        self.audit()

    @cached_property
    def _sample(self):
        return _split((self.period_ticks + MARGIN + 3) // 4, self.sample_lines)

    @cached_property
    def _reset(self):
        return _split((2 * self.period_ticks + MARGIN + 3) // 4, self.reset_lines)

    @cached_property
    def _start(self):
        return self.origin.offset(dx=2 * max(self._sample[0], self._reset[0]), dz=3)

    @property
    def _lines(self):
        return self.sample_lines * SAMPLES + self.reset_lines

    @property
    def _bridges(self):
        return self._lines - SAMPLES - 1

    @cached_property
    def _lanes(self):
        pitch = PITCH * self.sample_lines
        samples = tuple(_Lane(("held", i), self._start.offset(dy=i * pitch), self._sample)
                        for i in range(SAMPLES))
        reset = _Lane(("held_reset", 0), self._start.offset(dy=SAMPLES * pitch), self._reset)
        return (*samples, reset)

    @cached_property
    def bounds(self):
        return Box(self.origin, self._start.offset(11 if self._bridges else 2,
                                                  PITCH * (self._lines - 1) + 1, 0))

    @property
    def input_ports(self):
        return {"sample": tuple(lane.pins[0] for lane in self._lanes[:-1]),
                "rst": (self._lanes[-1].pins[0],)}

    @property
    def output_ports(self):
        return {"held": tuple(lane.pins[1] for lane in self._lanes[:-1]),
                "held_reset": (self._lanes[-1].pins[1],)}

    @property
    def leading_ticks(self):
        return {lane.output: lane.leading for lane in self._lanes}

    @property
    def hold_ticks(self):
        """Ticks from the source falling edge until the output falls."""
        return {lane.output: lane.leading + lane.extension for lane in self._lanes}

    def audit(self):
        if type(self.period_ticks) is not int or self.period_ticks < 1:
            raise ValueError("input sampling requires a positive integer period")
        if any(type(n) is not int or not 1 <= n <= 96 for n in (self.sample_lines, self.reset_lines)):
            raise ValueError("invalid pulse line count")
        if (type(self.surface_y) is not int or type(self.maximum_y) is not int or
                not -64 <= self.surface_y < self.origin.y <= self.bounds.max.y <= self.maximum_y <= 319):
            raise ValueError("pulse bank leaves the above-grass routing envelope")
        validate_position(self.origin)
        validate_position(self.bounds.max)
        for lane in self._lanes:
            a, y = lane.pins
            periods = 2 if lane.output[0] == "held_reset" else 1
            if min(lane.taps) < 1 or lane.extension < periods * self.period_ticks + MARGIN:
                raise ValueError("insufficient pulse delay for the assigned sample period")
            if (a.z != self.bounds.max.z or y.z != self.bounds.min.z or y.x != a.x + 2
                    or y.y - a.y != PITCH * (len(lane.taps) - 1)):
                raise ValueError("pulse line contacts must remain on opposite open faces")

    def translated(self, offset: Vec3):
        return replace(self, origin=self.origin.offset(offset.x, offset.y, offset.z))

    def routing_interfaces(self):
        access = {}
        obstacles = []
        for lane in self._lanes:
            a, y = lane.pins
            access[a] = ("south",)
            access[y] = ("north",)
            for p in (a, y):
                obstacles.append(Placement(p.offset(dy=-1), SUPPORT, "pulse-port"))
                obstacles.append(Placement(p, DUST, "pulse-port"))
        # Only the first flat segment may approach its own box. Both faces
        # are flush, and all climbs must start outside the complete bank.
        return RoutingInterfaces(access, tuple(obstacles), dict.fromkeys(access, self.bounds),
                                 (self.bounds,), self.surface_y + 1)

    def iter_placements(self, *, component=None) -> Iterator[Placement]:
        self.audit()
        component = component or self.top
        for lane in self._lanes:
            name = f"{component}:{lane.output[0]}[{lane.output[1]}]"
            for i, count in enumerate(lane.taps):
                base = lane.start.offset(dy=PITCH * i)
                yield from iter_pulse_stretcher(base, quarter_turns=3, taps=count, component=name)
                if i + 1 < len(lane.taps):
                    yield from _bridge(base, name)

    def add_footprint(self, footprint):
        # The two edge lines are continuous. All intermediate tap positions
        # project into the same chunks because the entire bank is four deep.
        box = self.bounds
        footprint.horizontal(box.min.z, box.min.x, box.max.x)
        footprint.horizontal(box.max.z, box.min.x, box.max.x if self._bridges else self._start.x)

    @property
    def cell_origins(self):
        return {f"{lane.output[0]}[{lane.output[1]}]/bridge[{i}]": lane.start.offset(3, PITCH * i, -3)
                for lane in self._lanes for i in range(len(lane.taps) - 1)}

    @property
    def cell_types(self):
        return dict.fromkeys(self.cell_origins, "BUF")

    @property
    def _total_taps(self):
        return SAMPLES * sum(self._sample) + sum(self._reset)

    @property
    def circuit_blocks(self):
        # Per line, three supported columns per tap (including tap zero),
        # one delay per interval and 2*taps+3 supported return positions.
        # Every inter-line bridge has 22 supported positions.
        return 12 * (self._total_taps + self._lines) + 44 * self._bridges

    @property
    def routing_tracks(self):
        return 2 * self._lines  # delay and return on each plane

    @property
    def net_count(self):
        return 2 * self._lines  # each line has an input and a buffered output

    def native_cell_counts(self):
        literal = 12 * (self._total_taps + self._lines) + 8 * self._bridges
        kinds = {"BUF": self._bridges, "PULSE_STRETCHER": self._lines}
        return {"cells": self._bridges, "cell_types": kinds, "physical_native_cells": sum(kinds.values()),
                "literal_cell_placements": literal, "literal_unique_cell_blocks": literal}

    def manifest(self):
        timing = {}
        for lane in (self._lanes[0], self._lanes[-1]):
            timing[lane.output[0]] = {
                "taps_per_line": list(lane.taps), "leading_ticks": lane.leading,
                "hold_ticks": lane.leading + lane.extension,
                "minimum_high_ticks": RAW_HIGH + lane.extension,
            }
        repeaters = sum(sum(2 * n + 2 + n // 5 for n in lane.taps) for lane in self._lanes)
        repeaters += 2 * self._bridges
        return {"top": self.top, "strategy": "vertically-cascaded-tapped-pulse-lines",
                "bounds": asdict(self.bounds), "cell_count": self._bridges, "net_count": self.net_count,
                "routing_tracks": self.routing_tracks, "literal_blocks": self.circuit_blocks,
                "emitted_placements": self.circuit_blocks,
                "block_counts": {"minecraft:stone": self.circuit_blocks // 2,
                                 "minecraft:repeater": repeaters,
                                 "minecraft:redstone_wire": self.circuit_blocks // 2 - repeaters},
                "input_ports": {k: [asdict(p) for p in v] for k, v in self.input_ports.items()},
                "output_ports": {k: [asdict(p) for p in v] for k, v in self.output_ports.items()},
                "timing": {"period_ticks": self.period_ticks, "minimum_input_high_ticks": RAW_HIGH,
                           "outputs": timing, "units": "redstone ticks",
                           "scope": "Static pin delays. Consecutive levels merge until release.",
                           "external_route_delay_included": False, "native_runtime_verified": False},
                "complete_machine_runtime_verified": False, "electrical_route_isolation_verified": False}

    def resource_counts(self):
        from ..placement_footprint import ChunkFootprint
        routes = ChunkFootprint()
        if self._bridges:
            # Omit the native BUF at X=3..6. All bridges project identically.
            routes.horizontal(self._start.z - 3, self._start.x + 7, self._start.x + 11)
            routes.horizontal(self._start.z, self._start.x + 1, self._start.x + 11)
        report = routes.report()
        return {**self.manifest(), **self.native_cell_counts(),
                "exact_child_route_chunks": report["occupied_horizontal_chunks"],
                "routing": {"minimum_route_chunks": report["occupied_horizontal_chunks"],
                            "minimum_route_region_bytes": report["minimum_anvil_bytes"],
                            "minimum_emitted_route_placements": 36 * self._bridges,
                            "maximum_single_net_delay_lower_bound_redstone_ticks": int(bool(self._bridges))}}


def place_input_pulse_bank(*, period_ticks, surface_y=-61, maximum_y=287) -> InputPulseBank:
    """Use all available uniform folds without exceeding the actual roof."""
    if type(surface_y) is not int or type(maximum_y) is not int:
        raise ValueError("pulse bank heights must be integers")
    levels = 1 + (maximum_y - surface_y - 2) // PITCH
    if levels < SAMPLES + 1:
        raise ValueError("pulse bank needs 27 isolated levels above grass")
    folds = max(1, levels // (SAMPLES + 2))
    reset_lines = min(2 * folds, levels - SAMPLES * folds)
    return InputPulseBank(Vec3(0, surface_y + 1, 0), period_ticks,
                          surface_y, maximum_y, folds, reset_lines)
