"""The 64-tick hardware option keeps all original clock and timer contacts."""
from dataclasses import replace

import pytest

from shamaos.hardware import clock_control as clock, raw_counter as raw
from shamaos.hardware import clock as oscillator
from shamaos.hardware.memory import repeater
from shamaos.model import Vec3
from shamaos.system_build import clock_control_artifacts
from test_narrow_counter import mapped


def test_oscillator_default_and_fast_setting_preserve_ports_and_drain_timers():
    origin = Vec3(-52, -60, 8)
    reference = list(oscillator.iter_clock(origin))
    assert reference==list(oscillator.iter_clock(origin,raw_period_ticks=70))
    quick = list(oscillator.iter_clock(origin,raw_period_ticks=64))
    changes = [(a,b) for a,b in zip(reference,quick,strict=True) if a!=b]
    (old,new), = changes
    assert old.pos==new.pos==origin.offset(31,1,12)
    assert old.block==repeater("west",delay=4) and new.block==repeater("west",delay=1)
    assert len({b.pos for b in quick})==1485
    for unsupported in (60,62,66,68,72,64.0,True,None):
        with pytest.raises(ValueError,match="raw clock"):
            list(oscillator.iter_clock(origin,raw_period_ticks=unsupported))


def test_fast_receiver_changes_only_dedicated_clock_positions(mapped):
    maps = clock_control_artifacts(mapped)
    slow = clock.place_clock_control(mapped,maps,tall_clock=True)
    fast = clock.place_clock_control(mapped,maps,tall_clock=True,raw_period_ticks=64)
    assert slow.raw_period_ticks==70 and fast.raw_period_ticks==64
    assert slow.bounds==fast.bounds and slow.input_ports==fast.input_ports and slow.output_ports==fast.output_ports
    assert slow.native_cell_counts()==fast.native_cell_counts()
    assert slow.layout==fast.layout
    a,b = dict(slow.children),dict(fast.children)
    assert a["u_raw_counter"].layout==b["u_raw_counter"].layout==raw.TALL_TEMPLATE.read_bytes()
    assert a["u_counter_release"].native_geometry_fingerprint()==b["u_counter_release"].native_geometry_fingerprint()
    assert a["u_step"].native_geometry_fingerprint()==b["u_step"].native_geometry_fingerprint()
    point,old,new = b["u_startup"].mode_repeater()
    assert point==Vec3(4892,-45,4821)
    assert old==repeater("south") and new==repeater("south",delay=3)
    cells = lambda part:{p.pos:p.block for p in part.iter_placements()}
    before,after = cells(a["u_startup"]),cells(b["u_startup"])
    assert before.keys()==after.keys()
    request_receipt = b["u_startup"].handshake_repeaters()
    assert len(request_receipt)==5
    assert {(p,v,after[p]) for p,v in before.items() if after[p]!=v}=={(point,old,new),*request_receipt}
    for group in (request_receipt[:2],request_receipt[2:]):
        assert sum(int(dict(new.properties)["delay"])-int(dict(old.properties).get("delay",0))
                   for _,old,new in group)==8
    for item,period in ((slow,70),(fast,64),(fast.translated(Vec3(-3275,0,-3717)),64)):
        data = clock.check_clock_rate(item,period)
        assert data["half_period_ticks"]==period//2
        doc = item.manifest()
        assert doc["reset_interface"]["raw_period_rt"]==period
        assert doc["partitions"]["u_raw_counter"]["native_timing"]["raw_period_redstone_ticks"]==period
        assert not data["complete_machine_runtime_verified"]
    assert fast.resource_counts()["literal_blocks"]==slow.resource_counts()["literal_blocks"]==1_936_404
    with pytest.raises(ValueError,match="differs"):
        replace(slow,raw_period_ticks=64).audit()
    with pytest.raises(ValueError,match="differ"):
        clock.check_clock_rate(fast,70)
    with pytest.raises(ValueError,match="tall"):
        clock.place_clock_control(mapped,maps,narrow_clock=True,raw_period_ticks=64)
    with pytest.raises(ValueError,match="raw clock"):
        clock.place_clock_control(mapped,maps,tall_clock=True,raw_period_ticks=62)


def test_unreviewed_ring_setting_is_rejected(mapped,monkeypatch):
    control = clock.place_clock_control(mapped,clock_control_artifacts(mapped),tall_clock=True,raw_period_ticks=64)
    original = oscillator.iter_clock
    monkeypatch.setattr(oscillator,"iter_clock",lambda origin,**kw: original(origin))
    with pytest.raises(ValueError,match="oscillator changed"):
        clock.check_clock_rate(control,64)


def test_native_64_tick_oscillator_preserves_every_shutdown_phase():
    from itertools import groupby
    from test_mchprs_runtime import run_case

    origin = Vec3(64,32,96)
    ports = oscillator.clock_ports(origin)
    blocks = list(oscillator.iter_clock(origin,raw_period_ticks=64))
    for phase in range(64):
        lead = 350+phase
        report = run_case(blocks,{"enable":ports.enable,"hold":ports.hold},
            {"clock":ports.clock},[
                dict(ticks=lead,expect={"clock":False},continuous=True),
                dict(ticks=lead,drive={"enable":True}),
                dict(ticks=128,drive={"hold":True}),
                dict(ticks=320,drive={"enable":False}),
                dict(ticks=450,drive={"hold":False},expect={"clock":False}),
                dict(ticks=64,expect={"clock":False},continuous=True),
            ],capture_trace=True,initial_ticks=0)
        assert not report["has_pending_ticks_after_scenario"]
        signal = report["traces"]["clock"]
        pulses = [(level,len(list(run))) for level,run in groupby(signal)]
        assert not pulses[0][0] and not pulses[-1][0]
        assert signal.index(True)+1-lead==151
        assert all(width==32 for _,width in pulses[1:-1])
        assert sum(signal[2*lead+128:2*lead+448])==160
