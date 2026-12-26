"""Structural timing fixtures only, with no engine, world or synthesized map."""
import json

import pytest

from shamaos.hardware import register_timing as timing
from shamaos.hardware.partition_placement import PlacementError, place_partition
from shamaos.hardware.partition_planner import Endpoint, Graph, Signal, build_plan
from shamaos.hardware.route_timing import RouteDelay, iter_route_delays


def _model(monkeypatch, cells, edges, *, outputs=(), ties=()):
    entities = [{"id": i, "name": name, "kind": "cell", "cell_type": kind}
                for i, (name, kind) in enumerate(cells.items())]
    for name in ("clk0", "clk1", "in0", "in1", *outputs):
        entities.append({"id": len(entities), "kind": "port", "name": name,
                         "port_name": name[:-1], "port_index": int(name[-1]),
                         "direction": "output" if name in outputs else "input"})
    ids = {e["name"]: e["id"] for e in entities}

    def end(text):
        name, _, pin = text.partition(".")
        if name not in cells:
            return Endpoint(ids[name], name[:-1], int(name[-1]))
        return Endpoint(ids[name], pin)

    def routes(plan, placed):
        for source, sink, ticks in edges:
            a, b = end(source), end(sink)
            prefix = int(a.entity >= len(cells) and ticks > 0)
            suffix = int(b.entity >= len(cells) and ticks > prefix)
            yield RouteDelay(a.entity + 2, a, b, b.pin == "C", ticks - prefix - suffix, prefix, suffix)

    monkeypatch.setattr(timing, "iter_route_delays", routes)
    return {"entities": entities, "summary": {"original_sink_uses": len(edges)},
            "constants": [{"endpoint": end(pin).record(), "value": "1"} for pin in ties]}


def test_end_to_end_data_and_facade_projections_use_each_gate_once(monkeypatch):
    plan = _model(monkeypatch, {"a": "$_DFF_P_", "b": "DFF", "inv": "$_NOT_", "buf": "BUF",
                                "or_n": "NOR", "nand": "NAND", "and": "AND"}, [
        ("clk0", "a.C", 7), ("clk0", "b.C", 7), ("in0", "a.D", 3),
        ("a.Q", "inv.A", 2), ("inv.Y", "buf.A", 4), ("buf.Y", "or_n.A", 1), ("in1", "or_n.B", 2),
        ("or_n.Y", "nand.A", 3), ("a.Q", "nand.B", 1), ("nand.Y", "and.A", 4),
        ("and.Y", "b.D", 2), ("b.Q", "out0", 6), ("and.Y", "out1", 5), ("in0", "out2", 8)],
        outputs=("out0", "out1", "out2"), ties=("and.B",))
    report = timing.analyze_register_timing(plan, None, period_ticks=45)
    assert json.loads(json.dumps(report)) == report
    assert report["complete"] and report["setup_ok"] and report["hold_ok"]
    assert report["runtime_verified"] is False
    assert (report["min_data_ticks"], report["max_data_ticks"]) == (15, 30)
    assert report["minimum_period_ticks"] == 7 + 30 + 8
    assert report["minimum_hold_margin_ticks"] == 7 + 15 - 2
    assert report["domains"][0]["clock"] == {"port": "clk", "index": 0}
    assert report["domains"][0]["critical_setup"]["data_ticks"] == 30
    assert report["domains"][0]["critical_hold"]["data_ticks"] == 15
    assert timing.analyze_register_timing(plan, None, period_ticks=44)["setup_ok"] is False

    def projection(key):
        return [(row["index"], row["min_ticks"], row["max_ticks"]) for row in report[key]]

    assert projection("input_to_register") == [(0, 3, 3), (1, 22, 22)]
    assert projection("register_to_output") == [(0, 13, 13), (1, 25, 40)]
    assert projection("input_to_output") == [(1, 25, 25), (2, 8, 8)]
    assert report["input_to_output"][0]["max_input"] == {"port": "in", "index": 1}


def test_measured_launch_skew_changes_the_setup_and_hold_witnesses(monkeypatch):
    plan = _model(monkeypatch, {"a": "DFF", "b": "DFF", "c": "DFF", "mix": "NAND"}, [
        ("clk0", "a.C", 1), ("clk0", "b.C", 20), ("clk0", "c.C", 15),
        ("a.Q", "mix.A", 15), ("b.Q", "mix.B", 2), ("mix.Y", "c.D", 1)], ties=("a.D", "b.D"))
    report = timing.analyze_register_timing(plan, None)
    domain, = report["domains"]
    assert (report["max_data_ticks"], report["min_data_ticks"]) == (19, 6)
    assert domain["clock_skew_ticks"] == 19
    assert domain["critical_setup"] == {"launch": "b", "capture": "c", "data_ticks": 6,
                                        "launch_clock_ticks": 20, "capture_clock_ticks": 15}
    assert domain["critical_hold"]["launch"] == "a"
    assert domain["minimum_period_ticks"] == 7 + 6 + 20 - 15 + 8
    assert domain["minimum_hold_margin_ticks"] == 7 + 19 + 1 - 15 - 2
    assert domain["setup_ok"] is None and report["hold_ok"]


@pytest.mark.parametrize("cell", ("WRITE_GUARD", "CLOCK_OR"))
def test_isolated_two_input_paths_count_both_drives(monkeypatch, cell):
    plan = _model(monkeypatch, {"g": cell},
                  [("in0", "g.A", 4), ("in1", "g.B", 7), ("g.Y", "out0", 3)], outputs=("out0",))
    report = timing.analyze_register_timing(plan, None)
    assert report["complete"]
    row, = report["input_to_output"]
    assert (row["min_ticks"], row["max_ticks"]) == (9, 12)


def test_hold_violation_and_clock_phase_floor(monkeypatch):
    plan = _model(monkeypatch, {"a": "DFF", "b": "DFF"}, [
        ("clk0", "a.C", 1), ("clk0", "b.C", 15), ("a.Q", "b.D", 2)], ties=("a.D",))
    report = timing.analyze_register_timing(plan, None, period_ticks=100)
    assert report["minimum_hold_margin_ticks"] == -7
    assert report["minimum_clock_period_ticks"] == 24
    assert report["setup_ok"] and not report["hold_ok"] and report["status"] == "violation"
    short = _model(monkeypatch, {"a": "DFF"}, [("clk0", "a.C", 1), ("a.Q", "a.D", 1)])
    report = timing.analyze_register_timing(short, None, period_ticks=20)
    assert report["setup_ok"] and report["hold_ok"] and report["clock_period_ok"] is False
    assert report["status"] == "violation"


def test_crossings_cannot_be_counted_as_synchronous_even_through_a_mixed_cone(monkeypatch):
    plan = _model(monkeypatch, {"a": "DFF", "b": "DFF", "c": "DFF", "mix": "NOR"}, [
        ("clk0", "a.C", 1), ("clk1", "b.C", 9), ("clk0", "c.C", 1),
        ("a.Q", "mix.A", 5), ("b.Q", "mix.B", 100), ("mix.Y", "c.D", 1),
        ("a.Q", "b.D", 4), ("mix.Y", "out0", 2)], outputs=("out0",), ties=("a.D",))
    report = timing.analyze_register_timing(plan, None, period_ticks=80)
    assert not report["complete"] and report["cross_domain_captures"] == 2
    assert report["max_data_ticks"] == 9
    assert report["domains"][0]["synchronous_captures"] == 1
    assert report["domains"][1]["minimum_period_ticks"] is None
    assert report["hold_ok"] is None and report["setup_ok"] is None
    assert report["register_to_output"][0]["mixed_clocks"]


def test_independent_clock_bits_with_feedback_are_checked_separately(monkeypatch):
    plan = _model(monkeypatch, {"a": "DFF", "b": "DFF"}, [
        ("clk0", "a.C", 0), ("clk1", "b.C", 92), ("a.Q", "a.D", 20), ("b.Q", "b.D", 30)])
    report = timing.analyze_register_timing(plan, None, period_ticks=38)
    assert report["complete"]
    assert [d["setup_ok"] for d in report["domains"]] == [True, False]
    assert [d["minimum_period_ticks"] for d in report["domains"]] == [35, 45]


def test_unknown_timing_generated_clocks_and_loops_are_incomplete(monkeypatch):
    guard = _model(monkeypatch, {"g": "CLOCK_GUARD"}, [])
    report = timing.analyze_register_timing(guard, None)
    assert report["unsupported_cells"] == {"CLOCK_GUARD": 1} and not report["complete"]
    divider = _model(monkeypatch, {"div": "DFF", "b": "DFF"}, [
        ("clk0", "div.C", 5), ("div.Q", "b.C", 20), ("b.Q", "b.D", 2)], ties=("div.D",))
    report = timing.analyze_register_timing(divider, None)
    assert not report["complete"] and report["generated_clock_domains"] == 1
    assert report["minimum_period_ticks"] is None
    loop = _model(monkeypatch, {"x": "NOT", "y": "NOT"}, [("x.Y", "y.A", 1), ("y.Y", "x.A", 1)])
    assert timing.analyze_register_timing(loop, None)["reason"] == "combinational cycle"


def test_deep_gate_chain_uses_nonrecursive_propagation(monkeypatch):
    gates = {f"g{i}": "BUF" for i in range(1500)}
    edges = [("in0", "g0.A", 0)] + [(f"g{i}.Y", f"g{i+1}.A", 2) for i in range(1499)]
    plan = _model(monkeypatch, gates, [*edges, ("g1499.Y", "out0", 2)], outputs=("out0",))
    report = timing.analyze_register_timing(plan, None)
    assert report["complete"] and report["registers"] == 0
    assert report["input_to_output"][0]["max_ticks"] == 4500


def test_missing_duplicate_and_invalid_timing_inputs_fail_closed(monkeypatch):
    for edges in ([], [("in0", "g.A", -1)], [("in0", "g.A", 0), ("in1", "g.A", 2)]):
        plan = _model(monkeypatch, {"g": "BUF"}, edges)
        with pytest.raises(PlacementError):
            timing.analyze_register_timing(plan, None)
    with pytest.raises(ValueError, match="positive integer"):
        timing.analyze_register_timing(plan, None, period_ticks=True)


def test_real_two_register_hierarchy_agrees_with_direct_route_readback():
    entities = [{"id": i, "name": name, "kind": "cell", "cell_type": "DFF"}
                for i, name in enumerate(("first", "second"))]
    for i, (name, bit, direction) in enumerate((("clk", 2, "input"), ("d", 3, "input"), ("q", 5, "output")), 2):
        entities.append({"id": i, "name": f"port:{name}[0]", "kind": "port", "port_name": name,
                         "port_index": 0, "direction": direction, "bit": bit})
    graph = Graph(entities, 2, {2: Signal(2, Endpoint(2, "clk"), (Endpoint(0, "C"), Endpoint(1, "C"))),
                                3: Signal(3, Endpoint(3, "d"), (Endpoint(0, "D"),)),
                                4: Signal(4, Endpoint(0, "Q"), (Endpoint(1, "D"),)),
                                5: Signal(5, Endpoint(1, "Q"), (Endpoint(4, "q"),))}, [], {})
    plan = build_plan(graph, cell_budget=1, boundary_budget=8, domain_budget=5, arity=4)
    placed = place_partition(graph, plan)
    rows = {route.bit: route.ticks for route in iter_route_delays(plan, placed)}
    report = timing.analyze_register_timing(plan, placed)
    assert report["minimum_period_ticks"] == 7 + rows[4] + 8
    assert report["input_to_register"][0]["max_ticks"] == rows[3]
    assert report["register_to_output"][0]["min_ticks"] == 7 + rows[5]
    assert report["domains"][0]["clock_skew_ticks"] == 0
