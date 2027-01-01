"""Drive every embedded cache and VRAM wire, including the crossing inclines.

The optional interpreter input is a temporary section stream of the actual
bus placements. The controllers and data cells are disconnected at the
tested pins. No Anvil save, terrain or game process is involved.
"""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from shamaos.hardware.external_router import _endpoint_path
from shamaos.hardware.memory import DUST
from shamaos.model import Vec3
from tools.check_counter_publication import REVISION, stream_case


def _probe(prepared):
    logic = prepared.logic
    wiring = logic.shell.wiring
    banks = logic.shell.local_banks
    local = prepared.fabric_routes.local
    if banks.routes is not local or len(local.nets)!=162:
        raise ValueError("the connected local-memory route inventory is required")
    signals = {d.name:(d.source,d.sink,d.ticks) for d in local.iter_delays()}
    if len(signals)!=len(local.nets):
        raise ValueError("missing lower bus probe")
    # Each lower trunk and the corresponding branch both emit the
    # shared two-block tap. Only those exact contacts may repeat.
    taps = {(local.escapes[p].branch_x,y,z):f"{local.component}:{net.name}"
            for net,z in zip(local.nets,local.track_zs,strict=True)
            for p in (net.source,*net.sinks) for y in (local.trunk_y-1,local.trunk_y)}
    blocks, palette = {}, {}
    def put(p,state,owner):
        code = palette.setdefault(state,len(palette))
        if p in blocks and (blocks[p]!=code or taps.pop(p,None)!=owner):
            raise ValueError(f"overlapping bus fixture at {p} on {owner}")
        blocks[p] = code

    for op in local.iter_placements():
        p = op.pos
        put((p.x,p.y,p.z),op.block,op.component)
    if taps:
        raise ValueError("an embedded bus is missing a physical trunk connection")

    # The first flat wire on the upper routing deck is a natural cut.
    # Retain the original polarities and every programmed stage below it.
    level = wiring.routes.branch_y
    owners = dict(logic.partitions)
    sources = {p for k in ("u_cache","u_vram") for group in owners[k].output_ports.values() for p in group}
    for i,lead in enumerate(banks.leads):
        p = lead.endpoint.offset(banks.offset.x,0,banks.offset.z)
        arm = wiring.tile.escapes[p]
        upper = Vec3(arm.branch_x,level,arm.escape_z-6)
        if (arm.wall_lead_z is not None or arm.escape_x is not None
                or arm.branch_direction!=-1 or arm.early_rise):
            raise ValueError("unexpected controller approach")
        ticks = 0
        for op in _endpoint_path(p,arm.escape_z,arm.branch_x,level,upper.z-1,
                                 source=p in sources,component="controller-contact"):
            q = op.pos
            state = wiring.tile.overrides.get(q,op.block)
            put((q.x,q.y,q.z),state,op.component)
            ticks += int(dict(state.properties).get("delay",0))
        start,end = (p,upper) if p in sources else (upper,p)
        signals[f"incline-{i}"] = (start,end,ticks)
    if len(signals)!=332:
        raise ValueError("missing controller approach")
    states = [dict(name=state.name,properties=dict(state.properties)) for state in palette]
    return signals,blocks,states


def _scenario(signals,blocks,states):
    def check(p):
        point = p.x,p.y,p.z
        if states[blocks[point]]["name"]!=DUST.name:
            raise ValueError(f"missing dust terminal {point}")
        return point

    inputs,outputs = {},{}
    for k,(a,b,ticks) in signals.items():
        check(a)
        outputs[k] = check(b)
        # The interpreter drives a block one cell south of the input.
        if (a.x,a.y,a.z-1) in blocks or ticks<=0:
            raise ValueError(f"no isolated stimulus pad for {k}")
        inputs[k] = (a.x,a.y,a.z-2)
    steps = []
    # A different pulse pattern on every bit catches swaps and crosstalk.
    # Complement each symbol, including the all-zero and all-one labels.
    for bit in range((len(inputs)-1).bit_length()):
        for inverted in (False,True):
            drive = {key:bool(i & (1<<bit))!=inverted for i,key in enumerate(inputs)}
            steps.append(dict(ticks=20,drive=drive))
    low = dict.fromkeys(inputs,False)
    steps.append(dict(ticks=max(s[2] for s in signals.values())+32,drive=low,expect=low))
    return dict(initial_ticks=32,steps=steps,inputs=inputs,outputs=outputs,capture_trace=True)


def verify(traces,signals,steps):
    length = sum(s["ticks"] for s in steps)
    if traces.keys()!=signals.keys():
        raise ValueError("missing bus trace")
    for k,(_,_,ticks) in signals.items():
        expected = [False]*(ticks-1)
        for row in steps:
            expected.extend([row["drive"][k]]*row["ticks"])
        if traces[k]!=expected[:length]:
            first = next((i for i,(a,b) in enumerate(zip(expected,traces[k])) if a!=b),length)
            raise ValueError(f"incorrect bus pulse at {k} sample {first}, expected delay {ticks}")
    return length


def measure(prepared,runner):
    signals,blocks,states = _probe(prepared)
    case = _scenario(signals,blocks,states)
    count = len(blocks)
    with TemporaryDirectory(prefix="shama-bus-") as d:
        stream,program = Path(d)/"wires.jsonl", Path(d)/"signals.json"
        stream_case(stream,dict(scope="connected local memory harness"),states,blocks)
        del blocks
        program.write_bytes(json.dumps(case,sort_keys=True).encode())
        result = subprocess.run([runner,stream,program,"50000"],stdout=subprocess.PIPE,timeout=240,check=True)
        receipt = json.loads(result.stdout)
        if (receipt["status"]!="passed" or receipt["has_pending_ticks_after_scenario"]
                or receipt["initialized_nonair_blocks"]!=count or receipt["decoded_nonair_blocks"]!=count
                or receipt["backend"]!="interpreted" or receipt["engine_revision"]!=REVISION
                or receipt["imported_stream_sha256"]!=sha256(stream.read_bytes()).hexdigest()
                or receipt["scenario_sha256"]!=sha256(program.read_bytes()).hexdigest()):
            raise ValueError("incomplete interpreter run or mismatched circuit")
    samples = verify(receipt["traces"],signals,case["steps"])
    return dict(backend="interpreted",engine=REVISION,signals=len(signals),samples=samples,
                controller_approaches=170,device_wires=162,blocks=count,settled=True,
                stream_sha256=receipt["imported_stream_sha256"],scenario_sha256=receipt["scenario_sha256"],
                trace_sha256=sha256(json.dumps(receipt["traces"],sort_keys=True).encode()).hexdigest(),
                scope="Isolated crossing wires and embedded buses with driven contacts",
                world_generated=False,complete_machine_runtime_verified=False)
