"""Replay the startup controller at the power lead measured on a connected board.

Keep both physical return paths, startup, release, STEP and selector. Supply
the raw pulses at the controller input, the divider opportunities and the
remote ticket. The test exercises a 94-tick reset pulse without a world save.
"""
from __future__ import annotations

import argparse
from bisect import bisect_left,bisect_right
from collections import deque
from hashlib import sha256
from itertools import groupby
import json
import lzma
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from shamaos.hardware import clock_control, counter_publication as counter, raw_counter
from shamaos.hardware.clock import FAST_PERIOD
from shamaos.hardware.logic import template_for, _pose_block
from shamaos.hardware.partition_planner import load_mapped_module
from shamaos.model import Vec3
from shamaos.system_build import clock_control_artifacts
from tools.check_counter_publication import REVISION, stream_case, _point
from tools.check_tall_controller import _blocks, _pads, _xyz


def _trace(network,pins,start,end,stops):
    """Pick out the directed path to the requested receiver and its supports."""
    blocks,table,_ = network
    first,last = pins[start],pins[end]
    todo,prev = deque([first]),{first:None}
    y = counter._Y
    while todo and last not in prev:
        p = todo.popleft()
        if p!=first and p in stops:
            continue
        reverse,_ = table[blocks[p]]
        for step in ((-reverse,) if reverse else counter._DIRECTIONS.values()):
            for dy in ((0,) if reverse else (0,y,-y)):
                q = p+step+dy
                if q in prev or q not in blocks or table[blocks[q]] is None:
                    continue
                facing,_ = table[blocks[q]]
                if ((facing and (dy or facing!=-step)) or dy>0 and p+y in blocks
                        or dy<0 and q+y in blocks):
                    continue
                prev[q] = p
                todo.append(q)
    if last not in prev:
        raise ValueError(f"missing clock receipt route to {end}")
    p = last
    while p is not None:
        yield p
        yield p-y
        p = prev[p]


def _returns(control):
    raw = dict(control.children)["u_raw_counter"]
    metadata,records = lzma.decompress(raw.layout).split(b"\n",1)
    header = json.loads(metadata)
    roles = tuple(sorted((role,raw.cell_types[k]) for role,k in raw.role_to_cell.items()
                         if role not in ("cleared_valid","cleared_ticket")))
    pins = counter._pins(header,roles)
    for k,offset in raw_counter.RECEIPT_PORTS.items():
        pins["receipt",k] = counter._key(*_xyz(raw_counter._receipt_point(raw,offset)))
    tag = raw.cell_origins[raw.role_to_cell["cleared_ticket"]]
    for pin,p in template_for("DFF").pins.items():
        pins["ticket",pin] = counter._key(*_xyz(tag.offset(-p.x,p.y,p.z)))
    network = counter._network(header,records)
    blocks,table,support = network
    routes = ((("port","clk"),(0,"C"),402),(("port","clk"),("ticket","C"),417),
              (("port","rst"),(0,"D"),402),(("receipt","request_ticket"),("ticket","D"),426),
              (("ticket","Q"),("receipt","cleared_ticket"),14029),((0,"Q"),("receipt","cleared_valid"),14123))
    stops = set(pins.values())
    used = set()
    for source,sink,_ in routes:
        used.update(_trace(network,pins,source,sink,stops))
    for role in (0,"ticket"):
        origin = Vec3(*_point(pins[role,"D"])).offset(dy=-1)
        for op in template_for("DFF").emitter(Vec3(0,0,0),"receipt"):
            pos = origin.offset(-op.pos.x,op.pos.y,op.pos.z)
            idx = counter._key(*_xyz(pos))
            expected = _pose_block(op.block,True,0)
            if header["palette"][blocks[idx]]!=dict(name=expected.name,properties=dict(expected.properties)):
                raise ValueError("controller return DFF changed")
            used.add(idx)
    subset = {p:blocks[p] for p in used}
    for source,sink,delay in routes:
        received,_,_ = counter._walk((subset,table,support),pins[source],stops)
        if received.get(pins[sink])!=delay:
            raise ValueError(f"wrong arrival at the real counter contact {sink}")
    probes = {f"ack{label}_{pin}":_point(pins[label,pin]) for label in (0,"ticket") for pin in "CDQ"}
    return header["palette"],subset,probes


def _fixture(control):
    palette,blocks = _blocks(control)
    colors,subset,probes = _returns(control)
    for index,value in subset.items():
        state = colors[value]
        if state not in palette:
            palette.append(state)
        code = palette.index(state)
        if blocks.setdefault(_point(index),code)!=code:
            raise ValueError("overlapping receipt and control blocks")
    for name,part in control.children:
        if name=="u_raw_counter":
            continue
        module,_ = load_mapped_module(part.graph.source["path"],part.top)
        for cell,kind in part.cell_types.items():
            if template_for(kind).cell_type!="DFF":
                continue
            output = module["cells"][cell]["connections"]["Q"]
            names = [k for k,v in module["netnames"].items() if v["bits"]==output]
            label = min(names,key=lambda k:(k.startswith("$"),len(k),k))
            anchor = part.cell_origins[cell]
            for pin,p in template_for("DFF").pins.items():
                probes[f"{name}/{label}_{pin}"] = _xyz(anchor.offset(*_xyz(p)))
    if len(probes)!=33 or len(set(probes.values()))!=33:
        raise ValueError("startup needs eleven complete register probes")
    inputs,outputs = _pads(control)
    del inputs["cleared_valid"],inputs["cleared_ticket"]
    return palette,blocks,inputs,outputs|probes,sorted({k.rsplit("_",1)[0] for k in probes})


def _scenario(lead):
    if type(lead) is not int or not 0<=lead<16000:
        raise ValueError("the first raw pulse must precede the divider exercise")
    events = {}
    def at(t,**values):
        events.setdefault(t,{}).update(values)
    at(0,power_switch=True)
    for i in range(770):
        at(lead+64*i,clk=True)
        at(lead+64*i+32,clk=False)
    for i in range(7):
        t = 17000+1850*i
        at(t-50,phase_tap=bool(i&1),turbo_switch=i in (2,3,4))
        at(t,fast_tap=True)
        at(t+800,fast_tap=False)
        if i==4:
            at(t+300,turbo_switch=False)
    at(19400,pause_switch=True)
    at(21100,step_button=True)
    at(21219,step_button=False)
    at(26100,step_delivered_ticket=True)
    at(26400,pause_switch=False)
    at(30500,reset_button=True)
    at(30594,reset_button=False)
    times = sorted(events)
    return [dict(ticks=b-a,drive=events[a]) for a,b in zip(times,times[1:]+[times[-1]+17000],strict=True)]


def _changes(values):
    return [i for i,v in enumerate(values) if i and values[i-1]!=v]


def check_register(c,d,q):
    """Check every edge and both sides of its sampling window."""
    gate = template_for("DFF")
    edges = [t for t in _changes(c) if c[t]]
    if len(c)!=len(d) or len(c)!=len(q) or not edges:
        raise ValueError("incomplete clocked register traces")
    changes = _changes(d)
    setup,hold,expected = len(c),len(c),[]
    prior = q[0]
    for tick in edges:
        first,after = bisect_left(changes,tick),bisect_right(changes,tick)
        setup = min(setup,tick-(changes[after-1] if after else 0))
        hold = min(hold,(changes[first] if first<len(changes) else len(c))-tick)
        if prior!=d[tick]:
            expected.append(tick+7)
        prior = d[tick]
    if expected!=_changes(q):
        raise ValueError("wrong register capture or clock-to-Q delay")
    phases = [sum(1 for _ in values) for _,values in groupby(c)][1:-1]
    if (setup<gate.setup_ticks or hold<gate.hold_ticks
            or min(phases,default=len(c))<gate.minimum_clock_half_period):
        raise ValueError("insufficient register setup, hold or clock phase")
    return dict(captures=len(edges),minimum_setup=setup,minimum_hold=hold,minimum_phase=min(phases,default=None))


def replay(mapped,runner,lead):
    control = clock_control.place_clock_control(mapped,clock_control_artifacts(mapped),
                                               tall_clock=True,raw_period_ticks=FAST_PERIOD)
    hardware = clock_control.check_clock_rate(control,FAST_PERIOD)
    palette,blocks,inputs,outputs,names = _fixture(control)
    size = len(blocks)
    steps = _scenario(lead)
    case = dict(inputs=inputs,outputs=outputs,initial_ticks=1800,steps=steps,capture_trace=True)
    with TemporaryDirectory(prefix="shama-receipts-") as directory:
        stream,program = Path(directory)/"controller.jsonl",Path(directory)/"pulses.json"
        stream_case(stream,dict(scope="clock with both real receipt paths"),palette,blocks)
        del blocks
        program.write_bytes(json.dumps(case,sort_keys=True).encode())
        run = subprocess.run([runner,stream,program,"90000"],capture_output=True,timeout=420,check=True)
        record = json.loads(run.stdout)
        if (record["engine_revision"]!=REVISION or record["backend"]!="interpreted"
                or record["has_pending_ticks_after_scenario"] or record["decoded_nonair_blocks"]!=size
                or record["initialized_nonair_blocks"]!=size or record["status"]!="executed-trace-only"
                or record["imported_stream_sha256"]!=sha256(stream.read_bytes()).hexdigest()
                or record["scenario_sha256"]!=sha256(program.read_bytes()).hexdigest()):
            raise ValueError("startup probe did not settle or lost its physical source")
    traces = record["traces"]
    samples = sum(row["ticks"] for row in steps)
    if (traces.keys()!=outputs.keys() or any(len(v)!=samples for v in traces.values())
            or len(_changes(traces["main.rst"]))!=3 or not _changes(traces["main.step_issue_ticket"])):
        raise ValueError("missing register, reset or STEP observation")
    result = {name:check_register(*(traces[name+"_"+k] for k in "CDQ")) for name in names}
    return dict(controller=hardware,engine=REVISION,backend="interpreted",signals=len(traces),samples=samples,
                blocks=size,power_lead_ticks=lead,reset_width=94,raw_edges=770,registers=result,
                settled=True,world_generated=False,complete_machine_runtime_verified=False,
                captures=sum(row["captures"] for row in result.values()),
                stream=record["imported_stream_sha256"],scenario=record["scenario_sha256"],
                trace=sha256(json.dumps(traces,sort_keys=True).encode()).hexdigest(),
                scope="Controller and both physical replies. Divider opportunities and remote ticket are supplied.")


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mapped",type=Path,required=True)
    parser.add_argument("--runner",type=Path,required=True)
    parser.add_argument("--lead",type=int,required=True)
    parser.add_argument("--report",type=Path,required=True)
    args = parser.parse_args()
    result = replay(args.mapped,args.runner,args.lead)
    args.report.parent.mkdir(parents=True,exist_ok=True)
    args.report.write_text(json.dumps(result,sort_keys=True,indent=2)+"\n",encoding="utf8")
