"""Replay the generated 64-bit binary timer with the pinned native interpreter.

Cold and pause runs use only the public inputs. The two long-carry tests
use a one-edge preload beside selected D pins with an actual redstone
block. Withdraw every fixture input and drain before counting. This makes
a real rollover observable without simulating 2**64 input pulses.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
from itertools import product
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from shamaos.hardware.binary_counter import (
    PUBLICATION_TICKS, TICKET_TICKS, VALID_TICKS, place_binary_counter,
)
from shamaos.hardware.clock import PROFILE_42, PROFILE_56
from shamaos.model import Vec3

if __package__:
    from .check_clock_rate_58 import _changes, _xyz, register_receipt
    from .check_counter_publication import REVISION, stream_case
    from .check_counter_rate_58 import _run
else:
    from check_clock_rate_58 import _changes, _xyz, register_receipt
    from check_counter_publication import REVISION, stream_case
    from check_counter_rate_58 import _run


def logic_check():
    """Relate the reachable source digit and carry arm to binary addition."""
    rings = [[False]*length for length in (1,2,4,8)]
    arm = False
    for n in range(16):
        value = sum(int(row[-1])<<i for i,row in enumerate(rings))
        fourteen = rings[3][6] and not rings[3][5]
        if value!=n or arm!=(n==15) or fourteen!=(n==14):
            raise ValueError("source phase recurrence differs from binary")
        for reset,advance in product((False,True),repeat=2):
            # An admitted reset clears all sixteen digits irrespective
            # of the carry. A blocked digit holds its complete state.
            if reset:
                after = [[False]*len(row) for row in rings]
                next_arm = False
            elif advance:
                after = [[not row[-1],*row[:-1]] for row in rings]
                next_arm = fourteen
            else:
                after,next_arm = rings,arm
            c = int(advance)
            binary = 0
            for i in range(4):
                q = (value>>i)&1
                binary |= int(bool(q^c) and not reset)<<i
                c &= q
            if (binary!=sum(int(row[-1])<<i for i,row in enumerate(after))
                    or next_arm!=(binary==15) or bool(c)!=(arm and advance)):
                raise ValueError("counter recurrence is not equivalent on reachable inputs")
        rings = [[not row[-1],*row[:-1]] for row in rings]
        arm = fourteen
    if arm or any(any(row) for row in rings):
        raise ValueError("unclosed digit orbit")
    return dict(reachable_digit_states=16,digit_transitions=64)


def _fixture(counter,seed):
    palette,blocks = {},{}
    for op in counter.iter_placements():
        p = _xyz(op.pos)
        if p in blocks:
            raise ValueError("duplicate binary timer block")
        blocks[p] = palette.setdefault(op.block,len(palette))
    inputs = {name:_xyz(pin) for name,(pin,) in counter.input_ports.items()}
    pins = counter.probes
    keys = [f"{i}/{name}" for i in range(64) for name in ("q","emit","delay")]
    keys += ["gate/valid","gate/ticket"]
    outputs = {f"{name}_{p}":_xyz(pins[f"{name}.{p}"]) for name in keys for p in "CDQ"}
    for name,points in counter.output_ports.items():
        for i,point in enumerate(points):
            outputs[name+str(i) if name=="value" else name] = _xyz(point)
    if len(outputs)!=648 or len(set(outputs.values()))!=648:
        raise ValueError("incomplete counter observation")
    hooks = {}
    if seed is not None:
        for i in range(64):
            if seed&(1<<i):
                # The sparse runner places a block south of this location.
                p = pins[f"{i}/q.D"].offset(dx=1 if i>=32 else -1)
                if _xyz(p) in blocks:
                    raise ValueError("preload would replace generated hardware")
                hooks[f"fixture{i}"] = _xyz(p.offset(dz=-1))
    states = [dict(name=b.name,properties=dict(b.properties)) for b in palette]
    return states,blocks,inputs|hooks,outputs,keys,hooks


def _scenario(inputs,outputs,hooks,events,seed,period=PROFILE_56):
    steps,rises,sampled = [],[],[]
    elapsed = 0

    def drive(ticks,**levels):
        nonlocal elapsed
        elapsed += ticks
        steps.append(dict(ticks=ticks,drive=levels))

    if seed is not None:
        drive(156,rst=True,**dict.fromkeys(hooks,True))
        rises.append(elapsed)
        sampled.append((True,False))
        drive(period//2,clk=True)
        drive(4300,clk=False)
        drive(240,rst=False,**dict.fromkeys(hooks,False))
    drive(800,rst=events[0][0],request_ticket=events[0][1])
    for i,(reset,ticket,extra) in enumerate(events):
        rises.append(elapsed)
        sampled.append((reset,ticket))
        drive(period//2,clk=True)
        rst,tag,_ = events[min(i+1,len(events)-1)]
        drive(period//2+extra,clk=False,rst=rst,request_ticket=tag)
    drive(4500)
    return dict(inputs=inputs,outputs=outputs,steps=steps,initial_ticks=0,capture_trace=True),rises,sampled


def _verify(traces,keys,rises,sampled,seed,proof):
    clocks = proof["source_to_clock_ticks"]
    due = {"gate/valid":26,"gate/ticket":41}
    due.update({f"{i}/{role}":delay for i,delay in enumerate(clocks) for role in ("q","emit","delay")})
    registers = {}
    for key in keys:
        expected = [t+due[key]-1+d for t in rises for d in (0,proof['raw_period_ticks']//2)]
        if _changes(traces[key+"_C"])!=expected:
            raise ValueError(f"incomplete or mistimed receiver clock at {key}")
        registers[key] = register_receipt(traces,key)
    words = []
    count = 0
    for n,(tick,(reset,ticket)) in enumerate(zip(rises,sampled,strict=True)):
        preload = seed is not None and n==0
        value = seed if preload else 0 if reset else (count+1)%(1<<64)
        if (traces["gate/valid_D"][tick+25]!=reset or traces["gate/ticket_D"][tick+40]!=ticket):
            raise ValueError("incorrect sampling phase for a reset input")
        carry = 1
        for bit,t in enumerate(clocks):
            carry &= (count>>bit)&1
            for name,want in (("q",(value>>bit)&1),("emit",carry),("delay",reset)):
                if traces[f"{bit}/{name}_D"][tick+t-1]!=want:
                    raise ValueError(f"incorrect {name} at raw edge {n}, bit {bit}")
        words.append(value)
        count = value

    def every_tick(key,delay,values):
        signal = traces[key]
        transitions = [t+delay-1 for i,t in enumerate(rises)
                       if values[i]!=(values[i-1] if i else False)]
        if signal[0] or _changes(signal)!=transitions:
            raise ValueError(f"spurious or missing transition at {key}")

    for i in range(64):
        every_tick(f"value{i}",PUBLICATION_TICKS,[bool(word&(1<<i)) for word in words])
    for i,(key,delay) in enumerate((("cleared_valid",VALID_TICKS),("cleared_ticket",TICKET_TICKS))):
        every_tick(key,delay,[pair[i] for pair in sampled])
    return dict(words=words,captures=sum(v["captures"] for v in registers.values()),
                minimum_setup=min(v["minimum_setup"] for v in registers.values()),
                minimum_hold=min(v["minimum_hold"] for v in registers.values()),
                minimum_phase=min(v["minimum_phase"] for v in registers.values()),
                registers=registers)


def replay(counter,runner,events,*,seed=None):
    states,blocks,inputs,outputs,keys,hooks = _fixture(counter,seed)
    case,rises,sampled = _scenario(inputs,outputs,hooks,events,seed,counter.raw_period_ticks)
    proof = counter.publication()
    with TemporaryDirectory() as folder:
        root = Path(folder)
        stream_case(root/"counter.jsonl",dict(scope="binary timer",geometry=proof["geometry_sha256"]),states,blocks)
        traces,report = _run(root,runner,case,len(blocks))
    return dict(**report,**_verify(traces,keys,rises,sampled,seed,proof),preloaded_word=seed,
                test_only_drives=len(hooks),raw_edges=rises)


def compare(mapped,runner,period=PROFILE_56):
    timer = place_binary_counter(mapped,origin=Vec3(0,0,0),raw_period_ticks=period)
    cold = [(True,False,0)]*2+[(False,False,0)]*19+[(True,True,0)]*2+[(False,True,0)]*3
    long_carry = [(False,False,0)]*10+[(True,True,0)]*2+[(False,True,0)]*5
    pause = [(False,False,0),(False,False,4050),(False,False,0),(True,True,600),
             (True,True,0),(False,True,4),(False,True,0),(True,False,4050),(False,False,0)]
    cases = {}
    for name,events,initial in (("cold",cold,None),("pause",pause,None),
            ("sign",long_carry,(1<<63)-3),("wrap",long_carry,(1<<64)-4)):
        cases[name] = replay(timer,runner,events,seed=initial)
    return dict(scope="Standalone timer. No controller, attached CPU or saved world.",
                engine=REVISION,backend="interpreted",logic=logic_check(),publication=timer.publication(),
                complete_machine_runtime_verified=False,world_generated=False,cases=cases)


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw-period",type=int,choices=(PROFILE_42,PROFILE_56),default=PROFILE_56)
    parser.add_argument("--mapped",type=Path,required=True)
    parser.add_argument("--runner",type=Path,required=True)
    parser.add_argument("--report",type=Path,required=True)
    args = parser.parse_args()
    data = compare(args.mapped,args.runner.resolve(),args.raw_period)
    args.report.parent.mkdir(exist_ok=True,parents=True)
    args.report.write_text(json.dumps(data,sort_keys=True,indent=2)+"\n")
