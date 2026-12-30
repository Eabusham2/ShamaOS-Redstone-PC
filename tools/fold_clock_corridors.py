"""Rebuild the optional compact clock from both pinned folded templates.

Move complete sections rigidly, rebuilding only the isolated flat wires
between them. No placement, saved game or timing qualification is implied.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
import json
import lzma
from pathlib import Path

from shamaos.hardware import clock_control as clock, raw_counter as raw, speed_selector
from shamaos.hardware.memory import DUST, SUPPORT, repeater
from shamaos.model import BlockState
from shamaos.size_floor import _phases

if __package__:
    from .fold_counter import CARDINAL, _check_line
else:
    from fold_counter import CARDINAL, _check_line


@dataclass(frozen=True)
class Cut:
    axis: int  # 0 for X, 2 for Z
    first: int
    stop: int
    width: int
    lanes: int

    @property
    def saved(self):
        return self.stop-self.first-self.width


# Source coordinates in folded_counter.blocks.xz. Stay north of the reset
# receipt, and east of the four fixed digits plus the divider publication.
DIGITS = tuple(Cut(0, 7117+1218*i, 7164+1218*i, 18, 3) for i in range(11))
RETURNS = (Cut(2,3778,3818,24,176), Cut(2,3952,4032,54,175), Cut(2,4049,4089,18,143))
TOWER = (Cut(2,5862,5966,24,14),)


def _slots(original, old_size, length, corners):
    """Preserve both refreshes and every originally separated diode pair."""
    lo, high = original[0], length-old_size+original[-1]
    if high <= lo:
        return None
    # The set at each index contains every straight location from which
    # the remaining stages can still reach the fixed final refresh.
    allowed = ((1 << (high+1))-1) & ~sum(1 << i for i in corners)
    reach = [0]*len(original)
    reach[-1] = 1 << high
    for j in range(len(original)-2,-1,-1):
        spacing = min(2, original[j+1]-original[j])
        choices = 0
        for gap in range(spacing,15):
            choices |= reach[j+1] >> gap
        reach[j] = choices & allowed
        if not reach[j]:
            return None
    if not reach[0] & (1 << lo):
        return None
    positions = [lo]
    for j in range(1,len(original)):
        spacing = min(2, original[j]-original[j-1])
        ideal = lo + round((high-lo)*j/(len(original)-1))
        choices = (p for p in range(positions[-1]+spacing,positions[-1]+15) if reach[j] & (1 << p))
        positions.append(min(choices, key=lambda p: abs(ideal-p)))
    return positions


def _shape(pitch, positions, old_size, limit):
    """A rectangular detour adds two straight legs per lateral block."""
    lead, tail = positions[0], old_size-1-positions[-1]
    direct = _slots(positions,old_size,pitch,())
    if direct:
        return [(0,i) for i in range(pitch)], direct
    first = max(2,lead+1)
    last = min(pitch-3,pitch-tail-2)
    minimum=lead+tail+1+sum(min(j-i,2) for i,j in zip(positions,positions[1:]))
    for width in range(max(2,(minimum-pitch+1)//2),limit+1):
        length = pitch + 2*width
        for a in range(first,last-1):
            for b in range(last,a+1,-1):
                turns = (a, a+width, b+width, b+2*width)
                hot = _slots(positions,old_size,length,turns)
                if not hot:
                    continue
                path = ([(0,j) for j in range(a+1)] +
                        [(j,a) for j in range(1,width+1)] +
                        [(width,j) for j in range(a+1,b+1)] +
                        [(j,b) for j in range(width-1,-1,-1)] +
                        [(0,j) for j in range(b+1,pitch)])
                return path, hot
    raise ValueError(f"no isolated detour for {old_size} -> {pitch} with {len(positions)} stages")


@lru_cache(maxsize=1024)
def shorten(old, pitch, horizontal, limit):
    """Keep polarity, delay sequence and both end segments of a flat line."""
    nominal = (1,0) if horizontal else (0,1)
    opposite = (-nominal[0],-nominal[1])
    directions = {CARDINAL[nominal]:-1, CARDINAL[opposite]:1}
    stages, delays, signs = [], [], set()
    for i, block in enumerate(old):
        if block == DUST:
            continue
        props = dict(block.properties)
        if (block.name != "minecraft:repeater" or props.get("facing") not in directions
                or props.get("locked") != "false" or props.get("powered") != "false"):
            raise ValueError("nonlinear or active component in a trial corridor")
        stages.append(i)
        delays.append(int(props["delay"]))
        signs.add(directions[props["facing"]])
    if len(stages)<2 or len(signs)!=1:
        raise ValueError("missing refreshes or mixed signal directions")
    path, hot = _shape(pitch,stages,len(old),limit)
    if horizontal:
        path = [(z,x) for x,z in path]
    sign, = signs
    states = [DUST]*len(path)
    for pos, delay in zip(hot,delays,strict=True):
        dx,dz = nominal if pos==0 else (path[pos][0]-path[pos-1][0],path[pos][1]-path[pos-1][1])
        states[pos] = repeater(CARDINAL[sign*dx,sign*dz],delay=delay)
    _check_line(list(old),path,states,horizontal)
    if any((j-i>1 and b-a==1) for i,j,a,b in zip(stages,stages[1:],hot,hot[1:])):
        raise ValueError("trial introduced a directly coupled diode pair")
    return tuple(path),tuple(states),len(stages),sum(delays)


@dataclass
class Trial:
    header: dict
    records: bytearray
    lines: list
    stats: dict

    def encode(self):
        return json.dumps(self.header,sort_keys=True,separators=(",",":")).encode()+b"\n"+self.records


def counter_point(x,y,z):
    """Map one point outside the cuts independently of the packing tables."""
    if any(c.first<=x<c.stop for c in DIGITS) or any(c.first<=z<c.stop for c in RETURNS):
        raise ValueError("a counter cell intersects a shortened wire")
    return (x-sum(c.saved for c in DIGITS if x>=c.stop),y,
            z+sum(c.saved for c in RETURNS if z<c.first))


def _source(counter):
    owner = raw if counter else clock
    packed = owner.FOLDED_TEMPLATE.read_bytes()
    if sha256(packed).hexdigest()!=owner.FOLDED_SHA:
        raise ValueError("unexpected folded template")
    if not counter:
        clock.check_step_corridors(clock.TEMPLATE.read_bytes(),packed)
    metadata, records = lzma.decompress(packed).split(b"\n",1)
    header = json.loads(metadata)
    if len(records)!=header["assigned"]*owner.RECORD.size:
        raise ValueError("unexpected source inventory")
    return header, records


def pack(*, counter=True, cuts=None):
    """Construct the trial entirely in memory. Keep the south face fixed."""
    if cuts is None:
        cuts = DIGITS+RETURNS if counter else TOWER
    header, records = _source(counter)
    palette = [BlockState.of(p["name"],**p["properties"]) for p in header["palette"]]
    ids = {p:i for i,p in enumerate(palette)}
    lookup = {0:{},2:{}}
    maps = {}
    for cut in cuts:
        if cut.saved<=0 or cut.width<3:
            raise ValueError("invalid trial dimensions")
        for i in range(cut.first,cut.stop):
            if i in lookup[cut.axis]:
                raise ValueError("overlapping trial corridors")
            lookup[cut.axis][i]=cut
    for axis in (0,2):
        west = counter and axis==2
        maps[axis] = {i:i+sum(c.saved if west else -c.saved for c in cuts
                              if c.axis==axis and (i<c.first if west else i>=c.stop))
                      for i in range(header["min"][axis],header["max"][axis]+1)}
    xcuts,zcuts = lookup[0],lookup[2]
    xmap,zmap = maps[0],maps[2]
    def move(point):
        x,y,z = point
        if x in xcuts or z in zcuts:
            raise ValueError("contact inside a trial corridor")
        return [xmap[x],y,zmap[z]]

    strips = {cut:defaultdict(dict) for cut in cuts}
    result = bytearray()
    write = raw.RECORD.pack
    for x,y,z,k in raw.RECORD.iter_unpack(records):
        cut = xcuts.get(x) or zcuts.get(z)
        if cut is None:
            result.extend(write(xmap[x],y,zmap[z],k))
            continue
        if x in xcuts and z in zcuts:
            raise ValueError("a trial lane crosses another cut")
        lateral, pos = (x,z) if cut.axis==2 else (z,x)
        row = strips[cut][lateral,y]
        if pos in row:
            raise ValueError("repeated source position")
        row[pos] = k

    lines, stats = [], Counter()
    for cut, channels in strips.items():
        indices = range(cut.first,cut.stop)
        if any(row.keys()!=set(indices) for row in channels.values()):
            raise ValueError("incomplete lane or branch in a trial corridor")
        active = {p for p,row in channels.items() if row[cut.first]!=ids[SUPPORT]}
        if (len(active)!=cut.lanes or len(channels)!=2*len(active) or
                any(set(channels.get((x,y-1),{}).values())!={ids[SUPPORT]} for x,y in active)):
            raise ValueError("missing supports or unexpected active lanes")
        horizontal = cut.axis==0
        for lateral,y in sorted(active):
            old = tuple(palette[channels[lateral,y][i]] for i in indices)
            # All detours face east (Z corridors) or south (X corridors).
            # Even at a bend we keep one clear column between neighboring
            # traces, including supports and diagonally adjacent levels.
            neighbors = [p-lateral for p,q in active if p>lateral and abs(q-y)<=2]
            edge = min(neighbors,default=66)-2
            if edge<0:
                raise ValueError("adjacent delay lines")
            path, states, count, ticks = shorten(old,cut.width,horizontal,min(64,edge))
            if horizontal:
                x0,z0=xmap[cut.first],zmap[lateral]
            else:
                x0,z0=xmap[lateral],zmap[cut.first]+(cut.saved if counter else 0)
            for (dx,dz),state in zip(path,states,strict=True):
                index=ids.setdefault(state,len(ids))
                result.extend(write(x0+dx,y-1,z0+dz,ids[SUPPORT]))
                result.extend(write(x0+dx,y,z0+dz,index))
            lines.append((cut,lateral,y,old,path,states))
            stats.update(lines=1,detours=int(len(path)>cut.width),diodes=count,ticks=ticks,
                         blocks_saved=2*(len(old)-len(path)))
    if counter:
        for key in ("binary","source","source_tag","logical_cell_origins"):
            header[key]={name:move(point) for name,point in header[key].items()}
        for gate in header["auxiliary"]:
            gate["origin"]=move(gate["origin"])
    else:
        fixed = [*header["inputs"].values(),*header["child_origins"].values()]
        fixed.extend(p for bus in header["outputs"].values() for p in bus)
        fixed.extend(cell["origin"] for cell in header["wrapper_cells"].values())
        for route in header["external_routes"].values():
            fixed.extend((route["source"],*route["sinks"]))
        if any(move(p)!=p for p in fixed):
            raise ValueError("trial moved a controller contact")
    header["min"],header["max"]=move(header["min"]),move(header["max"])
    header["palette"]=[dict(name=p.name,properties=dict(p.properties)) for p in ids]
    header["assigned"]-=stats["blocks_saved"]
    if len(result)!=header["assigned"]*raw.RECORD.size:
        raise ValueError("trial inventory mismatch")
    header["compaction"] = dict(stats, source_sha256=(raw if counter else clock).FOLDED_SHA,
                                cuts=[vars(c) for c in cuts],native_runtime_verified=False)
    return Trial(header,result,lines,dict(stats))


def verify_counter(trial):
    """Independently reconstruct all edited paths from the encoded output."""
    original, records = _source(True)
    palette = [BlockState.of(p["name"],**p["properties"]) for p in original["palette"]]
    # Compare the complete descriptor, including every moved native cell.
    for key in ("min","max"):
        original[key]=list(counter_point(*original[key]))
    for key in ("binary","source","source_tag","logical_cell_origins"):
        original[key]={k:list(counter_point(*p)) for k,p in original[key].items()}
    for gate in original["auxiliary"]:
        gate["origin"]=list(counter_point(*gate["origin"]))
    header = dict(trial.header)
    proof = header.pop("compaction")
    header["assigned"] += proof["blocks_saved"]
    if (original!=header or proof["source_sha256"]!=raw.FOLDED_SHA
            or proof["cuts"]!=[vars(c) for c in DIGITS+RETURNS]):
        raise ValueError("compact counter moved a contact or role incorrectly")

    old_bands, new_bands = ({0:{},2:{}} for _ in range(2))
    strips, outputs, starts = {},{},{}
    for cut in DIGITS+RETURNS:
        if cut.axis==0:
            start=counter_point(cut.first-1,0,0)[0]+1
        else:
            start=counter_point(0,0,cut.stop)[2]-cut.width
        starts[cut]=start
        old_bands[cut.axis].update(dict.fromkeys(range(cut.first,cut.stop),cut))
        new_bands[cut.axis].update(dict.fromkeys(range(start,start+cut.width),cut))
        strips[cut]=defaultdict(lambda: {})
        outputs[cut]={}
    xmap={x:counter_point(x,0,0)[0] for x in range(-124,20515) if x not in old_bands[0]}
    zmap={z:counter_point(0,0,z)[2] for z in range(3653,4618) if z not in old_bands[2]}
    after = raw.RECORD.iter_unpack(trial.records)
    # The constant part is serialized in source order. Comparing every
    # record here binds every gate, stair, receipt and untouched wire.
    for x,y,z,k in raw.RECORD.iter_unpack(records):
        cut = old_bands[0].get(x) or old_bands[2].get(z)
        if cut is None:
            if next(after,None)!=(xmap[x],y,zmap[z],k):
                raise ValueError("changed block outside a compact counter cut")
        elif palette[k]!=SUPPORT:
            lane,along = (xmap[x],z) if cut.axis==2 else (zmap[z],x)
            strips[cut][lane,y][along]=palette[k]
    for x,y,z,k in after:
        cut = new_bands[0].get(x) or new_bands[2].get(z)
        if cut is None or (x,y,z) in outputs[cut]:
            raise ValueError("duplicate or misplaced counter block")
        outputs[cut][x,y,z]=palette[k]
    totals=Counter()
    for cut,strip in strips.items():
        lines={key:[values[i] for i in range(cut.first,cut.stop)] for key,values in strip.items()}
        if len(lines)!=cut.lanes:
            raise ValueError("compact counter changed the number of independent signals")
        totals.update(clock.check_detours(lines,outputs[cut],axis=cut.axis,
                                          start=starts[cut],stop=starts[cut]+cut.width))
    if any(proof.get(k)!=n for k,n in totals.items()):
        raise ValueError("compact counter diode inventory changed")
    return dict(totals)


def projection(counter,controller):
    """Count actual stored X/Z coordinates, including the selector, at all 256 offsets."""
    west, east = controller.header["min"][0], counter.header["max"][0]
    north, south = counter.header["min"][2], controller.header["max"][2]
    width = east-west+1
    occupied, rows = {}, {}
    counter_pins = {tuple(p) for name in ("binary","source") for p in counter.header[name].values()}
    counter_pins.update((p.x,p.y,p.z) for p in raw.RECEIPT_PORTS.values())
    if len(counter_pins)!=69:
        raise ValueError("wrong number of counter contacts")
    unpowered = dict(DUST.properties)
    def mark(x,y,z):
        if not west<=x<=east or not north<=z<=south or not -60<=y<=152:
            raise ValueError("clock block outside compact envelope")
        i=x-west
        mask = 1<<i
        prior = occupied.get((y,z),0)
        if prior & mask:
            raise ValueError("overlapping clock block")
        occupied[y,z]=prior | mask
        if z not in rows:
            rows[z]=bytearray((width+7)//8)
        rows[z][i>>3] |= 1<<(i&7)
    for part in (counter,controller):
        if len(part.records)!=part.header["assigned"]*raw.RECORD.size:
            raise ValueError("clock inventory changed")
        for x,y,z,k in raw.RECORD.iter_unpack(part.records):
            if part is counter:
                if y>1 and x>3500:
                    raise ValueError("high counter blocks obstruct the shelf")
                if z==4617 and (x,y,z) in counter_pins:
                    if part.header["palette"][k]!=dict(name=DUST.name,properties=unpowered):
                        raise ValueError("counter contact is no longer isolated dust")
                    counter_pins.remove((x,y,z))
            if part is controller and (x,y,z) in speed_selector.CUT:
                continue
            mark(x,y,z)
    if counter_pins:
        raise ValueError("missing counter contact")
    for p,_ in speed_selector.states():
        mark(p.x,p.y,p.z)
    count = sum(r.bit_count() for r in occupied.values())
    if count!=counter.header["assigned"]+controller.header["assigned"]+speed_selector.NET_BLOCKS:
        raise ValueError("incorrect clock inventory with selector")
    return _phases(rows,west,width)


def verify(counter,controller):
    """Compare the pinned files with fresh outputs without generating a world."""
    from shamaos.size_floor import _stored_clock

    for part,owner in ((counter,raw),(controller,clock)):
        packed=owner.COMPACT_TEMPLATE.read_bytes()
        if sha256(packed).hexdigest()!=owner.COMPACT_SHA or lzma.decompress(packed)!=part.encode():
            raise ValueError("compact template does not reproduce the pinned records")
    counts = verify_counter(counter)
    clock.check_compact_step(clock.FOLDED_TEMPLATE.read_bytes(),clock.COMPACT_TEMPLATE.read_bytes())
    palette = [BlockState.of(p["name"],**p["properties"]) for p in controller.header["palette"]]
    speed_selector.audit_template(clock.RECORD.iter_unpack(controller.records),palette)
    old = _stored_clock(clock.FOLDED_TEMPLATE.read_bytes(), raw.FOLDED_TEMPLATE.read_bytes())["counts"]
    new = projection(counter,controller)
    saved = [old[x][z]-new[x][z] for x in range(16) for z in range(16)]
    if min(saved)<=0:
        raise ValueError("a chunk placement regressed")
    return dict(counter=counts, controller=controller.stats,
                dimensions=[counter.header["max"][0]-controller.header["min"][0]+1,
                            controller.header["max"][1]-controller.header["min"][1]+1,
                            controller.header["max"][2]-counter.header["min"][2]+1],
                alignments=len(saved), minimum_chunks=min(map(min,new)), maximum_chunks=max(map(max,new)),
                minimum_saved=min(saved),maximum_saved=max(saved),
                scope="Stored clock templates and selector only", runtime_verified=False)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",type=Path,help="new directory for the rebuilt assets")
    args=parser.parse_args()
    counter,controller=pack(),pack(counter=False)
    report=verify(counter,controller)
    if args.output:
        args.output.mkdir(parents=True,exist_ok=False)
        for part,owner in ((counter,raw),(controller,clock)):
            (args.output/owner.COMPACT_TEMPLATE.name).write_bytes(lzma.compress(part.encode(),preset=3))
    print(json.dumps(report,indent=2,sort_keys=True))
