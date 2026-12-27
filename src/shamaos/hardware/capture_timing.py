"""Static routed timing for the two-clock shama_input_capture mailbox ring.

Use an audited plan and placement. The crossing bounds assume the RTL toggle
protocol and stable reset release. Neither sampling phase, metastability nor
native electrical pulse behavior can be proved by summing repeater delays.
"""
from __future__ import annotations

from collections import defaultdict

from ..native_input_lifecycle import GATES
from . import register_timing as timing
from .logic import normalize_cell_type
from .partition_placement import PlacementError
from .partition_planner import load_mapped_module

_SLOTS, _BITS = 32, 26
_Q, _SETUP, _HOLD = (GATES[k] for k in ("clock_to_Q_rt", "setup_rt", "hold_rt"))


def _graph(plan, placed):
    kinds = bytearray()
    for i, entity in enumerate(plan["entities"]):
        if entity["id"] != i:
            raise PlacementError("nonconsecutive capture entities")
        if entity["kind"] == "port" and entity["direction"] in ("input", "output"):
            kind = timing._INPUT if entity["direction"] == "input" else timing._OUTPUT
        elif entity["kind"] == "cell":
            cell = normalize_cell_type(entity["cell_type"])
            if cell == "DFF":
                kind = timing._REG
            elif cell in timing._TWO_TICK_PAIRS:
                kind = timing._BINARY_TWO
            elif cell in timing._GATE:
                kind = timing._GATE[cell]
            else:
                raise PlacementError(f"unsupported capture gate {cell}")
        else:
            raise PlacementError("unknown capture entity")
        kinds.append(kind)
    graph = timing._DataGraph(plan, placed, kinds)
    clocks = [graph.clock(c) for c in graph.groups]
    if (len(clocks) != 2 or any(not c or c["index"] != 0 for c in clocks)
            or {c["port"] for c in clocks} != {"clk", "queue_clk"}):
        raise PlacementError("capture needs two distinct direct clocks")
    if not graph.order_gates():
        raise PlacementError("capture combinational cycle")
    return graph


def _labels(plan, graph, module):
    if module is None:
        source = plan["source"]
        module, info = load_mapped_module(source["path"], "shama_input_capture")
        if (source["top"] != info["top"] or source["sha256"] != info["sha256"]
                or source["container_sha256"] != info["container_sha256"]):
            raise PlacementError("capture source changed")
    drivers = {s["source"]["entity"]: s["bit"] for s in plan["signals"]}
    by_bit = {}
    names, domains, arrivals = {}, {}, {}
    for clock, regs in graph.groups.items():
        for reg in regs:
            name = graph.entities[reg]["name"]
            q = module["cells"][name]["connections"]["Q"]
            if len(q) != 1 or q[0] in by_bit or drivers.get(reg) != q[0]:
                raise PlacementError("capture Q differs from mapped signal")
            by_bit[q[0]] = reg
            names[reg] = name
            domains[reg] = graph.clock(clock)["port"]
            arrivals[reg] = graph.ticks[2*reg+1]

    assigned = set()

    def bind(field, width, clock):
        bits = module.get("netnames", {}).get(field, {}).get("bits", ())
        if len(bits) != width:
            raise PlacementError(f"missing mapped capture vector {field}")
        for i, bit in enumerate(bits):
            reg = by_bit.get(bit)
            if reg is None or reg in assigned or domains[reg] != clock:
                raise PlacementError(f"wrong domain or aliased capture bit {field}[{i}]")
            assigned.add(reg)
            names[reg] = field if width == 1 else f"{field}[{i}]"

    for field in ("issued", "ack_meta", "ack_sync"):
        bind(field, _SLOTS, "clk")
    for field in ("received", "token_meta", "token_sync"):
        bind(field, _SLOTS, "queue_clk")
    for slot in range(_SLOTS):
        bind(f"payload[{slot}]", _BITS, "clk")
    bind("presented", _BITS, "queue_clk")
    for field in ("reset_pending", "reply_meta", "reply_seen"):
        bind(field, 1, "clk")
    for field in ("clear_meta", "clear_seen"):
        bind(field, 1, "queue_clk")
    if len(set(names.values())) != len(names):
        raise PlacementError("ambiguous capture register labels")
    return names, {names[r]: domains[r] for r in names}, {names[r]: arrivals[r] for r in names}


def _pairs(graph, names):
    # Keep both extrema for each *specific* launch, even when two paths
    # reconverge. A single domain-wide maximum cannot bound a mailbox bit.
    paths = [None] * len(graph.entities)
    for reg in graph.registers:
        paths[reg] = {names[reg]: (0, 0)}

    def extend(slot, target):
        src = graph.source[slot]
        if src < 0 or not paths[src]:
            return
        delay = graph.ticks[slot]
        for name, (low, high) in paths[src].items():
            a, b = low + delay, high + delay
            if name in target:
                first, last = target[name]
                a, b = min(first, a), max(last, b)
            target[name] = a, b

    for gate in graph.order:
        current = paths[gate] = {}
        for slot in graph.gate_slots(gate):
            extend(slot, current)
    pairs = {}
    for reg in graph.registers:
        current = {}
        extend(2*reg, current)
        for launch, (low, high) in current.items():
            pairs[launch, names[reg]] = dict(launch=launch, capture=names[reg],
                                             min_data_ticks=low, max_data_ticks=high)
    return pairs


def _domain(clock, domains, arrivals, pairs):
    clocks = {name: arrivals[name] for name, domain in domains.items() if domain == clock}
    rows = []
    for (a, b), path in pairs.items():
        if a in clocks and b in clocks:
            offset = _Q + clocks[a] - clocks[b]
            rows.append(dict(path, minimum_period_ticks=offset + path["max_data_ticks"] + _SETUP,
                             hold_margin_ticks=offset + path["min_data_ticks"] - _HOLD))
    if not rows:
        raise PlacementError(f"no synchronous paths for {clock}")
    setup = max(rows, key=lambda row: row["minimum_period_ticks"])
    hold = min(rows, key=lambda row: row["hold_margin_ticks"])
    return dict(registers=len(clocks), clock_arrivals=clocks, paths=rows,
                clock_skew_ticks=max(clocks.values()) - min(clocks.values()),
                critical_setup=setup, critical_hold=hold,
                minimum_period_ticks=max(2*timing._DFF.minimum_clock_half_period, setup["minimum_period_ticks"]),
                minimum_hold_margin_ticks=hold["hold_margin_ticks"],
                hold_violations=sum(row["hold_margin_ticks"] < 0 for row in rows))


def analyze_capture_timing(plan, placed, *, module=None):
    """Return per-pair Q-to-D bounds and conservative bridge periods in RT.

    A period is a sizing constraint, never a waiver for a negative hold
    margin or a broken control chain. Crossing paths exclude C-to-Q and
    aperture times, which are charged separately in the period calculations.
    """
    graph = _graph(plan, placed)
    names, clocks, c = _labels(plan, graph, module)
    pairs = _pairs(graph, names)
    domains = {d: _domain(d, clocks, c, pairs) for d in ("clk", "queue_clk")}
    paths, allowed, faults = defaultdict(list), set(), []
    targets = defaultdict(set)
    for a, b in pairs:
        targets[a].add(b)

    def require(a, b, role):
        allowed.add((a, b))
        row = pairs.get((a, b))
        if row is None:
            faults.append(dict(launch=a, capture=b, reason="missing " + role))
        else:
            paths[role].append(row)
        return row

    def chain(a, meta, sync, role):
        first = require(a, meta, role)
        require(meta, sync, role + "_sync")
        for other in sorted(targets[meta] - {sync}):
            faults.append(dict(launch=meta, capture=other, reason="first stage bypass"))
        return first

    chain("reset_pending", "clear_meta", "clear_seen", "reset")
    chain("clear_seen", "reply_meta", "reply_seen", "reset_reply")
    payload_need = rewrite_need = 0
    for i in range(_SLOTS):
        token, ack = f"issued[{i}]", f"received[{i}]"
        tm, am = f"token_meta[{i}]", f"ack_meta[{i}]"
        ts, ac = f"token_sync[{i}]", f"ack_sync[{i}]"
        chain(token, tm, ts, "token")
        reply = chain(ack, am, ac, "ack")
        require(ts, ack, "read_authorization")
        require(ac, token, "write_authorization")
        for bit in range(_BITS):
            data, output = f"payload[{i}][{bit}]", f"presented[{bit}]"
            require(ts, output, "read_enable")
            require(ac, data, "write_enable")
            path = require(data, output, "payload")
            if not path or not reply:
                continue
            # Reserve one whole queue period, ignoring both the token wire
            # delay and the second synchronizer interval. Even a transition
            # inside the first receiver's hold aperture may be seen early.
            setup = (_Q + path["max_data_ticks"] + _SETUP + _HOLD
                     + max(0, c[data]-c[token]) + max(0, c[tm]-c[output]))
            # Relative to presented.C the earliest rewrite passes through
            # received.Q -> ack_meta.D, two fast edges, then payload.Q -> D.
            # Charge only one fast edge as credit, including the earliest
            # possible ack_meta sample and both intra-domain skew differences.
            earliest = (c[ack]-c[output] + _Q + reply["min_data_ticks"] - _HOLD
                        + c[data]-c[am] + _Q + path["min_data_ticks"])
            recovery = max(0, _HOLD-earliest)
            path.update(payload_setup_period_ticks=setup, rewrite_recovery_period_ticks=recovery)
            payload_need, rewrite_need = max(payload_need, setup), max(rewrite_need, recovery)

    for (a, b), row in pairs.items():
        if clocks[a] == clocks[b] or (a, b) in allowed:
            continue
        if a == "reset_pending" and b != "clear_seen":
            # The asynchronous reset assertion also gates the queue D inputs.
            # This is not a synchronizer and must be checked at the system level.
            paths["reset_fanout"].append(row)
        else:
            faults.append(dict(row, reason="unexpected clock crossing"))

    # Include the actual crossing route even when the remote first sample
    # could be delayed indefinitely by a stopped clock. Do not assume a
    # phase relationship between clk and queue_clk.
    def control_budget(*roles):
        return max((_Q + p["max_data_ticks"] + _SETUP + _HOLD
                    for role in roles for p in paths[role]), default=0)

    periods = {"clk": max(domains["clk"]["minimum_period_ticks"], rewrite_need,
                          control_budget("ack", "reset_reply")),
               "queue_clk": max(domains["queue_clk"]["minimum_period_ticks"], payload_need,
                                control_budget("token", "reset", "reset_fanout"))}
    margin = min(d["minimum_hold_margin_ticks"] for d in domains.values())
    return dict(clock_to_q_ticks=_Q, setup_ticks=_SETUP, hold_ticks=_HOLD, domains=domains,
                crossings=dict(paths), controls_ok=not faults, control_faults=faults,
                minimum_hold_margin_ticks=margin, hold_ok=margin >= 0,
                minimum_period_ticks=periods, payload_setup_period_ticks=payload_need,
                rewrite_recovery_period_ticks=rewrite_need, runtime_verified=False,
                asynchronous_apertures_verified=False, reset_release_verified=False)
