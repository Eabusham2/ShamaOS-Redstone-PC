"""Speed choice is a physical netlist transformation, not a forecast edit."""
import json
import lzma
from pathlib import Path
import shutil
import subprocess

import pytest

from shamaos.clock_profile import faster_candidates, identify, retime_reports, select_routed_profile, limits
from shamaos.hardware import clock_control as clock, speed_selector as cell
from shamaos.hardware.memory import DUST
from shamaos.input_schedule import InputSchedule, bind_panel_clocks, verify_panel_links
from shamaos.model import BlockState, Vec3
from test_compact_ports import _ports
from test_fabric_routes import _literal_ticks


@pytest.mark.parametrize("asset",[clock.TEMPLATE,clock.FOLDED_TEMPLATE])
def test_speed_gate_replaces_only_old_divider_stub(asset):
    h,raw=lzma.decompress(asset.read_bytes()).split(b"\n",1)
    palette = [BlockState.of(v["name"],**v["properties"]) for v in json.loads(h)["palette"]]
    rows = clock.RECORD.iter_unpack(raw)
    assert sum(cell.audit_template(rows, palette).values())==626
    live = dict(cell.states())
    assert len(live)==626
    live[Vec3(*cell.JOIN)] = DUST
    assert _literal_ticks(live,Vec3(5952,-27,4690),Vec3(5908,-27,4660))==cell.lead_delays()[0]
    assert _literal_ticks(live,Vec3(*cell.OUTPUT),Vec3(*cell.JOIN))==cell.lead_delays()[1]
    bad = (r for r in clock.RECORD.iter_unpack(raw) if r[:3] != cell.JOIN)
    with pytest.raises(ValueError,match="stale"):
        cell.audit_template(bad,palette)


def test_tap_phase_and_timer_rewired_together(tmp_path):
    base = _ports(tmp_path)
    for k in (8,10,12,16,17):
        schedule = InputSchedule(3,k)
        path = bind_panel_clocks(base,tmp_path/f"new-{k}.json",schedule)
        module = json.loads(path.read_bytes())["modules"]["shama_soc"]
        assert verify_panel_links(module)==schedule
        ctrl = module["cells"]["u_clock_control"]["connections"]
        cpu = module["cells"]["u_cpu"]["connections"]
        assert ctrl["fast_tap"]==[ctrl["time_counter"][k]]
        assert ctrl["phase_tap"]==[ctrl["time_counter"][k+1]]
        assert cpu["time_counter"]==["0"]*k+["1"]+ctrl["time_counter"][k+1:]
        assert ctrl["turbo_switch"] == module["ports"]["turbo_switch"]["bits"]
        assert schedule.queue==70<<(k+1)
        for field in ("fast_tap","phase_tap","turbo_switch"):
            old=ctrl[field]
            ctrl[field]=[ctrl["time_counter"][0]]
            with pytest.raises(ValueError):
                verify_panel_links(module)
            ctrl[field]=old
        cpu["time_counter"][k]="0"
        with pytest.raises(ValueError,match="timer"):
            verify_panel_links(module)
    with pytest.raises(ValueError):
        InputSchedule(9,10)


def test_holding_or_moving_the_switch_cannot_split_a_pulse(tmp_path):
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Icarus required for the pulse test")
    src=tmp_path/"test.sv"
    src.write_text("""
    module switch_test;
        logic a=0,b=0,turbo=0;
        wire y;
        CLOCK_PROFILE speed(.A(a),.B(b),.S(turbo),.Y(y));
        integer j,step,normal=0,fast=0;
        bit seen;
        initial begin
            #1; a=1; #1; a=0;
            for (j=0; j<512; j=j+1) begin
                b=j[0];
                turbo=j>=128 && j<256;
                if(j>=256) turbo=j[1];
                #2;
                if(y!==0) $fatal(1,"clock high before source");
                seen=b||turbo;
                a=1;
                for (step=0;step<16;step=step+1) begin
                    #1;
                    if(j>=256 && step==(j%16)) turbo=!turbo;
                    #1;
                    if(y!==seen) $fatal(1,"partial pulse %d/%d",j,step);
                end
                if(j<128) normal=normal+y;
                else if(j<256) fast=fast+y;
                a=0;
                #1;
                if(y!==0) $fatal(1,"late clock");
            end
            if(normal!=64 || fast!=128) $fatal(1,"profile count mismatch");
            $display("CLOCK PROFILES PASS");
            $finish;
        end
    endmodule""")
    rtl=Path(__file__).resolve().parents[1]/"rtl"
    binary=tmp_path/"run"
    subprocess.run(["iverilog","-g2012","-I",rtl,"-s","switch_test","-o",binary,
                    rtl/"shama_clock_control.sv",src],check=True,timeout=20)
    out=subprocess.check_output(["vvp",binary],text=True,timeout=15)
    assert "CLOCK PROFILES PASS" in out


def example(bit=17):
    schedule=InputSchedule(3,bit)
    p=schedule.queue
    report={"components":{"u_cpu":{"registers":4,"minimum_clock_period_ticks":70000}},
            "direct_register_handoffs":{"domains":[dict(clock_bit=1,minimum_period_ticks=90000)]},
            "combinational_handoffs":{"domains":[]},
            "private_memory":{"call":{"nominal_period_ticks":p,"margins_ticks":{"setup":p-300}}},
            "shell_clocks":{"domains":[dict(bit=1,pin="core_clk")]},
            "input_acknowledgment":{"setup_margin_ticks":p-1500},
            "nominal_core_period_ticks":p,"memory_transactions":{},
            "display_latches":{"period_ticks":p,"worst":{"data_setup":{"margin_ticks":p-3000}}},
            "panel_transport":schedule.report(),"delivery_minimum_ticks":1000,"static_violations":[],
            "selector_paths":dict(phase_half_ticks=25000,timer_half_ticks=30000,step_half_ticks=15000)}
    report["clock_profile"]=identify(schedule,limits(report))
    return bit,{"computer":dict(occupied_horizontal_chunks=200,chunk_width=30,chunk_depth=20)},report


def test_pick_fastest_feasible_profile_and_keep_failure_reasons():
    baseline=example()
    choices=list(faster_candidates(baseline[-1]))
    assert choices[0].core_bit==9
    assert not example(9)[-1]["clock_profile"]["statically_eligible"]
    def reconnect(schedule):
        option=example(schedule.core_bit)
        if schedule.core_bit==10:
            option[2]["static_violations"].append("memory-cache")
        if schedule.core_bit==11:
            option[1]["computer"]["chunk_width"]+=2
        return option
    winner=select_routed_profile(baseline,reconnect)
    assert winner[0]==12 and winner[-1]["nominal_core_period_ticks"]==573440
    trials=winner[-1]["clock_profile"]["trials"]
    assert [d["core_bit"] for d in trials]==[9,10,11,12]
    assert all("rejected" in d for d in trials[:3])
    assert winner[-1]["clock_profile"]["normal_period_ticks"]==1146880
    assert not winner[-1]["clock_profile"]["native_runtime_verified"]


def test_no_unqualified_faster_fallback_or_missing_holds():
    original=example()
    def reject(schedule):
        raise ValueError("negative hold margin")
    assert select_routed_profile(original,reject) is original
    assert original[2]["clock_profile"]["trials"][-1]==dict(core_bit=17,selected=True)
    record=dict(registers=1,minimum_clock_period_ticks=36000,minimum_period_ticks=36000,
                hold_ok=False,domains=[dict(synchronous_captures=1,minimum_period_ticks=36000)])
    reports={"u_cpu":record}
    retime_reports(reports,InputSchedule(1,8))
    assert reports["u_cpu"]["status"]=="violation" and not reports["u_cpu"]["clock_period_ok"]
    assert not reports["u_cpu"]["domains"][0]["setup_ok"]
    assert "period_ticks" not in record["domains"][0]
    retime_reports(reports,InputSchedule(1,17))
    assert reports["u_cpu"]["setup_ok"] and not reports["u_cpu"]["hold_ok"]
    assert reports["u_cpu"]["status"]=="violation"

def test_real_counter_normal_turbo_pause_step_and_poweroff(tmp_path):
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Icarus required for the physical clock logic")
    root = Path(__file__).resolve().parents[1]
    rtl=root/"rtl"
    sim=tmp_path/"clock"
    files=[rtl/p for p in ("shama_raw_counter.sv","shama_startup_control.sv",
                            "shama_counter_release.sv","shama_clock_control.sv","shama_soc.sv")]
    subprocess.run(["iverilog","-g2012","-I",rtl,"-s","clock_profiles","-o",sim,
                    *files,root/"tests/rtl/clock_profiles.sv"],check=True,timeout=30)
    result = subprocess.run(["vvp",sim],text=True,capture_output=True,timeout=20)
    assert result.returncode==0 and "TWO SPEEDS PASS" in result.stdout, result.stdout+result.stderr


def test_both_selected_pulses_and_every_high_timer_bit_follow_the_routed_source():
    """Use real directed shell wires, including the phase bit's two receivers."""
    from types import SimpleNamespace as Obj

    from shamaos.clock_profile import selector_paths, PUBLICATION_RESERVE, STEP_HIGH
    from shamaos.hardware.interfaces import RoutingInterfaces
    from shamaos.hardware.partition_placement import _literal_states
    from shamaos.hardware.shell_clock import wire_shell
    from shamaos.synthesis import Endpoint, PhysicalNetlist, RoutedNet
    from test_fabric_routes import _check_emission
    from test_wall_routes import _check_isolation

    tap = 9
    sources = [Vec3(4*i,1,-256) for i in range(64)]
    timer = [Vec3(4*i+300,1,0) for i in range(64)]
    fast, phase = Vec3(580,1,0), Vec3(610,1,0)
    nets = []
    for i in range(tap,64):
        driver = Endpoint(f"macro:driver[{i}]", "data", sources[i], True)
        pins = [fast] if i==tap else [timer[i]]
        if i==tap+1:
            pins.append(phase)
        loads = tuple(Endpoint(f"macro:receiver[{n}]", "word", p, False) for n,p in enumerate(pins))
        nets.append(RoutedNet(i,driver,loads,i-tap))
    layout = PhysicalNetlist("selector", Vec3(0,-60,0), {},{},{},{},tuple(nets),(),
                             routing_branch_y=36,routing_trunk_y=40,minimum_build_y=-60,track_pitch=3)
    faces = {p.pos:("south",) for net in nets for p in (net.source,*net.sinks)}
    wiring = wire_shell(layout,RoutingInterfaces(faces,(),{},(),-60),{},maximum_y=319,compact_links=True)
    _check_emission(wiring.routes)
    _check_isolation(wiring.routes,())
    states = _literal_states(wiring.iter_placements("audit"))
    step = dict(source_to_tag_c_ticks=110,source_to_tag_d_ticks=110,tag_q_return_wire_ticks=120)
    timing = dict(domains=[dict(pin="core_clk", arrivals={"u_cpu.clk[0]":100})], step=step)
    controller = Obj(input_ports={"fast_tap":[fast],"phase_tap":[phase]},output_ports={"time_counter":sources})
    cpu = Obj(input_ports={"time_counter":timer})
    data = Obj(tile=wiring.tile, panel_schedule=InputSchedule(3,tap), timing=timing)
    model = Obj(partitions=[("u_clock_control",controller),("u_cpu",cpu)],shell=Obj(wiring=data))
    inputs = [dict(port="time_counter",index=i,clock=dict(port="clk",index=0),min_ticks=80,max_ticks=100)
              for i in range(tap+1,64)]
    report = dict(u_cpu=dict(input_to_register=inputs))
    actual = selector_paths(model,report)
    a = _literal_ticks(states,sources[tap],fast)
    b = _literal_ticks(states,sources[tap+1],phase)
    assert actual["fast_wire_ticks"] == a and actual["phase_wire_ticks"] == b
    assert actual["timer_bits"] == 54 and not actual["native_runtime_verified"]
    assert actual["phase_half_ticks"] == PUBLICATION_RESERVE+abs(b-a)+cell.lead_delays()[0]+12
    assert actual["step_half_ticks"] == STEP_HIGH+230

    # Force setup to be limited by the last data bit, then break its clock.
    inputs[-1]["max_ticks"] = 91000
    slow = selector_paths(model,report)
    tail = _literal_ticks(states,sources[63],timer[63])
    assert slow["timer_half_ticks"] == PUBLICATION_RESERVE+12+tail+91000-a-100
    assert 2*slow["timer_half_ticks"] > data.panel_schedule.queue
    inputs[-1]["mixed_clocks"] = True
    with pytest.raises(ValueError,match="timer capture"):
        selector_paths(model,report)
    inputs[-1]["mixed_clocks"] = False
    step["source_to_tag_d_ticks"] += 1
    with pytest.raises(ValueError,match="STEP ticket"):
        selector_paths(model,report)
    step["source_to_tag_d_ticks"] -= 1
    timer[-1],timer[-2] = timer[-2],timer[-1]
    with pytest.raises(ValueError,match="ordered incorrectly"):
        selector_paths(model,report)
    timer[-1] = fast
    with pytest.raises(ValueError,match="aliases"):
        selector_paths(model,report)


def test_clock_search_finds_exact_storage_phase_boundary_and_rejects_failed_hold():
    from shamaos.memory_timing import _phase_margins

    snapshot = example()[-1]
    def window(a,b):
        return {"earliest":a, "latest":b}
    paths = dict(row_address=window(1,310), bank_select=window(180,222),
                 write_commit=window(117,181), read_enable=window(45,190),
                 selected_word=window(20,74), write_data=window(29,77000))
    snapshot["memory_transactions"]["RAM"] = dict(period_ticks=InputSchedule(3).queue,
                                                   paths=paths,local_reserve_ticks=60)
    n = limits(snapshot)["RAM transactions"]
    assert n == 77000-117+60
    assert min(_phase_margins(paths,n,60).values()) == 0
    assert min(_phase_margins(paths,n-1,60).values()) == -1
    paths["read_enable"]["earliest"] = paths["selected_word"]["earliest"] = 0
    with pytest.raises(ValueError,match="failing memory"):
        limits(snapshot)
