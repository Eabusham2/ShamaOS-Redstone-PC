"""Exercise the actual two wire legs, clock branches and queue receive pins."""
from types import SimpleNamespace

import pytest

from shamaos.hardware.interfaces import RoutingInterfaces
from shamaos.hardware.panel_timing import check_panel, match_panel
from shamaos.hardware.partition_placement import _literal_states
from shamaos.hardware.shell_clock import wire_shell
from shamaos.input_schedule import InputSchedule, choose_schedule, delivery_period
from shamaos.machine_timing import _apply_input_periods, _across_shell, _check_clock_coverage, CORE_PERIOD
from shamaos.model import Vec3
from shamaos.synthesis import Endpoint, PhysicalNetlist, RoutedNet
from test_fabric_routes import _literal_ticks


def _reports():
    fifo = dict(hold_ok=True, minimum_period_ticks=1121, minimum_hold_margin_ticks=12,
                acknowledgment_clock="core_clk")
    bridge = dict(hold_ok=True, controls_ok=True, minimum_period_ticks=dict(clk=280, queue_clk=500),
                  minimum_hold_margin_ticks=8, domains={name: dict(minimum_hold_margin_ticks=margin)
                                                     for name, margin in (("clk", 8), ("queue_clk",22))})
    return bridge, fifo


def test_clock_taps_include_both_receivers_and_their_wire():
    bridge, fifo = _reports()
    assert choose_schedule(bridge, fifo) == InputSchedule(1)
    assert choose_schedule(bridge, fifo, delivery=CORE_PERIOD) == InputSchedule(1)
    assert choose_schedule(bridge, fifo).queue == CORE_PERIOD
    with pytest.raises(ValueError, match="no safe"):
        choose_schedule(bridge, fifo, delivery=CORE_PERIOD+1)
    with pytest.raises(ValueError, match="ACK"):
        choose_schedule(bridge, dict(fifo, acknowledgment_clock="raw"))
    for record, key in ((fifo, "hold_ok"), (bridge, "hold_ok"), (bridge, "controls_ok")):
        record[key] = False
        with pytest.raises(ValueError):
            choose_schedule(bridge, fifo)
        record[key] = True
    for a in (-1, 16, 5.5, False):
        with pytest.raises(ValueError):
            InputSchedule(a)


def test_recheck_actual_clock_periods_preserves_unqualified_crossings():
    bridge, fifo = _reports()
    def domain(port):
        return dict(clock=dict(port=port, index=0), minimum_period_ticks=70, setup_ok=False)
    reports = {"u_input":dict(complete=True, domains=[domain("clk")], input_fifo=fifo),
               "u_input_capture":dict(complete=False, domains=[domain("clk"),domain("queue_clk")],
                                      mailboxes=bridge)}
    _apply_input_periods(reports, choose_schedule(bridge, fifo))
    assert reports["u_input"]["period_ticks"] == CORE_PERIOD
    assert reports["u_input"]["status"] == "analyzed"
    capture = reports["u_input_capture"]
    assert capture["assigned_periods"] == {"clk":280, "queue_clk":CORE_PERIOD}
    assert [d["minimum_hold_margin_ticks"] for d in capture["domains"]] == [8,22]
    assert capture["clock_period_ok"] and capture["status"] == "incomplete"
    with pytest.raises(ValueError, match="setup"):
        _apply_input_periods(reports, InputSchedule(0))


def _panel(*, latched=False, tap=1):
    parts, nets = {}, []
    schedule = InputSchedule(tap)
    for name in ("u_clock_control","u_panel_sample","u_panel_pulse","u_input_capture","u_input"):
        parts[name] = SimpleNamespace(input_ports={}, output_ports={}, timing={})
        parts[name].register_timing = lambda name=name: parts[name].timing
    def link(driver, outgoing, index, *sinks):
        x = len(nets)*44
        start = Vec3(x,-59,0)
        port = parts[driver].output_ports.setdefault(outgoing,[])
        port.extend([None] * (index+1-len(port)))
        port[index] = start
        source = Endpoint(f"macro:{driver}[{index}]", outgoing, start, True)
        contacts = []
        for j, (name, pin, i) in enumerate(sinks):
            end = start.offset(dx=12+12*j, dz=32)
            pins = parts[name].input_ports.setdefault(pin,[])
            assert len(pins) == i
            pins.append(end)
            contacts.append(Endpoint(f"macro:{name}[{i}]", pin, end, False))
        nets.append(RoutedNet(len(nets)+1,source,tuple(contacts),0))
    def stage(name, label, port, index, ticks, clock="clk"):
        parts[name].timing.setdefault(label, []).append(
            dict(port=port, index=index, min_ticks=ticks, max_ticks=ticks, clock={"port":clock,"index":0}))
    link("u_clock_control","time_counter",tap,("u_input_capture","clk",0))
    link("u_clock_control","core_clk",0,("u_input_capture","queue_clk",0),("u_input","clk",0))
    parts["u_input_capture"].input_clock_loads = lambda: {("clk",0):(5,8), ("queue_clk",0):(40,12)}
    parts["u_input"].input_clock_loads = lambda: {("clk",0):(7,23)}
    pulse = parts["u_panel_pulse"]
    pulse.period_ticks = schedule.capture
    pulse.leading_ticks, pulse.hold_ticks = {}, {}
    if latched:
        link("u_input_capture","feedback_reset",0,("u_panel_pulse","feedback_reset",0))
        link("u_panel_pulse","held_reset",0,("u_input_capture","rst",0))
        stage("u_input_capture","register_to_output","feedback_reset",0,11)
        stage("u_input_capture","input_to_register","rst",0,150)
    for pin, out, first, width in (("kb_rows","rows_out",0,8), ("kb_cols","cols_out",8,8),
                                    ("controller","controller_out",16,10)):
        for i in range(width):
            bit = first+i
            link("u_panel_sample","sample",bit,("u_panel_pulse","sample",bit))
            link("u_panel_pulse","held",bit,("u_input_capture",pin,i))
            if latched:
                link("u_input_capture","feedback",bit,("u_panel_pulse","feedback",bit))
                stage("u_input_capture","register_to_output","feedback",bit,13+bit*24)
            link("u_input_capture",out,i,("u_input",pin,i))
            stage("u_panel_sample","register_to_output","sample",bit,7+bit*16)
            stage("u_input_capture","input_to_register",pin,i,5)
            stage("u_input_capture","register_to_output",out,i,20+i,"queue_clk")
            stage("u_input","input_to_register",pin,i,11)
            pulse.leading_ticks["held",bit] = 10
            pulse.hold_ticks["held",bit] = 10 + schedule.capture + 34
    physical = PhysicalNetlist("panel", Vec3(0,-60,0), {}, {}, {}, {}, tuple(nets), (),
                               routing_branch_y=-34, routing_trunk_y=-30, minimum_build_y=-60)
    access = {e.pos: ("south",) for n in nets for e in (n.source,*n.sinks)}
    routing = RoutingInterfaces(access, (), {}, (), -60)
    wiring = wire_shell(physical, routing, parts, maximum_y=319)
    return wiring, parts


def test_clock_coverage_follows_the_actual_producer_tap_and_receiver():
    from copy import deepcopy
    from dataclasses import replace
    wiring, parts = _panel()
    bridge, fifo = _reports()
    reports = {}
    for name in ("u_input_capture", "u_input"):
        domains = [dict(clock=dict(port=pin, index=index), registers=count, generated_clock=False,
                        min_clock_ticks=ticks, max_clock_ticks=ticks, synchronous_captures=1)
                   for (pin, index), (ticks, count) in parts[name].input_clock_loads().items()]
        reports[name] = dict(domains=domains, registers=sum(row["registers"] for row in domains),
                             complete=name == "u_input")
    reports["u_input_capture"]["mailboxes"] = bridge
    reports["u_input"]["input_fifo"] = fifo
    _apply_input_periods(reports, wiring.panel_schedule)
    _check_clock_coverage(wiring, reports)
    for source, bad in (("time_counter", "macro:u_clock_control[7]"), ("core_clk", "port:clk[0]")):
        timing = deepcopy(wiring.timing)
        next(row for row in timing["domains"] if row["pin"] == source)["source"] = bad
        with pytest.raises(ValueError, match="wrong physical clock source"):
            _check_clock_coverage(replace(wiring, timing=timing), reports)
    with pytest.raises(ValueError, match="receiver without register timing"):
        _check_clock_coverage(wiring, {"u_input_capture": reports["u_input_capture"]})
    bridge["controls_ok"] = False
    with pytest.raises(ValueError, match="unqualified crossing"):
        _check_clock_coverage(wiring, reports)


def test_every_button_arrives_together_across_both_legs_and_queue():
    wiring, parts = _panel()
    assert wiring.panel_schedule == InputSchedule(1)
    assert wiring.panel_report["overlap_margin_ticks"] == 10
    assert wiring.timing["registers"] == 43
    logic = SimpleNamespace(partitions=parts, shell=SimpleNamespace(wiring=wiring))
    interval = delivery_period(logic)
    groups = _across_shell(wiring, {k:v.timing for k,v in parts.items()})["domains"]
    assert len(groups) == 1 and groups[0]["direct_paths"] == 26
    assert groups[0]["minimum_period_ticks"] == interval
    states = _literal_states(wiring.iter_placements("panel"))
    nets = {n.bit:n for n in wiring.tile.physical.nets}
    def read(bit):
        net = nets[bit]
        return _literal_ticks(states, net.source.pos, net.sinks[0].pos)
    assert {read(a)+read(b)+d for a,b,d,_ in wiring.panel_lanes} == {
        wiring.panel_report["sample_to_capture_ticks"]}
    lanes = [(a,b,d,303) for a,b,d,_ in wiring.panel_lanes]
    with pytest.raises(ValueError, match="overlap"):
        check_panel(wiring.tile, lanes, wiring.panel_schedule)
    parts["u_input_capture"].input_ports["kb_rows"].reverse()
    with pytest.raises(ValueError, match="mismatched"):
        match_panel(wiring.tile,parts)
    parts["u_input"].input_ports["kb_cols"].reverse()
    with pytest.raises(ValueError,match="ordering"):
        delivery_period(logic)


def test_real_latch_return_wires_choose_a_safe_tap_and_check_again_at_emission():
    slow, _ = _panel(latched=True)
    assert slow.panel_report["feedback_setup_margin_ticks"] < 0
    bridge, fifo = _reports()
    schedule = choose_schedule(bridge,fifo,feedback=slow.panel_report["feedback_minimum_ticks"])
    wiring, parts = _panel(latched=True,tap=schedule.capture_bit)
    assert wiring.panel_report["feedback_lines"] == 27
    assert wiring.panel_report["feedback_setup_margin_ticks"] >= 0
    assert wiring.panel_report["feedback_hold_margin_ticks"] >= 0
    states = _literal_states(wiring.iter_placements("feedback"))
    wires = {n.bit:n for n in wiring.tile.physical.nets}
    bounds = []
    for bit,ack,lo,hi in wiring.panel_lanes.receipts:
        elapsed = sum(_literal_ticks(states,wires[key].source.pos,wires[key].sinks[0].pos) for key in (bit,ack))
        bounds.append(elapsed+hi+12)
    assert max(bounds) == wiring.panel_report["feedback_minimum_ticks"]
    parts["u_panel_pulse"].input_ports["feedback"].reverse()
    with pytest.raises(ValueError,match="latch receipt"):
        match_panel(wiring.tile,parts)
