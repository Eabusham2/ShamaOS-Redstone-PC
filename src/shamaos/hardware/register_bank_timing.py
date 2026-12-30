"""Static directed paths through the three-port register macro.

Timing follows register_timing's convention. The phase at C includes the
internal clock distribution exactly once. Q is the unbuffered slave output,
four ticks from C. Ordinary surrounding DFFs expose Q after seven ticks.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache

from .logic import template_for
from .register_bank import RegisterBank, _PORTS
from .register_timing import _Q

_DFF = template_for("DFF")
_SLAVE_Q = 4
_CLOCK = ("clk", 0)
Pin = tuple[str, int]


@dataclass(frozen=True, slots=True)
class TimingWindow:
    """Clock phase at an external register and travel relative to that edge.

    A launch includes the external register's C-to-Q and route to the
    physical input pin. A capture includes travel from the output pin to D.
    """
    clock_ticks: int
    min_ticks: int
    max_ticks: int

    def __post_init__(self):
        if (any(type(v) is not int or v < 0 for v in (self.clock_ticks, self.min_ticks, self.max_ticks))
                or self.min_ticks > self.max_ticks):
            raise ValueError("invalid register boundary timing window")


@dataclass(frozen=True, slots=True)
class _Path:
    source: Pin | str
    sink: Pin | str
    ticks: int


def _pins(groups):
    return {(name, i) for name, pins in groups.items() for i in range(len(pins))}


def _paths(bank, states):
    """Each term is an independent physical path, including all select taps."""
    def ticks(p):
        block = states[p]
        if block.name == "minecraft:repeater":
            return int(dict(block.properties)["delay"])
        if block.name in ("minecraft:comparator", "minecraft:redstone_torch"):
            return 1
        if block.name in ("minecraft:stone", "minecraft:target", "minecraft:redstone_wire"):
            return 0
        raise ValueError(f"unknown register path block {block.name}")

    for bit in range(bank.bits):
        plane = bank.origin.offset(dy=8*bit)
        # Every tower from the common mask plane to this bit has the
        # same polarity. Count the actual torches along the route.
        def mask(x, z):
            return sum(ticks(bank.origin.offset(x, y, z)) for y in range(-5, 8*bit + 1))

        for row in range(16):
            x = row * bank.pitch
            cell = plane.offset(dx=x)
            at = cell.offset
            reg = f"R{row}[{bit}]"
            if row:
                if bank.local_writes:
                    # Common scalar data, distributed masks and Q feedback.
                    take = ticks(at(0, 0, -14)) + ticks(at(0, 0, -11))
                    bus = sum(ticks(plane.offset(j, 0, -16)) for j in range(5, x+1))
                    yield _Path(("write_data", bit), reg, bus + ticks(at(0, 0, -15)) + take)
                    yield _Path(("from_bus", row-1), reg, mask(x+2, -14) + ticks(at(1, 0, -14)) + take)
                    hold = ticks(at(-2, 0, -3)) + ticks(at(-1, 0, -3))
                    yield _Path(("keep", row-1), reg, mask(x-2, -1) + ticks(at(-2, 0, -2)) + hold)
                    feedback = ticks(at(-1, 0, 5)) + sum(ticks(at(-3, 0, z)) for z in range(-3, 6))
                    yield _Path(reg, reg, hold + feedback)
                    if row <= 8 or row == 15:
                        special = ticks(at(2, 0, -7)) + ticks(at(1, 0, -7))
                        special_enable = mask(x+2, -9) + ticks(at(2, 0, -8)) + special
                        if row <= 8:
                            special_enable += sum(ticks(bank.origin.offset(j, -5, -10)) for j in range(5, x+3))
                        yield _Path(("trap_write" if row == 15 else "round_write", 0), reg, special_enable)
                        bridge = sum(ticks(at(j, 3, 2)) for j in range(-2, 3))
                        external = {1: "round_a", 5: "round_e", 15: "trap_data"}.get(row)
                        if external:
                            launch = sum(ticks(at(-3, 3, z)) for z in range(-18, 3))
                            yield _Path((external, bit), reg, launch + bridge + special)
                        else:
                            old = ticks(at(-7, 1, 7)) + ticks(at(-7, 3, 7)) + ticks(at(-6, 3, 6))
                            yield _Path(f"R{row-1}[{bit}]", reg, old + bridge + special)
                else:
                    yield _Path((f"incoming[{row}]", bit), reg, 0)
                yield _Path(reg, ("debug_registers", row*bank.bits+bit),
                            sum(ticks(at(dz=z)) for z in range(5, 27)))

            for port, z in _PORTS:
                out = (f"read_{port}", bit)
                rail = sum(ticks(plane.offset(j, 3, z+1)) for j in range(x+3, 15*bank.pitch+8))
                common = rail + ticks(at(2, 0, z)) + ticks(at(3, 1, z)) + ticks(at(3, 3, z))
                select = (f"select_{port}", row-1) if row else (f"bypass_{port}", 0)
                yield _Path(select, out, mask(x+2, z-2) + ticks(at(2, 0, z-1)) + common)
                source = reg if row else ("bypass_data", bit)
                source_wire = sum(ticks(at(dz=k)) for k in range(5 if row else -2, z+1))
                yield _Path(source, out, source_wire + ticks(at(1, 0, z)) + common)


@lru_cache(maxsize=6)
def _measure(bank: RegisterBank):
    states = {}
    for p in bank.iter_placements():
        if p.pos in states:
            raise ValueError(f"register timing encountered a collision at {p.pos}")
        states[p.pos] = p.block
    clock = bank.clock_receipt(states)
    # The shell clock tree balances to the equivalent DFF C, one tick
    # before the master lock and four ticks before the slave Q update.
    phase = clock["master_lock_ticks"] - 1
    if phase + _SLAVE_Q != clock["slave_update_ticks"]:
        raise ValueError("inconsistent register launch phase")
    paths = tuple(_paths(bank, states))
    sources = {p.source for p in paths if isinstance(p.source, tuple)}
    outputs = {p.sink for p in paths if isinstance(p.sink, tuple)}
    tied = {("debug_registers", i) for i in range(bank.bits)}
    if (sources != _pins(bank.input_ports) - {_CLOCK} or outputs != _pins(bank.output_ports) - tied
            or len({p.sink for p in paths if isinstance(p.sink, str)}) != 15*bank.bits):
        raise ValueError("register timing does not cover every port or register")
    return phase, paths


def _pin(pin):
    return {"port": pin[0], "index": pin[1]}


def _projections(paths, *, capture=False, transfer=False):
    groups = defaultdict(list)
    for edge in paths:
        groups[edge.source if capture else edge.sink].append(edge)
    result = []
    for pin, edges in sorted(groups.items()):
        early = min(edges, key=lambda p: p.ticks)
        late = max(edges, key=lambda p: p.ticks)
        offset = 0 if capture or transfer else _SLAVE_Q
        row = _pin(pin) | dict(min_ticks=early.ticks+offset, max_ticks=late.ticks+offset)
        if transfer:
            row.update(min_input=_pin(early.source), max_input=_pin(late.source))
        else:
            row.update(clock=_pin(_CLOCK), mixed_clocks=False, generated_clock=False,
                       min_register=early.sink if capture else early.source,
                       max_register=late.sink if capture else late.source)
        result.append(row)
    return result


def _graph(paths):
    # The shell reader expects binary weighted joins. Each mask, the
    # bypass data and the bypass select remain individually reachable.
    inputs = sorted({p.source for p in paths})
    indices = {key: i for i, key in enumerate(inputs)}
    groups = defaultdict(list)
    for edge in paths:
        groups[edge.sink].append((indices[edge.source], edge.ticks))
    joins, outputs = [], []
    for output, edges in sorted(groups.items()):
        node = edges[0]
        for edge in edges[1:]:
            joins.append([*node, *edge])
            node = (len(inputs)+len(joins)-1, 0)
        outputs.append([*output, *node])
    return dict(inputs=[list(key) for key in inputs], joins=joins, outputs=outputs)


def register_timing(bank: RegisterBank, *, period_ticks: int, include_transfers=True) -> dict:
    """Project local timing with the same fields as analyze_register_timing."""
    if type(period_ticks) is not int or period_ticks < 1:
        raise ValueError("positive register period required")
    phase, paths = _measure(bank)
    internal, inputs, outputs, transfers = [], [], [], []
    for edge in paths:
        if isinstance(edge.source, str):
            (internal if isinstance(edge.sink, str) else outputs).append(edge)
        else:
            (inputs if isinstance(edge.sink, str) else transfers).append(edge)
    early = min((p.ticks for p in internal), default=None)
    late = max((p.ticks for p in internal), default=None)
    period = None if late is None else _SLAVE_Q + late + _DFF.setup_ticks
    hold = None if early is None else _SLAVE_Q + early - _DFF.hold_ticks
    floor = max(_DFF.minimum_clock_half_period * 2, period or 0)
    details = dict(registers=15*bank.bits, cross_domain_captures=0, min_data_ticks=early, max_data_ticks=late,
                   minimum_period_ticks=period, minimum_hold_margin_ticks=hold,
                   setup_ok=None if period is None else period_ticks >= period,
                   hold_ok=None if hold is None else hold >= 0)
    domain = dict(details, clock=_pin(_CLOCK), clock_source="clk[0]", generated_clock=False,
                  min_clock_ticks=phase, max_clock_ticks=phase, clock_skew_ticks=0, complete=True,
                  synchronous_captures=len({p.sink for p in internal}))
    if internal:
        for key, compare in (("critical_setup", max), ("critical_hold", min)):
            p = compare(internal, key=lambda edge: edge.ticks)
            domain[key] = dict(launch=p.source, capture=p.sink, data_ticks=p.ticks,
                               launch_clock_ticks=phase, capture_clock_ticks=phase)
    report = dict(details, status="analyzed" if period_ticks >= floor and (hold is None or hold >= 0) else "violation",
                  complete=True, runtime_verified=False, period_ticks=period_ticks, domains=[domain],
                  scope="Static timing within the register bank. Connections outside the contacts excluded.",
                  generated_clock_domains=0, unsupported_cells={}, gate_ticks={}, clock_to_q_ticks=_SLAVE_Q,
                  setup_ticks=_DFF.setup_ticks, hold_ticks=_DFF.hold_ticks, minimum_clock_period_ticks=floor,
                  minimum_clock_half_period_ticks=_DFF.minimum_clock_half_period, clock_period_ok=period_ticks >= floor,
                  input_to_register=_projections(inputs, capture=True), register_to_output=_projections(outputs),
                  input_to_output=_projections(transfers, transfer=True),
                  constant_outputs=[dict(port="debug_registers", index=i, value="0") for i in range(bank.bits)])
    if include_transfers:
        report["transfer_graph"] = _graph(transfers)
    return report


def matched_windows(bank: RegisterBank):
    """Zero wire, matched C phases and the project's ordinary seven-tick launch."""
    phase, _ = _measure(bank)
    sources = {p: TimingWindow(phase, _Q, _Q) for p in _pins(bank.input_ports) - {_CLOCK}}
    tied = {("debug_registers", i) for i in range(bank.bits)}
    sinks = {p: TimingWindow(phase, 0, 0) for p in _pins(bank.output_ports) - tied}
    return sources, sinks


def check_register_boundary(bank: RegisterBank, *, period_ticks: int,
                            launches: dict[Pin, TimingWindow], captures: dict[Pin, TimingWindow]) -> dict:
    """Check every external and internal path against explicit clock epochs.

    The two maps are mandatory and exact. Setup consumes the latest edge,
    hold the earliest. Both the pre-commit D and raw debug/read outputs are
    accounted for, including paths that only pass through a read gate.
    """
    if type(period_ticks) is not int or period_ticks < 1:
        raise ValueError("positive boundary period required")
    phase, paths = _measure(bank)
    expected_in, expected_out = matched_windows(bank)
    for actual, expected in ((launches, expected_in), (captures, expected_out)):
        if (actual.keys() != expected.keys() or any(not isinstance(v, TimingWindow) for v in actual.values())
                or any(type(k[1]) is not int for k in actual)):
            raise ValueError("all active boundary contacts require an explicit timing window")

    lanes = defaultdict(list)
    for path in paths:
        source = launches[path.source] if isinstance(path.source, tuple) else TimingWindow(phase, _SLAVE_Q, _SLAVE_Q)
        target = captures[path.sink] if isinstance(path.sink, tuple) else TimingWindow(phase, 0, 0)
        first = source.clock_ticks + source.min_ticks + path.ticks + target.min_ticks
        last = source.clock_ticks + source.max_ticks + path.ticks + target.max_ticks
        lanes[path.sink].append((path.source, first, last, target.clock_ticks))

    def label(p):
        return p if isinstance(p, str) else f"{p[0]}[{p[1]}]"

    results = []
    for sink, entries in lanes.items():
        earliest = min(entries, key=lambda item: item[1])
        latest = max(entries, key=lambda item: item[2])
        capture = earliest[3]
        hold = earliest[1] - capture - _DFF.hold_ticks
        setup = period_ticks + capture - latest[2] - _DFF.setup_ticks
        results.append(dict(sink=label(sink), kind="output" if isinstance(sink, tuple) else "storage",
                            earliest_ticks=earliest[1], latest_ticks=latest[2],
                            earliest_source=label(earliest[0]), latest_source=label(latest[0]),
                            capture_clock_ticks=capture, setup_margin_ticks=setup, hold_margin_ticks=hold,
                            missing_hold_ticks=max(0, -hold), paths=len(entries)))
    worst_setup = min(results, key=lambda row: row["setup_margin_ticks"])
    worst_hold = min(results, key=lambda row: row["hold_margin_ticks"])
    required = max(2*_DFF.minimum_clock_half_period, period_ticks-worst_setup["setup_margin_ticks"])
    return dict(period_ticks=period_ticks, minimum_period_ticks=required, clock_load_ticks=phase,
                setup_ok=period_ticks >= required, hold_ok=worst_hold["hold_margin_ticks"] >= 0,
                critical_setup=worst_setup, critical_hold=worst_hold,
                minimum_hold_margin_ticks=worst_hold["hold_margin_ticks"],
                earliest_bank_q_ticks=phase+_SLAVE_Q, latest_bank_q_ticks=phase+_SLAVE_Q,
                paths=len(paths), lanes=results, runtime_verified=False,
                scope="Local arc inventory with caller-specified launch and receiver timings.")
