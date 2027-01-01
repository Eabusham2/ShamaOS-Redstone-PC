"""Native trace of the complete 58- or 56-tick counter, including every DFF.

The first scenario includes a 15 to 16 carry and two reset epochs. A
second fixture drives complementary payloads at the publication bank to
exercise all 64 bits without implying a natural 64-bit rollover.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
import lzma
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from shamaos.hardware import clock_control, counter_publication as pub, raw_counter as raw
from shamaos.hardware.clock import PROFILE_56, PROFILE_58
from shamaos.hardware.logic import template_for
from shamaos.mchprs_trace import TraceReader
from shamaos.system_build import clock_control_artifacts

if __package__:
    from .check_clock_rate_58 import _xyz, register_receipt
    from .check_counter_publication import _point, extract, stream_case, MASKS, REVISION
else:
    from check_clock_rate_58 import _xyz, register_receipt
    from check_counter_publication import _point, extract, stream_case, MASKS, REVISION


def _run(root,runner,case,blocks):
    stream,events,trace = (root/name for name in ("counter.jsonl","case.json","trace.jsonl"))
    events.write_bytes(json.dumps(case,sort_keys=True).encode())
    length = sum(step["ticks"] for step in case["steps"])
    limit = case["initial_ticks"] + length + 1
    result = subprocess.run([runner,stream,events,str(limit),"--trace-jsonl",trace],
                            check=True,stdout=subprocess.PIPE,timeout=600)
    row = json.loads(result.stdout)
    expected = "passed" if any("expect" in step for step in case["steps"]) else "executed-trace-only"
    if (row["engine_revision"]!=REVISION or row["backend"]!="interpreted" or row["status"]!=expected
            or row["initialized_nonair_blocks"]!=blocks or row["decoded_nonair_blocks"]!=blocks
            or row["has_pending_ticks_after_scenario"] or row["pending_ticks_after_scenario"]
            or row["scenario_sha256"]!=sha256(events.read_bytes()).hexdigest()
            or row["imported_stream_sha256"]!=sha256(stream.read_bytes()).hexdigest()):
        raise ValueError("native counter replay incomplete")
    packet = row["trace_jsonl"]
    head = packet["header"]
    if (head["scenario_sha256"]!=row["scenario_sha256"]
            or head["imported_stream_sha256"]!=row["imported_stream_sha256"]
            or head["engine_revision"]!=REVISION or head["backend"]!="interpreted"
            or head["sample_count"]!=length):
        raise ValueError("unexpected counter trace header")
    with TraceReader(trace,expected_sha256=packet["sha256"],expected_bytes=packet["bytes"],
                     expected_header=head) as reader:
        if {name:tuple(p) for name,p in reader.contacts}!=case["outputs"]:
            raise ValueError("counter probe names or locations differ")
        records = {name:bytearray() for name,_ in reader.contacts}
        pins = list(records.values())
        for sample in reader:
            for i,values in enumerate(pins):
                values.append((sample.bits[i//8]>>(i%8))&1)
        if not reader.verified or any(len(signal)!=length for signal in pins):
            raise ValueError("truncated native counter observation")
    trace.unlink()
    return records,dict(samples=length,probes=len(pins),settled=True,blocks=blocks,
                        assertions=row["assertions"],stream=row["imported_stream_sha256"],
                        events=row["scenario_sha256"],trace=packet["sha256"])


def complete(root,runner,control):
    period = control.raw_period_ticks
    part = dict(control.children)["u_raw_counter"]
    meta,records = lzma.decompress(part.layout).split(b"\n",1)
    head = json.loads(meta)
    roles = tuple(sorted((name,part.cell_types[cell]) for name,cell in part.role_to_cell.items()
                         if name not in ("cleared_valid","cleared_ticket")))
    pins = pub._pins(head,roles)
    ticket = part.cell_origins[part.role_to_cell["cleared_ticket"]]
    for name,p in template_for("DFF").pins.items():
        pins["ticket",name]=pub._key(*_xyz(ticket.offset(-p.x,p.y,p.z)))
    names = sorted((name for name,p in pins if p=="C"),key=str)
    outputs = {f"{name}_{p}":_point(pins[name,p]) for name in names for p in ("C","D","Q")}
    for name,points in part.output_ports.items():
        if name=="value":
            outputs.update({f"value{i}":_xyz(p) for i,p in enumerate(points)})
        else:
            p, = points
            outputs[name]=_xyz(p)
    inputs = {name:_xyz(p) for name,(p,) in part.input_ports.items()}
    if len(names)!=337 or len(outputs)!=1077 or len(set(outputs.values()))!=1077:
        raise ValueError("missing or aliased timing probe")

    class Blocks:
        # Avoid a second copy of this million-block circuit in Python.
        def __len__(self):
            return head["assigned"]

        def items(self):
            for x,y,z,index in raw.RECORD.iter_unpack(records):
                yield (x,y,z),index

    stream_case(root/"counter.jsonl",dict(layout=sha256(part.layout).hexdigest()),head["palette"],Blocks())
    sequence = [(True,False)]*2+[(False,False)]*19+[(True,True)]*2+[(False,True)]*3
    steps = [dict(drive={"rst":True},ticks=800)]
    expected = []
    value = 0
    for i,(reset,_) in enumerate(sequence):
        value = 0 if reset else value+1
        expected.append(value)
        rst,request = sequence[min(i+1,len(sequence)-1)]
        steps.append(dict(drive=dict(clk=True),ticks=period//2))
        steps.append(dict(drive=dict(clk=False,rst=rst,request_ticket=request),ticks=period//2))
    steps.append(dict(ticks=15000))
    case = dict(inputs=inputs,outputs=outputs,steps=steps,initial_ticks=1350,capture_trace=True)
    traces,report = _run(root,runner,case,part.literal_blocks)
    registers = {str(name):register_receipt(traces,str(name)) for name in names}

    def check(name,values,delay):
        reference = bytearray(report["samples"])
        for i,bit in enumerate(values):
            start = 800+period*i+delay-1
            reference[start:]=bytes([int(bit)])*(len(reference)-start)
        if traces[name]!=reference:
            raise ValueError(f"{name} pulse or value mismatch")

    for bit in range(64):
        check(f"value{bit}",[bool(v&(1<<bit)) for v in expected],14313)
    check("cleared_valid",[v for v,_ in sequence],14532)
    check("cleared_ticket",[v for _,v in sequence],14453)
    captures = sum(row["captures"] for row in registers.values())
    if captures!=3169:
        raise ValueError("unexpected clock capture count")
    return dict(**report,registers=registers,raw_edges=len(sequence),captures=captures,values=expected)


def complementary(root,runner,control):
    period = control.raw_period_ticks
    proof = pub.publication(control)
    if (proof["registers"],proof["source_to_clock_ticks"],proof["latency_ticks"],proof["skew_ticks"])!=(64,14302,14313,0):
        raise ValueError("publication delays differ")
    pins,palette,blocks = extract(control)
    count = len(blocks)
    stream_case(root/"counter.jsonl",dict(scope=f"{period}-tick publication test"),palette,blocks)
    del blocks
    inputs = {"raw":_point(pins["port","clk"])}
    outputs = {}
    for i in range(64):
        x,y,z = _point(pins[21+i,"D"])
        inputs[f"in{i}"] = (x,y,z-2)
        outputs[f"Q{i}"] = _point(pins["value",i])
        outputs[f"C{i}"] = _point(pins[21+i,"C"])
    steps = []
    for _ in MASKS:
        steps.extend([dict(ticks=period//2,drive={"raw":True}),dict(ticks=period//2,drive={"raw":False})])
    steps.append(dict(ticks=14302-period*len(MASKS)-20))
    for mask in MASKS:
        steps.append(dict(ticks=period,drive={f"in{i}":bool(mask&(1<<i)) for i in range(64)},
                          expect={f"Q{i}":bool(mask&(1<<i)) for i in range(64)}))
    case = dict(inputs=inputs,outputs=outputs,steps=steps,initial_ticks=period,capture_trace=True)
    traces,report = _run(root,runner,case,count)
    if report["assertions"]!=256:
        raise ValueError("incomplete complementary payload replay")
    length = report["samples"]
    clocks = bytearray(length)
    for i in range(len(MASKS)):
        first = 14302-1+period*i
        clocks[first:first+period//2] = bytes([1])*(period//2)
    for bit in range(64):
        values = bytearray(length)
        for i,mask in enumerate(MASKS):
            first = 14313-1+period*i
            values[first:]=bytes([bool(mask&(1<<bit))])*(length-first)
        if traces[f"C{bit}"]!=clocks or traces[f"Q{bit}"]!=values:
            raise ValueError(f"publication pulse or value mismatch at bit {bit}")
    return dict(**report,static=proof,masks=list(MASKS))


def compare(mapped,runner,*,raw_period=PROFILE_58,raised_clock=False):
    control = clock_control.place_clock_control(mapped,clock_control_artifacts(mapped),
                                                tall_clock=True,raw_period_ticks=raw_period,
                                                return_clock=raw_period==PROFILE_56,raised_clock=raised_clock)
    clock_control.check_clock_rate(control,raw_period)
    with TemporaryDirectory() as folder:
        root = Path(folder)
        circuit = complete(root,runner,control)
        parallel = complementary(root,runner,control)
    return dict(backend="interpreted",engine=REVISION,full_counter=circuit,publication=parallel,
                complete_machine_runtime_verified=False,world_generated=False)


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raised-clock",action="store_true")
    parser.add_argument("--raw-period",type=int,choices=(PROFILE_58,PROFILE_56),default=PROFILE_58)
    parser.add_argument("--runner",type=Path,required=True)
    parser.add_argument("--mapped",type=Path,required=True)
    parser.add_argument("--report",type=Path,required=True)
    args = parser.parse_args()
    data = compare(args.mapped,args.runner.resolve(),raw_period=args.raw_period,raised_clock=args.raised_clock)
    args.report.parent.mkdir(exist_ok=True,parents=True)
    args.report.write_text(json.dumps(data,sort_keys=True,indent=2)+"\n")
