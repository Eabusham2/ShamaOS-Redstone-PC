"""Replay a real 58- or 56-tick tall controller and its two delayed reset replies.

The caller supplies the measured POWER lead at the clock-controller pins.
The divider opportunities and the remote delivered STEP tag are external
stimuli. The feedback wires, reset sampling DFFs and startup, release,
selector and STEP circuits are the actual generated geometry. No save is
created. Complete-machine and oscillator transport checks remain separate.
"""
from __future__ import annotations

import argparse
from bisect import bisect_left, bisect_right
from collections import deque
from hashlib import sha256
from itertools import groupby
import json
import lzma
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from shamaos.hardware import clock_control as clock, raw_counter as raw, counter_publication as pub
from shamaos.hardware.clock import PROFILE_42, PROFILE_56, PROFILE_58
from shamaos.hardware.logic import _pose_block, template_for
from shamaos.hardware.partition_planner import load_mapped_module
from shamaos.hardware.shell_clock import _check_step_source
from shamaos.model import Vec3
from shamaos.system_build import clock_control_artifacts

if __package__:
    from .check_tall_controller import _blocks, _pads
    from .check_counter_publication import _point, stream_case, REVISION
else:
    from check_tall_controller import _blocks, _pads
    from check_counter_publication import _point, stream_case, REVISION


def _xyz(p):
    return p.x,p.y,p.z


def _path(network,stops,start,end):
    """Keep only the declared receiver arm of a shared fanout."""
    blocks,table,_ = network
    todo = deque([start])
    parent = {start:None}
    while todo:
        p = todo.popleft()
        if p==end:
            while p is not None:
                yield p
                yield p-pub._Y
                p = parent[p]
            return
        if p!=start and p in stops:
            continue
        backwards,_ = table[blocks[p]]
        for step in ((-backwards,) if backwards else pub._DIRECTIONS.values()):
            for dy in ((0,) if backwards else (0,pub._Y,-pub._Y)):
                q = p+step+dy
                if q in parent or q not in blocks or table[blocks[q]] is None:
                    continue
                direction,_ = table[blocks[q]]
                if direction and (dy or direction!=-step):
                    continue
                if (dy>0 and p+pub._Y in blocks) or (dy<0 and q+pub._Y in blocks):
                    continue
                parent[q]=p
                todo.append(q)
    raise ValueError("missing counter receipt branch")


def _feedback(control):
    """Read the actual sampling C, D and Q paths, including the long returns."""
    part = dict(control.children)["u_raw_counter"]
    data,records = lzma.decompress(part.layout).split(b"\n",1)
    head = json.loads(data)
    roles = tuple(sorted((key,part.cell_types[cell]) for key,cell in part.role_to_cell.items()
                         if key not in ("cleared_valid","cleared_ticket")))
    pins = pub._pins(head,roles)
    for key,p in raw.RECEIPT_PORTS.items():
        pins["port",key]=pub._key(*_xyz(raw._receipt_point(part,p)))
    origin = part.cell_origins[part.role_to_cell["cleared_ticket"]]
    dff = template_for("DFF")
    for key,p in dff.pins.items():
        pins["ticket",key]=pub._key(*_xyz(origin.offset(-p.x,p.y,p.z)))
    network = pub._network(head,records)
    blocks,table,support = network
    links = [(("port","clk"),(0,"C"),402),(("port","clk"),("ticket","C"),417),
             (("port","rst"),(0,"D"),402),(("port","request_ticket"),("ticket","D"),426),
             ((0,"Q"),("port","cleared_valid"),14123),
             (("ticket","Q"),("port","cleared_ticket"),14029)]
    stops = set(pins.values())
    sites = set()
    for source,sink,_ in links:
        sites.update(_path(network,stops,pins[source],pins[sink]))
    for name in (0,"ticket"):
        base = Vec3(*_point(pins[name,"D"])).offset(dy=-1)
        for op in dff.emitter(Vec3(0,0,0),"ack"):
            p = base.offset(-op.pos.x,op.pos.y,op.pos.z)
            index = pub._key(*_xyz(p))
            state = _pose_block(op.block,True,0)
            if head["palette"][blocks[index]]!=dict(name=state.name,properties=dict(state.properties)):
                raise ValueError("receipt DFF differs from the native template")
            sites.add(index)
    cut = {p:blocks[p] for p in sites}
    for source,sink,ticks in links:
        deliveries,_,_ = pub._walk((cut,table,support),pins[source],stops)
        if deliveries.get(pins[sink])!=ticks:
            raise ValueError("changed counter sample or return delay")
    contacts = {f"ack{tag}_{p}":_point(pins[tag,p]) for tag in (0,"ticket") for p in ("C","D","Q")}
    return head["palette"],{_point(k):v for k,v in cut.items()},contacts


def _registers(control):
    regs = {}
    for name,part in control.children:
        if name=="u_raw_counter":
            continue
        module,_ = load_mapped_module(part.graph.source["path"],part.top)
        for cell,kind in part.cell_types.items():
            if template_for(kind).cell_type!="DFF":
                continue
            bits = module["cells"][cell]["connections"]["Q"]
            names = [k for k,row in module["netnames"].items() if row["bits"]==bits]
            label = name+"/"+min(names,key=lambda k:(k.startswith("$"),len(k),k))
            for key,p in template_for(kind).pins.items():
                regs[label+"_"+key]=_xyz(part.cell_origins[cell].offset(*_xyz(p)))
    if len(regs)!=27:
        raise ValueError("expected all nine controller register pin groups")
    return regs


def _scenario(control,stream,lead,width):
    palette,blocks = _blocks(control)
    table,extra,probes = _feedback(control)
    probes.update(_registers(control))
    ids = []
    for state in table:
        if state not in palette:
            palette.append(state)
        ids.append(palette.index(state))
    for point,k in extra.items():
        if blocks.setdefault(point,ids[k])!=ids[k]:
            raise ValueError("counter response conflicts with a controller block")
    inputs,outputs = _pads(control)
    del inputs["cleared_ticket"],inputs["cleared_valid"]
    outputs.update(probes)
    period = control.raw_period_ticks
    stream_case(stream,dict(scope=f"{period}-tick controller and physical replies"),palette,blocks)
    return dict(inputs=inputs,outputs=outputs,steps=_stimuli(period,lead,width),
                initial_ticks=1800,capture_trace=True),probes,len(blocks)


def _edge_count(period):
    # Cover the full delayed valid reply even when pulses arrive closer
    # together. Hold the test time horizon beyond the second reset.
    return 1072 if period==PROFILE_42 else 860


def _stimuli(period,lead,width):
    if type(lead) is not int or lead<0 or type(width) is not int or width not in (94,119):
        raise ValueError("expected a measured nonnegative power lead and a 94- or 119-tick reset")
    events = {}
    def event(t,**drives):
        events.setdefault(t,{}).update(drives)
    event(0,power_switch=True)
    for n in range(_edge_count(period)):
        event(lead+period*n,clk=True)
        event(lead+period*n+period//2,clk=False)
    # Preserve time for the physical acknowledgment even at very long leads.
    shift = max(0,lead-1600)
    for i in range(7):
        t=17000+1850*i+shift
        event(t-50,phase_tap=bool(i&1),turbo_switch=i in (2,3,4))
        event(t,fast_tap=True)
        event(t+800,fast_tap=False)
        if i==4:
            event(t+300,turbo_switch=False)
    event(19400+shift,pause_switch=True)
    event(21100+shift,step_button=True)
    event(21219+shift,step_button=False)
    event(26100+shift,step_delivered_ticket=True)
    event(26400+shift,pause_switch=False)
    event(30500+shift,reset_button=True)
    event(30500+shift+width,reset_button=False)
    times = sorted(events)
    steps = [dict(ticks=e-t,drive=events[t]) for t,e in zip(times,times[1:]+[times[-1]+17000],strict=True)]
    return steps


def _changes(trace):
    return [i for i in range(1,len(trace)) if trace[i]!=trace[i-1]]


def register_receipt(traces,name):
    c,d,q = [traces[name+"_"+pin] for pin in ("C","D","Q")]
    edges = [i for i in _changes(c) if c[i]]
    if not edges:
        raise ValueError(f"unexercised capture at {name}")
    changes = _changes(d)
    phase = min([sum(1 for _ in changes) for _,changes in groupby(c)][1:-1],default=0)
    setup = hold = len(c)
    expected = q[0]
    output_edges = []
    for tick in edges:
        before,after = bisect_right(changes,tick),bisect_left(changes,tick)
        setup = min(setup,tick-(changes[before-1] if before else 0))
        hold = min(hold,(changes[after] if after<len(changes) else len(c))-tick)
        if expected!=d[tick]:
            output_edges.append(tick+7)
            expected=d[tick]
    spec = template_for("DFF")
    if (_changes(q)!=output_edges or setup<spec.setup_ticks or hold<spec.hold_ticks
            or phase<spec.minimum_clock_half_period):
        raise ValueError(f"unsafe capture {name} setup {setup} hold {hold} phase {phase}")
    return dict(captures=len(edges),minimum_setup=setup,minimum_hold=hold,minimum_phase=phase)


def _check(traces,probes,lead,width,period=PROFILE_58,*,plate=False):
    # The stacked guard adds one input diode and takes that tick back
    # on both branches. Assert the shifted midpoint AND both exact arrivals.
    offset = int(plate)
    if type(plate) is not bool or plate and period not in (PROFILE_56,PROFILE_42) or period==PROFILE_42 and not plate:
        raise ValueError("unqualified selector and control period")
    regs = {name:register_receipt(traces,name) for name in sorted({n.rsplit("_",1)[0] for n in probes})}
    for source,sink,delay,edges in (
            ("main.clk","u_raw_counter.clk",258,2*_edge_count(period)),
            ("main.clk","u_counter_release.raw",540,2*_edge_count(period)),
            ("main.clk","u_startup.clk",615,2*_edge_count(period)),
            ("selector","u_step.divider_high",460-offset,10),
            ("selector","u_startup.divider_high",463-offset,10),
            ("u_raw_counter.cleared_valid","u_counter_release.cleared_valid",287,4),
            ("u_raw_counter.cleared_ticket","u_counter_release.cleared_ticket",289,1),
            ("u_counter_release.request_ticket","u_raw_counter.request_ticket",650,1),
            ("main.core_clk","u_step.core_clk_issued",435,None)):
        before,after = _changes(traces[source]),_changes(traces[sink])
        # A simultaneous startup drive is already high in sample zero.
        if source=="main.clk" and lead==0:
            before.insert(0,0)
        if (edges is not None and len(before)!=edges) or after!=[t+delay for t in before]:
            raise ValueError(f"unexpected transition at {sink}")
    shift = max(0,lead-1600)
    selector = [17005+offset+shift+i*1850+t for i in range(1,6) for t in (0,800)]
    if _changes(traces["selector"])!=selector:
        raise ValueError("Normal/Turbo switch changed an admitted phase")
    rises = _changes(traces["main.core_clk"])
    high = [(a,b) for a,b in zip(rises[::2],rises[1::2],strict=True)]
    if (not high or any(b-a not in (period//2,800) for a,b in high)
            or sum(b-a==800 for a,b in high)!=4):
        raise ValueError("incomplete startup or divided pulse")
    issue = _changes(traces["main.step_issue_ticket"])
    reset = _changes(traces["main.rst"])
    if (not traces["main.clock_hold"][-1] or traces["main.rst"][-1] or len(reset)!=3
            or _changes(traces["main.reset_button"])!=[30500+shift,30500+shift+width]
            or not reset[0]<reset[1]<_changes(traces["u_counter_release.cleared_ticket"])[0]<reset[2]
            or _changes(traces["main.step_delivered_ticket"])!=[26100+shift]
            or not issue or issue[0]!=22376+shift or any(t<=rises[-1] for t in issue[1:])):
        raise ValueError("incorrect STEP, power or reset response")
    return regs


def compare(mapped,runner,lead,reset_width=94,*,return_clock=False,raw_period=PROFILE_58,raised_clock=False):
    control = clock.place_clock_control(mapped,clock_control_artifacts(mapped),tall_clock=True,
                                        raw_period_ticks=raw_period,return_clock=return_clock,raised_clock=raised_clock)
    proof = clock.check_clock_rate(control,raw_period)
    if raw_period==PROFILE_56:
        proof["release_sha256"] = dict(control.children)["u_counter_release"].native_geometry_fingerprint()
        proof["counter_sha256"] = control.manifest()["counter_layout_sha256"]
    if return_clock:
        proof["return_routing_sha256"] = control.manifest()["layout_sha256"]
    _check_step_source(control)
    with TemporaryDirectory() as directory:
        stream,events = Path(directory)/"island.jsonl",Path(directory)/"events.json"
        case,probes,count = _scenario(control,stream,lead,reset_width)
        events.write_bytes(json.dumps(case,sort_keys=True).encode())
        ticks = case["initial_ticks"] + sum(s["ticks"] for s in case["steps"]) + 1
        result = subprocess.run([runner,stream,events,str(ticks)],stdout=subprocess.PIPE,timeout=420,check=True)
        receipt = json.loads(result.stdout)
        if (receipt["status"]!="executed-trace-only" or receipt["engine_revision"]!=REVISION
                or receipt["backend"]!="interpreted" or receipt["has_pending_ticks_after_scenario"]
                or receipt["decoded_nonair_blocks"]!=count or receipt["initialized_nonair_blocks"]!=count
                or receipt["scenario_sha256"]!=sha256(events.read_bytes()).hexdigest()
                or receipt["imported_stream_sha256"]!=sha256(stream.read_bytes()).hexdigest()):
            raise ValueError("incomplete native clock-controller observation")
    traces = receipt["traces"]
    length = sum(step["ticks"] for step in case["steps"])
    if len(traces)!=78 or traces.keys()!=case["outputs"].keys() or any(len(v)!=length for v in traces.values()):
        raise ValueError("truncated controller probes")
    registers = _check(traces,probes,lead,reset_width,raw_period)
    return dict(scope="Controller and both physical replies. Divider opportunities and remote ticket are supplied.",
                complete_machine_runtime_verified=False,world_generated=False,
                raw_edges=860,power_lead_ticks=lead,reset_width=reset_width,settled=True,
                engine=REVISION,backend="interpreted",controller=proof,registers=registers,
                samples=length,blocks=count,signals=len(traces),
                captures=sum(v["captures"] for v in registers.values()),
                scenario=receipt["scenario_sha256"],stream=receipt["imported_stream_sha256"],
                trace=sha256(json.dumps(traces,sort_keys=True).encode()).hexdigest())


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mapped",type=Path,required=True)
    parser.add_argument("--runner",type=Path,required=True)
    parser.add_argument("--power-lead",type=int,required=True)
    parser.add_argument("--raised-clock",action="store_true")
    parser.add_argument("--raw-period",type=int,choices=(PROFILE_58,PROFILE_56),default=PROFILE_58)
    parser.add_argument("--return-clock",action="store_true",help="Use the folded south return wiring")
    parser.add_argument("--reset-width",type=int,default=94,choices=(94,119))
    parser.add_argument("--report",type=Path,required=True)
    args = parser.parse_args()
    data = compare(args.mapped,args.runner.resolve(),args.power_lead,args.reset_width,
                   return_clock=args.return_clock,raw_period=args.raw_period,raised_clock=args.raised_clock)
    args.report.parent.mkdir(exist_ok=True,parents=True)
    args.report.write_text(json.dumps(data,indent=2,sort_keys=True)+"\n")
