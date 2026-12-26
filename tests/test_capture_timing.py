"""Synthetic two-slot timing fixtures with no physical generator or simulator."""
import json

import pytest

from shamaos.hardware import capture_timing as timing
from shamaos.hardware.partition_placement import PlacementError
from shamaos.hardware.partition_planner import Endpoint
from shamaos.hardware.route_timing import RouteDelay


def _model(monkeypatch, *, skew=None, swap=False, bypass=False, short=False):
    monkeypatch.setattr(timing, "_BITS", 2)
    monkeypatch.setattr(timing, "_SLOTS", 2)
    entities, ids, routes, signals, cells, netnames = [], {}, [], [], {}, {}

    def add(name, kind):
        i = ids[name] = len(ids)
        if kind == "port":
            entities.append(dict(id=i, name=name, kind="port", port_name=name, port_index=0, direction="input"))
        else:
            entities.append(dict(id=i, name=name, kind="cell", cell_type=kind))
        signals.append(dict(source=dict(entity=i), bit=i+100))
        return i+100

    def edge(a, b, pin, delay):
        source = Endpoint(ids[a], "Q" if a in cells else a if a in ("clk", "queue_clk") else "Y")
        routes.append(RouteDelay(ids[a]+100, source, Endpoint(ids[b], pin), pin=="C", delay, 0, 0))

    def register(name, clock, width=2):
        bits = []
        for index in range(width):
            key = f"{name}[{index}]" if width > 1 else name
            bit = add(key, "DFF")
            bits.append(bit)
            cells[key] = dict(connections={"Q": [bit]})
            edge(clock, key, "C", (skew or {}).get(key, 10))
        netnames[name] = dict(bits=bits)

    def join(a, b, first=0, last=0):
        result = f"merge{len(ids)}"
        add(result, "CLOCK_OR")
        edge(a, result, "A", first)
        edge(b, result, "B", last)
        return result

    add("clk", "port")
    add("queue_clk", "port")
    for name in ("ack_meta", "ack_sync", "issued", "payload[0]", "payload[1]"):
        register(name, "clk")
    for name in ("token_meta", "token_sync", "received", "presented"):
        register(name, "queue_clk")
    for name in ("reset_pending", "reply_meta", "reply_seen"):
        register(name, "clk", 1)
    for name in ("clear_meta", "clear_seen"):
        register(name, "queue_clk", 1)
    for a, b in (("reset_pending", "clear_meta"), ("clear_meta", "clear_seen"),
                 ("clear_seen", "reply_meta"), ("reply_meta", "reply_seen"),
                 ("reply_seen", "reset_pending")):
        edge(a, b, "D", 12)

    for i in range(2):
        edge(f"issued[{1-i if swap else i}]", f"token_meta[{i}]", "D", 6)
        edge(f"token_meta[{i}]", f"token_sync[{i}]", "D", 4 if short and not i else 8)
        edge(f"token_sync[{i}]", f"received[{i}]", "D", 9)
        edge(f"received[{i}]", f"ack_meta[{i}]", "D", 2)
        edge(f"ack_meta[{i}]", f"ack_sync[{i}]", "D", 8)
        edge(f"ack_sync[{i}]", f"issued[{i}]", "D", 14)
        for bit in range(2):
            edge(f"ack_sync[{i}]", f"payload[{i}][{bit}]", "D", 11)
    for bit in range(2):
        data = f"payload[0][{bit}]"
        if not bit:
            data = join(data, data, 1, 70)
        data = join(data, f"payload[1][{bit}]")
        data = join(data, join("token_sync[0]", "token_sync[1]"))
        data = join(data, "reset_pending")
        if bypass:
            data = join(data, "token_meta[0]")
        edge(data, f"presented[{bit}]", "D", 5)
    monkeypatch.setattr(timing.timing, "iter_route_delays", lambda *_: iter(routes))
    return dict(entities=entities, constants=[], signals=signals,
                summary=dict(original_sink_uses=len(routes))), dict(cells=cells, netnames=netnames)


def test_payload_is_bound_to_its_slot_and_own_token_with_both_path_extrema(monkeypatch):
    plan, module = _model(monkeypatch, skew={"payload[0][0]": 13, "token_meta[0]": 15})
    report = timing.analyze_capture_timing(plan, None, module=module)
    assert report == json.loads(json.dumps(report))
    assert report["controls_ok"] and report["hold_ok"]
    assert not report["runtime_verified"] and not report["asynchronous_apertures_verified"]
    assert not report["reset_release_verified"]
    bundle = report["crossings"]
    assert len(bundle["payload"]) == 4 and len(bundle["reset_fanout"]) == 2
    assert all(len(bundle[key]) == 2 for key in ("token", "token_sync", "ack", "ack_sync"))
    first = bundle["payload"][0]
    assert (first["launch"], first["capture"]) == ("payload[0][0]", "presented[0]")
    assert (first["min_data_ticks"], first["max_data_ticks"]) == (1+4*2+5, 70+4*2+5)
    assert report["payload_setup_period_ticks"] == 7+83+12+12+3+5
    assert report["minimum_period_ticks"] == {"clk": 7+12+12+12, "queue_clk": 122}
    assert report["minimum_hold_margin_ticks"] == 3
    assert report["domains"]["clk"]["clock_skew_ticks"] == 3


def test_hold_is_independent_of_period_and_rewrite_accounts_for_skew(monkeypatch):
    plan, module = _model(monkeypatch, short=True, skew={"ack_meta[0]": 100, "presented[0]": 20})
    report = timing.analyze_capture_timing(plan, None, module=module)
    assert report["domains"]["queue_clk"]["hold_violations"] >= 1
    assert report["minimum_hold_margin_ticks"] < 0 and not report["hold_ok"]
    first = report["crossings"]["payload"][0]
    assert first["rewrite_recovery_period_ticks"] == 12 - (-10+7+2-12-90+7+14)
    assert report["rewrite_recovery_period_ticks"] == first["rewrite_recovery_period_ticks"]
    assert report["minimum_period_ticks"]["clk"] >= report["rewrite_recovery_period_ticks"]
    assert report["domains"]["clk"]["critical_setup"]["launch"] == "ack_meta[0]"


@pytest.mark.parametrize("fault", ["swap", "bypass"])
def test_wrong_toggle_slot_or_first_stage_fanout_blocks_selection(monkeypatch, fault):
    plan, module = _model(monkeypatch, **{fault: True})
    report = timing.analyze_capture_timing(plan, None, module=module)
    assert not report["controls_ok"]
    reasons = {row["reason"] for row in report["control_faults"]}
    if fault == "swap":
        assert {"missing token", "unexpected clock crossing"} <= reasons
    else:
        assert "first stage bypass" in reasons


def test_source_reload_checks_pinned_mapping_and_unique_q_labels(monkeypatch):
    plan, module = _model(monkeypatch)
    plan["source"] = dict(path="unused", top="shama_input_capture", sha256="a", container_sha256="b")
    info = dict(plan["source"])
    monkeypatch.setattr(timing, "load_mapped_module", lambda *_: (module, info))
    assert timing.analyze_capture_timing(plan, None)["controls_ok"]
    info["sha256"] = "wrong"
    with pytest.raises(PlacementError, match="source changed"):
        timing.analyze_capture_timing(plan, None)
    module["netnames"]["received"]["bits"][1] = module["netnames"]["received"]["bits"][0]
    with pytest.raises(PlacementError, match="aliased"):
        timing.analyze_capture_timing(plan, None, module=module)
