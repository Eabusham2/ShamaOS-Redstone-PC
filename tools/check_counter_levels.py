"""Audit the three-plane counter independently against the compact reference.

The geometry audit checks every stored block, six new stair runs and the
clearance between levels. The path audit reconstructs all 660 drivers and
all 1,364 driven pin arrivals in both layouts. Neither is a game-world run.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
import lzma
from pathlib import Path
from tempfile import TemporaryDirectory

from shamaos.hardware import clock_control as clock, counter_publication as pub
from shamaos.hardware import raw_counter as raw, speed_selector
from shamaos.hardware.logic import template_for
from shamaos.hardware.memory import DUST, SUPPORT
from shamaos.hardware.routing import _wire_for_point
from shamaos.hardware.shell_clock import _check_step_source
from shamaos.model import BlockState, Vec3
from shamaos.size_floor import clock_size
from shamaos.system_build import clock_control_artifacts, synthesize_partition

if __package__:
    from . import fold_counter_levels as folding
else:
    import fold_counter_levels as folding

ROOT = Path(__file__).resolve().parents[1]
CUTS = (7117, 13062)
Z_LANES = (4141, 4161, 4251)
WEST = -194


def _move(x, y, z):
    if x < 7117:
        return x, y, z
    if 7135 <= x < 13062:
        return 13601-x, y+68, z
    if x >= 13080:
        return x-12723, y+136, z
    raise ValueError("native counter role intersects a wire corridor")


def _snapshot(path, expected):
    blob = path.read_bytes()
    if sha256(blob).hexdigest() != expected:
        raise ValueError("counter audit requires pinned assets")
    meta, records = lzma.decompress(blob).split(b"\n", 1)
    head = json.loads(meta)
    if len(records) != head["assigned"]*raw.RECORD.size:
        raise ValueError("counter inventory changed")
    return head, records


def _reflect(item):
    swap = {"east": "west", "west": "east"}
    attrs = {swap.get(k,k): swap.get(v,v) if k=="facing" else v
             for k,v in item["properties"].items()}
    return dict(name=item["name"],properties=attrs)


def _put(plane, x, y, z):
    if not WEST <= x <= 7472 or not -60 <= y <= 152 or not 3717 <= z <= 5886:
        raise ValueError("counter block outside controller bounds")
    mask = 1 << (x-WEST)
    row = plane.get((y,z),0)
    if row & mask:
        raise ValueError("duplicate block on counter level")
    plane[y,z] = row | mask


def _separate(planes):
    """Require an air gap around arbitrary unrelated live and supporting blocks."""
    for i,a in enumerate(planes):
        for b in planes[i+1:]:
            for (y,z),row in a.items():
                halo = row | (row << 1) | (row >> 1)
                if any(halo & b.get((y+dy,z+dz),0)
                       for dy in range(-2,3) for dz in (-1,0,1)):
                    raise ValueError("unrelated counter levels could interact")


def _verify_stair(path, source, direction):
    before = folding.signature(source,1,1)
    after = folding.signature(path,direction,-direction)
    if before!=after:
        raise ValueError("clock stair changed its diode sequence or margins")
    def runs(items):
        indices = [i for i,(_,b) in enumerate(items) if b.name!=DUST.name]
        return [b-a==1 for a,b in zip(indices,indices[1:])]
    if runs(path)!=runs(source):
        raise ValueError("clock stair changed a directly coupled stage")
    points = [Vec3(*p) for p,_ in path]
    for i,(_,state) in enumerate(path):
        if state.name==DUST.name and state!=_wire_for_point(points,i):
            raise ValueError("clock stair has an incorrect climbing arm")
    return after[2]


def _read_stairs(live, bodies, originals):
    """Follow actual neighbors and account for all allowed cross-plane contacts."""
    support = {p for p,b in live.items() if b==SUPPORT}
    wires = live.keys()-support
    if support!={(x,y-1,z) for x,y,z in wires}:
        raise ValueError("missing or stray clock stair support")
    remaining = set(wires)
    visits = []
    for seam,direction,source in originals:
        z0 = source[0][0][2]
        first = _move(seam-1000,-59,z0)
        x,y,z = _move(seam+18,-59,z0)
        end = x+direction,y,z
        previous,point = None,first
        path = []
        while True:
            if point not in remaining:
                raise ValueError("disconnected, cyclic or shared stair")
            remaining.remove(point)
            x,y,z = point
            path.append((point,live[point]))
            # A cut meets a body only through the original two socket
            # columns. Include the solid support in the exclusion volume.
            expected = (x-direction,y,z) if point in (first,end) else None
            touches = set()
            adjacent = []
            for dx,dz in ((0,0),(0,1),(0,-1),(1,0),(-1,0)):
                mask = 1 << (x+dx-WEST)
                for dy in range(-2,3):
                    q = x+dx,y+dy,z+dz
                    if any(row.get((q[1],q[2]),0)&mask for row in bodies):
                        touches.add(q)
                    if q in wires and (dx or dz) and abs(dy)<=1 and q!=previous:
                        adjacent.append(q)
            allowed = set() if expected is None else {expected,(expected[0],expected[1]-1,expected[2])}
            if touches!=allowed:
                raise ValueError(f"unplanned stair connection at {point} ({touches}, want {allowed})")
            if point==end and not adjacent:
                break
            if len(adjacent)!=1 or point==end:
                raise ValueError("unexpected clock stair branch")
            nxt, = adjacent
            lower = min((nxt,point),key=lambda p:p[1])
            if nxt[1]!=y and (lower[0],lower[1]+1,lower[2]) in live:
                raise ValueError("blocked climbing dust")
            previous,point = point,nxt
        stages = _verify_stair(path,source,direction)
        visits.append(dict(seam=seam,z=z0,old_positions=len(source),new_positions=len(path),
                           diodes=len(stages),ticks=sum(stages)))
    if remaining:
        raise ValueError("extra conductors on clock stair")
    return visits


def geometry():
    prior, records = _snapshot(raw.COMPACT_TEMPLATE,raw.COMPACT_SHA)
    meta, after = _snapshot(raw.NARROW_TEMPLATE,raw.NARROW_SHA)
    for key in ("source","source_tag","binary","logical_cell_origins"):
        if {k:list(_move(*v)) for k,v in prior[key].items()}!=meta[key]:
            raise ValueError("counter terminal or role moved off its assigned level")
    for old,new in zip(prior["auxiliary"],meta["auxiliary"],strict=True):
        target=dict(old,origin=list(_move(*old["origin"])))
        if 7135<=old["origin"][0]<13062:
            target["mirror"]=True
        if target!=new:
            raise ValueError("rotated or reflected counter register changed")
    pins = {tuple(p) for p in meta["source"].values()} | {tuple(p) for p in meta["binary"].values()}
    pins.update((p.x,p.y,p.z) for p in raw.RECEIPT_PORTS.values())
    if len(pins)!=69:
        raise ValueError("incorrect or aliased counter contacts")
    palette = [BlockState.of(p["name"],**p["properties"]) for p in prior["palette"]]
    dest = [BlockState.of(p["name"],**p["properties"]) for p in meta["palette"]]
    same = [dest.index(b) for b in palette]
    flipped = [meta["palette"].index(_reflect(item)) for item in prior["palette"]]
    sections = {seam:{} for seam in CUTS}
    bands = [{},{},{}]
    next_block = raw.RECORD.iter_unpack(after)
    stable = 0
    for x,y,z,k in raw.RECORD.iter_unpack(records):
        seam = 7117 if x<7135 else 13062
        if (seam<=x<seam+18 or
                (seam-1000<=x<seam and z in Z_LANES and y in (-60,-59))):
            sections[seam][x,y,z]=palette[k]
            continue
        tier = 0 if x < 7117 else 1 if x < 13062 else 2
        a,b,c = _move(x,y,z)
        code = (flipped if tier==1 else same)[k]
        if next(next_block,None)!=(a,b,c,code):
            raise ValueError("changed counter circuitry outside the six wires")
        if (a,b,c) in pins:
            if dest[code]!=DUST or c!=4617:
                raise ValueError("lost south-facing counter point")
            pins.remove((a,b,c))
        _put(bands[tier],a,b,c)
        stable+=1
    if pins:
        raise ValueError("unreached counter pin")
    changed = {}
    for x,y,z,k in next_block:
        if (x,y,z) in changed:
            raise ValueError("duplicated folded stair block")
        changed[x,y,z] = dest[k]
    wrapper, extra = _snapshot(clock.COMPACT_TEMPLATE,clock.COMPACT_SHA)
    for x,y,z,k in raw.RECORD.iter_unpack(extra):
        if (x,y,z) not in speed_selector.CUT:
            _put(bands[0],x,y,z)
    for point,_ in speed_selector.states():
        _put(bands[0],point.x,point.y,point.z)
    _separate(bands)
    original = [(seam,sign,line) for seam,sign in zip(CUTS,(1,-1),strict=True)
                for _,line in folding._original_lanes(sections[seam],seam)]
    visits = _read_stairs(changed,bands,original)
    return dict(stable_blocks=stable, bridges=visits, raw_contacts=69, selector_unchanged=True,
                wrapper_sha256=clock.COMPACT_SHA, raw_template_sha256=raw.NARROW_SHA,
                inventory_before=prior["assigned"],inventory_after=meta["assigned"])


def paths(control):
    counter = dict(control.children)["u_raw_counter"]
    data,records = lzma.decompress(counter.layout).split(b"\n",1)
    header = json.loads(data)
    roles = tuple(sorted((role,counter.cell_types[entity]) for role,entity in counter.role_to_cell.items()
                         if role not in ("cleared_valid","cleared_ticket")))
    pins = pub._pins(header,roles)
    for name,p in raw.RECEIPT_PORTS.items():
        tap = raw._receipt_point(counter,p)
        pins["receipt",name] = pub._key(tap.x,tap.y,tap.z)
    origin = counter.cell_origins[counter.role_to_cell["cleared_ticket"]]
    for name,p in template_for("DFF").pins.items():
        dx = -p.x if counter.tall_clock else p.x
        pins["sampler",name]=pub._key(origin.x+dx-counter.translation.x,
                                     origin.y+p.y-counter.translation.y,
                                     origin.z+p.z-counter.translation.z)
    inv = {bit:f"{name}/{pin}" for (name,pin),bit in pins.items()}
    if len(inv)!=len(pins):
        raise ValueError("aliased clock contacts")
    network = pub._network(header,records)
    boundaries = set(inv)
    drivers = {p for (name,pin),p in pins.items()
               if name=="port" or (name,pin)==("receipt","request_ticket") or pin in ("Q","Y")}
    arrivals,seen,loads = {},set(),set()
    longest = 0
    for pt in drivers:
        sinks,sites,dust = pub._walk(network,pt,boundaries)
        if not seen.isdisjoint(sites) or not loads.isdisjoint(sinks):
            raise ValueError("counter paths have a shared conductor or a second driver")
        seen.update(sites)
        loads.update(sinks)
        longest = max(longest,dust)
        arrivals[inv[pt]] = {inv[p]:delay for p,delay in sinks.items()}
    unconnected = {inv[p] for p in boundaries-drivers-loads}
    if unconnected!={f"digit{i}.clock/B" for i in range(16)}:
        raise ValueError("incorrect constant inhibit inventory")
    return arrivals,dict(pins=len(pins),drivers=len(drivers),driven_contacts=len(loads),
                         constant_inhibits=len(unconnected),positions=len(seen),longest_dust_run=longest)


def compare(mapped):
    topology = geometry()
    maps = clock_control_artifacts(mapped)
    base = clock.place_clock_control(mapped,maps,folded=True,compact_clock=True)
    stacked = clock.place_clock_control(mapped,maps,narrow_clock=True)
    _check_step_source(stacked)
    prior,old = paths(base)
    updated,new = paths(stacked)
    if prior!=updated:
        raise ValueError("counter path changes a sink, driver, or delivery tick")
    elapsed = pub.publication(stacked)
    a = clock_size(compact_clock=True)
    b = clock_size(compact_clock=True,narrow_clock=True)
    saved = [p-q for row,col in zip(a.pop("counts"),b.pop("counts"),strict=True)
             for p,q in zip(row,col,strict=True)]
    if min(saved)<=0 or len(saved)!=256:
        raise ValueError("counter did not improve every chunk phase")
    return dict(template=topology,before=old,after=new,publication=elapsed,previous_extent=a,
                new_extent=b,matching_phases=len(saved),minimum_saved=min(saved),maximum_saved=max(saved),
                driver_arrivals_sha256=sha256(json.dumps(prior,sort_keys=True,separators=(",",":")).encode()).hexdigest(),
                full_machine_measured=False,world_generated=False)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report",type=Path)
    args=parser.parse_args()
    with TemporaryDirectory() as tmp:
        mapped = Path(tmp)/"controller.json"
        synthesize_partition(ROOT,"shama_clock_control",mapped)
        report = compare(mapped)
    encoded = json.dumps(report,indent=2,sort_keys=True)
    if args.report:
        args.report.write_text(encoded+"\n",encoding="utf8")
    print(encoded)
