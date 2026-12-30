"""Structural path witnesses for the raw or core-clock input queue.

The input lifecycle requires a wider aperture than an isolated DFF. Use the
actual routed graph, including the raw capture epoch. No native waveform,
button width, sensitization or cross-domain behavior is inferred here.
"""
from __future__ import annotations

from array import array
from copy import copy

from ..native_input_lifecycle import GATES, INPUT_WIDTHS, STATE_WIDTHS
from . import register_timing as timing
from .logic import normalize_cell_type
from .partition_placement import PlacementError

# Order of the packed capture_epoch vector, least significant bit first.
_RAW = tuple((name, bit) for name in ("kb_rows", "kb_cols", "controller", "event_ack", "event_ack_data")
             for bit in range(INPUT_WIDTHS[name]))
_MIN = GATES["hold_rt"] - GATES["clock_to_Q_rt"]

# In the core-clock version the CPU already registers the complete ACK,
# and a queue entry holds a seven-bit symbol and ten controller levels.
# The independent raw-clock capture budget and trace layout stay unchanged.
CORE_STATE_WIDTHS = {
    **{name: width for name, width in STATE_WIDTHS.items() if not name.startswith("fifo[")},
    "capture_epoch": 26,
    **{f"compact_fifo[{slot}]": 17 for slot in range(16)},
}


def uses_core_ack(registers):
    """Resolve the FIFO contract before tracing a sealed input placement.

    The core-clock queue also compresses each of its sixteen entries from
    26 levels to a 7-bit symbol and 10 levels. Removing the 27 ACK sample
    bits alone does not describe the hardware. Reject unknown inventories.
    """
    if type(registers) is int:
        if registers == sum(CORE_STATE_WIDTHS.values()):
            return True
        if registers == sum(STATE_WIDTHS.values()):
            return False
    raise PlacementError("missing or extra input DFFs")


def _input_graph(plan, placed, *, core_ack=False):
    kinds = bytearray()
    intrinsic = []
    for index, entity in enumerate(plan["entities"]):
        if entity["id"] != index:
            raise PlacementError("nonconsecutive input entity IDs")
        gate = 0
        if entity["kind"] == "port" and entity["direction"] in ("input", "output"):
            kind = timing._INPUT if entity["direction"] == "input" else timing._OUTPUT
        elif entity["kind"] == "cell":
            cell = normalize_cell_type(entity["cell_type"])
            if cell == "DFF":
                kind = timing._REG
            elif cell in timing._GATE:
                gate = timing._GATE[cell]
                kind = timing._KIND[cell]
            else:
                raise PlacementError(f"unmodeled input gate {cell}")
        else:
            raise PlacementError("unsupported input entity")
        kinds.append(kind)
        intrinsic.append(gate)

    graph = timing._DataGraph(plan, placed, kinds)
    widths = CORE_STATE_WIDTHS if core_ack else STATE_WIDTHS
    if len(graph.registers) != sum(widths.values()):
        raise PlacementError("missing or extra input DFFs")
    if len(graph.groups) != 1 or graph.clock(next(iter(graph.groups))) != {"port": "clk", "index": 0}:
        raise PlacementError("input registers must use the same direct raw clock")
    if len({graph.ticks[2*r+1] for r in graph.registers}) != 1:
        raise PlacementError("raw input register clocks have unequal arrivals")
    if not graph.order_gates():
        raise PlacementError("input combinational cycle")
    return graph, intrinsic


def _classify(graph, *, core_ack=False):
    """Propagate driver bit sets to each D. No traversal through storage."""
    ports = {(graph.entities[n]["port_name"], graph.entities[n]["port_index"]): n for n in graph.inputs}
    if any(pin not in ports for pin in _RAW):
        raise PlacementError("missing raw capture port")
    drivers = [0] * len(graph.entities)
    width = 26 if core_ack else len(_RAW)
    for i, pin in enumerate(_RAW[:width]):
        drivers[ports[pin]] = 1 << i
    if core_ack:
        # ACK and its payload are registered externally on this same clock.
        # They terminate feedback tracing and cannot count as raw controls.
        for pin in _RAW[width:]:
            drivers[ports[pin]] = 1 << (width + len(graph.registers))
    for i, reg in enumerate(graph.registers):
        drivers[reg] = 1 << (width + i)

    def incoming(slot):
        src = graph.source[slot]
        return drivers[src] if src >= 0 else 0

    for gate in graph.order:
        for slot in graph.gate_slots(gate):
            drivers[gate] |= incoming(slot)
    mask = (1 << width) - 1
    if any(incoming(2*out) & mask for out in graph.outputs):
        raise PlacementError("raw input bypasses the capture bank")
    capture, predecessors = {}, []
    for reg in graph.registers:
        bits = incoming(2*reg)
        predecessors.append(bits >> width)
        if bits & mask:
            bit = bits.bit_length() - 1
            if bits.bit_count() != 1 or bit in capture:
                raise PlacementError("mixed or duplicated raw capture")
            capture[bit] = reg
        elif not bits:
            raise PlacementError("input state D lacks a registered driver")
    if len(capture) != width:
        raise PlacementError("incomplete raw capture bank")

    # Transitive closure of the internal registers identifies directed cycles.
    # This excludes long feed-forward paths from the feedback witnesses.
    for i in range(len(predecessors)):
        flag = 1 << i
        for j, bits in enumerate(predecessors):
            if bits & flag:
                predecessors[j] |= predecessors[i]
    groups = {}
    for i, bits in enumerate(predecessors):
        if bits & (1 << i):
            # Members of a strongly connected component have exactly the
            # same reachable predecessors, including themselves.
            groups.setdefault(bits, []).append(graph.registers[i])
    if not groups:
        raise PlacementError("missing input queue feedback")
    return [capture[i] for i in range(width)], list(groups.values())


def _state_labels(graph, module, capture, nets, *, core_ack=False):
    """Optional source labels must agree with the exact mapped Q drivers."""
    if module is None:
        return {}
    names = {}
    widths = CORE_STATE_WIDTHS if core_ack else STATE_WIDTHS
    for field, width in widths.items():
        bits = module["netnames"].get(field, {}).get("bits", ())
        if len(bits) != width:
            raise PlacementError(f"input state width mismatch for {field}")
        for i, bit in enumerate(bits):
            if type(bit) is not int or bit in names:
                raise PlacementError("aliased input state Q")
            names[bit] = f"{field}[{i}]"
    labels = {}
    for reg in graph.registers:
        cell = module["cells"][graph.entities[reg]["name"]]
        if reg not in nets or nets[reg] not in names or cell["connections"]["Q"] != [nets[reg]]:
            raise PlacementError("input state Q differs from the mapped net")
        labels[reg] = names[nets[reg]]
    if len(set(labels.values())) != len(labels):
        raise PlacementError("duplicated input state binding")
    if any(labels[reg] != f"capture_epoch[{i}]" for i, reg in enumerate(capture)):
        raise PlacementError("swapped capture_epoch bits")
    return labels


def analyze_input_timing(plan, placed, *, module=None, core_ack=False, period_ticks=None):
    """Evaluate an audited shama_input placement at its connected clock.

    Optionally pass the mapped module dict for FIFO slot and bit labels.
    A path's wire budget is shared by all its hops. A negative budget even
    without wires cannot be corrected by shortening routes alone.
    """
    period = GATES["period_rt"] if period_ticks is None else period_ticks
    if type(period) is not int or period < 1 or period % 2:
        raise ValueError("input clock requires a positive whole number of ticks per phase")
    maximum = period - GATES["setup_rt"] - GATES["clock_to_Q_rt"]
    graph, intrinsic = _input_graph(plan, placed, core_ack=core_ack)
    capture, components = _classify(graph, core_ack=core_ack)
    nets = {s["source"]["entity"]: s["bit"] for s in plan["signals"]}
    labels = _state_labels(graph, module, capture, nets, core_ack=core_ack)
    for i, reg in enumerate(capture):
        name, index = _RAW[i]
        labels[reg] = f"{name}[{index}]"
    names = [e["name"] for e in graph.entities]
    # A separate dynamic program is necessary. The worst path by gate delay
    # alone need not be the longest physical path.
    gates = copy(graph)
    gates.ticks = array("q", (intrinsic[graph.slot_owner(i)] for i in range(len(graph.ticks))))

    def witness(model, values, reg):
        hops = []
        slot = 2*reg
        while True:
            source, sink = graph.source[slot], graph.slot_owner(slot)
            pin = "D" if sink == reg else graph.gate_pin(slot)
            hops.append(dict(bit=nets[source], source=names[source], sink=names[sink], pin=pin,
                             wire_ticks=graph.ticks[slot]-intrinsic[sink], gate_ticks=intrinsic[sink]))
            if graph.kinds[source] == timing._REG:
                break
            slot = next(s for s in graph.gate_slots(source)
                        if graph.source[s] >= 0 and values[graph.source[s]] >= 0
                        and values[graph.source[s]] + model.ticks[s] == values[source])
        wire = sum(h["wire_ticks"] for h in hops)
        logic = sum(h["gate_ticks"] for h in hops)
        return dict(launch=names[source], capture=names[reg],
                    launch_state=labels.get(source), capture_state=labels.get(reg),
                    data_ticks=wire+logic, wire_ticks=wire, gate_ticks=logic,
                    max_wire_ticks=maximum-logic, setup_margin_ticks=maximum-wire-logic,
                    hold_margin_ticks=wire+logic-_MIN, hops=hops[::-1])

    def bounds(model, paths, sinks):
        rows = []
        for reg in sinks:
            driver = graph.source[2*reg]
            if driver >= 0 and paths.high[driver] >= 0:
                tail = model.ticks[2*reg]
                rows.append((paths.low[driver]+tail, paths.high[driver]+tail, reg))
        if not rows:
            return None
        fastest = min(rows, key=lambda row: row[0])
        slowest = max(rows, key=lambda row: row[1])
        return dict(captures=len(rows),
                    setup_violations=sum(hi > maximum for _, hi, _ in rows),
                    hold_violations=sum(lo < _MIN for lo, _, _ in rows),
                    critical_setup=witness(model, paths.high, slowest[2]),
                    critical_hold=witness(model, paths.low, fastest[2]))

    recurrent = {reg for members in components for reg in members}
    history = sorted(set(graph.registers) - recurrent - set(capture))
    all_paths = bounds(graph, graph.forward(graph.registers), graph.registers)
    floor = bounds(gates, gates.forward(graph.registers), graph.registers)["critical_setup"]
    paths = {}
    for label, sources in (("buttons", capture[:26]), ("ack", capture[26:]), ("history", history)):
        if not sources:
            continue
        times = graph.forward(sources)
        for target, sinks in (("history", history), ("admission", sorted(recurrent))):
            row = bounds(graph, times, sinks)
            if row:
                paths[f"{label}_to_{target}"] = row
    feedback = [bounds(graph, graph.forward(group), group) for group in components]
    paths["feedback"] = dict(
        components=len(components), captures=len(recurrent),
        setup_violations=sum(row["setup_violations"] for row in feedback),
        hold_violations=sum(row["hold_violations"] for row in feedback),
        critical_setup=max((row["critical_setup"] for row in feedback), key=lambda w: w["data_ticks"]),
        critical_hold=min((row["critical_hold"] for row in feedback), key=lambda w: w["data_ticks"]))
    return dict(contract=dict(GATES,period_rt=period,half_period_rt=period//2),
                registers=len(graph.registers), capture_bits=len(capture),
                acknowledgment_clock="core_clk" if core_ack else "raw",
                min_allowed_data_ticks=_MIN, max_allowed_data_ticks=maximum,
                setup_ok=not all_paths["setup_violations"], hold_ok=not all_paths["hold_violations"],
                minimum_period_ticks=all_paths["critical_setup"]["data_ticks"] + GATES["clock_to_Q_rt"] + GATES["setup_rt"],
                minimum_hold_margin_ticks=all_paths["critical_hold"]["hold_margin_ticks"],
                logic_exceeds_budget=floor["max_wire_ticks"] < 0, critical_logic=floor,
                synchronous=all_paths, paths=paths, runtime_verified=False)
