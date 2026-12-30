"""Exercise an actual placed short register pipeline without saving a world."""
from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
from random import Random
import re
import sys

from shamaos.model import Vec3


def examples(name):
    """Give each operation all-zero, all-one, boundary and mixed operands."""
    operation,width = re.fullmatch(r"([a-z]+)(\d+)",name).groups()
    width = int(width)
    mask = (1<<width)-1
    rng = Random(4213)
    old = 0
    for i in range(max(20, width if operation=="shift" else 0)):
        a,b,c,d = [rng.getrandbits(width) for _ in range(4)]
        if i==0:
            a=b=c=d=0
        if i==1:
            a=b=c=d=mask
        if i==2:
            a,b,c,d = mask,1,mask//3,mask-mask//3
        if i==3:
            a,b,c,d = mask//3,mask-mask//3,mask,1
        if operation=="shift":
            n = i % width
            a = (0x9f31 ^ (1171*n)) & mask if width==16 else a | 1<<(width-1)
            yield dict(a=a,n=n),a>>n
        elif operation=="add":
            yield dict(a=a,b=b),a+b
        elif operation=="combined":
            yield dict(a=a,b=b),(a^b)&((a|b)>>1)
        elif operation=="select":
            yield dict(a=a,b=b,s=i&1),a if i&1 else b
        elif operation=="sel":
            yield dict(a=a,b=b,c=c,d=d,sel=i%4),(d,c,b,a)[i%4]
        elif operation=="maj":
            yield dict(a=a,b=b,c=c),(a&b)|((a|b)&c)
        elif operation=="pixel":
            yield dict(old_word=a,data_in=b,mask=c),(a&~c)|(b&c)
        elif operation=="enable":
            if i&1:
                old = a
            yield dict(a=a,e=i&1),old
        elif operation=="xor":
            yield dict(a=a,b=b),a^b
        else:
            raise ValueError("missing independent datapath function")


def check(name,part,timing):
    runner = os.environ.get("SHAMA_MCHPRS_RUNNER")
    if not runner or not Path(runner).is_file():
        raise ValueError("set SHAMA_MCHPRS_RUNNER to the interpreted redstone test runner")
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tests"))
    from test_mchprs_runtime import run_case
    origin = part.bounds.min
    shifted = part.translated(Vec3(24-origin.x,16-origin.y,24-origin.z))
    ins,outs = shifted.input_ports,shifted.output_ports
    assert len(ins["clk"])==1 and set(outs)=={"q"}
    def pins(ports):
        return {f"{k}.{i}":p for k,positions in ports.items() for i,p in enumerate(positions)}
    def bits(key,value,count):
        if not 0<=value<1<<count:
            raise ValueError("invalid stimulus width")
        return {f"{key}.{i}":bool(value & (1<<i)) for i in range(count)}

    steps = []
    vectors = list(examples(name))
    launch, loads = part.input_clock_loads()["clk",0]
    if loads != timing["registers"]:
        raise ValueError("a clock load was omitted")
    # These deliberately spacious clock phases check data and isolation.
    # They make no claim about the lowest permissible operating period.
    paths = [e["max_ticks"] or 0 for group in ("input_to_register","register_to_output")
             for e in timing.get(group,())]
    duration = launch+max(240,timing["minimum_clock_period_ticks"],*paths)+64
    last = 0
    for operands,expected in vectors:
        if set(operands)!=set(ins)-{"clk"}:
            raise ValueError("datapath input inventory changed")
        drive = {}
        for k,v in operands.items():
            drive.update(bits(k,v,len(ins[k])))
        steps.append(dict(ticks=duration,drive=drive,expect=bits("q",last,len(outs["q"])),continuous=True))
        for stage in range(1 if name=="enable32" else 2):
            result = expected if stage or name=="enable32" else last
            want = bits("q",result,len(outs["q"]))
            steps.extend([dict(ticks=duration,drive={"clk.0":True},expect=want),
                          dict(ticks=duration,drive={"clk.0":False},expect=want,continuous=True)])
        last = expected
    measured = run_case(shifted.iter_placements(),pins(ins),pins(outs),steps,initial_ticks=duration*2,
                        timeout=180,runner=runner)
    if measured["has_pending_ticks_after_scenario"] or measured["backend"]!="interpreted":
        raise ValueError("the interpreted circuit did not settle")
    return dict(backend=measured["backend"], revision=measured["revision"], phase_ticks=duration,
                vectors=len(vectors), output_bits=len(outs["q"]), steps=measured["steps"],
                ticks=measured["ticks"], settled=True,
                vectors_sha256=sha256(json.dumps(vectors,sort_keys=True).encode()).hexdigest())
