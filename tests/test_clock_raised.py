"""All raised controller and counter arms retain their driven pulse sequences."""
from collections import Counter
from dataclasses import replace
from hashlib import sha256
import lzma

import pytest

from shamaos.hardware import clock_control as clock, counter_publication as pub, raw_counter as raw
from shamaos.hardware.clock import PROFILE_56
from shamaos.hardware.clock_raised import check_raised_step
from shamaos.hardware.memory import DUST
from shamaos.model import Vec3
from shamaos.size_floor import clock_size
from shamaos.system_build import clock_control_artifacts
from test_mchprs_runtime import run_case
from test_narrow_counter import mapped, _fixture
from tools.check_clock_height import controller_arrivals
from tools.check_counter_levels import paths
from tools.fold_clock_raised import payloads


@pytest.fixture(scope="module")
def clocks(mapped):
    sources = clock_control_artifacts(mapped)
    return tuple(clock.place_clock_control(mapped,sources,raw_period_ticks=PROFILE_56,
        tall_clock=True,return_clock=True,raised_clock=flag) for flag in (False,True))


@pytest.fixture(scope="module")
def arms():
    items = []
    templates = payloads(observe=lambda *row:items.append(row))
    for data,owner in zip(templates,(raw,clock),strict=True):
        encoded = owner.RAISED_TEMPLATE.read_bytes()
        assert sha256(encoded).hexdigest()==owner.RAISED_SHA and lzma.decompress(encoded)==data
    assert Counter(row[0] for row in items)==dict(turn=70,rail=30,reply=4,wrapper=7)
    return items


def test_generated_rows_bound_to_original_clock(arms):
    base,raised = clock.RETURN_TEMPLATE.read_bytes(),clock.RAISED_TEMPLATE.read_bytes()
    assert len(arms)==111
    assert check_raised_step(base,raised)==clock.TEMPLATE_SHA
    with pytest.raises(ValueError,match="unreviewed"):
        check_raised_step(base,raised+b"changed")


def test_every_route_and_both_control_interfaces(clocks):
    a,b = clocks
    assert a.bounds.size==Vec3(3920,342,1817) and b.bounds.size==Vec3(3332,342,1817)
    assert a.manifest()["literal_blocks"]==1929332 and b.manifest()["literal_blocks"]==1875756
    assert a.native_cell_counts()==b.native_cell_counts()
    assert len(b.routing_interfaces().access)==78
    prior,info = paths(a)
    current,inventory = paths(b)
    assert current==prior
    assert (inventory["drivers"],inventory["driven_contacts"],inventory["constant_inhibits"])==(660,1364,16)
    assert inventory["longest_dust_run"]==info["longest_dust_run"]==14
    assert inventory["positions"]<info["positions"]
    expected = controller_arrivals(a)
    assert len(expected)==14 and expected==controller_arrivals(b)
    proof = pub.publication(b)
    assert proof["registers"]==64 and proof["latency_ticks"]==14313 and proof["skew_ticks"]==0
    assert clock.check_clock_rate(a,56)==clock.check_clock_rate(b,56)
    left,right = (clock_size(tall_clock=True,return_clock=True,raised_clock=flag)["counts"]
                  for flag in (False,True))
    savings = [x-y for old,new in zip(left,right,strict=True) for x,y in zip(old,new,strict=True)]
    assert len(savings)==256 and (min(savings),max(savings))==(325,684)


def test_contact_displacements_and_west_stack_cutout(clocks):
    old,new = clocks
    a,b = (replace(item,stack_bay=True).translated(Vec3(-3275,0,-3717)) for item in clocks)
    for key,points in a.input_ports.items():
        delta = -588 if key in ("clk","power_switch","pause_switch","shutdown_ready","step_button") else 0
        assert b.input_ports[key]==tuple(p.offset(dx=delta) for p in points)
    for key,points in old.output_ports.items():
        if key!="time_counter":
            assert new.output_ports[key]==points
    bank = dict(b.children)["u_raw_counter"]
    assert len(b._counter_interfaces(bank).access)==69
    assert len(bank.metadata["raised_rows"]["role_flips"])==110
    from test_clock_return import test_exposed_clock_face_routes_both_stacks_and_registers
    test_exposed_clock_face_routes_both_stacks_and_registers(clocks)


def test_mixed_templates_and_unqualified_periods_rejected(mapped,clocks):
    original,raised = clocks
    maps = clock_control_artifacts(mapped)
    for opts in (dict(tall_clock=True),dict(tall_clock=True,return_clock=True,raw_period_ticks=58)):
        with pytest.raises(ValueError,match="raised"):
            clock.place_clock_control(mapped,maps,raised_clock=True,**opts)
    for item in (replace(original,raised_clock=True),replace(raised,raised_clock=False),
                 replace(raised,children=original.children),replace(raised,layout=original.layout)):
        with pytest.raises(ValueError):
            item.audit()
    with pytest.raises(ValueError):
        clock_size(tall_clock=True,raised_clock=True)


def _native_batch(batch):
    """Drive each extracted pair in its own actual diode direction."""
    blocks,drives,outputs,delays = [],{},{},[]
    for i,(kind,before,after) in enumerate(batch):
        z = 180 if kind=="reply" else 20+30*i
        first = next(state for _,state in before if state.name!=DUST.name)
        direction = 1 if dict(first.properties)["facing"]=="west" else -1
        for label,path,y in (("old",before,12),("new",after,112)):
            if direction<0:
                path = path[::-1]
            start,end = (1,-1) if label=="new" and kind=="turn" else (direction,direction)
            level = y+path[0][0][1]-min(p[1] for p,state in path)
            fixture,begin,finish = _fixture(path,start,end,level,z)
            blocks.extend(fixture)
            drives[label+str(i)] = begin
            outputs[label+str(i)] = finish
        delays.append(sum(int(dict(state.properties).get("delay",0)) for _,state in before))
    wave = [(False,8),(True,28),(False,28),(True,56),(False,56),(True,28),(False,120)]
    for short in (1,2,4,7,12,14):
        wave.extend([(True,short),(False,20)])
    wave.append((False,max(delays)+60))
    steps = [dict(ticks=n,drive=dict.fromkeys(drives,v)) for v,n in wave]
    result = run_case(blocks,drives,outputs,steps,capture_trace=True,initial_ticks=16)
    assert not result["has_pending_ticks_after_scenario"]
    for i,delay in enumerate(delays):
        trace = result["traces"]["old"+str(i)]
        assert len(trace)==sum(n for v,n in wave)
        assert trace==result["traces"]["new"+str(i)]
        expected = [False]*(delay-1)+[v for v,n in wave for _ in range(n)]
        assert trace[:delay+312]==expected[:delay+312]


def test_native_folded_pulses(arms):
    for kind in ("turn","rail","reply","wrapper"):
        group = [record for record in arms if record[0]==kind]
        stride = 1 if kind=="reply" else 6
        for start in range(0,len(group),stride):
            _native_batch(group[start:start+stride])
