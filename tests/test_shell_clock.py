"""Directed block checks on the physical owner clock and STEP ticket."""
from dataclasses import replace
import json
import lzma
from types import SimpleNamespace

import pytest

from shamaos.hardware.clock_control import TEMPLATE
from shamaos.hardware.interfaces import RoutingInterfaces
from shamaos.hardware.logic import template_for
from shamaos.hardware.partition_placement import _literal_states
from shamaos.hardware.shell_clock import check_clock_arrivals, match_shell_clocks, wire_shell
from shamaos.model import Vec3
from shamaos.synthesis import Endpoint, PhysicalNetlist, RoutedNet
from test_fabric_routes import _literal_ticks


def test_step_contact_phase_comes_from_the_source_bound_reference():
    # The measured reference preserved both 1856-tick waveforms. Count
    # the external delay-one repeaters with the same reference path rules.
    from experiments.step_control_timing.check_receipt import approach, connect
    with lzma.open(TEMPLATE) as stream:
        ports = json.loads(stream.readline())["outputs"]
    owner = template_for("DFF_CLOCK_RECEIPT")
    tag = template_for("DFF")

    def tick_count(start, end, height, z):
        left, right = approach(start, height, 1, z), approach(end, height, 1, z)
        points = left + [Vec3(x, height, z) for x in range(start.x+1, end.x)] + right[::-1]
        states = {p.pos for p in connect(points) if p.block.name == "minecraft:repeater"}
        for i in range(1, len(points) - 2):
            if points[i] in states and points[i+1] in states:
                states.remove(points[i if i+1 == len(points)-2 else i+1])
        return len(states)

    c = tick_count(Vec3(*ports["core_clk"][0]), owner.pins["C"].offset(7000, -60, 7100), 200, 12000)
    y = tick_count(owner.pins["Y"].offset(7000, -60, 7100), tag.pins["C"].offset(7120, -60, 7100), 216, 14000)
    d = tick_count(Vec3(*ports["step_issue_ticket"][0]), tag.pins["D"].offset(7120, -60, 7100), 208, 15250)
    assert 1856 - c - 1 - y == -609
    assert 1856 - d == 146


def _ticket(extra_ticks):
    origins = {"owner": Vec3(96, -60, 0), "tag": Vec3(136, -60, 0)}
    types = {"owner": "DFF_CLOCK_RECEIPT", "tag": "DFF"}

    def contact(name, pin):
        d = template_for(types[name]).pins[pin]
        return Endpoint(name, pin, origins[name].offset(d.x, d.y, d.z), pin in ("Q", "Y"))

    def macro(pin, x, source):
        return Endpoint("macro:u_clock_control[0]", pin, Vec3(x, -59, 0), source)

    class Child:
        input_ports = {"clk": (Vec3(240, -59, 0),)}

        def input_clock_loads(self):
            return {("clk", 0): (extra_ticks, 5)}

    child = Endpoint("macro:cpu[0]", "clk", Child.input_ports["clk"][0], False)
    nets = (RoutedNet(1, macro("core_clk", 0, True), (contact("owner", "C"), child), 0),
            RoutedNet(2, contact("owner", "Y"), (contact("tag", "C"),), 1),
            RoutedNet(3, macro("step_issue_ticket", 24, True), (contact("tag", "D"),), 2),
            RoutedNet(4, contact("tag", "Q"), (macro("step_delivered_ticket", 280, False),), 3))
    physical = PhysicalNetlist("small", Vec3(0, -60, 0), origins, types, {}, {}, nets, (),
                               routing_branch_y=-32, routing_trunk_y=-28, minimum_build_y=-60)
    access = {p.pos: ("south",) for net in nets for p in (net.source, *net.sinks)}
    routing = RoutingInterfaces(access, tuple(physical._iter_local_placements("local")), {}, (), -60)
    return wire_shell(physical, routing, {"cpu": Child()}, maximum_y=319)


@pytest.mark.parametrize("delay", [17, 1703])
def test_step_delayed_at_either_end_remains_matched_after_emission(delay):
    original = _ticket(delay)
    tile = replace(original.tile, overrides={}, clock_delays={}, _balanced_positions={})
    matched, report = match_shell_clocks(tile, original.loads, step=True)
    assert report["registers"] == 7
    assert report["step"]["source_to_tag_c_ticks"] == report["step"]["source_to_tag_d_ticks"]
    assert not report["step"]["electrical_timing_verified"]
    assert not tile.overrides
    states = _literal_states(matched.iter_placements())
    clk, receipt, data, back = tile.physical.nets
    ticks = lambda net, i: _literal_ticks(states, net.source.pos, net.sinks[i].pos)
    assert ticks(clk, 0) == ticks(clk, 1) + delay
    assert ticks(clk, 0) + 1 + ticks(receipt, 0) - 609 == ticks(data, 0) + 146
    assert ticks(back, 0) == report["step"]["tag_q_return_wire_ticks"]
    matched.overrides.clear()
    with pytest.raises(ValueError, match="arrivals|transports"):
        check_clock_arrivals(matched, original.loads, step=True)


def test_ack_waits_for_latest_physical_payload_and_register_paths():
    sends, receives, nets, launch, capture = {}, {}, [], [], []
    for pin, width in (("event_ack", 1), ("event_ack_data", 26)):
        sends[pin], receives[pin] = [], []
        for i in range(width):
            start = Vec3(len(nets)*32, -59, 0)
            end = start.offset(dx=12, dz=60)
            sends[pin].append(start)
            receives[pin].append(end)
            nets.append(RoutedNet(len(nets), Endpoint(f"macro:u_services[{i}]", pin, start, True),
                (Endpoint(f"macro:u_input[{i}]", pin, end, False),), 0))
            row = dict(port=pin, index=i, clock={"port":"clk", "index":0})
            launch.append(dict(row, min_ticks=7, max_ticks=7+10*i))
            capture.append(dict(row, min_ticks=2, max_ticks=2+i))
    parts = {"u_services": SimpleNamespace(output_ports=sends,
                 register_timing=lambda: {"register_to_output":launch}),
             "u_input": SimpleNamespace(input_ports=receives,
                 register_timing=lambda: {"input_to_register":capture})}
    physical = PhysicalNetlist("ack", Vec3(0, -60, 0), {}, {}, {}, {}, tuple(nets), (),
                               routing_branch_y=-34, routing_trunk_y=-30, minimum_build_y=-60)
    access = {e.pos: ("south",) for n in nets for e in (n.source, *n.sinks)}
    routing = RoutingInterfaces(access, (), {}, (), -60)
    wiring = wire_shell(physical, routing, parts, maximum_y=319)
    states = _literal_states(wiring.iter_placements("input-test"))
    ticks = [_literal_ticks(states, net.source.pos, net.sinks[0].pos) for net in nets]
    latest = max(ticks[i] + launch[i]["max_ticks"] + capture[i]["max_ticks"] for i in range(1, 27))
    assert wiring.acknowledgment["payload_bits"] == 26
    assert wiring.acknowledgment["latest_payload_ticks"] == latest
    assert ticks[0] + 9 - latest == wiring.acknowledgment["lead_ticks"] >= 94
    from shamaos.hardware.shell_clock import _ack_arrivals
    synchronous = _ack_arrivals(wiring.tile,wiring.ack_paths,1000)
    assert synchronous["clock"] == "core_clk" and synchronous["setup_margin_ticks"] > 0
    with pytest.raises(ValueError,match="fails setup or hold"):
        _ack_arrivals(wiring.tile,wiring.ack_paths,100)
    receives["event_ack_data"].reverse()
    with pytest.raises(ValueError, match="unrelated physical bit"):
        wire_shell(physical, routing, parts, maximum_y=319)
