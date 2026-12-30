"""A positive-edge CPU register slice with three independent read buses.

Two storage boundaries are supported. The narrow one accepts the CPU's
existing incoming[r] vectors. The wider one builds the shared scalar bus,
hold feedback and fixed shift paths locally. Both use one-hot read selects.
The emitter only places blocks. All state changes happen in redstone.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Iterator

from ..model import BlockState, Box, Placement, Vec3
from .memory import DUST, SUPPORT, TORCH, TORCH_OFF, _same_polarity_riser, comparator, repeater
from .routing import _wire_for_point, iter_stair


_TARGET = BlockState.of("minecraft:target", power="0")
_SLAVE_INVERTER = BlockState.of("minecraft:redstone_wall_torch", facing="south", lit="true")
_PORTS = (("a", 10), ("b", 16), ("d", 22))
_TURN = ((0, 0), (-1, 0), (-2, 0), (-3, 0), (-3, 1), (-3, 2),
         (-3, 3), (-2, 3), (-1, 3), (0, 3), (0, 2), (0, 1))


def _cell(pos: Vec3, block: BlockState, name: str) -> Iterator[Placement]:
    yield Placement(pos.offset(dy=-1), SUPPORT, name)
    yield Placement(pos, block, name)


def _clock_points(start: Vec3, bits: int):
    points = [start]
    y = 0
    for step in range(1, (bits - 1)*12 + 1):
        phase = step % 12
        if phase not in (1, 2, 7, 8):
            y += 1
        x, z = _TURN[phase]
        points.append(start.offset(x, y, z))
    return points


def _clock_delay(extra: int, stage: int) -> int:
    return 1 + min(3, max(0, extra - 3*stage))


def _clock(start: Vec3, bits: int, pitch: int, entry: int, stages_x: int, name: str) -> Iterator[Placement]:
    """Balance two repeaters per eight-block turn and every horizontal tap."""
    points = _clock_points(start, bits)
    stages = 3 if pitch == 8 else 2
    far = 15*pitch + 2
    first, stride = (7, 16) if pitch == 8 else (8, 16)
    longest = len(range(first, far, stride))
    for i, p in enumerate(points):
        phase = i % 12
        if phase in (1, 7):
            # Below the feed, the same staircase conducts downward.
            west = (phase == 1) != (i // 12 < entry)
            block = repeater("west" if west else "east")
        else:
            block = _wire_for_point(points, i)
        yield from _cell(p, block, name)
    for i in range(bits):
        tap = start.offset(dy=8*i)
        # Each buffer can add three extra ticks. Both directions of
        # the helix cost exactly two ticks per completed turn.
        extra = 2 * (max(entry, bits - 1 - entry) - abs(i - entry))
        for stage in range(stages_x):
            delay = _clock_delay(extra, stage)
            yield from _cell(tap.offset(dx=1+stage), repeater("east", delay=delay), name)
        left = tap.offset(dx=stages_x + 6)
        for x in range(-5, far+1):
            refresh = (x - first) % stride == 0
            yield from _cell(left.offset(dx=x), repeater("east") if refresh else DUST, name)
        for row in range(1, 16):
            x = pitch*row + 2
            remaining = longest - len(range(first, x, stride))
            for stage in range(stages):
                yield from _cell(left.offset(x, 0, stage+1),
                                 repeater("south", delay=_clock_delay(remaining, stage)), name)
            yield from _cell(left.offset(x, 0, stages+1), DUST, name)
            root = left.offset(x, 0, stages+2)
            for h, state in enumerate((_TARGET, TORCH, SUPPORT, TORCH_OFF)):
                yield Placement(root.offset(dy=h), state, name)


def _register(point: Vec3, name: str) -> Iterator[Placement]:
    """Master locks one tick after C, slave opens after three ticks.

    The four-tick middle diode holds the old master value until the slave
    has relocked on a falling edge, as in the project's DFF template.
    """
    for z in (-2, -1, 1, 3):
        yield from _cell(point.offset(dz=z), DUST, name)
    yield from _cell(point, repeater("south"), name)
    yield from _cell(point.offset(dz=2), repeater("south", delay=4), name)
    yield from _cell(point.offset(dz=4), repeater("south", locked=True), name)
    yield from _cell(point.offset(dx=1), repeater("west"), name)
    yield from _cell(point.offset(dx=2), DUST, name)
    yield from _cell(point.offset(2, 0, 1), repeater("south"), name)
    yield Placement(point.offset(2, 0, 2), SUPPORT, name)
    yield Placement(point.offset(2, 0, 3), _SLAVE_INVERTER, name)
    yield from _cell(point.offset(2, 0, 4), DUST, name)
    yield from _cell(point.offset(1, 0, 4), repeater("west", powered=True), name)


def _contact(north: Vec3, key: str, centered: bool, local: bool) -> Vec3:
    """Separate the bottom controls without adding any clocked stages."""
    if centered:
        if key in ("keep", "d"):
            return north.offset(dz=2)
        if key == "a" and local:
            return north.offset(dx=-2, dz=1)
        if key in ("b", "trap_write"):
            return north.offset(dx=2, dz=1)
    return north


def _select(point: Vec3, bits: int, name: str, *, shared=False, contact=None) -> Iterator[Placement]:
    """An active high select drops the full-strength inhibit on each slice."""
    base = point.offset(dz=1)
    if not shared:
        pin = point if contact is None else contact
        yield from _cell(pin, DUST, name)
        if pin.x != base.x:
            yield from _cell(base.offset(dx=(pin.x-base.x)//2), DUST, name)
    yield Placement(base, _TARGET, name)
    for y in range(1, 6 + 8*(bits-1)):
        state = (TORCH if y % 4 == 1 else TORCH_OFF) if y % 2 else SUPPORT
        yield Placement(base.offset(dy=y), state, name)


def _read(point: Vec3, name: str) -> Iterator[Placement]:
    yield from _cell(point.offset(dx=1), repeater("east"), name)
    yield from _cell(point.offset(2, 0, -1), repeater("south", powered=True), name)
    yield from _cell(point.offset(dx=2), comparator("east"), name)
    yield from _same_polarity_riser(point.x + 3, point.y, point.z, component=name)


def _writer(point: Vec3, row: int, name: str) -> Iterator[Placement]:
    """Local D = (old Q & keep) | (scalar & take) | (fixed & special).

    Hold crosses back to D on the west side. A fixed source arrives at
    the east side after crossing over the clock on a separate level.
    Every product has a full-strength subtract mask and isolated output.
    """
    at = point.offset
    # West feedback and hold gate. Bridge the Q-to-D distance with two
    # repeaters. The second isolates the adjoining inhibit torch.
    yield from _cell(at(-1, 0, 5), repeater("west"), name)
    yield from _cell(at(-2, 0, 5), DUST, name)
    for z in range(5, -4, -1):
        yield from _cell(at(-3, 0, z), repeater("north") if z in (3, -1) else DUST, name)
    yield from _cell(at(-2, 0, -3), comparator("east"), name)
    yield from _cell(at(-2, 0, -2), repeater("north", powered=True), name)
    yield from _cell(at(-1, 0, -3), repeater("east"), name)

    # The broadcast wire is common to all fifteen writable rows.
    yield from _cell(at(0, 0, -15), repeater("south"), name)
    yield from _cell(at(0, 0, -14), comparator("south"), name)
    yield from _cell(at(1, 0, -14), repeater("west", powered=True), name)
    for z in range(-13, -2):
        yield from _cell(at(dz=z), repeater("south") if z == -11 else DUST, name)
    if row > 8 and row != 15:
        return

    # The two round results and the trap/return payload are external.
    # Six other fixed sources are the preceding slave's Q.
    if row in (1, 5, 15):
        for z in range(-18, 3):
            yield from _cell(at(-3, 3, z), repeater("south") if z in (-17, -4) else DUST, name)
    else:
        root = at(-7, 0, 7)
        for h, state in enumerate((_TARGET, TORCH, SUPPORT, TORCH_OFF)):
            yield Placement(root.offset(dy=h), state, name)
        for x in range(-7, -2):
            yield from _cell(at(x, 3, 6), repeater("east") if x == -6 else DUST, name)
        for z in range(5, 1, -1):
            yield from _cell(at(-3, 3, z), DUST, name)
    for x in range(-2, 3):
        yield from _cell(at(x, 3, 2), repeater("east") if x in (-2, 2) else DUST, name)
    for z in (2, 1, 0):
        yield from _cell(at(3, 3, z), DUST, name)
    yield from iter_stair(at(3, 3, -1), at(3, 0, -7), axis="z", signal_forward=True, component=name)
    yield from _cell(at(2, 0, -7), comparator("west"), name)
    yield from _cell(at(2, 0, -8), repeater("south", powered=True), name)
    yield from _cell(at(1, 0, -7), repeater("west"), name)


def _write_buses(origin: Vec3, bits: int, name: str, centered: bool):
    for bit in range(bits):
        for x in range(5, 121):
            state = repeater("east") if (x - 17) % 16 == 0 else DUST
            yield from _cell(origin.offset(x, 8*bit, -16), state, name)
    for x in range(5, 67):
        state = repeater("east") if (x - 17) % 16 == 0 else DUST
        yield from _cell(origin.offset(x, -5, -10), state, name)
    for row in range(1, 16):
        at = origin.offset(dx=8*row).offset
        keep = at(-2, -5, -2)
        yield from _select(keep, bits, name, contact=_contact(keep, "keep", centered, True))
        yield from _select(at(2, -5, -15), bits, name)
        if row <= 8 or row == 15:
            enable = at(2, -5, -10)
            yield from _select(enable, bits, name, shared=row <= 8,
                               contact=_contact(enable, "trap_write", centered, True))


@dataclass(frozen=True)
class RegisterBank:
    """Fifteen writable words. R0 is hardwired low beside the bypass column.

    Active-high select_a/b/d are indexed R1 through R15. For each port
    choose one row, the bypass, or neither (R0). Local write sources use
    the CPU's resolved one-hot enables. On reset all enables are low.
    """

    origin: Vec3
    bits: int = 32
    local_writes: bool = False
    centered_clock: bool = False

    def __post_init__(self):
        if type(self.centered_clock) is not bool:
            raise ValueError("centered_clock must be a boolean")
        if type(self.local_writes) is not bool:
            raise ValueError("local_writes must be a boolean")
        if type(self.bits) is not int or not 1 <= self.bits <= 32:
            raise ValueError("register bank bit width must be 1 through 32")
        if self.origin.y - 6 < -64 or self.origin.y + 8*(self.bits-1) + 3 > 307:
            raise ValueError("register bank outside Java routing envelope")

    @property
    def pitch(self):
        return 8 if self.local_writes else 4

    @property
    def clock_entry(self):
        return (self.bits - 1) // 2 if self.centered_clock else 0

    @property
    def clock_stages(self):
        return max(1, (2 * (self.bits - 1 - self.clock_entry) + 2) // 3) if self.centered_clock else 21

    @property
    def clock_base(self):
        return self.origin.offset(-self.clock_stages - 6, -3, -6 if self.local_writes else -5)

    @property
    def clock(self):
        return self.clock_base.offset(dy=8*self.clock_entry)

    @property
    def input_ports(self):
        inputs = {"clk": (self.clock,)}
        inputs["bypass_data"] = tuple(self.origin.offset(0, 8*i, -2) for i in range(self.bits))
        if self.local_writes:
            inputs["write_data"] = tuple(self.origin.offset(5, 8*i, -16) for i in range(self.bits))
            inputs["round_write"] = (self.origin.offset(5, -5, -10),)
            inputs["trap_write"] = (_contact(self.origin.offset(122, -5, -10), "trap_write", self.centered_clock, True),)
            inputs["keep"] = tuple(_contact(self.origin.offset(8*r-2, -5, -2), "keep", self.centered_clock, True)
                                   for r in range(1, 16))
            inputs["from_bus"] = tuple(self.origin.offset(8*r+2, -5, -15) for r in range(1, 16))
            for row, key in ((1, "round_a"), (5, "round_e"), (15, "trap_data")):
                inputs[key] = tuple(self.origin.offset(8*row-3, 8*i+3, -18) for i in range(self.bits))
        else:
            for row in range(1, 16):
                inputs[f"incoming[{row}]"] = tuple(self.origin.offset(self.pitch*row, 8*i, -2) for i in range(self.bits))
        for port, z in _PORTS:
            pins = tuple(_contact(self.origin.offset(self.pitch*row+2, -5, z-3), port,
                                  self.centered_clock, self.local_writes) for row in range(16))
            inputs[f"bypass_{port}"] = pins[:1]
            inputs[f"select_{port}"] = pins[1:]
        return inputs

    @property
    def output_ports(self):
        outputs = {f"read_{port}": tuple(self.origin.offset(15*self.pitch+7, 8*i+3, z+1) for i in range(self.bits))
                   for port, z in _PORTS}
        outputs["debug_registers"] = tuple(self.origin.offset(self.pitch*row, 8*i, 26)
                                            for row in range(16) for i in range(self.bits))
        return outputs

    def iter_placements(self, component="register") -> Iterator[Placement]:
        yield from _clock(self.clock_base, self.bits, self.pitch, self.clock_entry, self.clock_stages,
                          component + ":clock")
        if self.local_writes:
            yield from _write_buses(self.origin, self.bits, component + ":write", self.centered_clock)
        for row in range(16):
            base = self.origin.offset(dx=self.pitch*row)
            for port, z in _PORTS:
                point = base.offset(2, -5, z-3)
                contact = _contact(point, port, self.centered_clock, self.local_writes)
                yield from _select(point, self.bits, f"{component}:select_{port}", contact=contact)
            for bit in range(self.bits):
                point = base.offset(dy=8*bit)
                if row:
                    yield from _register(point, component + ":storage")
                    if self.local_writes:
                        yield from _writer(point, row, component + ":write")
                else:
                    # The zero debug term is an unpowered, isolated contact.
                    # The separate bypass column has no writable state.
                    yield from _cell(point.offset(dz=26), DUST, component + ":r0")
                for dz in (range(5, 27) if row else range(-2, 23)):
                    # A full block isolates the preceding read riser at
                    # four-column pitch. Adjacent dust would feed its Q.
                    if dz in (10, 16, 22):
                        yield Placement(point.offset(dz=dz), SUPPORT, component + ":source")
                    else:
                        state = repeater("south") if dz in (-1, 9, 15, 21, 25) else DUST
                        yield from _cell(point.offset(dz=dz), state, component + ":source")
                for port, z in _PORTS:
                    yield from _read(point.offset(dz=z), f"{component}:read_{port}")
        for port, z in _PORTS:
            for bit in range(self.bits):
                for x in range(3, 15*self.pitch+8):
                    refresh = x == 15*self.pitch + 6 or (x - 14) % 16 == 0
                    state = repeater("east") if refresh else DUST
                    yield from _cell(self.origin.offset(x, 8*bit+3, z+1), state, f"{component}:out_{port}")

    def clock_receipt(self, states: dict[Vec3, BlockState]) -> dict:
        """Read the emitted clock delays. A missing or unequal tap fails closed."""
        def delay(pos, output):
            block = states.get(pos)
            if block is None or block.name != "minecraft:repeater":
                raise ValueError(f"missing register clock diode at {pos}")
            ticks = int(dict(block.properties)["delay"])
            if block != repeater(output, delay=ticks):
                raise ValueError(f"invalid register clock diode at {pos}")
            return ticks

        taps = _clock_points(self.clock_base, self.bits)
        turns = []
        for i in range(self.bits - 1):
            first, second = ("east", "west") if i < self.clock_entry else ("west", "east")
            turns.append(delay(taps[12*i+1], first) + delay(taps[12*i+7], second))
        arrivals = []
        for i in range(self.bits):
            lo, hi = sorted((self.clock_entry, i))
            root = taps[12*i]
            prefix = sum(turns[lo:hi]) + sum(delay(root.offset(dx=n), "east") for n in range(1, self.clock_stages+1))
            bus = root.offset(dx=self.clock_stages + 6)
            for x in range(-5, 15*self.pitch + 3):
                position = bus.offset(dx=x)
                if states.get(position) != DUST:
                    prefix += delay(position, "east")
                if x < self.pitch + 2 or (x - 2) % self.pitch:
                    continue
                last = self.origin.z - position.z - 2
                lead = sum(delay(position.offset(dz=j), "south") for j in range(1, last))
                rise = position.offset(dz=last+1)
                if (states.get(position) != DUST or states.get(position.offset(dz=last)) != DUST
                        or tuple(states.get(rise.offset(dy=j)) for j in range(4))
                        != (_TARGET, TORCH, SUPPORT, TORCH_OFF)):
                    raise ValueError("invalid register clock riser")
                cell = rise.offset(-2, 3, 1)
                master = delay(cell.offset(dx=1), "west")
                slave = delay(cell.offset(2, 0, 1), "south")
                if (states.get(cell.offset(2, 0, 3)) != _SLAVE_INVERTER
                        or states.get(cell.offset(1, 0, 4)) != repeater("west", powered=True)
                        or states.get(cell.offset(dz=2)) != repeater("south", delay=4)):
                    raise ValueError("invalid register slave or falling-edge isolation")
                arrivals.append((prefix + lead + 2 + master, prefix + lead + 2 + slave + 2))
        if len(arrivals) != 15*self.bits or len(set(arrivals)) != 1:
            raise ValueError("register word clocks do not arrive together")
        master, slave = arrivals[0]
        if slave - master != 2:
            raise ValueError("register latch phases are not separated by two ticks")
        return dict(storage_bits=len(arrivals), master_lock_ticks=master, slave_unlock_ticks=slave,
                    slave_update_ticks=slave+1, debug_update_ticks=slave+5, clock_skew_ticks=0)

    @property
    def bounds(self):
        return Box(self.origin.offset(-self.clock_stages-9, -6, -18 if self.local_writes else -5),
                   self.origin.offset(15*self.pitch+7, 8*(self.bits-1)+3, 26))

    def access_faces(self):
        """Straight exterior approaches, including select wires below bit zero."""
        if not self.centered_clock:
            raise ValueError("the original register control columns have no isolated approach")
        access = {}
        for key, pins in self.input_ports.items():
            south = (key in ("keep", "select_d", "bypass_d") or
                     self.local_writes and key in ("select_a", "bypass_a", "select_b", "bypass_b"))
            for pin in pins:
                access[pin] = ("south" if south else "north",)
        for key, pins in self.output_ports.items():
            for pin in pins:
                access[pin] = ("south" if key == "debug_registers" else "east",)
        return access

    def routing_interfaces(self):
        from .interfaces import RoutingInterfaces
        access = self.access_faces()
        bounds = self.bounds
        return RoutingInterfaces(access, tuple(self.iter_placements()), dict.fromkeys(access, bounds),
                                 (bounds,), bounds.min.y)

    def input_clock_loads(self):
        """Include the path to every receiver's C in shell clock matching."""
        from .register_bank_timing import _measure
        phase, _ = _measure(self)
        return {("clk", 0): (phase, self.bits * 15)}

    def register_timing(self, *, period_ticks=None, include_transfers=True):
        from .register_bank_timing import register_timing
        if period_ticks is None:
            from ..machine_timing import CORE_PERIOD
            period_ticks = CORE_PERIOD
        return register_timing(self, period_ticks=period_ticks, include_transfers=include_transfers)

    def profile(self) -> dict:
        """Measure a standalone candidate including all internal routing."""
        states, groups, chunks = {}, Counter(), set()
        for block in self.iter_placements():
            point = block.pos
            if point in states:
                raise ValueError(f"register cell collision at {point}")
            states[point] = block.block
            groups[block.component.split(":")[-1]] += 1
            chunks.add((point.x // 16, point.z // 16))
        pins = [p for mapping in (self.input_ports, self.output_ports)
                for vector in mapping.values() for p in vector]
        if len(set(pins)) != len(pins) or any(states.get(p) != DUST or states.get(p.offset(dy=-1)) != SUPPORT
                                               for p in pins):
            raise ValueError("register macro needs distinct supported dust contacts")
        size = [max(getattr(p, k) for p in states) - min(getattr(p, k) for p in states) + 1 for k in "xyz"]
        # The longest select starts at the bypass column. It climbs the
        # full tower, then crosses the buffered mask, comparator and riser.
        bus = self.origin.offset(dy=3, dz=_PORTS[0][1] + 1)
        links = sum(states[bus.offset(dx=x)].name == "minecraft:repeater"
                    for x in range(3, 15*self.pitch + 8))
        return dict(width_blocks=size[0], height_blocks=size[1], depth_blocks=size[2],
                    literal_blocks=len(states), occupied_chunks=len(chunks), groups=dict(groups),
                    inputs=sum(map(len, self.input_ports.values())), outputs=sum(map(len, self.output_ports.values())),
                    clock=self.clock_receipt(states), longest_select_ticks=3 + 4*(self.bits-1) + 4 + links,
                    read_ports=3, word_bits=self.bits, writable_words=15, hardwired_zero=True,
                    independent_bypass=True, local_round_shifts=6 if self.local_writes else 0,
                    external_route_isolation_verified=False, complete_clock_timing_verified=False)


def _template_cost(local_writes: bool) -> dict:
    """Equivalent explicit bypass-enabled RTL terms before any inter-cell wires."""
    from .logic import template_for
    counts = {"DFF": 15*32, "AO22": 3*8*32, "OR8": 3*32}
    if local_writes:
        counts["AO22"] += 15*32
        counts["AO21"] = 8*32
        counts["MUX"] = 32  # R15 priority, with trap/return value already resolved.
    result = {"cells": counts}
    for key, compact in (("regular", False), ("folded", True)):
        blocks = 0
        for kind, count in counts.items():
            template = template_for(kind, narrow=compact, packed=compact, folded=compact)
            blocks += count * len({p.pos for p in template.emitter(Vec3(0, 0, 0), "register-ref")})
        result[key] = blocks
    return result


def register_bank_report(*, check_contacts=False) -> dict:
    """Compare both feed positions without presuming a connected CPU shell."""
    from .register_bank_timing import check_register_boundary, matched_windows
    from .register_bank_boundary import plan_register_prefixes

    original, matched = {}, {}
    for key, local in (("incoming", False), ("shared_write", True)):
        base = Vec3(32, 10, 32)
        bank = RegisterBank(base, local_writes=local)
        original[key] = bank.profile() | {"isolated_template_blocks": _template_cost(local)}
        bank = RegisterBank(base, local_writes=local, centered_clock=True)
        launch, receive = matched_windows(bank)
        check = check_register_boundary(bank, period_ticks=176, launches=launch, captures=receive)
        check["checked_lanes"] = len(check.pop("lanes"))
        matched[key] = bank.profile() | {"matched_clock_model": check}
        if check_contacts:
            paths = plan_register_prefixes(bank, branch_y=bank.bounds.max.y + 16)
            matched[key]["prefixes"] = dict(count=len(paths),
                max_z_displacement=max(abs(p.z-path.escape_z) for p, path in paths.items()),
                external_trunks_included=False)
    return dict(variants=original, matched_variants=matched, connected=False, selected=False,
                reason="Clock matching closes the local model. Real CPU shell routing and timing remain unverified.",
                scope="Isolated templates omit inter-cell wiring. Matched windows assume external DFFs and zero wire delay.")
