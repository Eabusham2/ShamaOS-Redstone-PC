"""The fast ring is an alternative physical design with identical control semantics."""
from dataclasses import replace
from types import SimpleNamespace as NS

import pytest

from shamaos import clock_profile, system_build
from shamaos.hardware.clock import iter_clock
from shamaos.hardware.interfaces import RoutingInterfaces
from shamaos.hardware.panel_timing import match_panel
from shamaos.input_schedule import InputSchedule, choose_schedule
from shamaos.model import Vec3
from test_clock_choices import placed
from test_input_schedule import _reports, _panel


def test_raw_capture_deadline_selects_a_real_edge_and_rejects_stale_seeds():
    controls,fifo = _reports()
    ordinary = choose_schedule(controls,fifo)
    fast = choose_schedule(controls,fifo,raw_period_ticks=64)
    assert ordinary.capture_bit==1 and ordinary.capture==280
    assert fast.capture_bit==2 and fast.capture==512
    parts = placed(ticks=32760)
    parts["u_clock_control"].raw_period_ticks = 64
    calls = []
    def bind(s):
        calls.append(s)
        return None,1000,1997
    seed = InputSchedule(4,8,64)
    with pytest.raises(ValueError,match="oscillator"):
        clock_profile.connect_local_clock(controls,fifo,parts,bind,seed=InputSchedule(4,8))
    assert not calls
    schedule,_,_,_,plan = clock_profile.connect_local_clock(controls,fifo,parts,bind,seed=seed)
    assert calls==[seed] and schedule==seed
    assert schedule.queue==32768 and schedule.capture==2048
    assert InputSchedule.from_report(plan["initial"])==seed
    assert plan["initial"]["normal_period_ticks"]==65536
    for wrong in (True,0,62,63,65,66,64.0,None):
        with pytest.raises(ValueError,match="raw clock"):
            replace(seed,raw_period_ticks=wrong)


def test_latch_receipts_belong_to_the_actual_rate():
    old,parts = _panel(latched=True,tap=4)
    parts["u_clock_control"].raw_period_ticks = 64
    with pytest.raises(ValueError,match="pulse bank"):
        match_panel(old.tile,parts)
    parts["u_panel_pulse"].period_ticks = InputSchedule(4,17,64).capture
    _,schedule,report = match_panel(old.tile,parts)
    assert schedule.raw_period_ticks==64
    assert report["capture_period_ticks"]==2048
    assert report["feedback_setup_margin_ticks"]==2048-report["feedback_minimum_ticks"]
    assert report["overlap_margin_ticks"]==2048-64-24


def test_clock_change_updates_routing_and_raw_sampler_in_the_same_frame():
    origin = Vec3(-349,-57,-104)
    slow = tuple(iter_clock(origin))
    links = RoutingInterfaces({},slow,{},(),-60)
    assert system_build._oscillator_contract(links,origin,70) is links
    fast = system_build._oscillator_contract(links,origin,64)
    assert fast.obstacles==tuple(iter_clock(origin,raw_period_ticks=64))!=slow
    with pytest.raises(ValueError,match="stage"):
        system_build._oscillator_contract(replace(links,obstacles=()),origin,64)
    schedule = InputSchedule(4,8,64)
    control = NS(raw_period_ticks=64)
    logic = NS(partitions=[("u_clock_control",control)],shell=NS(wiring=NS(panel_schedule=schedule)))
    assert system_build._raw_clock(logic)==64
    control.raw_period_ticks = 70
    with pytest.raises(ValueError,match="disagree"):
        system_build._raw_clock(logic)
    original = dict(registers=26,domains=[dict(synchronous_captures=26,minimum_period_ticks=65)],
                    minimum_clock_period_ticks=65,minimum_period_ticks=65,hold_ok=True)
    rows = {"u_panel_sample":original}
    clock_profile.retime_reports(rows,schedule)
    assert rows["u_panel_sample"]["period_ticks"]==64
    assert rows["u_panel_sample"]["clock_period_ok"] is False
    assert rows["u_panel_sample"]["status"]=="violation" and "period_ticks" not in original


@pytest.mark.parametrize('rate',[58,56])
def test_short_ring_reservations_and_capture_phases_are_real(rate):
    origin = Vec3(-116,-56,3060)
    old = tuple(iter_clock(origin))
    links = RoutingInterfaces({},old,{},(),-60)
    new = system_build._oscillator_contract(links,origin,rate)
    assert new.obstacles==tuple(iter_clock(origin,raw_period_ticks=rate))
    sites = {a.pos for a,b in zip(old,new.obstacles,strict=True) if a!=b}
    expect = {origin.offset(31,1,12),origin.offset(32,1,7)}
    if rate==56:
        expect.add(origin.offset(32,1,5))
    assert sites==expect
    for p in sites:
        with pytest.raises(ValueError,match="stage"):
            system_build._oscillator_contract(replace(links,obstacles=tuple(a for a in old if a.pos!=p)),origin,rate)
    timing = InputSchedule(4,8,rate)
    assert timing.capture==rate*32 and timing.queue==rate*512


@pytest.mark.parametrize("period,rotation",[(70,0)]+[(p,r) for p in (64,58,56) for r in (0,1,3)])
def test_shipped_keyboard_and_controller_sampler_at_full_rate(tmp_path,period,rotation):
    from pathlib import Path
    from shamaos import direct_tiles, machine_build
    from shamaos.circuit_library import CircuitLibrary,FOLDER
    from test_mchprs_runtime import run_case

    source = machine_build._digest(machine_build._sources(Path(__file__).resolve().parents[1]))
    library = CircuitLibrary.open(source)
    lowered = tmp_path/"sampler.json"
    with (FOLDER/"u_panel_sample.chip").open("rb") as stream:
        records = direct_tiles._Records(stream)
        direct_tiles._header(records)
        lowered.write_bytes(records.read(b"M"))
    part = library.restore("u_panel_sample","shama_panel_sample",lowered,
        cache=tmp_path/"timing",reserve=0,surface=-61,roof=287,dense=False,center=False,
        fold=False,middle=False,pin_array=False)
    try:
        circuit = part
        if rotation:
            from shamaos.hardware.side_ports import SidePorts
            from shamaos.placement_footprint import component_projections, ChunkFootprint
            from shamaos.hardware.pulse import rotate_block
            circuit = SidePorts(part,rotation).translated(Vec3(-44,7,-182))
            circuit.audit()
            assert circuit.manifest()["quarter_turns"]==rotation
            raw = list(part.iter_placements())
            assert {(p.pos,p.block) for p in circuit.iter_placements()}=={
                (circuit.point(b.pos),rotate_block(b.block,rotation)) for b in raw}
            poses = [part,circuit,circuit.translated(Vec3(11,4,19)),circuit.translated(Vec3(-32,0,16))]
            for variant,(mask,x,z) in zip(poses,component_projections(poses),strict=True):
                moved = ChunkFootprint()
                moved.merge(mask,dx=x,dz=z)
                literal = ChunkFootprint()
                for item in variant.iter_placements():
                    literal.point(item.pos.x,item.pos.z)
                assert literal.regions==moved.regions
            with pytest.raises(ValueError,match="quarter turn"):
                SidePorts(part,2)
            with pytest.raises(ValueError,match="grass"):
                circuit.translated(Vec3(0,-11,0))

        corner = circuit.bounds.min
        def pos(p):
            return p.offset(16-corner.x,12-corner.y,16-corner.z)
        order = [pos(p) for k in ("kb_rows","kb_cols","controller") for p in circuit.input_ports[k]]
        drivers = {f"in{i}":p for i,p in enumerate(order)}
        drivers["clock"] = pos(circuit.input_ports["clk"][0])
        if rotation:
            drivers = {k:p.offset(-1 if rotation==1 else 1,0,-1) for k,p in drivers.items()}
        receivers = {f"out{i}":pos(p) for i,p in enumerate(circuit.output_ports["sample"])}
        taps,fanout = circuit.input_clock_loads()["clk",0]
        assert fanout==len(receivers)==len(order)==26
        times = {r["index"]:r["max_ticks"]+taps for r in circuit.register_timing()["register_to_output"]}
        assert max(times.values())<period
        states = [replace(b,pos=pos(b.pos)) for b in circuit.iter_placements()]
        masks = [0x1555555,0x2aaaaaa,0x3ffffff,0,*(1<<i for i in range(26)),0]
        steps = []
        for mask in masks:
            steps.append(dict(ticks=period//2,drive=dict(clock=True,**{
                f"in{i}":bool(mask&(1<<i)) for i in range(26)})))
            steps.append(dict(ticks=period//2,drive={"clock":False}))
        # The final falling edge crosses 29 matched wire ticks followed
        # by three ticks of internal release. Observe that last edge all
        # the way through. Keep every active high and low phase intact.
        drain = max(0,taps+3-period//2)
        assert drain=={56:4,58:3,64:0,70:0}[period]
        if drain:
            steps.append(dict(ticks=drain,drive={"clock":False}))
        result = run_case(states,drivers,receivers,steps,capture_trace=True)
        for i,ticks in times.items():
            expected = [False]*(ticks-1)+[bool(mask & (1<<i)) for mask in masks for _ in range(period)]
            assert result["traces"][f"out{i}"]==expected[:len(masks)*period]+[False]*drain
        assert not result["has_pending_ticks_after_scenario"]
    finally:
        part.close()
