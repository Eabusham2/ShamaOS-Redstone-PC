"""Check all 64 simultaneous clock and data outputs in the pinned interpreter.

The JSONL stream is an isolated circuit in a temporary directory. It has
the clock spine, the real final registers and all timestamp output wires.
Drive the D contacts directly. This tests publication timing and isolation,
not counting, cold boot, the shell or a Minecraft world.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from hashlib import sha256
import json
import lzma
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from shamaos.hardware.clock_control import place_clock_control
from shamaos.hardware.counter_publication import _pins, _network, _walk, _key, _X, _Y, publication
from shamaos.hardware.logic import _pose_block, template_for
from shamaos.hardware.pulse import rotate_point, rotate_block
from shamaos.model import Vec3
from shamaos.system_build import clock_control_artifacts, synthesize_partition

ROOT = Path(__file__).resolve().parents[1]
MASKS = (0xaaaaaaaaaaaaaaaa,0x5555555555555555,0xffffffffffffffff,0)
REVISION = "f9e10d2572116bf5dcb9a36a305f28e40641a61a"


def _point(index):
    x,rem = divmod(index+_X//2,_X)
    y,z = divmod(rem-_X//2+_Y//2,_Y)
    return x,y,z-_Y//2


def extract(control):
    counter = dict(control.children)["u_raw_counter"]
    roles = tuple(sorted((role,counter.cell_types[name]) for role,name in counter.role_to_cell.items()
                         if role not in ("cleared_valid","cleared_ticket")))
    head,records = lzma.decompress(counter.layout).split(b"\n",1)
    header = json.loads(head)
    net = _network(header,records)
    pins = _pins(header,roles)
    boundaries = set(pins.values())
    _,seen,_ = _walk(net,pins["port","clk"],boundaries)
    blocks = net[0]
    selected = set(seen)
    selected.update(p-_Y for p in seen)
    for i,row in enumerate(header["auxiliary"][21:],21):
        origin = Vec3(*row["origin"])
        mirrored = row.get("mirror",False)
        for op in template_for(row["type"]).emitter(Vec3(0,0,0),"clock"):
            delta = rotate_point(op.pos,row["rotation"])
            p = origin.offset(-delta.x if mirrored else delta.x,delta.y,delta.z)
            index = _key(p.x,p.y,p.z)
            state = header["palette"][blocks[index]]
            expected = rotate_block(op.block,row["rotation"])
            if mirrored:
                expected = _pose_block(expected,True,0)
            if state!=dict(name=expected.name,properties=dict(expected.properties)):
                raise ValueError("publication cell does not match the pinned physical template")
            selected.add(index)
        _,sites,_ = _walk(net,pins[i,"Q"],boundaries)
        selected.update(sites)
        selected.update(p-_Y for p in sites)
    return pins,header["palette"],{_point(p):blocks[p] for p in sorted(selected)}


def stream_case(path,source,palette,blocks):
    """Use air for entirely empty sections. Keep every emitted block state."""
    sections = defaultdict(list)
    comparators = []
    for (x,y,z),code in blocks.items():
        sections[x//16,z//16,y//16].append(((x&15)|((z&15)<<4)|((y&15)<<8),code))
        if palette[code]["name"]=="minecraft:comparator":
            comparators.append([x,y,z])
    chunks = sorted({(x,z) for x,z,y in sections})
    with path.open("w",encoding="utf8",newline="\n") as handle:
        air = dict(name="minecraft:air",properties={})
        def add(kind,**kwargs):
            print(json.dumps(dict(kind=kind,**kwargs),separators=(",",":")),file=handle)
        add("header",schema="shama-native-anvil-sections-v2",surface_y=None,source=source)
        for x,z in chunks:
            for y in range(-4,20):
                sec = sections.get((x,z,y))
                if not sec:
                    add("uniform_section",chunk=[x,z],y=y,state=air,nonair=0)
                    continue
                codes = sorted({i for _,i in sec})
                index = {k:i+1 for i,k in enumerate(codes)}
                bits = max(4,len(codes).bit_length())
                step = 64//bits
                data = [0]*(4095//step+1)
                for i,v in sec:
                    data[i//step] |= index[v]<<(bits*(i%step))
                add("section",chunk=[x,z],y=y,bits=bits,nonair=len(sec),data=data,
                    palette=[air]+[palette[i] for i in codes])
        for pos in comparators:
            add("comparator",pos=pos,output_strength=0)
        add("complete",chunks=len(chunks),sections=len(chunks)*24,nonair=len(blocks),comparators=len(comparators))


def scenario(pins,proof):
    inputs = {"raw":_point(pins["port","clk"])}
    outputs = {}
    for i in range(64):
        x,y,z = _point(pins[21+i,"D"])
        inputs[f"in{i}"] = [x,y,z-2]
        outputs[f"Q{i}"] = _point(pins["value",i])
        outputs[f"C{i}"] = _point(pins[21+i,"C"])
    steps = []
    for _ in MASKS:
        steps.extend([dict(ticks=35,drive={"raw":True}),dict(ticks=35,drive={"raw":False})])
    steps.append(dict(ticks=proof["source_to_clock_ticks"]-70*len(MASKS)-20))
    for mask in MASKS:
        steps.append(dict(ticks=70,drive={f"in{i}":bool(mask&(1<<i)) for i in range(64)},
                          expect={f"Q{i}":bool(mask&(1<<i)) for i in range(64)}))
    return dict(initial_ticks=70,steps=steps,inputs=inputs,outputs=outputs,capture_trace=True)


def verify(traces,proof,length):
    if set(traces)!={f"{kind}{i}" for i in range(64) for kind in "CQ"}:
        raise ValueError("missing publication probe")
    clocks = [False]*length
    for n in range(len(MASKS)):
        first = proof["source_to_clock_ticks"]-1+70*n
        clocks[first:first+35] = [True]*35
    for bit in range(64):
        values = [False]*length
        for n,mask in enumerate(MASKS):
            first = proof["latency_ticks"]-1+70*n
            values[first:] = [bool(mask&(1<<bit))]*(length-first)
        if traces[f"C{bit}"]!=clocks or traces[f"Q{bit}"]!=values:
            raise ValueError(f"publication pulse or value mismatch at bit {bit}")


def measure(path,runner,folder,compact,*,narrow=False,tall=False):
    control = place_clock_control(path,clock_control_artifacts(path),folded=True,compact_clock=compact,
                                  narrow_clock=narrow,tall_clock=tall)
    proof = publication(control)
    pins,palette,blocks = extract(control)
    count = len(blocks)
    stream = folder/"clock.jsonl"
    inputs = folder/"events.json"
    stream_case(stream,dict(scope="counter output fixture",template=proof["layout"]),palette,blocks)
    del blocks
    case = scenario(pins,proof)
    inputs.write_bytes(json.dumps(case,sort_keys=True).encode())
    result = subprocess.run([runner,stream,inputs,"20000"],stdout=subprocess.PIPE,timeout=120,check=True)
    receipt = json.loads(result.stdout)
    if (receipt["status"]!="passed" or receipt["has_pending_ticks_after_scenario"]
            or receipt["initialized_nonair_blocks"]!=count or receipt["decoded_nonair_blocks"]!=count
            or receipt["backend"]!="interpreted" or receipt["engine_revision"]!=REVISION
            or receipt["imported_stream_sha256"]!=sha256(stream.read_bytes()).hexdigest()
            or receipt["scenario_sha256"]!=sha256(inputs.read_bytes()).hexdigest()):
        raise ValueError("incomplete clock circuit or simulator result")
    length = sum(s["ticks"] for s in case["steps"])
    verify(receipt["traces"],proof,length)
    return dict(static=proof,signals=128,samples=length,assertions=receipt["assertions"],
                blocks=count,clock_pulses=len(MASKS),settled=True,template_sha256=proof["layout"],
                stream_sha256=receipt["imported_stream_sha256"],scenario_sha256=receipt["scenario_sha256"],
                trace_sha256=sha256(json.dumps(receipt["traces"],sort_keys=True).encode()).hexdigest())


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runner",type=Path,required=True)
    parser.add_argument("--report",type=Path,required=True)
    parser.add_argument("--narrow",action="store_true",help="also replay the folded three-plane layout")
    parser.add_argument("--tall",action="store_true",help="also replay the upright clock layout")
    args = parser.parse_args()
    with TemporaryDirectory() as temp:
        directory = Path(temp)
        source = directory/"clock.json"
        synthesize_partition(ROOT,"shama_clock_control",source)
        records = {k:measure(source,args.runner.resolve(),directory,v)
                   for k,v in (("folded",False),("compact",True))}
        if args.narrow:
            records["narrow"]=measure(source,args.runner.resolve(),directory,True,narrow=True)
            if records["narrow"]["trace_sha256"]!=records["compact"]["trace_sha256"]:
                raise ValueError("three-tier counter changed a publication waveform")
        if args.tall:
            records["tall"]=measure(source,args.runner.resolve(),directory,True,tall=True)
            if records["tall"]["trace_sha256"]!=records["compact"]["trace_sha256"]:
                raise ValueError("tall counter changed a publication waveform")
    report = dict(scope="Clock distribution and output registers with driven data pins",
                  engine=REVISION,backend="interpreted",world_generated=False,
                  complete_machine_runtime_verified=False,layouts=records)
    args.report.parent.mkdir(exist_ok=True,parents=True)
    args.report.write_text(json.dumps(report,indent=2,sort_keys=True)+"\n",encoding="utf8")
