"""Drive adjacent long rails and verify every delay from their emitted blocks."""
from dataclasses import replace
from itertools import chain

import pytest

from shamaos.hardware import data_runs
from shamaos.hardware.external_router import ExternalNet
from shamaos.hardware.fabric_routes import plan_fabric_routes
from shamaos.hardware.partition_placement import _literal_states
from shamaos.hardware.route_timing import delay_reader
from shamaos.hardware.shell_reflow import retune_shell
from shamaos.hardware.shell_clock import fixed_wires
from shamaos.model import Vec3
from test_fabric_routes import _check_emission, _literal_ticks
from test_mchprs_runtime import run_case
from test_shell_reflow import _rack, _shell


def _data(wiring):
    # The shell fixture has anonymous contacts. Bind the regular data
    # contacts to processor owners and leave the clock source untouched.
    def label(e):
        return replace(e,name=e.name.replace("macro:data[","macro:u_cpu["))
    nets = tuple(replace(n,source=label(n.source),sinks=tuple(map(label,n.sinks)))
                 for n in wiring.tile.physical.nets)
    physical = replace(wiring.tile.physical,nets=nets)
    return replace(wiring,tile=replace(wiring.tile,physical=physical))


def _check(old,new):
    assert new is not old
    _check_emission(new.routes)
    states = _literal_states(new.iter_placements("test"))
    prior = _literal_states(old.iter_placements("test"))
    assert states.keys()==prior.keys()
    assert states==_literal_states(new.tile.iter_placements())
    def repeaters(row):
        return sum(s.name=="minecraft:repeater" for s in row.values())
    report = new.resources["data_runs"]
    assert repeaters(prior)-repeaters(states)==report["repeaters_removed"]>0
    assert old.timing==new.timing and old.tile.overrides==new.tile.overrides
    a,b = delay_reader(old.tile),delay_reader(new.tile)
    gains = []
    for i,n in enumerate(new.tile.physical.nets):
        for x,y in zip(a(n),b(n),strict=True):
            assert x.ticks>=y.ticks==_literal_ticks(states,y.source.pos,y.sink.pos)
            if i in fixed_wires(old):
                assert x==y
            gains.append(x.ticks-y.ticks)
    assert sum(g>0 for g in gains)==report["shorter_paths"]
    assert sum(gains)==report["summed_path_ticks_saved"]


@pytest.mark.parametrize("pitch,clock",[(2,False),(3,False),(2,True)])
def test_trunk_and_both_branches_keep_all_controls_and_taps(pitch,clock):
    base,links = _rack(layers=4,pitch=pitch,clocks=clock)
    old = _data(retune_shell(base,links))
    new = data_runs.accelerate(old)
    _check(old,new)
    assert data_runs.accelerate(new) is new
    with pytest.raises(ValueError,match="unmatched"):
        list(replace(new,routes=replace(new.routes,long_lines=frozenset())).iter_placements("bad"))


def test_bidirectional_fanout_lengths_and_skew():
    # Deliberately land on the periodic phase, just after it and just
    # before it on both sides. Include long branches and short endpoints.
    taps = tuple(Vec3(i,8,210) for i in (-296,-151,-91,-45,60,91,161,227,321))
    wire = ExternalNet("shell-bit-1",Vec3(0,8,20),taps)
    old = _data(_shell(plan_fabric_routes([wire],branch_y=36,trunk_y=40)))
    _check(old,data_runs.accelerate(old))


def test_adjacent_alternating_edges_match_the_predicted_redstone_ticks():
    base,links = _rack(layers=4,pitch=2)
    new = data_runs.accelerate(_data(retune_shell(base,links)))
    nets = new.routes.nets
    paths = tuple(new.routes.iter_delays())
    run = max(d.ticks for d in paths)+9
    steps = [dict(ticks=run,drive={n.name:bool(mask & (1<<i)) for i,n in enumerate(nets)})
             for mask in (0xaaaaaa,0x555555,0x000000,0xffffff,0x801003,0)]
    drivers = {n.name:n.source.offset(dz=-2) for n in nets}
    outputs = {n.name:n.sinks[0] for n in nets}
    result = run_case(chain(links.obstacles,new.iter_placements("short")),
                      drivers,outputs,steps,capture_trace=True)
    assert not result["has_pending_ticks_after_scenario"]
    for d in paths:
        expected = [False]*(d.ticks-1)+[s["drive"][d.name] for s in steps for _ in range(s["ticks"])]
        assert result["traces"][d.name]==expected[:len(steps)*run]


def test_shorter_runs_survive_translation_and_fall_back_on_hold_failure(monkeypatch):
    from shamaos import machine_timing
    from shamaos.bounded_system import BoundedShell, BoundedSystemLogic
    from shamaos.system_compaction import _shift_logic
    base,links = _rack(layers=3,pitch=2,clocks=True)
    wired = _data(retune_shell(base,links))
    circuit = BoundedShell(wired.tile.physical,links,{"height_buses":"parallel-rows"},319,None,wired)
    initial = BoundedSystemLogic(circuit,())
    def safe(logic):
        return [dict(clock_bit=1,minimum_period_ticks=500 if logic is initial else 471,
                     minimum_hold_margin_ticks=13)]
    monkeypatch.setattr(machine_timing,"qualify_interconnect",safe)
    candidate = data_runs.fit_data_runs(initial)
    assert candidate.shell.source["data_runs"]["after_ticks"]==471
    assert "data_runs" not in initial.shell.source
    delta = Vec3(-1203,0,509)
    translated = _shift_logic(candidate,delta).shell.wiring
    assert translated.resources["data_runs"]==candidate.shell.wiring.resources["data_runs"]
    states = _literal_states(candidate.shell.wiring.iter_placements("shell"))
    assert _literal_states(translated.iter_placements("shell"))=={
        p.offset(delta.x,0,delta.z):v for p,v in states.items()}
    before = delay_reader(candidate.shell.wiring.tile)
    after = delay_reader(translated.tile)
    for a,b in zip(candidate.shell.physical.nets,translated.tile.physical.nets,strict=True):
        assert [r.ticks for r in before(a)]==[r.ticks for r in after(b)]
    def held(logic):
        if logic is initial:
            return safe(logic)
        raise ValueError("hold window")
    monkeypatch.setattr(machine_timing,"qualify_interconnect",held)
    assert data_runs.fit_data_runs(initial) is initial


def test_setup_recovery_reconnects_the_pinned_geometry_and_keeps_all_guards(monkeypatch):
    from shamaos import clock_profile, machine_build, machine_timing
    from shamaos.bounded_system import BoundedShell, BoundedSystemLogic
    from shamaos.hardware.partition_placement import PlacementError
    base,links = _rack()
    old = _data(base)
    shell = BoundedShell(old.tile.physical,links,dict(height_buses="parallel-rows",layout="dense"),
                         319,None,old)
    initial = BoundedSystemLogic(shell,())
    def qualify(logic):
        if logic is initial:
            raise ValueError("setup too late")
        return [dict(clock_bit=1,period_ticks=500,setup_ok=True,minimum_period_ticks=475,
                     minimum_hold_margin_ticks=17)]
    monkeypatch.setattr(machine_timing,"qualify_interconnect",qualify)
    def reroute(logic,*,layered):
        assert layered and logic is initial
        source = dict(logic.shell.source,clock_wire_refit=dict(selected="routed-reflow"))
        return replace(logic,shell=replace(shell,source=source,wiring=retune_shell(old,links)))
    monkeypatch.setattr(clock_profile,"restore_compact_routes",reroute)
    retry = machine_build._retry_shorter_routes
    result = retry([initial],[],native_search=True,qualify=qualify)
    assert result.shell.source["layout"]=="dense-reflow"
    assert result.shell.wiring.resources["data_runs"]["repeaters_removed"]>0
    assert result.shell.wiring.tile.physical==old.tile.physical
    assert retry([initial],[initial],native_search=True,qualify=qualify) is None
    assert retry([initial],[],native_search=False,qualify=qualify) is None
    with pytest.raises(PlacementError,match="interface timing"):
        retry([initial],[],native_search=True,qualify=lambda _:qualify(initial))


def test_setup_only_retry_needs_the_programmed_route_and_full_hold_checks(monkeypatch):
    from shamaos import machine_timing
    from shamaos.bounded_system import BoundedShell, BoundedSystemLogic
    base,links = _rack(layers=3,pitch=2,clocks=True)
    wired = _data(retune_shell(base,links))
    shell = BoundedShell(wired.tile.physical,links,{"height_buses":"central-rows"},319,None,wired)
    initial = BoundedSystemLogic(shell,())
    original = dict(clock_bit=9,period_ticks=500,minimum_period_ticks=513,
                    minimum_hold_margin_ticks=12,hold_ok=True,setup_ok=False)
    violations = ["shell-bit-9"]
    def measure(logic):
        assert logic is initial
        return dict(direct_register_handoffs=dict(domains=[]),
                    combinational_handoffs=dict(domains=[original]),static_violations=violations),{}
    def qualified(logic):
        assert logic is not initial
        assert logic.shell.wiring.routes.long_lines
        return [dict(original,setup_ok=True,minimum_period_ticks=473)]
    monkeypatch.setattr(machine_timing,"interconnect_timing",measure)
    monkeypatch.setattr(machine_timing,"qualify_interconnect",qualified)
    def trial():
        return data_runs.fit_data_runs(initial,allow_setup_repair=True)
    repaired = trial()
    assert repaired.shell.source["data_runs"]["after_ticks"]==473
    assert not initial.shell.wiring.routes.long_lines
    violations.append("u_input")
    assert trial() is initial
    violations.pop()
    original["hold_ok"] = False
    assert trial() is initial
    original["hold_ok"] = True
    def delayed(logic):
        raise ValueError("the final clock period still fails")
    monkeypatch.setattr(machine_timing,"qualify_interconnect",delayed)
    assert trial() is initial
