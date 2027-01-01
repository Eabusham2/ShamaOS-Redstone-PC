"""The 56-tick source is qualified only with the tall return wiring."""
from dataclasses import replace
from hashlib import sha256
from itertools import groupby
import lzma

import pytest

from shamaos.hardware import clock,clock_control as control,counter_publication,raw_counter as raw
from shamaos.hardware.memory import DUST,repeater
from shamaos.model import Vec3
from shamaos.size_floor import _stored_clock
from shamaos.system_build import clock_control_artifacts
from test_mchprs_runtime import run_case
from test_narrow_counter import mapped
from tools.check_clock_height import controller_arrivals
from tools.fold_counter_56 import payload,verify_paths,verify_release


@pytest.fixture(scope="module")
def clocks(mapped):
    maps = clock_control_artifacts(mapped)
    return tuple(control.place_clock_control(mapped,maps,tall_clock=True,return_clock=True,raw_period_ticks=t)
                 for t in (58,56))


def test_qualified_56_feedback_and_reproducible_data():
    origin = Vec3(64,32,96)
    before,after = (list(clock.iter_clock(origin,raw_period_ticks=t)) for t in (58,56))
    (a,b), = ((a,b) for a,b in zip(before,after,strict=True) if a!=b)
    assert a.pos==b.pos==origin.offset(32,1,5)
    assert a.block==repeater("south",delay=4) and b.block==repeater("south",delay=3)
    assert len({p.pos for p in after})==1485
    stored = raw.TALL_56_TEMPLATE.read_bytes()
    assert sha256(stored).hexdigest()==raw.TALL_56_SHA and lzma.decompress(stored)==payload()
    for unsupported in (54,55,56.0,57,58.0,59,60,62):
        with pytest.raises(ValueError,match="raw clock"):
            list(clock.iter_clock(origin,raw_period_ticks=unsupported))


def test_controller_route_delays_and_original_footprint(clocks):
    a,b = clocks
    assert a.input_ports==b.input_ports and a.output_ports==b.output_ports and a.bounds==b.bounds
    assert a.layout==b.layout==control.RETURN_TEMPLATE.read_bytes()
    assert a.native_cell_counts()==b.native_cell_counts()
    assert a.manifest()["literal_blocks"]==b.manifest()["literal_blocks"]==1929332
    assert _stored_clock(a.layout,dict(a.children)["u_raw_counter"].layout)==_stored_clock(
        b.layout,dict(b.children)["u_raw_counter"].layout)
    paths = verify_paths(a,b)
    assert paths["retimed_contacts"]==13 and paths["driven_contacts"]==1364
    assert paths["driver_arrivals_sha256"]=="eafef7e00dfb75273b2291da11ab6b58573e6ef45d4bf7a2335cf715fd2e267e"
    assert verify_release(a,b)==dict(driven_contacts=36,shortened_data_contacts=3)
    before = controller_arrivals(a)
    assert len(before)==14 and controller_arrivals(b)==before
    proof = counter_publication.publication(b)
    assert proof["registers"]==64 and proof["latency_ticks"]==14313 and proof["skew_ticks"]==0


def test_only_data_paths_change_in_release_and_private_clocks_in_startup(clocks):
    a,b = clocks
    old,new = dict(a.children),dict(b.children)
    assert old["u_step"].native_geometry_fingerprint()==new["u_step"].native_geometry_fingerprint()
    def states(item):
        return {block.pos:block.block for block in item.iter_placements()}
    x,y = (states(c["u_counter_release"]) for c in (old,new))
    assert x.keys()==y.keys()
    changed = [(state,y[p]) for p,state in x.items() if state!=y[p]]
    assert len(changed)==88
    assert sum(s.name=="minecraft:repeater" and t==DUST for s,t in changed)==52
    assert sum(s==DUST and t.name=="minecraft:repeater" for s,t in changed)==36
    assert new["u_counter_release"].native_geometry_fingerprint()==raw.RELEASE_56_SHA
    before,after = (c["u_startup"].manifest()["startup_handshake_delay"] for c in (old,new))
    assert (before["request_extra_ticks"],before["receipt_extra_ticks"])==(22,30)
    assert (after["request_extra_ticks"],after["receipt_extra_ticks"])==(24,34)
    moved = replace(b,stack_bay=True).translated(Vec3(-3275,0,-3717))
    proof = control.check_clock_rate(b,56)
    assert proof==control.check_clock_rate(moved,56)
    assert proof["half_period_ticks"]==28 and not proof["complete_machine_runtime_verified"]


def test_56_rejects_an_unmatched_controller(mapped,clocks):
    a,b = clocks
    for kwargs in ({},{"tall_clock":True},{"narrow_clock":True}):
        with pytest.raises(ValueError):
            control.place_clock_control(mapped,clock_control_artifacts(mapped),raw_period_ticks=56,**kwargs)
    for name in ("u_counter_release","u_startup","u_raw_counter"):
        children = dict(b.children)
        children[name] = dict(a.children)[name]
        with pytest.raises(ValueError):
            replace(b,children=tuple(children.items())).audit()
    with pytest.raises(ValueError):
        replace(dict(b.children)["u_raw_counter"],layout=raw.TALL_58_TEMPLATE.read_bytes()).audit()


def test_native_56_phases_and_hold():
    origin = Vec3(64,32,96)
    ports = clock.clock_ports(origin)
    blocks = list(clock.iter_clock(origin,raw_period_ticks=56))
    for phase in range(56):
        lead = 350+phase
        report = run_case(blocks,{"enable":ports.enable,"hold":ports.hold},{"clock":ports.clock},[
            dict(ticks=lead,expect={"clock":False},continuous=True),
            dict(ticks=lead,drive={"enable":True}),
            dict(ticks=112,drive={"hold":True}),
            dict(ticks=280,drive={"enable":False}),
            dict(ticks=450,drive={"hold":False},expect={"clock":False}),
            dict(ticks=56,expect={"clock":False},continuous=True),
        ],capture_trace=True,initial_ticks=0)
        assert not report["has_pending_ticks_after_scenario"]
        wave = report["traces"]["clock"]
        pulses = [(level,len(list(run))) for level,run in groupby(wave)]
        assert wave.index(True)+1-lead==143 and not pulses[0][0] and not pulses[-1][0]
        assert all(width==28 for _,width in pulses[1:-1])
        assert sum(wave[2*lead+112:2*lead+392])==140
