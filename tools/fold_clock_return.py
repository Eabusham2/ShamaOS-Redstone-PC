"""Route the tall controller's south trunk back under its timestamp bank.

The five external controls, all contacts and prior islands remain fixed.
Thirty-three flat leads receive individual return ramps. The intact far
end is reflected along Z and lowered twelve blocks.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
from itertools import accumulate
import json
import lzma
from pathlib import Path

from shamaos.hardware import clock_control as clock
from shamaos.hardware.logic import _pose_block
from shamaos.hardware.memory import DUST, SUPPORT, repeater
from shamaos.hardware.routing import _wire_for_point
from shamaos.model import Vec3

if __package__:
    from .fold_clock_height import _ramp
    from .fold_counter_levels import _intervals, _read
else:
    from fold_clock_height import _ramp
    from fold_counter_levels import _intervals, _read


BEGIN, SEAM = 5150, 5612
SHIFT_X, SHIFT_Y, SUM_Z = 2, -12, 10736


def _isolate(states):
    """Follow the straight portion of each incoming lead back to a flat cut."""
    through = sorted((x,y) for (x,y,z),state in states.items() if z==SEAM-1 and state!=SUPPORT)
    if len(through)!=33:
        raise ValueError("expected 33 independent controller lanes")
    lines = {}
    allowed = (DUST, repeater("north"), repeater("south"))
    for x,y in through:
        last = SEAM-1
        while (last>=BEGIN and states.get((x,y-1,last))==SUPPORT
               and states.get((x,y,last)) in allowed):
            last -= 1
        start = max(BEGIN,last+3)
        wire = []
        for z in range(start,SEAM):
            if states.pop((x,y-1,z))!=SUPPORT:
                raise ValueError("unsupported controller lead")
            wire.append(states.pop((x,y,z)))
        lines[x,y] = start,wire
    return lines


def _turn(x,y,start,wire):
    """Find a short turn with a dust gap between all consecutive diodes."""
    stages = [i for i,state in enumerate(wire) if state!=DUST]
    if (len(stages)<4 or len({wire[i] for i in stages})!=1
            or min(b-a for a,b in zip(stages,stages[1:]))<2):
        raise ValueError("expected separated, unidirectional delay-one stages")
    lead,tail = stages[0],len(wire)-1-stages[-1]
    finish = SUM_Z-SEAM+1
    # At the only three-block pitch, land the west arm first. The other
    # arm descends on the way back, keeping both corner shoulders apart.
    down = 0 if x==4492 else SHIFT_Y
    choices = []
    for left in range(2,len(stages)-1):
        right = len(stages)-left
        apex = max(start+lead+1+2*(left-1)+abs(down),
                   finish+tail+1+2*(right-1)+abs(SHIFT_Y-down))
        outward = apex-start-lead-1
        back = apex-finish-tail-1
        if outward<=14*(left-1) and back<=14*(right-1):
            choices.append((apex,left,outward,back))
    if not choices:
        raise ValueError("insufficient separated delay stages for the turn")
    apex,split,outward,back = min(choices)
    first = _intervals(stages[:split],outward)
    last = _intervals(stages[split:],back)
    heights = ([y]*lead+_ramp(y,first,down)+[y+down]*3
               +_ramp(y+down,last,SHIFT_Y-down)+[y+SHIFT_Y]*tail)
    span = ([(x,z) for z in range(start,apex+1)]+[(x+1,apex)]
            +[(x+SHIFT_X,z) for z in range(apex,finish-1,-1)])
    points = [Vec3(px,h,pz) for (px,pz),h in zip(span,heights,strict=True)]
    states = [_wire_for_point(points,i) for i in range(len(points))]
    forward = wire[stages[0]]
    reflected = _pose_block(forward,True,2)
    for i in accumulate(first+[4]+last,initial=lead):
        states[i] = forward if points[i].x==x else reflected
    return zip(points,states,strict=True)


def payload():
    head,palette,records = _read(clock.TALL_TEMPLATE,clock.TALL_SHA)
    states = {(x,y,z):palette[k] for x,y,z,k in clock.RECORD.iter_unpack(records)}
    if len(states)!=head["assigned"]:
        raise ValueError("duplicate source controller position")
    lanes = _isolate(states)
    ids = {state:i for i,state in enumerate(palette)}
    reflected = {state:_pose_block(state,True,2) for state in palette}
    occupied = set()
    output = bytearray()

    def add(x,y,z,state):
        if (x,y,z) in occupied:
            raise ValueError("clock return overlaps a second conductor")
        occupied.add((x,y,z))
        output.extend(clock.RECORD.pack(x,y,z,ids.setdefault(state,len(ids))))

    for (x,y,z),state in states.items():
        if z<SEAM:
            add(x,y,z,state)
        else:
            add(x+SHIFT_X,y+SHIFT_Y,SUM_Z-z,reflected[state])
    for (x,y),(start,wire) in lanes.items():
        for p,state in _turn(x,y,start,wire):
            add(p.x,p.y-1,p.z,SUPPORT)
            add(p.x,p.y,p.z,state)
    head["max"][2] = 5533  # Existing south contact row on the upper digit.
    head["return_routing"] = dict(source_sha256=clock.TALL_SHA,seam=SEAM,lanes=len(lanes),
                                  x=SHIFT_X,y=SHIFT_Y,z_sum=SUM_Z,blocks_saved=head["assigned"]-len(occupied))
    head["assigned"] = len(occupied)
    head["palette"] = [dict(name=b.name,properties=dict(b.properties)) for b in ids]
    return json.dumps(head,sort_keys=True,separators=(",",":")).encode()+b"\n"+output


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",type=Path)
    args = parser.parse_args()
    body = payload()
    if args.output:
        blob = lzma.compress(body,preset=3)
        with args.output.open("xb") as target:
            target.write(blob)
    else:
        blob = clock.RETURN_TEMPLATE.read_bytes()
        if sha256(blob).hexdigest()!=clock.RETURN_SHA or lzma.decompress(blob)!=body:
            raise ValueError("unreviewed return routing")
    print(sha256(blob).hexdigest())
