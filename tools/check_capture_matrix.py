"""Replay a complete mapped input array in the sparse native interpreter.

The transfer case records every C, D and Q. Saturation and board-period trials
observe all Qs and every public output. In each trial only the public south
contacts are stimulated. The panel latches, event FIFO and CPU remain external.
"""
from __future__ import annotations

import argparse
from bisect import bisect_left, bisect_right
from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from shamaos.hardware.capture_matrix import place_capture_matrix
from shamaos.hardware.capture_rows import template
from shamaos.hardware.logic import normalize_cell_type
from shamaos.hardware.partition_planner import load_mapped_module
from shamaos.mchprs_trace import TraceReader
from shamaos.model import Vec3
from shamaos.native_input_lifecycle import GATES

if __package__:
    from .check_counter_publication import stream_case,REVISION
else:
    from check_counter_publication import stream_case,REVISION


def _xyz(p):
    return p.x,p.y,p.z


def _stream(file,part):
    """Import the ordinary placement iterator and include all occupied blocks."""
    codes = {state:i for i,state in enumerate(part._proof.palette)}
    palette = [dict(name=s.name,properties=dict(s.properties)) for s in codes]
    descriptor = dict(schema="capture-test",assigned=part.circuit_blocks,
                      min=_xyz(part.bounds.min),max=_xyz(part.bounds.max),
                      cells={name:[point,kind] for name,(point,kind) in part._proof.cells},
                      ports={k:[_xyz(p) for p in bus] for k,bus in (part.input_ports|part.output_ports).items()},
                      palette=palette)
    from shamaos.hardware.capture_wiring import RECORD
    digest = sha256(json.dumps(descriptor,sort_keys=True,separators=(",",":")).encode()+b"\n")
    for op in part.iter_placements():
        digest.update(RECORD.pack(*_xyz(op.pos),codes[op.block]))

    class Blocks:
        def __len__(self):
            return part.circuit_blocks

        def items(self):
            for op in part.iter_placements():
                yield _xyz(op.pos),codes[op.block]

    stream_case(file,dict(scope="capture matrix",layout=digest.hexdigest()),palette,Blocks())


def _stimulus(trial):
    events = defaultdict(dict)
    events[0]["rst0"] = True
    start = 1000
    period,ratio,count = {"transfer":(896,4,32),"burst":(896,4,66),"routed":(1344,16,130)}[trial]
    for i in range(count):
        t = start+i*period
        events[t]["clk0"] = True
        events[t+period//2]["clk0"] = False
        # Offset the matched 199/191-tick clock inputs by half a fast
        # period at receiver C. A stationary reader is legal.
        if i%ratio==0 and (trial!="burst" or i<=12 or i>=48):
            edge = t+period//2+8
            events[edge]["queue_clk0"] = True
            events[edge+period*ratio//2]["queue_clk0"] = False
    events[start+2*period+period//2]["rst0"] = False
    if trial=="burst":
        words = [(i,0 if i==49 else ((i*3198171+453131)^(i<<14))%(1<<26))
                 for i in range(9,50)]
    else:
        levels = ([(4,1,2,1),(7,0,0,0),(9,0,0,0x3ff),(13,0,0,0),(16,0x80,0x20,0)]
                  if trial=="transfer" else [(5,4,8,3),(9,0,0,0),(13,1,2,0x200)])
        words = [(n,row|(col<<8)|(buttons<<16)) for n,row,col,buttons in levels]
    for i,value in words:
        data = events[start+i*period+period//2]
        for name,width in (("kb_rows",8),("kb_cols",8),("controller",10)):
            for j in range(width):
                data[name+str(j)] = bool(value&(1<<j))
            value >>= width
    times = sorted(events)
    tail = {"transfer":2400,"burst":2750,"routed":2300}[trial]
    return [dict(ticks=b-a,drive=events[a]) for a,b in zip(times,times[1:]+[times[-1]+tail],strict=True)]


def _case(part,module,trial):
    registers = {}
    outputs = {}
    origins = part.cell_origins
    for name,cell in module["cells"].items():
        if cell["type"]!="DFF":
            continue
        bit, = cell["connections"]["Q"]
        key = "reg"+str(bit)
        registers[bit] = key
        for pin,delta in template("DFF").pins.items():
            if pin=="Q" or trial=="transfer":
                outputs[key+"_"+pin] = _xyz(origins[name].offset(*_xyz(delta)))
    inputs = {}
    for name,points in part.input_ports.items():
        for i,p in enumerate(points):
            inputs[name+str(i)] = _xyz(p)
    for name,points in part.output_ports.items():
        for i,p in enumerate(points):
            outputs[name+str(i)] = _xyz(p)
    if len(registers)!=1156 or len(inputs)!=29 or len(outputs)!=(3524 if trial=="transfer" else 1212):
        raise ValueError("capture observation is incomplete")
    return registers,dict(inputs=inputs,outputs=outputs,initial_ticks=1200,
                          steps=_stimulus(trial),capture_trace=True)


def _events(trace,result,case,source,events):
    if (result["engine_revision"]!=REVISION or result["backend"]!="interpreted"
            or result["status"]!="executed-trace-only" or result["has_pending_ticks_after_scenario"]
            or result["pending_ticks_after_scenario"]!=0
            or result["initialized_nonair_blocks"]!=2766774 or result["decoded_nonair_blocks"]!=2766774
            or result["imported_stream_sha256"]!=sha256(source.read_bytes()).hexdigest()
            or result["scenario_sha256"]!=sha256(events.read_bytes()).hexdigest()):
        raise ValueError("incomplete or altered native capture fixture")
    packet = result["trace_jsonl"]
    head = packet["header"]
    if (head["engine_revision"]!=REVISION or head["backend"]!="interpreted"
            or head["sample_count"]!=sum(step["ticks"] for step in case["steps"])
            or head["scenario_sha256"]!=result["scenario_sha256"]
            or head["imported_stream_sha256"]!=result["imported_stream_sha256"]):
        raise ValueError("unexpected capture trace descriptor")
    with TraceReader(trace,expected_sha256=packet["sha256"],expected_bytes=packet["bytes"],
                     expected_header=head) as reader:
        if {k:tuple(p) for k,p in reader.contacts}!={k:tuple(p) for k,p in case["outputs"].items()}:
            raise ValueError("capture probe locations differ")
        # Every bit in every sample contributes. Store only transitions.
        changes = {k:[] for k,p in reader.contacts}
        columns = tuple(changes.values())
        previous = 0
        for tick,sample in enumerate(reader):
            state = int.from_bytes(sample.bits,"little")
            delta = previous^state
            while delta:
                bit = delta & -delta
                columns[bit.bit_length()-1].append(tick)
                delta -= bit
            previous = state
        if not reader.verified:
            raise ValueError("truncated capture signal transcript")
    return changes


def _logic(kind,p):
    a,b,c,d = (p.get(pin,False) for pin in "ABCD")
    if kind in ("OR","OR4","OR8","CLOCK_OR"):
        return any(p.values())
    if kind=="AND":
        return a and b
    if kind=="NOT":
        return not a
    if kind=="NAND":
        return not (a and b)
    if kind=="NOR":
        return not (a or b)
    if kind=="ORNOT":
        return a or not b
    if kind=="WRITE_GUARD":
        return a and not b
    if kind=="AO22":
        return (a and b) or (c and d)
    if kind=="AOI4":
        return not ((a and b) or (c and d))
    if kind=="AOI3":
        return not ((a and b) or c)
    if kind=="OAI4":
        return not ((a or b) and (c or d))
    if kind in ("MUX","NMUX"):
        return (b if p["S"] else a)^(kind=="NMUX")
    raise ValueError("unknown source-level input gate")


def _compare(trial,module,timing,case,registers,changes):
    ports = module["ports"]
    arrivals = {d["clock"]["port"]:d["min_clock_ticks"] for d in timing["domains"]}
    external,domains,events = {},{},[]
    for name,port in ports.items():
        if port["direction"]=="input":
            for index,b in enumerate(port["bits"]):
                external[name+str(index)] = b
                if name in arrivals:
                    domains[b] = name
    t = 0
    for step in case["steps"]:
        for key,value in step["drive"].items():
            b = external[key]
            events.append((t+(arrivals[domains[b]]-1 if b in domains else 0),b,value))
        t += step["ticks"]
    gates = {}
    for cell in module["cells"].values():
        kind = normalize_cell_type(cell["type"])
        out = "Q" if kind=="DFF" else "Y"
        k, = cell["connections"][out]
        gates[k] = kind,{pin:v[0] for pin,v in cell["connections"].items() if pin!=out}
    q = dict.fromkeys(registers,False)
    controls = dict.fromkeys(external.values(),False)
    expected = {b:[] for b in registers}
    clock_edges = defaultdict(list)
    queues = []
    full = None

    def vector(name):
        return sum(q[b]<<i for i,b in enumerate(module["netnames"][name]["bits"]))

    for tick,bit,value in sorted(events):
        controls[bit] = value
        if bit not in domains:
            continue
        clock_edges[bit].append(tick)
        if not value:
            continue
        before = {**controls,**q}

        def read(k):
            if k not in before:
                kind,pins = gates[k]
                before[k] = _logic(kind,{name:read(v) for name,v in pins.items()})
            return before[k]

        for b,key in registers.items():
            pins = gates[b][1]
            if pins["C"]!=bit:
                continue
            updated = read(pins["D"])
            if trial=="transfer" and (bisect_right(changes[key+"_D"],tick)&1)!=updated:
                raise ValueError(f"incorrect D sample on {key} at {tick}")
            if updated!=q[b]:
                expected[b].append(tick+GATES["clock_to_Q_rt"])
                q[b] = updated
        if domains[bit]=="queue_clk":
            queues.append(dict(tick=tick,issued=vector("issued"),received=vector("received"),
                               presented=vector("presented")))
        if full is None and vector("issued")==0xffffffff:
            full = tick

    setup = hold = t
    captures = 0
    for b,key in registers.items():
        if changes[key+"_Q"]!=expected[b]:
            raise ValueError(f"capture register differs from the mapped logic at {key}")
        if trial!="transfer":
            continue
        edges = clock_edges[gates[b][1]["C"]]
        if changes[key+"_C"]!=edges:
            raise ValueError("capture clock distortion")
        data = changes[key+"_D"]
        for tick in edges[::2]:
            captures += 1
            i,j = bisect_right(data,tick),bisect_left(data,tick)
            setup = min(setup,tick-(data[i-1] if i else 0))
            hold = min(hold,(data[j] if j<len(data) else t)-tick)
    if setup<GATES["setup_rt"] or hold<GATES["hold_rt"]:
        raise ValueError("unsafe capture at observed clock phase")
    outputs = {(row["port"],row["index"]):row for row in timing["register_to_output"]}
    for name,port in ports.items():
        if port["direction"]!="output":
            continue
        for i,b in enumerate(port["bits"]):
            if b not in registers:
                if name not in ("queue_reset","input_busy"):
                    raise ValueError("untracked combinational capture output")
                continue
            path = outputs[name,i]
            if path["min_ticks"]!=path["max_ticks"]:
                raise ValueError("ambiguous registered output latency")
            actual = [v+path["min_ticks"]-GATES["clock_to_Q_rt"] for v in expected[b]]
            if changes[name+str(i)]!=actual:
                raise ValueError(f"capture output differs at {name}[{i}]")
    if (changes["queue_reset0"]!=[182,queues[3]["tick"]+119]
            or changes["input_busy0"]!=[393]):
        raise ValueError("queue reset or busy waveform differs")
    if trial=="burst":
        if (full is None or not changes["capture_overflow0"]
                or changes["capture_overflow0"][0]<=full or queues[-1]["issued"]==0xffffffff
                or not queues[-1]["received"]):
            raise ValueError("missing saturation, acknowledgment or retry")
    elif changes["capture_overflow0"]:
        raise ValueError("unexpected input overflow")
    return dict(probes=len(changes),samples=t,registers=len(registers),
                full_at=full,overflow=changes["capture_overflow0"],
                queue_reset=changes["queue_reset0"],reader_edges=queues,
                sampled_captures=captures,minimum_setup=setup if captures else None,
                minimum_hold=hold if captures else None)


def compare(mapped,runner,trials):
    part = place_capture_matrix(mapped,origin=Vec3(0,0,0),maximum_y=319)
    module,_ = load_mapped_module(mapped,part.top)
    timing = part.register_timing()
    reports = {}
    with TemporaryDirectory() as directory:
        stream = Path(directory)/"capture.jsonl"
        _stream(stream,part)
        for trial in trials:
            registers,case = _case(part,module,trial)
            events = stream.with_name("events.json")
            events.write_bytes(json.dumps(case,sort_keys=True).encode())
            trace = stream.with_name("trace.jsonl")
            limit = sum(k["ticks"] for k in case["steps"])+case["initial_ticks"]+1
            proc = subprocess.run([runner,stream,events,str(limit),"--trace-jsonl",trace],
                                  check=True,stdout=subprocess.PIPE,timeout=1200)
            result = json.loads(proc.stdout)
            wave = _events(trace,result,case,stream,events)
            trace.unlink()
            reports[trial] = dict(**_compare(trial,module,timing,case,registers,wave),
                                  source=result["imported_stream_sha256"],scenario=result["scenario_sha256"],
                                  trace=result["trace_jsonl"]["sha256"],settled=True)
    return dict(scope="Physical capture array with externally driven contacts",cases=reports,
                backend="interpreted",engine=REVISION,blocks=part.circuit_blocks,
                complete_machine_runtime_verified=False,world_generated=False)


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mapped",required=True,type=Path)
    parser.add_argument("--runner",required=True,type=Path)
    parser.add_argument("--case",choices=("transfer","burst","routed"),action="append")
    parser.add_argument("--report",required=True,type=Path)
    args = parser.parse_args()
    data = compare(args.mapped,args.runner.resolve(),args.case or ("transfer","burst","routed"))
    args.report.parent.mkdir(exist_ok=True,parents=True)
    args.report.write_text(json.dumps(data,sort_keys=True,indent=2)+"\n")
