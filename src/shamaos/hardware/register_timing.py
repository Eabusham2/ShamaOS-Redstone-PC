"""Static timing of a complete audited mapped component, in redstone ticks.

Combinational paths are structural, including both sides of reconvergent logic.
A constant is not a transition. Only directly driven primary clock domains
admit setup and hold checks. No simulation or electrical claim is implied.
"""
from __future__ import annotations

from array import array
from collections import Counter

from .logic import REDUCTION_DELAYS, normalize_cell_type, template_for
from .partition_placement import PlacementError
from .route_timing import iter_route_delays


# Native input repeater, torch and output repeater chains in hardware.logic.
_GATE = {"BUF": 1, "NOT": 2, "NOR": 3, "NAND": 3, "AND": 5, "OR": 2, "XOR": 8, "XNOR": 9,
         "MUX": 6, "NMUX": 7, "ANDNOT": 4, "ORNOT": 3,
         "AOI3": 6, "AOI4": 6, "OAI3": 4, "OAI4": 4,
         "CARRY_JOIN": 3,
         "WRITE_GUARD": 2, "CLOCK_OR": 2, "AO21": 5, "AO22": 5, **REDUCTION_DELAYS}
# Gate delay cannot identify the pin list. A MUX and an AOI4 both take
# six ticks, but the latter has four data pins and no select input.
_KIND = {name: i for i, name in enumerate(_GATE, 1)}
_PINS = ((), *(tuple(sorted(set(template_for(name).pins)-{"Y"})) for name in _GATE))
_DELAY = (0, *_GATE.values())
_Q = 7
_DFF = template_for("DFF")
_INPUT, _OUTPUT, _REG = range(len(_PINS), len(_PINS)+3)
_NONE, _TIE, _MIXED = -1, -2, -3


class _Paths:
    """Arrival bounds, witness IDs and clock identity, without per-node dicts."""

    def __init__(self, count):
        self.low = array("q", [-1]) * count
        self.high = array("q", [-1]) * count
        self.first = array("i", [-1]) * count
        self.last = array("i", [-1]) * count
        self.domain = array("i", [_NONE]) * count

    def add(self, node, low, high, first, last, clock):
        if self.high[node] < 0:
            self.domain[node] = clock
        elif self.domain[node] != clock:
            self.domain[node] = _MIXED
        if self.low[node] < 0 or low < self.low[node]:
            self.low[node], self.first[node] = low, first
        if high > self.high[node]:
            self.high[node], self.last[node] = high, last

    def extend(self, source, target, ticks):
        if source >= 0 and target >= 0 and self.high[source] >= 0:
            self.add(target, self.low[source] + ticks, self.high[source] + ticks,
                     self.first[source], self.last[source], self.domain[source])


class _DataGraph:
    """Two fixed slots per entity and a sparse tail for additional data pins."""

    def __init__(self, plan, placed, kinds):
        self.entities = plan["entities"]
        self.kinds = kinds
        size = len(kinds)
        self.extra = array("i", [_NONE]) * size
        self.owners = array("i")
        for node, kind in enumerate(kinds):
            if kind < _INPUT and len(_PINS[kind]) > 2:
                self.extra[node] = 2*size+len(self.owners)
                self.owners.extend([node]*(len(_PINS[kind])-2))
        slots = 2*size + len(self.owners)
        self.source = array("i", [_NONE]) * slots
        self.ticks = array("q", [0]) * slots
        self.inputs, self.outputs, self.registers = array("i"), array("i"), array("i")
        self.groups = {}

        def assign(node, pin, driver, ticks):
            kind = kinds[node]
            if kind == _OUTPUT or (kind == _REG and pin == "D"):
                slot = 2 * node
            elif kind == _REG and pin == "C":
                slot = 2 * node + 1
            elif kind < _INPUT and pin in _PINS[kind]:
                index = _PINS[kind].index(pin)
                slot = 2*node+index if index < 2 else self.extra[node]+index-2
            else:
                raise PlacementError("unsupported timing sink pin")
            if self.source[slot] != _NONE:
                raise PlacementError("duplicate timing sink pin")
            self.source[slot] = driver
            # Store a gate's pin-to-output delay once, on each incoming edge.
            self.ticks[slot] = ticks + (_DELAY[kind] if kind < _INPUT else 0)

        for tie in plan["constants"]:
            pin = tie["endpoint"]
            if tie["value"] not in ("0", "1"):
                raise PlacementError("unknown timing constant")
            assign(pin["entity"], pin["pin"], _TIE, 0)
        count = 0
        for route in iter_route_delays(plan, placed):
            source, sink = route.source, route.sink
            expected_clock = kinds[sink.entity] == _REG and sink.pin == "C"
            if route.is_clock != expected_clock or type(route.ticks) is not int or route.ticks < 0:
                raise PlacementError("invalid clock identity or negative route delay")
            if (kinds[source.entity] == _OUTPUT
                    or (kinds[source.entity] == _REG and source.pin != "Q")
                    or (kinds[source.entity] < _INPUT and source.pin != "Y")):
                raise PlacementError("invalid timing driver pin")
            assign(sink.entity, sink.pin, source.entity, route.ticks)
            count += 1
        if count != plan["summary"]["original_sink_uses"]:
            raise PlacementError("incomplete mapped timing route inventory")

        for node, kind in enumerate(kinds):
            if kind == _INPUT:
                self.inputs.append(node)
                continue
            slot = 2 * node
            slots = ((slot,) if kind == _OUTPUT else (slot, slot+1) if kind == _REG
                     else self.gate_slots(node))
            if any(self.source[s] == _NONE for s in slots):
                raise PlacementError("missing driven or tied timing pin")
            if kind == _OUTPUT:
                self.outputs.append(node)
            elif kind == _REG:
                self.registers.append(node)
                clock = self.source[slot + 1]
                if clock not in self.groups:
                    self.groups[clock] = array("i")
                self.groups[clock].append(node)

    def gate_slots(self, node):
        count = len(_PINS[self.kinds[node]])
        if count <= 1:
            return (2*node,)
        if count == 2:
            return 2*node, 2*node+1
        first = self.extra[node]
        return (2*node, 2*node+1, *range(first, first+count-2))

    def slot_owner(self, slot):
        index = slot - 2*len(self.kinds)
        return self.owners[index] if index >= 0 else slot//2

    def gate_pin(self, slot):
        owner = self.slot_owner(slot)
        index = slot % 2 if slot < 2*len(self.kinds) else slot-self.extra[owner]+2
        return _PINS[self.kinds[owner]][index]

    def order_gates(self):
        """Iterative postorder. Q launches a new path and breaks feedback."""
        marks = bytearray(len(self.kinds))
        self.order = array("i")
        stack = array("i")
        for gate, kind in enumerate(self.kinds):
            if kind >= _INPUT or marks[gate]:
                continue
            stack.append(gate)
            while stack:
                node = stack.pop()
                if node < 0:
                    marks[~node] = 2
                    self.order.append(~node)
                elif marks[node] == 1:
                    return False
                elif marks[node] == 0:
                    marks[node] = 1
                    stack.append(~node)
                    for slot in reversed(self.gate_slots(node)):
                        pin = self.source[slot]
                        if pin >= 0 and self.kinds[pin] < _INPUT:
                            stack.append(pin)
        return True

    def forward(self, launches, *, include_clock=False):
        paths = _Paths(len(self.kinds))
        for node in launches:
            c = 2 * node + 1
            ticks = self.ticks[c] if include_clock else 0
            paths.add(node, ticks, ticks, node, node, self.source[c])
        for gate in self.order:
            for slot in self.gate_slots(gate):
                paths.extend(self.source[slot], gate, self.ticks[slot])
        for out in self.outputs:
            paths.extend(self.source[2 * out], out, self.ticks[2 * out])
        return paths

    def backward(self):
        # Reverse propagation gives each input its extrema to any D pin in
        # one pass, with no input-by-register or input-by-output table.
        paths = _Paths(len(self.kinds))
        for reg in self.registers:
            slot = 2 * reg
            node = self.source[slot]
            if node >= 0:
                delay = self.ticks[slot]
                paths.add(node, delay, delay, reg, reg, self.source[slot + 1])
        for gate in reversed(self.order):
            for slot in self.gate_slots(gate):
                paths.extend(gate, self.source[slot], self.ticks[slot])
        return paths

    def port(self, node):
        record = self.entities[node]
        return {"port": record["port_name"], "index": record["port_index"]}

    def clock(self, source):
        if source >= 0 and self.kinds[source] == _INPUT:
            return self.port(source)
        return None

    def projection(self, paths, ports, *, from_input=False, offset=0):
        rows = []
        for node in ports:
            if paths.high[node] < 0:
                continue
            row = dict(self.port(node), min_ticks=paths.low[node] + offset, max_ticks=paths.high[node] + offset)
            first, last = paths.first[node], paths.last[node]
            if from_input:
                row.update(min_input=self.port(first), max_input=self.port(last))
            else:
                clock = paths.domain[node]
                row.update(clock=self.clock(clock), mixed_clocks=clock == _MIXED,
                           generated_clock=clock != _MIXED and self.clock(clock) is None,
                           min_register=self.entities[first]["name"], max_register=self.entities[last]["name"])
            rows.append(row)
        return rows

    def transfer_graph(self, paths):
        """Keep exact port-to-port reachability without a dense timing matrix.

        Work backwards from reachable outputs. A chain with a single active
        predecessor becomes one weighted edge. A two-input gate retains each
        incoming edge, including the gate delay on that edge. A register or
        tie terminates a path, so only the outside inputs appear as sources.
        """
        alive = bytearray(len(self.kinds))
        outputs = [idx for idx in self.outputs if paths.high[idx] >= 0]
        for idx in outputs:
            alive[self.source[2*idx]] = 1
        for idx in reversed(self.order):
            if alive[idx]:
                for slot in self.gate_slots(idx):
                    driver = self.source[slot]
                    if driver >= 0 and paths.high[driver] >= 0:
                        alive[driver] = 1
        inputs, joins, sinks = [], [], []
        def label(idx):
            e = self.entities[idx]
            return [e["port_name"], e["port_index"]]
        refs = {}
        for idx in self.inputs:
            if alive[idx]:
                refs[idx] = len(inputs), 0
                inputs.append(label(idx))
        for idx in self.order:
            if not alive[idx]:
                continue
            edges = []
            for slot in self.gate_slots(idx):
                parent = self.source[slot]
                if parent >= 0 and paths.high[parent] >= 0:
                    src, extra = refs[parent]
                    edges.append((src, extra+self.ticks[slot]))
            if not edges:
                raise PlacementError("combinational transfer lost its original input")
            # The serialized transfer graph uses binary joins. Each pin
            # delay is already charged once, including the select input.
            refs[idx] = edges[0]
            for edge in edges[1:]:
                joins.append([*refs[idx], *edge])
                refs[idx] = len(inputs)+len(joins)-1, 0
        for idx in outputs:
            src, delay = refs[self.source[2*idx]]
            sinks.append([*label(idx), src, delay+self.ticks[2*idx]])
        return dict(inputs=inputs, joins=joins, outputs=sinks)

    def witness(self, launch, capture, relative):
        start, end = self.ticks[2 * launch + 1], self.ticks[2 * capture + 1]
        return {"launch": self.entities[launch]["name"], "capture": self.entities[capture]["name"],
                "data_ticks": relative + end - start, "launch_clock_ticks": start, "capture_clock_ticks": end}

    def domain(self, source, registers, all_paths, period):
        clock = self.clock(source)
        early = min(self.ticks[2 * reg + 1] for reg in registers)
        late = max(self.ticks[2 * reg + 1] for reg in registers)
        row = {"clock": clock, "generated_clock": clock is None, "registers": len(registers),
               "clock_source": self.entities[source]["name"] if source >= 0 else "constant",
               "min_clock_ticks": early, "max_clock_ticks": late, "clock_skew_ticks": late - early,
               "cross_domain_captures": 0, "synchronous_captures": 0, "min_data_ticks": None,
               "max_data_ticks": None, "minimum_period_ticks": None, "minimum_hold_margin_ticks": None,
               "setup_ok": None, "hold_ok": None}
        mixed = False
        for reg in registers:
            driver = self.source[2 * reg]
            if driver < 0:
                continue
            domain = all_paths.domain[driver]
            mixed |= domain == _MIXED
            if domain not in (_NONE, source):
                row["cross_domain_captures"] += 1
        row["complete"] = clock is not None and not row["cross_domain_captures"]
        if clock is None:
            return row

        # Common case: one pass for every matched domain. Re-run just a
        # mixed cone's launch group to exclude asynchronous competitors.
        # With skew, timing-critical launches can differ from longest data.
        data = self.forward(registers) if mixed else all_paths
        timed = self.forward(registers, include_clock=True) if early != late else data
        for reg in registers:
            slot = 2 * reg
            driver = self.source[slot]
            if driver < 0 or data.domain[driver] != source:
                continue
            row["synchronous_captures"] += 1
            wire, capture = self.ticks[slot], self.ticks[slot + 1]
            low, high = data.low[driver] + wire, data.high[driver] + wire
            if row["min_data_ticks"] is None or low < row["min_data_ticks"]:
                row["min_data_ticks"] = low
            if row["max_data_ticks"] is None or high > row["max_data_ticks"]:
                row["max_data_ticks"] = high
            shift = wire - capture + (early if early == late else 0)
            setup = _Q + timed.high[driver] + shift + _DFF.setup_ticks
            hold = _Q + timed.low[driver] + shift - _DFF.hold_ticks

            if row["minimum_period_ticks"] is None or setup > row["minimum_period_ticks"]:
                row["minimum_period_ticks"] = setup
                row["critical_setup"] = self.witness(timed.last[driver], reg, timed.high[driver] + shift)
            if row["minimum_hold_margin_ticks"] is None or hold < row["minimum_hold_margin_ticks"]:
                row["minimum_hold_margin_ticks"] = hold
                row["critical_hold"] = self.witness(timed.first[driver], reg, timed.low[driver] + shift)
        if row["synchronous_captures"]:
            row["hold_ok"] = row["minimum_hold_margin_ticks"] >= 0
            if period is not None:
                row["setup_ok"] = period >= row["minimum_period_ticks"]
        return row


def analyze_register_timing(plan, placed, *, period_ticks=None, include_transfers=False):
    """Analyze static paths in an already audited complete component.

    Register data ticks run from Q to D. Setup and hold include C-to-Q and
    measured launch-minus-capture skew. Input paths stop at D. Register output
    projections start at the launch edge. Port projections include facades and
    describe independent extrema, not pairwise reachability or external timing.
    """
    if period_ticks is not None and (type(period_ticks) is not int or period_ticks <= 0):
        raise ValueError("period_ticks must be a positive integer")
    kinds = bytearray()
    unsupported = Counter()
    for index, entity in enumerate(plan["entities"]):
        if entity["id"] != index:
            raise PlacementError("timing requires consecutive mapped entity IDs")
        if entity["kind"] == "port" and entity["direction"] in ("input", "output"):
            kinds.append(_INPUT if entity["direction"] == "input" else _OUTPUT)
        elif entity["kind"] == "cell":
            name = normalize_cell_type(entity["cell_type"])
            if name not in _GATE and name != "DFF":
                unsupported[name] += 1
            kinds.append(_REG if name == "DFF" else _KIND.get(name, 0))
        else:
            raise PlacementError("unrecognized mapped timing entity")
    report = {"status": "incomplete", "complete": False, "runtime_verified": False,
              "scope": "static primary-clock Q-to-D paths in one component, no external timing",
              "period_ticks": period_ticks, "registers": kinds.count(_REG) + unsupported["DFF_CLOCK_RECEIPT"],
              "domains": [],
              "clock_to_q_ticks": _Q, "setup_ticks": _DFF.setup_ticks, "hold_ticks": _DFF.hold_ticks,
              "minimum_clock_half_period_ticks": _DFF.minimum_clock_half_period,
              "gate_ticks": dict(_GATE), "unsupported_cells": dict(unsupported),
              "generated_clock_domains": 0, "cross_domain_captures": 0,
              "min_data_ticks": None, "max_data_ticks": None, "minimum_period_ticks": None,
              "minimum_clock_period_ticks": None, "minimum_hold_margin_ticks": None,
              "setup_ok": None, "hold_ok": None, "clock_period_ok": None,
              "input_to_register": [], "register_to_output": [], "input_to_output": [], "constant_outputs": []}
    if unsupported:
        return dict(report, reason="unsupported native cell timing")
    graph = _DataGraph(plan, placed, kinds)
    report["constant_outputs"] = [
        dict(graph.port(tie["endpoint"]["entity"]), value=tie["value"]) for tie in plan["constants"]
        if kinds[tie["endpoint"]["entity"]] == _OUTPUT
    ]
    if not graph.order_gates():
        return dict(report, reason="combinational cycle")
    if graph.inputs and graph.outputs:
        arrivals = graph.forward(graph.inputs)
        report["input_to_output"] = graph.projection(arrivals, graph.outputs, from_input=True)
        if include_transfers:
            report["transfer_graph"] = graph.transfer_graph(arrivals)
        del arrivals
    if graph.registers:
        if graph.inputs:
            report["input_to_register"] = graph.projection(graph.backward(), graph.inputs)
        paths = graph.forward(graph.registers)
        report["register_to_output"] = graph.projection(paths, graph.outputs, offset=_Q)
        for clock, group in sorted(graph.groups.items()):
            report["domains"].append(graph.domain(clock, group, paths, period_ticks))
    domains = report["domains"]
    report["cross_domain_captures"] = sum(d["cross_domain_captures"] for d in domains)
    report["generated_clock_domains"] = sum(d["generated_clock"] for d in domains)
    complete = not (report["generated_clock_domains"] or report["cross_domain_captures"])
    report["complete"] = complete
    for key, reduce in (("min_data_ticks", min), ("max_data_ticks", max),
                        ("minimum_period_ticks", max), ("minimum_hold_margin_ticks", min)):
        report[key] = reduce((d[key] for d in domains if d[key] is not None), default=None)
    if any(not d["generated_clock"] for d in domains):
        report["minimum_clock_period_ticks"] = max(2 * _DFF.minimum_clock_half_period, report["minimum_period_ticks"] or 0)
        if period_ticks is not None:
            if period_ticks < report["minimum_clock_period_ticks"]:
                report["clock_period_ok"] = False
            elif complete:
                report["clock_period_ok"] = True
    for key in ("setup_ok", "hold_ok"):
        if any(d[key] is False for d in domains):
            report[key] = False
        elif complete and any(d[key] is True for d in domains):
            report[key] = True
    if complete:
        violated = False in (report["setup_ok"], report["hold_ok"], report["clock_period_ok"])
        report["status"] = "violation" if violated else "analyzed"
    else:
        report["reason"] = "generated clocks or asynchronous data crossings require separate timing"
    return report
