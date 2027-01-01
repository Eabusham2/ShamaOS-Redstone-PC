"""Isolated native differential fixture for the startup, STEP and selector.

Supply the two counter receipt lines and divider phases externally. Keep the
real release circuit, startup and STEP children, selector and reset pulses.
The separate publication fixture measures the clock and 64 output DFFs.
Neither fixture runs a complete computer or saves a Minecraft world.
"""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from shamaos.hardware import clock_control as clock, speed_selector as selector
from shamaos.hardware.memory import DUST, SUPPORT
from shamaos.hardware.shell_clock import _check_step_source
from shamaos.system_build import clock_control_artifacts

if __package__:
    from .check_counter_publication import stream_case, REVISION
else:
    from check_counter_publication import stream_case, REVISION


def _xyz(p):
    return p.x, p.y, p.z


def _pads(control):
    counter = dict(control.children)["u_raw_counter"]
    # The runner uses a redstone block south of each declared input.
    inputs = {}
    for name,(p,) in control.input_ports.items():
        inputs[name] = _xyz(p.offset(-1,0,-1) if name=="reset_button" else p)
    for name in ("cleared_valid","cleared_ticket"):
        inputs[name] = _xyz(counter.output_ports[name][0].offset(dz=-2))
    outputs = {"selector": _xyz(control.point(selector.OUTPUT))}
    for owner,part in (("main",control), *control.children):
        for vector in (part.input_ports,part.output_ports):
            for name,points in vector.items():
                if name not in ("time_counter","value"):
                    tap, = points
                    outputs[owner+"."+name] = _xyz(tap)
    return inputs,outputs


def _blocks(control):
    states, palette = {}, {}
    def put(p,b):
        key = _xyz(p)
        code = palette.setdefault(b,len(palette))
        if states.setdefault(key,code)!=code:
            raise ValueError(f"controller fixture has conflicting blocks at {p}")
    for block in control._additional_placements("clock"):
        put(block.pos,block.block)
    for name,child in control.children:
        if name!="u_raw_counter":
            for block in child.iter_placements(component="clock"):
                put(block.pos,block.block)
        else:
            for pins in (child.input_ports,child.output_ports):
                for key,points in pins.items():
                    if key=="value":
                        continue
                    for p in points:
                        put(p,DUST)
                        put(p.offset(dy=-1),SUPPORT)
    return [dict(name=b.name,properties=dict(b.properties)) for b in palette],states


def _scenario(inputs, outputs):
    events = {}
    def at(tick,**pins):
        events.setdefault(tick,{}).update(pins)
    at(0,power_switch=True)
    at(2100,cleared_valid=True)
    at(4900,pause_switch=True)
    at(7000,step_button=True)
    at(7350,step_button=False)
    at(11025,step_delivered_ticket=True)
    at(11900,pause_switch=False)
    at(13650,reset_button=True)
    at(13755,reset_button=False)
    at(16800,shutdown_ready=True,power_switch=False)
    for i in range(260):
        at(i*70,clk=True)
        at(i*70+35,clk=False)
    for n in range(12):
        t = 2450 + n*1260
        at(t-50,phase_tap=bool(n%2),turbo_switch=3<=n<=8)
        at(t,fast_tap=True)
        if n in (0,3,6,8,10):
            at(t+105,turbo_switch=n not in (3,6,8))
        at(t+630,fast_tap=False)
    times = sorted(events)
    steps = [dict(drive=events[t],ticks=end-t) for t,end in zip(times,times[1:]+[21200],strict=True)]
    return dict(initial_ticks=1800,steps=steps,inputs=inputs,outputs=outputs,capture_trace=True)


def _edges(values):
    return [i for i,v in enumerate(values) if v!=(values[i-1] if i else False)]


def _verify(traces, outputs):
    if traces.keys()!=outputs.keys() or len(outputs)!=45 or any(len(v)!=21200 for v in traces.values()):
        raise ValueError("incomplete controller observation")
    transitions = {name:_edges(samples) for name,samples in traces.items()}
    if (transitions["main.clock_hold"]!=[1014,17814] or transitions["main.rst"]!=[0,3130,13680]
            or transitions["main.step_issue_ticket"]!=[8276]
            or transitions["u_step.delivered_ticket"]!=[11025]
            or transitions["u_step.step_button"]!=[7867,8217]
            or transitions["u_startup.reset_button"]!=[13682,14453]
            or transitions["u_counter_release.released"]!=[2758,14518]):
        raise ValueError("startup, STEP or reset receipt changed")
    for src,dst,delay,count in (
            ("main.clk","u_raw_counter.clk",258,520),
            ("main.clk","u_counter_release.raw",540,520),
            ("main.clk","u_startup.clk",615,520),
            ("selector","u_step.divider_high",460,18),
            ("selector","u_startup.divider_high",463,18),
            ("u_counter_release.request_ticket","u_raw_counter.request_ticket",650,1),
            ("main.core_clk","u_step.core_clk_issued",435,88)):
        if (len(transitions[src])!=count
                or transitions[dst]!=[e+delay for e in transitions[src]]):
            raise ValueError(f"controller pulse at {dst} differs from {src} by an unexpected delay")
    if any(b-a!=630 for a,b in zip(transitions["selector"][::2],transitions["selector"][1::2])):
        raise ValueError("switch split an active high pulse")
    return transitions


def _run(control, runner, folder):
    _check_step_source(control)
    inputs,outputs = _pads(control)
    palette,blocks = _blocks(control)
    count = len(blocks)
    stream,events = folder/"controller.jsonl",folder/"events.json"
    stream_case(stream,dict(scope="clock controller with driven counter responses"),palette,blocks)
    del blocks
    events.write_bytes(json.dumps(_scenario(inputs,outputs),sort_keys=True).encode())
    trial = subprocess.run([runner,stream,events,"40000"],stdout=subprocess.PIPE,check=True,timeout=180)
    data = json.loads(trial.stdout)
    if (data["status"]!="executed-trace-only" or data["backend"]!="interpreted"
            or data["engine_revision"]!=REVISION or data["has_pending_ticks_after_scenario"]
            or data["initialized_nonair_blocks"]!=count or data["decoded_nonair_blocks"]!=count
            or data["imported_stream_sha256"]!=sha256(stream.read_bytes()).hexdigest()
            or data["scenario_sha256"]!=sha256(events.read_bytes()).hexdigest()):
        raise ValueError("incomplete controller trace")
    edges = _verify(data["traces"],outputs)
    return dict(blocks=count,controller_sha256=control.manifest()["layout_sha256"],
                stream_sha256=data["imported_stream_sha256"],scenario_sha256=data["scenario_sha256"],
                trace_sha256=sha256(json.dumps(data["traces"],sort_keys=True).encode()).hexdigest(),
                edges=edges)


def compare(mapped,runner):
    maps = clock_control_artifacts(mapped)
    report = {}
    with TemporaryDirectory() as folder:
        for tag,args in (("narrow",dict(narrow_clock=True)),("tall",dict(tall_clock=True))):
            control = clock.place_clock_control(mapped,maps,**args)
            report[tag] = _run(control,runner,Path(folder))
    if (report["narrow"]["edges"]!=report["tall"]["edges"]
            or report["narrow"]["trace_sha256"]!=report["tall"]["trace_sha256"]):
        raise ValueError("tall clock changed a controller waveform")
    for record in report.values():
        record.pop("edges")
    return dict(scope="Native release, selector, startup and STEP with driven divider and clear responses",
                backend="interpreted",engine=REVISION,signals=45,samples=21200,layouts=report,
                world_generated=False,complete_machine_runtime_verified=False)


if __name__=="__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mapped",type=Path,required=True)
    parser.add_argument("--runner",type=Path,required=True)
    parser.add_argument("--report",type=Path,required=True)
    args = parser.parse_args()
    data = compare(args.mapped,args.runner.resolve())
    args.report.parent.mkdir(parents=True,exist_ok=True)
    args.report.write_text(json.dumps(data,indent=2,sort_keys=True)+"\n")
