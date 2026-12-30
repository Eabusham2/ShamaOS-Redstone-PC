"""Check the cold start, feedback, and exterior timing passes without creating a world."""
from dataclasses import dataclass
from types import SimpleNamespace

import pytest

from shamaos import clock_profile as cp
from shamaos import system_build as system
from shamaos.hardware.partition_placement import PlacementError
from shamaos.input_schedule import InputSchedule
from test_clock_profile import example
from test_input_schedule import _reports


def placed(ticks=47000):
    def component(minimum):
        report=dict(complete=True,hold_ok=True,registers=30,minimum_period_ticks=minimum,
                    minimum_clock_period_ticks=minimum,clock_period_ok=True)
        return SimpleNamespace(register_timing=lambda:report)
    return {n:component(ticks if n=="u_gpu" else 22000) for n,_ in system.PARTITION_SPECS}


def test_start_at_first_locally_possible_clock_and_keep_every_contact():
    bridge, fifo = _reports()
    parts = placed()
    connections = []
    def connect(schedule):
        connections.append(schedule)
        return "layout",150,130
    schedule,logic,_,_,plan = cp.connect_local_clock(bridge,fifo,parts,connect)
    assert schedule==InputSchedule(1,9)
    assert connections == [schedule] and logic=="layout"
    assert plan["initial"] == plan["requested"] == schedule.report()
    assert plan["earliest_taps"]["u_gpu"]==9
    assert plan["critical"]=="u_gpu"
    assert plan["local_ticks"]["u_cpu"]==22000
    assert plan["native_runtime_verified"] is False


def test_measured_starting_taps_still_have_to_meet_all_clock_limits():
    bridge,fifo = _reports()
    calls = []
    def connect(schedule):
        calls.append(schedule)
        return "board",500,1400
    result = cp.connect_local_clock(bridge,fifo,placed(),connect,seed=InputSchedule(3,8))
    assert calls == [InputSchedule(3,9),InputSchedule(4,9)]
    assert result[0]==calls[-1]
    assert result[-1]["seed"] == InputSchedule(3,8).report()
    with pytest.raises(ValueError,match="real counter"):
        cp.connect_local_clock(bridge,fifo,placed(),connect,seed=(4,9))


def test_feedback_and_delivery_raise_different_taps_without_a_search_loop():
    bridge,fifo=_reports()
    calls=[]
    def connect(s):
        calls.append(s)
        return "layout",80000 if len(calls)==1 else 1500,400 if len(calls)==1 else 180
    result=cp.connect_local_clock(bridge,fifo,placed(),connect)
    assert calls==[InputSchedule(1,9),InputSchedule(2,10)]
    assert result[0]==calls[-1] and len(result[-1]["connection_trials"])==2
    # Even if a later layout has shorter feedback, its period can never
    # drop below the slowest measured requirement from an earlier pass.
    assert result[-1]["local_ticks"]["input delivery"]==80000


def test_capture_miss_rebinds_the_producer_without_trying_a_slower_consumer():
    bridge,fifo = _reports()
    calls = []
    def connect(schedule):
        calls.append(schedule)
        if schedule.capture_bit == 1:
            raise cp.MailboxWindow(410)
        return object(), 720, 410
    result = cp.connect_local_clock(bridge,fifo,placed(),connect)
    assert calls == [InputSchedule(1,9), InputSchedule(2,9)]
    assert result[-1]["connection_trials"][0]["feedback_minimum_ticks"] == 410
    assert result[-1]["initial"] == calls[-1].report()
    def stuck(schedule):
        raise cp.MailboxWindow(schedule.capture)
    with pytest.raises(ValueError,match="would not change"):
        cp.connect_local_clock(bridge,fifo,placed(),stuck)


def test_no_local_period_or_missing_hold_proof_cannot_be_overridden_by_the_lever():
    bridge,fifo=_reports()
    with pytest.raises(ValueError,match="cannot settle"):
        cp.first_local_schedule(bridge,fifo,{"u_gpu":InputSchedule(15).queue+1})
    with pytest.raises(ValueError,match="inventory"):
        cp.local_clock_limits({})
    for key,val in (("registers",0),("minimum_clock_period_ticks",None),("hold_ok",False),("hold_ok",None),
                    ("clock_period_ok",False),("complete",False)):
        parts=placed()
        parts["u_cpu"].register_timing()[key]=val
        with pytest.raises(ValueError,match="local"):
            cp.local_clock_limits(parts)


def test_retry_a_failed_inner_route_once_then_try_intermediate_taps():
    bridge,fifo=_reports()
    calls=[]
    def connect(plan):
        calls.append(plan)
        if plan.core_bit!=17:
            raise PlacementError("timing rejected")
        return object(),650,130
    answer=cp.connect_local_clock(bridge,fifo,placed(),connect)
    assert calls==[InputSchedule(1,9),InputSchedule(1,17)]
    assert answer[-1]["connection_trials"][0]["rejected"]=="timing rejected"
    with pytest.raises(PlacementError):
        cp.connect_local_clock(bridge,fifo,placed(),lambda s:(_ for _ in ()).throw(PlacementError("reject")))


def test_first_fast_local_tap_rejected_by_storage_cannot_be_published():
    failed=example(9)
    report=failed[2]
    report["local_clock_plan"]=dict(initial=InputSchedule(3,9).report())
    report["static_violations"]=["memory-vram"]
    del report["clock_profile"]
    attempted=[]
    def try_clock(s):
        attempted.append(s)
        option=example(s.core_bit)
        if s.core_bit==10:
            option[2]["clock_profile"]["normal_period_ticks"]-=1
        if s.core_bit==11:
            option[2]["static_violations"]=["display-latches"]
        return option
    chosen=cp.select_routed_profile(failed,try_clock)
    assert [s.core_bit for s in attempted]==[10,11,12]
    assert all(s.capture_bit==3 for s in attempted)
    assert chosen[0]==12 and not chosen[2]["static_violations"]
    history=chosen[2]["clock_profile"]["trials"]
    assert [v["core_bit"] for v in history]==[9,10,11,12]
    assert all("rejected" in row for row in history[:-1])
    assert report["static_violations"]==["memory-vram"]

    def reject(s):
        raise ValueError("could not hold")
    assert cp.select_routed_profile(failed,reject) is failed
    assert report["static_violations"]==["memory-vram"]
    assert len(report["clock_search_failures"])==9


def test_wire_refit_uses_emitted_paths_and_keeps_a_timing_fallback(monkeypatch):
    from shamaos import machine_timing
    from test_cross_row_routes import _bus
    from test_fabric_routes import _check_emission
    from test_wall_routes import _check_isolation

    @dataclass
    class Shell:
        wiring: object
        routing: object
        source: dict
        maximum_y: int = 319
    @dataclass
    class Tiny:
        shell: Shell

    plain,_,routing=_bus(12,reverse=True,clock=True,pitch=3)
    original=Tiny(Shell(plain,routing,{}))
    tried=[]
    def qualify(item):
        route=item.shell.wiring
        _check_emission(route.routes)
        _check_isolation(route.routes,())
        tried.append(route)
        return []
    monkeypatch.setattr(machine_timing,"qualify_interconnect",qualify)
    better=cp.restore_compact_routes(original)
    assert better is not original and better.shell.wiring in tried
    proof=better.shell.source["clock_wire_refit"]
    assert proof["wire_chunks"]<proof["prior_chunks"]
    assert proof["wire_placements"]<proof["prior_placements"]
    assert better.shell.wiring.timing==plain.timing
    assert len(list(better.shell.wiring.iter_placements("test")))==proof["wire_placements"]
    def fail(item):
        raise ValueError("hold")
    monkeypatch.setattr(machine_timing,"qualify_interconnect",fail)
    assert cp.restore_compact_routes(original) is original
    assert original.shell.source["clock_wire_refit"]["rejected"]


@pytest.mark.parametrize("wrong", ["minimum", "critical", "high"])
def test_tap_cannot_understate_the_slowest_path_or_change_pulse_width(wrong):
    baseline = example(12)
    profile = baseline[2]["clock_profile"]
    if wrong == "minimum":
        # Even mutually consistent margins must reflect the routed maximum.
        profile["minimum_period_ticks"] -= 1
        profile["turbo_margin_ticks"] += 1
        profile["normal_margin_ticks"] += 1
    elif wrong == "critical":
        profile["critical"] = "u_cpu"
    else:
        profile["high_ticks"] -= 1
    with pytest.raises(ValueError, match="unsafe"):
        cp.select_routed_profile(baseline, lambda s: pytest.fail("untrusted baseline"))
