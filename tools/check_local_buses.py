"""Drive every embedded memory wire, including the crossing inclines.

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
from tools.check_counter_publication import REVISION


class _Sections:
    """Store one byte per position only in the sparse occupied sections."""
    def __init__(self):
        self.pages = {}
        self.count = 0

    def _locate(self,pos):
        x,y,z = pos
        return (x//16,z//16,y//16),(x&15)|((z&15)<<4)|((y&15)<<8)

    def put(self,pos,code):
        key,slot = self._locate(pos)
        if not -4<=key[2]<20:
            raise ValueError("bus fixture exceeds Java world height")
        if key not in self.pages:
            self.pages[key] = bytearray(4096)
        page = self.pages[key]
        if page[slot]:
            return page[slot]-1
        page[slot] = code+1
        self.count += 1
        return None

    def get(self,pos):
        key,slot = self._locate(pos)
        page = self.pages.get(key)
        return page[slot]-1 if page and page[slot] else None

    def stream(self,path,states):
        air = dict(name="minecraft:air",properties={})
        chunks = sorted({(x,z) for x,z,_ in self.pages})
        with path.open("w",encoding="utf8",newline="\n") as handle:
            def append(kind,**entry):
                print(json.dumps(dict(kind=kind,**entry),separators=(",",":")),file=handle)
            append("header",schema="shama-native-anvil-sections-v2",surface_y=None,
                   source=dict(scope="connected local memory harness"))
            for x,z in chunks:
                for y in range(-4,20):
                    page = self.pages.get((x,z,y))
                    if not page:
                        append("uniform_section",chunk=[x,z],y=y,state=air,nonair=0)
                        continue
                    codes = sorted(set(page)-{0})
                    labels = {value:k+1 for k,value in enumerate(codes)}
                    palette = [air]+[states[i-1] for i in codes]
                    if any(b["name"]=="minecraft:comparator" for b in palette):
                        raise ValueError("unexpected comparator in a memory wire")
                    bits = max(4,len(codes).bit_length())
                    step = 64//bits
                    data = [0]*(4095//step+1)
                    for index,code in enumerate(page):
                        if code:
                            data[index//step] |= labels[code]<<(bits*(index%step))
                    append("section",chunk=[x,z],y=y,bits=bits,nonair=4096-page.count(0),
                           palette=palette,data=data)
            append("complete",chunks=len(chunks),sections=len(chunks)*24,nonair=self.count,comparators=0)


def _probe(prepared):
    logic = prepared.logic
    wiring = logic.shell.wiring
    banks = logic.shell.local_banks
    local = prepared.fabric_routes.local
    from shamaos.hardware.local_banks import NAMES, PROCESSOR, ALL_STORES
    wires,receivers,leads = {NAMES:(162,162,170),PROCESSOR:(270,346,258),
                             ALL_STORES:(410,638,347)}[banks.names]
    if banks.routes is not local or len(local.nets)!=wires:
        raise ValueError("the connected local-memory route inventory is required")
    signals = {}
    for d in local.iter_delays():
        label = d.name
        if label in signals:
            label += ".third" if label+".second" in signals else ".second"
        if label in signals:
            raise ValueError("too many drivers on local memory contact")
        signals[label] = d.source,d.sink,d.ticks
    if len(signals)!=receivers:
        raise ValueError("missing lower bus probe")
    # Each lower trunk and the corresponding branch both emit the
    # shared two-block tap. Only those exact contacts may repeat.
    taps = {(local.escapes[p].branch_x,y,z):f"{local.component}:{net.name}"
            for net,z in zip(local.nets,local.track_zs,strict=True)
            for p in (net.source,*net.sinks) for y in (local.trunk_y-1,local.trunk_y)}
    blocks, palette = _Sections(), {}
    def put(p,state,owner):
        code = palette.setdefault(state,len(palette))
        previous = blocks.put(p,code)
        if previous is not None and (previous!=code or taps.pop(p,None)!=owner):
            raise ValueError(f"overlapping bus fixture at {p} on {owner}")

    for op in local.iter_placements():
        p = op.pos
        put((p.x,p.y,p.z),op.block,op.component)
    if taps:
        raise ValueError("an embedded bus is missing a physical trunk connection")

    # The first flat wire on the upper routing deck is a natural cut.
    # Retain the original polarities and every programmed stage below it.
    level = wiring.routes.branch_y
    owners = dict(logic.partitions)
    sources = {p for k in banks.names for group in owners["u_"+k].output_ports.values() for p in group}
    if banks.queue_leads:
        from shamaos.hardware.command_banks import command_stack
        queues = command_stack(owners)
        sources.update(p for bank in queues for p in bank.output_ports["selected_word"])
        if len(banks.queue_leads)!=292:
            raise ValueError("incomplete GPU command queue approaches")
        leads += 292
    for i,lead in enumerate((*banks.leads,*banks.queue_leads)):
        p = lead.endpoint.offset(banks.offset.x,0,banks.offset.z)
        arm = wiring.tile.escapes[p]
        upper = Vec3(arm.branch_x,level,arm.escape_z-6)
        if (arm.wall_lead_z is not None or (arm.escape_x is not None)!=(i>=len(banks.leads))
                or arm.branch_direction!=-1 or arm.early_rise):
            raise ValueError("unexpected controller approach")
        ticks = 0
        for op in _endpoint_path(p,arm.escape_z,arm.branch_x,level,upper.z-1,
                                 source=p in sources,component="controller-contact",escape_x=arm.escape_x):
            q = op.pos
            state = wiring.tile.overrides.get(q,op.block)
            put((q.x,q.y,q.z),state,op.component)
            ticks += int(dict(state.properties).get("delay",0))
        start,end = (p,upper) if p in sources else (upper,p)
        signals[f"incline-{i}"] = (start,end,ticks)
    if len(signals)!=receivers+leads:
        raise ValueError("missing controller approach")
    states = [dict(name=state.name,properties=dict(state.properties)) for state in palette]
    return signals,blocks,states


def _scenario(signals,blocks,states):
    def check(p):
        point = p.x,p.y,p.z
        if blocks.get(point) is None or states[blocks.get(point)]["name"]!=DUST.name:
            raise ValueError(f"missing dust terminal {point}")
        return point

    inputs,outputs,seen = {},{},{}
    shared = {}
    for k,(a,b,ticks) in signals.items():
        check(a)
        outputs[k] = check(b)
        # The interpreter drives a block one cell south of the input.
        if blocks.get((a.x,a.y,a.z-1)) is not None or ticks<=0:
            raise ValueError(f"no isolated stimulus pad for {k}")
        driver = seen.setdefault(a,k)
        inputs[driver] = (a.x,a.y,a.z-2)
        shared.setdefault(b,[]).append(driver)
    steps = []
    # A different pulse pattern on every bit catches swaps and crosstalk.
    # Complement each symbol, including the all-zero and all-one labels.
    for bit in range((len(inputs)-1).bit_length()):
        for inverted in (False,True):
            drive = {key:bool(i & (1<<bit))!=inverted for i,key in enumerate(inputs)}
            steps.append(dict(ticks=20,drive=drive))
    # Exercise each branch driving a shared read-return bus alone.
    for index in range(max(map(len,shared.values()))):
        active = {v[index] for v in shared.values() if len(v)>1 and index<len(v)}
        if active:
            steps.append(dict(ticks=24,drive={key:key in active for key in inputs}))
    steps.append(dict(ticks=max(s[2] for s in signals.values())+32,
                      drive=dict.fromkeys(inputs,False),expect=dict.fromkeys(outputs,False)))
    return dict(initial_ticks=32,steps=steps,inputs=inputs,outputs=outputs,capture_trace=True)


def verify(traces,signals,steps):
    length = sum(s["ticks"] for s in steps)
    if traces.keys()!=signals.keys():
        raise ValueError("missing bus trace")
    drivers,windows = {},{}
    for k,(a,b,ticks) in signals.items():
        driver = drivers.setdefault(a if a is not None else k,k)
        expected = windows.setdefault(b if b is not None else k,bytearray(length))
        start = ticks-1
        for row in steps:
            width = min(row["ticks"],max(0,length-start))
            if row["drive"][driver] and width:
                expected[start:start+width] = b"\1"*width
            start += row["ticks"]
    for k,(_,b,ticks) in signals.items():
        expected = windows[b if b is not None else k]
        if bytes(traces[k])!=expected:
            first = next((i for i,(a,b) in enumerate(zip(expected,traces[k])) if a!=b),length)
            raise ValueError(f"incorrect bus pulse at {k} sample {first}, expected delay {ticks}")
    return length


def measure(prepared,runner):
    signals,blocks,states = _probe(prepared)
    case = _scenario(signals,blocks,states)
    count = blocks.count
    with TemporaryDirectory(prefix="shama-bus-") as d:
        stream,program = Path(d)/"wires.jsonl", Path(d)/"signals.json"
        blocks.stream(stream,states)
        del blocks
        program.write_bytes(json.dumps(case,sort_keys=True).encode())
        result = subprocess.run([runner,stream,program,"50000"],stdout=subprocess.PIPE,timeout=600,check=True)
        receipt = json.loads(result.stdout)
        if (receipt["status"]!="passed" or receipt["has_pending_ticks_after_scenario"]
                or receipt["initialized_nonair_blocks"]!=count or receipt["decoded_nonair_blocks"]!=count
                or receipt["backend"]!="interpreted" or receipt["engine_revision"]!=REVISION
                or receipt["imported_stream_sha256"]!=sha256(stream.read_bytes()).hexdigest()
                or receipt["scenario_sha256"]!=sha256(program.read_bytes()).hexdigest()):
            raise ValueError("incomplete interpreter run or mismatched circuit")
    samples = verify(receipt["traces"],signals,case["steps"])
    return dict(backend="interpreted",engine=REVISION,signals=len(signals),samples=samples,
                controller_approaches=len(prepared.logic.shell.local_banks.leads),
                command_approaches=len(prepared.logic.shell.local_banks.queue_leads),
                device_wires=len(prepared.fabric_routes.local.nets),blocks=count,settled=True,
                stream_sha256=receipt["imported_stream_sha256"],scenario_sha256=receipt["scenario_sha256"],
                trace_sha256=sha256(json.dumps(receipt["traces"],sort_keys=True).encode()).hexdigest(),
                scope="Isolated crossing wires and embedded buses with driven contacts",
                world_generated=False,complete_machine_runtime_verified=False)
