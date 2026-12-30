"""In-memory timing graphs only. No synthesis, physical placement or engine."""
import json

import pytest

from shamaos.hardware import input_timing as timing
from shamaos.hardware.partition_placement import PlacementError
from shamaos.hardware.partition_planner import Endpoint
from shamaos.hardware.route_timing import RouteDelay


def _fixture(monkeypatch, *, button=3, feedback=49, hold=5, chain=0, skew=0, fault=None, core_ack=False):
    # Keep every raw pin, but use two FIFO bits and a single history bit.
    slot = "compact_fifo[0]" if core_ack else "fifo[0]"
    monkeypatch.setattr(timing, "CORE_STATE_WIDTHS" if core_ack else "STATE_WIDTHS",
                        {"capture_epoch": 26 if core_ack else 53, "prev_rows": 1, slot: 2})
    entities, ids, routes, signals, ties = [], {}, [], [], []
    cells = {}
    netnames = {}

    def add(name, kind, index=0):
        i = ids[name] = len(entities)
        entity = dict(id=i, name=name)
        if kind in ("input", "output"):
            entity.update(kind="port", direction=kind, port_name=name.split("[")[0], port_index=index)
        else:
            entity.update(kind="cell", cell_type=kind)
        entities.append(entity)
        signals.append({"bit": i+100, "source": {"entity": i}})
        return i

    def edge(src, dst, pin, ticks):
        routes.append(RouteDelay(ids[src]+100, Endpoint(ids[src], "Q" if src in cells else "Y"),
                                 Endpoint(ids[dst], pin), pin == "C", ticks, 0, 0))

    def register(name, field):
        bit = add(name, "DFF") + 100
        netnames.setdefault(field, {"bits": []})["bits"].append(bit)
        cells[name] = {"connections": {"Q": [bit]}}
        edge("clk", name, "C", 15 + (skew if name == "a" else 0))

    add("clk", "input")
    for i, (name, index) in enumerate(timing._RAW):
        pin = f"{name}[{index}]"
        add(pin, "input", index)
        if core_ack and i >= 26:
            continue
        register(f"e{i}", "capture_epoch")
        edge("kb_rows[0]" if fault == "duplicate" and i == 1 else pin, f"e{i}", "D", 8)
    if fault == "bypass":
        add("event_valid", "output")
        edge("kb_rows[0]", "event_valid", "event_valid", 1)
    register("history", "prev_rows")
    register("a", slot)
    register("b", slot)
    add("admit", "CLOCK_OR")
    add("ack", "WRITE_GUARD")
    add("merge", "CLOCK_OR")
    edge("e0", "history", "D", hold)
    edge("e0", "admit", "A", button)
    edge("b", "admit", "B", feedback)
    edge("admit", "a", "D", 0)
    edge("event_ack[0]" if core_ack else "e26", "ack", "A", 4)
    edge("a", "ack", "B", 5)
    edge("ack", "merge", "A", 4)
    prev = "history"
    for i in range(chain):
        gate = f"and{i}"
        add(gate, "AND")
        edge(prev, gate, "A", 0)
        ties.append({"endpoint": Endpoint(ids[gate], "B").record(), "value": "1"})
        prev = gate
    edge(prev, "merge", "B", 4)
    edge("merge", "b", "D", 1)
    monkeypatch.setattr(timing.timing, "iter_route_delays", lambda *_: iter(routes))
    return (dict(entities=entities, signals=signals, constants=ties,
                 summary={"original_sink_uses": len(routes)}),
            dict(cells=cells, netnames=netnames))


def test_seal_selects_exact_mapped_queue_inventory():
    assert timing.uses_core_ack(344)
    assert not timing.uses_core_ack(515)
    for count in (343, 345, 515 - 27, 516, 344.0):
        with pytest.raises(PlacementError, match="extra input DFFs"):
            timing.uses_core_ack(count)


def test_core_queue_keeps_26_sample_bits_and_measures_the_actual_period(monkeypatch):
    plan, module = _fixture(monkeypatch, core_ack=True, feedback=180)
    report = timing.analyze_input_timing(plan, None, module=module, core_ack=True, period_ticks=1000)
    assert report["capture_bits"] == 26 and report["registers"] == 29
    assert report["setup_ok"] and report["hold_ok"] and report["max_allowed_data_ticks"] == 981
    assert report["contract"]["period_rt"] == 1000 and report["acknowledgment_clock"] == "core_clk"
    assert report["minimum_period_ticks"] > 70
    assert "ack_to_admission" not in report["paths"]


@pytest.mark.parametrize("damage", ["short", "alias", "legacy-label", "extra-register"])
def test_core_queue_requires_distinct_compact_symbols_and_exact_register_count(monkeypatch, damage):
    plan, module = _fixture(monkeypatch, core_ack=True)
    slots = module["netnames"]["compact_fifo[0]"]["bits"]
    if damage == "short":
        slots.pop()
    elif damage == "alias":
        slots[0] = slots[1]
    elif damage == "legacy-label":
        module["netnames"]["fifo[0]"] = module["netnames"].pop("compact_fifo[0]")
    else:
        monkeypatch.setitem(timing.CORE_STATE_WIDTHS, "compact_fifo[0]", 1)
    with pytest.raises(PlacementError, match="width mismatch|aliased input|extra input DFFs"):
        timing.analyze_input_timing(plan, None, module=module, core_ack=True)


def test_input_aperture_is_inclusive_and_stricter_than_generic_dffs(monkeypatch):
    plan, module = _fixture(monkeypatch)
    report = timing.analyze_input_timing(plan, None, module=module)
    assert json.loads(json.dumps(report)) == report
    assert report["setup_ok"] and report["hold_ok"] and not report["runtime_verified"]
    assert report["minimum_period_ticks"] == 70 and report["minimum_hold_margin_ticks"] == 0
    assert report["min_allowed_data_ticks"] == 5 and report["max_allowed_data_ticks"] == 51
    assert report["paths"]["ack_to_admission"]["critical_setup"]["launch_state"] == "event_ack[0]"
    loop = report["paths"]["feedback"]
    witness = loop["critical_setup"]
    assert loop["components"] == 1 and loop["captures"] == 2
    assert (witness["launch_state"], witness["capture_state"]) == ("fifo[0][1]", "fifo[0][0]")
    assert [(h["source"], h["sink"], h["pin"], h["wire_ticks"], h["gate_ticks"])
            for h in witness["hops"]] == [("b", "admit", "B", 49, 2), ("admit", "a", "D", 0, 0)]

    plan, _ = _fixture(monkeypatch, feedback=50, hold=4)
    report = timing.analyze_input_timing(plan, None)
    assert not report["setup_ok"] and not report["hold_ok"]
    assert report["paths"]["feedback"]["critical_setup"]["setup_margin_ticks"] == -1
    assert report["paths"]["buttons_to_history"]["critical_hold"]["hold_margin_ticks"] == -1
    assert not report["logic_exceeds_budget"]


def test_long_feedforward_route_does_not_hide_feedback_or_gate_floor(monkeypatch):
    plan, module = _fixture(monkeypatch, button=200, feedback=52, chain=11)
    report = timing.analyze_input_timing(plan, None, module=module)
    assert report["synchronous"]["critical_setup"]["launch_state"] == "kb_rows[0]"
    assert report["paths"]["feedback"]["critical_setup"]["data_ticks"] == 54
    assert report["logic_exceeds_budget"]
    floor = report["critical_logic"]
    assert floor["launch_state"] == "prev_rows[0]"
    assert floor["gate_ticks"] == 57 and floor["max_wire_ticks"] == -6
    assert floor["wire_ticks"] == 5 and floor["data_ticks"] == 62


@pytest.mark.parametrize(("options", "message"), [
    ({"skew": 1}, "unequal arrivals"),
    ({"fault": "bypass"}, "bypasses"),
    ({"fault": "duplicate"}, "duplicated raw capture"),
])
def test_reject_invalid_capture_topology(monkeypatch, options, message):
    plan, _ = _fixture(monkeypatch, **options)
    with pytest.raises(PlacementError, match=message):
        timing.analyze_input_timing(plan, None)


def test_swapped_epoch_net_labels_cannot_reassign_real_input_pins(monkeypatch):
    plan, module = _fixture(monkeypatch)
    bits = module["netnames"]["capture_epoch"]["bits"]
    bits[0], bits[1] = bits[1], bits[0]
    with pytest.raises(PlacementError, match="swapped capture_epoch"):
        timing.analyze_input_timing(plan, None, module=module)
