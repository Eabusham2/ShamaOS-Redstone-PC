"""Closed-loop signal tests on the emitted latch blocks, independent of Yosys."""
from collections import deque
from dataclasses import replace

import pytest

from shamaos.hardware.external_router import _plan_escapes
from shamaos.hardware.input_latch_bank import CLEAR_TICKS, LOOP_TICKS, SET_TICKS, place_input_latch_bank
from shamaos.hardware.memory import SUPPORT
from shamaos.hardware.partition_placement import _literal_states
from shamaos.model import Vec3
from shamaos.placement_footprint import ChunkFootprint

DIR = {"north":(0,-1),"south":(0,1),"west":(-1,0),"east":(1,0)}


def _step(p, direction, sign=1):
    dx,dz = direction
    return p.offset(dx*sign,0,dz*sign)


def _trace(states, pins, commands):
    """Propagate dust strengths and apply actual one-tick diodes in lockstep."""
    start, receipt, output = pins
    dust = {p for p,s in states.items() if p.y==start.y and s.name.endswith(":redstone_wire")}
    diodes, sides = {}, {}
    for p,s in states.items():
        if p.y!=start.y or p in dust:
            continue
        props = dict(s.properties)
        direction = DIR[props["facing"]]
        diodes[p] = _step(p,direction), _step(p,direction,-1)
        assert props["powered"] == "false"
        if s.name.endswith(":comparator"):
            assert props["mode"]=="subtract"
            sides[p] = [_step(p,(direction[1],direction[0]),k) for k in (1,-1)]
        else:
            assert s.name.endswith(":repeater") and props["delay"]=="1"
    assert len(sides) == 1
    state = dict.fromkeys(diodes,0)
    outputs = []
    for add,clear,duration in commands:
        segment = []
        for _ in range(duration):
            power = dict.fromkeys(dust,0)
            def deliver():
                q = deque()
                def push(point,n):
                    if point in power and power[point]<n:
                        power[point]=n
                        q.append(point)
                push(start,15*add)
                push(receipt,15*clear)
                for p,(_,front) in diodes.items():
                    push(front,state[p])
                while q:
                    v = q.popleft()
                    for d in DIR.values():
                        push(_step(v,d),power[v]-1)
            deliver()
            def strength(p, target):
                if p in dust:
                    return power[p]
                return state[p] if p in diodes and diodes[p][1]==target else 0
            updated = {}
            for p,(back,front) in diodes.items():
                main = strength(back,p)
                if p in sides:
                    side = max(strength(q,p) for q in sides[p])
                    assert side in (0,15) and main in (0,15)
                    updated[p]=max(0,main-side)
                else:
                    assert not any(q in diodes and diodes[q][1]==p for q in
                        (_step(p,(back.z-p.z,back.x-p.x),k) for k in (1,-1)))
                    updated[p]=15 if main else 0
            state = updated
            assert power[start]==15*add and power[receipt]==15*clear
            segment.append(bool(power[output]))
        outputs.append(segment)
    return outputs


@pytest.mark.parametrize("pitch,height",[(2,54),(3,80)])
def test_all_lanes_hold_to_the_registered_return_on_real_blocks(pitch,height):
    bank = place_input_latch_bank(period_ticks=71680,pitch=pitch)
    states = _literal_states(bank.iter_placements())
    assert len(states)==bank.circuit_blocks
    assert all(states[p.offset(dy=-1)]==SUPPORT for p,s in states.items() if s!=SUPPORT)
    assert bank.bounds.size==Vec3(8,height,8)
    assert bank.manifest()["lane_pitch"]==pitch
    assert bank.circuit_blocks == 2 * 27 * 29
    assert (SET_TICKS, LOOP_TICKS, CLEAR_TICKS) == (2, 3, 5)
    controls, outputs = bank.input_ports,bank.output_ports
    for pins in zip(controls["sample"]+controls["rst"],controls["feedback"]+controls["feedback_reset"],
                    outputs["held"]+outputs["held_reset"],strict=True):
        trace = _trace(states,pins,((0,0,6),(1,0,10),(0,0,40),(0,1,10),(0,0,12),
                                   (1,0,10),(1,1,12),(0,1,12),(0,0,10)))
        assert trace[0]==[False]*6
        assert trace[1]==[False]*2+[True]*8
        assert all(trace[2])
        assert trace[3]==[True]*5+[False]*5
        assert not any(trace[4])
        assert all(trace[6]) and not any(trace[7][2:]+trace[8])


@pytest.mark.parametrize("pitch",[2,3])
def test_period_independent_size_pin_access_and_footprint(pitch):
    a,b = [place_input_latch_bank(period_ticks=p,pitch=pitch) for p in (140,70<<16)]
    assert a.bounds==b.bounds and a.circuit_blocks==b.circuit_blocks
    for bank in (a,b.translated(Vec3(-45,1,8))):
        footprint = ChunkFootprint()
        bank.add_footprint(footprint)
        states = _literal_states(bank.iter_placements())
        assert footprint.report()["occupied_horizontal_chunks"]==len({(p.x//16,p.z//16) for p in states})
        routing = bank.routing_interfaces()
        assert len(routing.access)==81
        paths = _plan_escapes(routing.access,301,routing.obstacles,access=routing.access,
                              endpoint_bounds=routing.endpoint_bounds,obstacle_bounds=routing.obstacle_bounds,
                              minimum_y=bank.surface_y+1)
        assert len(paths)==81
    with pytest.raises(ValueError,match="feedback"):
        replace(a,period_ticks=2).audit()
    for bad in (1,2.0,3.0,True):
        with pytest.raises(ValueError,match="pitch"):
            replace(a,pitch=bad).audit()


@pytest.mark.parametrize("pitch",[2,3])
def test_native_latch_edges_hold_and_bank_isolation(pitch):
    """Drive the literal stack, including reset, through the pinned simulator."""
    from test_mchprs_runtime import run_case

    bank = place_input_latch_bank(period_ticks=140,pitch=pitch).translated(Vec3(32,92,32))
    controls, outputs = bank.input_ports, bank.output_ports
    sample = controls["sample"] + controls["rst"]
    ack = controls["feedback"] + controls["feedback_reset"]
    held = outputs["held"] + outputs["held_reset"]
    assert len(sample) == len(ack) == len(held) == 27
    pins = {f"{kind}{i}": p for kind, axis in (("s", sample), ("a", ack)) for i,p in enumerate(axis)}
    probes = {f"q{i}": p for i,p in enumerate(held)}
    steps, expected = [], []

    def drive(levels, feedback, ticks, old, new, delay=1):
        values = {key: bool((levels if key[0]=="s" else feedback) & (1<<int(key[1:])))
                  for key in pins}
        steps.append(dict(drive=values, ticks=ticks))
        # The runner samples immediately after each tick.
        expected.extend([old]*(delay-1)+[new]*(ticks-delay+1))

    for mask in [*(1<<i for i in range(27)), 0x5555555, 0x2aaaaaa, (1<<27)-1]:
        drive(mask, 0, 7, 0, mask, SET_TICKS)
        drive(0, 0, 70, mask, mask)
        drive(0, mask, 8, mask, 0, CLEAR_TICKS)
        drive(0, 0, 8, 0, 0)
    # A held key dominates a simultaneous ACK. Once that ACK has cut
    # the loop, releasing the source takes the two forward diodes.
    all_on = (1<<27)-1
    drive(all_on, 0, 8, 0, all_on, SET_TICKS)
    drive(all_on, all_on, 12, all_on, all_on)
    drive(0, all_on, 8, all_on, 0, SET_TICKS)
    drive(0, 0, 8, 0, 0)
    result = run_case(bank.iter_placements(), pins, probes, steps, capture_trace=True)
    assert not result["has_pending_ticks_after_scenario"]
    for i, name in enumerate(probes):
        assert result["traces"][name] == [bool(mask & (1<<i)) for mask in expected], name


@pytest.mark.parametrize("period",[70,64])
def test_raw_sample_latch_and_actual_queue_rearm(tmp_path,period):
    import shutil
    import subprocess
    from pathlib import Path
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("requires Icarus Verilog")
    rtl = Path(__file__).resolve().parents[1]/"rtl"
    bench = tmp_path/"feedback.sv"
    image = tmp_path/"feedback.vvp"
    bench.write_text(FEEDBACK.replace("RAW_HALF",str(period//2)).replace("RAW_PERIOD",str(period)))
    run = subprocess.run(["iverilog","-g2012","-I",rtl,"-s","feedback_test","-o",image,
                          rtl/"shama_panel_sample.sv",rtl/"shama_input_capture.sv",
                          rtl/"shama_compact_input.svh",bench],text=True,capture_output=True,timeout=15)
    assert run.returncode==0,run.stderr[-1200:]
    result = subprocess.run(["vvp",image],capture_output=True,text=True,timeout=25)
    assert result.returncode==0 and "FULL FEEDBACK PASS" in result.stdout, result.stdout+result.stderr


FEEDBACK = r"""
`timescale 1ns/1ps
module feedback_test;
    reg raw=0, clk=0, queue_clk=0, cold=1;
    reg [7:0] rows=0,cols=0;
    reg [9:0] buttons=0;
    wire [25:0] sample,held,feedback;
    wire feedback_reset,rst;
    wire [7:0] rows_out,cols_out;
    wire [9:0] controller_out;
    wire queue_reset,input_busy,capture_overflow;
    wire [9:0] controller_latched;
    wire [7:0] key_code,event_code,queued_count;
    wire event_valid,input_overflow,keyboard_shift;
    reg event_ack=0;
    reg [25:0] event_ack_data=0;
    always #RAW_HALF raw=~raw;
    // Deliberately vary phase against both the sampler and the reader.
    always #279 clk=~clk;
    shama_panel_sample sampler(.clk(raw),.kb_rows(rows),.kb_cols(cols),.controller(buttons),.sample);
    shama_input_latch_bank bank(.sample,.rst(cold),.feedback,.feedback_reset,.held,.held_reset(rst));
    shama_input_capture bridge(.kb_rows(held[7:0]),.kb_cols(held[15:8]),.controller(held[25:16]),.*);
    shama_input fifo(.clk(queue_clk),.rst(queue_reset),.kb_rows(rows_out),.kb_cols(cols_out),
        .controller(controller_out),.event_ack,.event_ack_data,.event_valid,.event_code,.key_code,
        .controller_latched,.queued_count,.input_overflow,.keyboard_shift);

    task automatic tick;
        begin #613; queue_clk=1; #604; queue_clk=0; end
    endtask
    task automatic press(input integer phase,input reg odd);
        begin
            @(negedge raw);#(phase);
            // Different matrix arrival times, 101 ticks of overlap.
            rows=1; #18; cols=odd ? 2 : 1;
            #101; rows=0; #18; cols=0;
            repeat(6) @(negedge clk);
            if(held!==0 || feedback!==0) $fatal(1,"release did not rearm");
        end
    endtask
    task automatic pop(input reg odd);
        begin
            if(!event_valid || event_code!==1 || key_code!==(odd ? 8'h42 : 8'h41)) $fatal(1,"wrong key");
            event_ack_data={controller_latched,key_code,event_code}; event_ack=1; tick();
            event_ack=0; tick();
        end
    endtask
    integer i;
    initial begin
        // A short Reset must clear the receiver before its own release,
        // even when its first edge is entirely between receiver clocks.
        #94; cold=0;
        repeat(9) tick();
        if(queue_reset!==0 || queued_count!==0 || feedback_reset!==0) $fatal(1,"startup reset");
        for(i=0;i<RAW_PERIOD;i=i+1) begin
            press(i,i[0]); repeat(8) tick();
            if(queued_count!==1 || input_busy) $fatal(1,"dropped key at phase %d",i);
            pop(i[0]);
        end
        for(i=0;i<16;i=i+1) press((i*19)%RAW_PERIOD,i[0]);
        repeat(40) tick();
        if(queued_count!==16 || capture_overflow || input_overflow) $fatal(1,"stopped reader lost events");
        for(i=0;i<16;i=i+1) pop(i[0]);
        if(queued_count!==0 || input_busy) $fatal(1,"stuck busy");
        press(53,0);cold=1;#94;cold=0;repeat(12) tick();
        if(queued_count!==0 || event_valid || input_busy || held!==0) $fatal(1,"stale key after reset");
        $display("FULL FEEDBACK PASS");
        $finish;
    end
endmodule
"""
