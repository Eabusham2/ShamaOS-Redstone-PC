"""Optional 58-tick physical clock with all original controls and timestamps."""
from dataclasses import replace
from hashlib import sha256
from itertools import groupby
import lzma

import pytest

from shamaos.hardware import clock, clock_control as control, counter_publication as pub, raw_counter as raw
from shamaos.hardware.memory import repeater
from shamaos.hardware.shell_clock import _check_step_source
from shamaos.model import Vec3
from shamaos.system_build import clock_control_artifacts
from test_mchprs_runtime import run_case
from test_narrow_counter import mapped
from tools.check_clock_rate_58 import register_receipt
from tools.fold_counter_58 import payload, verify_paths


def test_ten_repeater_payload_is_reproducible():
    stored = raw.TALL_58_TEMPLATE.read_bytes()
    assert sha256(stored).hexdigest()==raw.TALL_58_SHA
    assert lzma.decompress(stored)==payload()


def test_exact_rate_and_feedback_gate():
    origin = Vec3(-52,-60,8)
    def placed(rate):
        return list(clock.iter_clock(origin,raw_period_ticks=rate))
    before,after = placed(64),placed(58)
    (a,b), = ((a,b) for a,b in zip(before,after,strict=True) if a!=b)
    assert len({p.pos for p in after})==1485
    assert a.pos==b.pos==origin.offset(32,1,7)
    assert a.block==repeater("south",delay=4) and b.block==repeater("south")
    assert list(clock.iter_clock(origin))==placed(70)
    for unsupported in (54,55,56.0,57,58.0,59,60,62):
        with pytest.raises(ValueError,match="raw clock"):
            placed(unsupported)


def test_only_seven_counter_receivers_retimed(mapped):
    maps = clock_control_artifacts(mapped)
    a,b = (control.place_clock_control(mapped,maps,tall_clock=True,raw_period_ticks=t) for t in (64,58))
    assert a.input_ports==b.input_ports and a.output_ports==b.output_ports
    assert a.native_cell_counts()==b.native_cell_counts() and a.layout==b.layout and a.bounds==b.bounds
    assert a.resource_counts()["literal_blocks"]==b.resource_counts()["literal_blocks"]==1936404
    paths = verify_paths(a,b)
    assert paths["driven_contacts"]-paths["retimed_contacts"]==1357
    proof = pub.publication(b)
    assert proof["layout"]==raw.TALL_58_SHA
    assert (proof["registers"],proof["latency_ticks"],proof["skew_ticks"])==(64,14313,0)
    _check_step_source(b)
    fast = dict(b.children)
    counter = fast["u_raw_counter"]
    assert counter.layout==raw.TALL_58_TEMPLATE.read_bytes()
    for name in ("u_counter_release","u_step"):
        assert fast[name].native_geometry_fingerprint()==dict(a.children)[name].native_geometry_fingerprint()
    with pytest.raises(ValueError):
        replace(counter,layout=raw.TALL_TEMPLATE.read_bytes()).audit()
    with pytest.raises(ValueError):
        replace(a,raw_period_ticks=58).audit()
    with pytest.raises(ValueError,match="tall"):
        control.place_clock_control(mapped,maps,narrow_clock=True,raw_period_ticks=58)


def test_receiver_delay_uses_private_wires_and_survives_both_bays(mapped):
    maps = clock_control_artifacts(mapped)
    reference = control.place_clock_control(mapped,maps,tall_clock=True)
    candidate = control.place_clock_control(mapped,maps,tall_clock=True,raw_period_ticks=58)
    startup = dict(candidate.children)["u_startup"]
    manifest = startup.manifest()["startup_handshake_delay"]
    assert (manifest["request_extra_ticks"],manifest["receipt_extra_ticks"])==(22,30)
    def states(part):
        return {v.pos:v.block for v in part.iter_placements()}
    before = states(dict(reference.children)["u_startup"])
    after = states(startup)
    expected = (startup.mode_repeater(), *startup.handshake_repeaters())
    assert before.keys()==after.keys()
    assert {(p,v,after[p]) for p,v in before.items() if after[p]!=v}==set(expected)
    def delay(b):
        return int(dict(b.properties).get("delay","0"))
    assert sum(delay(new)-delay(old) for _,old,new in expected)==54
    receipt = control.check_clock_rate(candidate,58)
    assert receipt["half_period_ticks"]==29 and not receipt["complete_machine_runtime_verified"]
    for east in (True,False):
        moved = replace(candidate,stack_bay=True,east_stack_bay=east).translated(Vec3(-3275,0,-3717))
        assert control.check_clock_rate(moved,58)==receipt
    with pytest.raises(ValueError,match="differ"):
        control.check_clock_rate(candidate,64)


def test_native_58_shutdown_and_start_edge_at_all_phases():
    origin = Vec3(64,32,96)
    ports = clock.clock_ports(origin)
    blocks = list(clock.iter_clock(origin,raw_period_ticks=58))
    for phase in range(58):
        lead = 350+phase
        report = run_case(blocks,{"enable":ports.enable,"hold":ports.hold},{"clock":ports.clock},[
            dict(ticks=lead,expect={"clock":False},continuous=True),
            dict(ticks=lead,drive={"enable":True}),
            dict(ticks=116,drive={"hold":True}),
            dict(ticks=290,drive={"enable":False}),
            dict(ticks=450,drive={"hold":False},expect={"clock":False}),
            dict(ticks=58,expect={"clock":False},continuous=True),
        ],capture_trace=True,initial_ticks=0)
        assert not report["has_pending_ticks_after_scenario"]
        signal = report["traces"]["clock"]
        pulses = [(level,len(list(run))) for level,run in groupby(signal)]
        assert not pulses[0][0] and not pulses[-1][0]
        assert signal.index(True)+1-lead==145
        assert all(width==29 for _,width in pulses[1:-1])
        assert sum(signal[2*lead+116:2*lead+406])==145


def test_native_receipt_rejects_early_capture_even_if_output_is_correct():
    def high(start,end):
        return [start<=t<end for t in range(120)]
    traces = {"ff_C":high(30,59),"ff_D":high(22,100),"ff_Q":high(37,120)}
    assert register_receipt(traces,"ff")==dict(captures=1,minimum_setup=8,minimum_hold=70,minimum_phase=29)
    with pytest.raises(ValueError,match="setup 7"):
        register_receipt(dict(traces,ff_D=high(23,100)),"ff")
    with pytest.raises(ValueError,match="hold 1"):
        register_receipt(dict(traces,ff_D=high(22,31)),"ff")
    with pytest.raises(ValueError,match="phase 11"):
        register_receipt(dict(traces,ff_C=high(30,41)),"ff")
    with pytest.raises(ValueError,match="unsafe capture"):
        register_receipt(dict(traces,ff_Q=high(38,120)),"ff")
