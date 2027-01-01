"""Derive the 56-tick counter from the pinned 58-tick tall counter.

Twelve private data paths have adjacent refresh spans whose combined
length is at most thirteen blocks. Replace the redundant stage with dust.
Only the carry-arm clock and the first ring-eight clock gain a tick.
All endpoint names and original block coordinates are retained.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
import lzma
from pathlib import Path

from shamaos.hardware import raw_counter as raw
from shamaos.hardware.clock import PROFILE_56
from shamaos.hardware.memory import DUST, SUPPORT
from shamaos.model import BlockState


# Coordinates and the old Minecraft block-state orientation.
_DATA = (
    (6925,-41,3753,"west"),
    (6766,-45,3786,"north"),
    (6797,-41,3753,"west"),
    (6782,-45,3770,"south"),
    (6735,-41,3765,"east"),
    (6575,-41,3753,"east"),
    (6558,-45,3774,"south"),
    (6701,-41,3765,"west"),
    (6054,-45,3782,"north"),
    (6110,-45,3786,"south"),
    (6253,-41,3773,"west"),
    (5997,-41,3773,"west"),
)
_CLOCK = ((6130,-59,3792,"south",2),(6440,-45,3786,"north",3))


def _changes(blocks):
    edits = {}
    for x,y,z,face,delay in (*_CLOCK,*((*row,1) for row in _DATA)):
        state = BlockState.of("minecraft:repeater",powered="false",locked="false",
                              facing=face,delay=str(delay))
        if blocks[x,y,z]!=state or blocks.get((x,y-1,z))!=SUPPORT:
            raise ValueError("changed private timing stage")
        if delay!=1:
            edits[x,y,z] = BlockState.of(state.name,**dict(dict(state.properties),delay=str(delay+1)))
            continue
        # Only an untapped straight run may lose an isolation diode.
        dx,dz = (0,1) if face in ("north","south") else (1,0)
        for sign in (-1,1):
            for dy in (-1,0,1):
                if blocks.get((x+sign*dz,y+dy,z+sign*dx)) not in (None,SUPPORT):
                    raise ValueError("nearby live wire at a proposed dust location")
            neighbor = blocks.get((x+sign*dx,y,z+sign*dz))
            inward = ("west" if sign==1 else "east") if dx else ("north" if sign==1 else "south")
            if (neighbor is None or neighbor.name!=DUST.name
                    or dict(neighbor.properties).get(inward)!="side"):
                raise ValueError("counter edit loses a flat wire approach")
        edits[x,y,z] = DUST
    return edits


def payload():
    blob = raw.TALL_58_TEMPLATE.read_bytes()
    if sha256(blob).hexdigest()!=raw.TALL_58_SHA:
        raise ValueError("unreviewed 58-tick source")
    meta,data = lzma.decompress(blob).split(b"\n",1)
    head = json.loads(meta)
    if head["assigned"]!=raw.TALL_LITERAL_BLOCKS or len(data)!=head["assigned"]*raw.RECORD.size:
        raise ValueError("unexpected raw timing inventory")
    palette = [BlockState.of(row["name"],**row["properties"]) for row in head["palette"]]
    blocks = {(x,y,z):palette[k] for x,y,z,k in raw.RECORD.iter_unpack(data) if x>=5853 and y<=1}
    edits = _changes(blocks)
    ids = {s:i for i,s in enumerate(palette)}
    records = bytearray(data)
    for i,(x,y,z,_) in enumerate(raw.RECORD.iter_unpack(data)):
        replacement = edits.pop((x,y,z),None)
        if replacement is not None:
            raw.RECORD.pack_into(records,raw.RECORD.size*i,x,y,z,ids.setdefault(replacement,len(ids)))
    if edits:
        raise ValueError("missing counter stage")
    head["palette"] = [dict(name=b.name,properties=dict(b.properties)) for b in ids]
    head["private_timing"] = dict(source_sha256=raw.TALL_58_SHA,period_ticks=PROFILE_56,
                                  retimed_repeaters=len(_CLOCK),isolated_dust=len(_DATA))
    return json.dumps(head,sort_keys=True,separators=(",",":")).encode()+b"\n"+records


def verify_paths(old,updated):
    """Independently walk all 660 drivers and check the exact 13 deltas."""
    if __package__:
        from .check_counter_levels import paths
    else:
        from check_counter_levels import paths
    before,base = paths(old)
    after,now = paths(updated)
    if (base!=now or now["pins"]!=2040 or now["drivers"]!=660 or now["driven_contacts"]!=1364
            or now["constant_inhibits"]!=16 or now["longest_dust_run"]>14):
        raise ValueError("counter contact inventory or strength changed")
    edits = {
        ("port/clk","digit0.carry.arm/C"):1,
        ("digit0.clock/Y","digit0.ring8.phase0/C"):1,
    }
    for ring,phase,count in ((2,0,1),(4,0,1),(4,2,1),(4,3,1),(8,1,1),(8,7,1)):
        sink = f"digit0.ring{ring}.phase{phase}"
        edits[sink+".shift/Y",sink+"/D"] = -count
    for ring,phase,count in ((4,0,1),(4,1,2),(4,3,1),(8,0,1),(8,1,1)):
        source = f"digit0.ring{ring}.phase{(phase-1)%ring}/Q"
        sink = f"digit0.ring{ring}.phase{phase}.shift/"+("B" if (ring,phase)==(8,0) else "A")
        edits[source,sink] = -count
    for (source,sink),delay in edits.items():
        before[source][sink] += delay
    if before!=after:
        raise ValueError("a new timing change reached another raw-counter receiver")
    return dict(**now,retimed_contacts=len(edits),
                driver_arrivals_sha256=sha256(json.dumps(after,sort_keys=True,separators=(",",":")).encode()).hexdigest())


def _release_paths(part):
    """Read the complete physical release circuit, including its clock inputs."""
    from shamaos.hardware import counter_publication as pub
    from shamaos.hardware.logic import template_for
    from shamaos.hardware.partition_planner import load_mapped_module

    module,_ = load_mapped_module(part.graph.source["path"],part.top)
    cells = module["cells"]
    q = module["netnames"]["issue"]["bits"]
    issue, = (k for k,row in cells.items()
              if row["type"]=="DFF" and row["connections"]["Q"]==q)
    gate, = (k for k,row in cells.items()
             if row["connections"].get("Y")==cells[issue]["connections"]["D"])

    pins,drivers = {},set()
    for name,p in part.cell_origins.items():
        for pin,delta in template_for(part.cell_types[name]).pins.items():
            key = pub._key(p.x+delta.x,p.y+delta.y,p.z+delta.z)
            pins[key] = name,pin
            if pin in ("Y","Q"):
                drivers.add(key)
    for name,(p,) in (part.input_ports|part.output_ports).items():
        key = pub._key(p.x,p.y,p.z)
        pins[key] = "port",name
        if name in part.input_ports:
            drivers.add(key)
    if len(pins)!=60 or len(drivers)!=24:
        raise ValueError("unexpected release contact or source inventory")
    blocks = {}
    palette = {SUPPORT:0,DUST:1}
    for op in part.iter_placements():
        pos = pub._key(op.pos.x,op.pos.y,op.pos.z)
        k = palette.setdefault(op.block,len(palette))
        if blocks.setdefault(pos,k)!=k:
            raise ValueError("conflicting release states")
    if len(blocks)!=30254:
        raise ValueError("release block count changed")
    table = []
    for state in palette:
        if state.name=="minecraft:repeater":
            attrs = dict(state.properties)
            table.append((pub._DIRECTIONS[attrs["facing"]],int(attrs["delay"])))
        else:
            table.append((0,0) if state.name==DUST.name else None)
    network = blocks,table,palette[SUPPORT]
    routes,seen = {},set()
    for start in drivers:
        arrivals,sites,longest = pub._walk(network,start,set(pins))
        if not seen.isdisjoint(sites) or longest>14:
            raise ValueError("release path sharing or strength violation")
        seen.update(sites)
        for sink,ticks in arrivals.items():
            if pins[sink] in routes:
                raise ValueError("two drivers on a release pin")
            routes[pins[sink]] = pins[start],ticks
    if routes.keys()!={name for p,name in pins.items() if p not in drivers}:
        raise ValueError("missing physical release pin")
    return routes,{(issue,"D"):(18,15),(gate,"A"):(16,15),("port","request_ticket"):(158,146)}


def verify_release(old,updated):
    before,cuts = _release_paths(dict(old.children)["u_counter_release"])
    after,targets = _release_paths(dict(updated.children)["u_counter_release"])
    if targets!=cuts:
        raise ValueError("release receiver identity changed")
    for sink,(prior,shorter) in cuts.items():
        driver,delay = before[sink]
        if delay!=prior:
            raise ValueError("release source delay differs")
        before[sink] = driver,shorter
    if before!=after:
        raise ValueError("release change reached another path")
    return dict(driven_contacts=len(after),shortened_data_contacts=len(cuts))


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",type=Path)
    args = parser.parse_args()
    canonical = payload()
    if args.output:
        packed = lzma.compress(canonical,preset=3)
        with args.output.open("xb") as file:
            file.write(packed)
    else:
        packed = raw.TALL_56_TEMPLATE.read_bytes()
        if sha256(packed).hexdigest()!=raw.TALL_56_SHA or lzma.decompress(packed)!=canonical:
            raise ValueError("unreviewed 56-tick counter layout")
    print(sha256(packed).hexdigest())
