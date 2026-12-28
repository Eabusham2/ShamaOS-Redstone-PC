"""Shorten three flat wire corridors in the original clock controller.

The fixed counter, STEP, startup and release contacts precede the first
corridor. Keep the wrapper's coordinate frame, pulse polarity, diode
sequence, input and output points and all original stair shapes.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
import lzma
from pathlib import Path

from shamaos.hardware import clock_control as clock
from shamaos.hardware.memory import DUST, SUPPORT
from shamaos.model import BlockState

if __package__:
    from .fold_counter import _check_line, _positions
else:
    from fold_counter import _check_line, _positions


# Z start, exclusive stop and expected independent signals.
CORRIDORS = ((5502,5996,33), (6097,6136,14), (6266,6800,14))


def _channel(rows, first, stop, count, palette):
    active = {(x,y) for (x,y),pid in rows[first].items() if palette[pid] != SUPPORT}
    if len(active) != count or any((x+dx,y+dy) in active for x,y in active
                                    for dx in (-1,0,1) for dy in (-1,0,1) if dx or dy):
        raise ValueError("unexpected or adjacent lanes in controller channel")
    # These are complete slices across the entire tower. There can be
    # no branch, stair support, crossing or hidden refresh outside a line.
    supports = {(x,y-1) for x,y in active}
    required = active | supports
    for z in range(first,stop):
        if rows[z].keys() != required or any(palette[rows[z][p]] != SUPPORT for p in supports):
            raise ValueError("incomplete controller wire or unexpected branch")
    lines = {}
    width = 0
    for p in sorted(active):
        wire = [palette[rows[z][p]] for z in range(first, stop)]
        diodes = [(i,state) for i,state in enumerate(wire) if state != DUST]
        if len(diodes) < 2 or any(b.name != "minecraft:repeater" for _,b in diodes):
            raise ValueError("a flat controller run must have two or more diodes")
        props = [dict(b.properties) for _,b in diodes]
        if (len({d["facing"] for d in props}) != 1 or props[0]["facing"] not in ("north","south")
                or any(d["locked"] != "false" or d["powered"] != "false" for d in props)):
            raise ValueError("controller line is not a unidirectional passive run")
        lead, tail = diodes[0][0], len(wire)-1-diodes[-1][0]
        # Preserve all dust up to the first diode and after the last.
        # The longest irreducible line fixes the pitch of the whole strip.
        # Leave a dust block between delay-one diodes just as on the
        # ticket reference paths. Never create a direct diode chain.
        width = max(width, lead+2*len(diodes)-1+tail)
        lines[p] = wire, diodes, lead, tail
    trace = [(0,z) for z in range(width)]
    output = {}
    stats = Counter()
    for p,(wire,diodes,lead,tail) in lines.items():
        positions = _positions(trace,lead,tail,len(diodes))
        if any(j-i < 2 for i,j in zip(positions,positions[1:])):
            raise ValueError("controller refreshes must be separated by dust")
        shortened = [DUST]*width
        for i,(_,state) in zip(positions,diodes,strict=True):
            shortened[i] = state
            stats["ticks"] += int(dict(state.properties)["delay"])
        _check_line(wire,trace,shortened,False)
        stats["diodes"] += len(diodes)
        output[p] = shortened
    stats.update(lines=len(output), depth_saved=stop-first-width,
                 blocks_saved=2*len(output)*(stop-first-width))
    return output, stats


def pack():
    data = clock.TEMPLATE.read_bytes()
    if sha256(data).hexdigest() != clock.TEMPLATE_SHA:
        raise ValueError("unexpected original clock controller")
    metadata, records = lzma.decompress(data).split(b"\n",1)
    header = json.loads(metadata)
    palette = [BlockState.of(v["name"], **v["properties"]) for v in header["palette"]]
    ids = {b:i for i,b in enumerate(palette)}
    immutable = [*header["inputs"].values(), *header["child_origins"].values()]
    immutable.extend(p for bus in header["outputs"].values() for p in bus)
    immutable.extend(cell["origin"] for cell in header["wrapper_cells"].values())
    for route in header["external_routes"].values():
        immutable.extend((route["source"], *route["sinks"]))
    if max(z for _,_,z in immutable) >= CORRIDORS[0][0]-1:
        raise ValueError("a clock contact lies in the moving area")
    rows = defaultdict(dict)
    for x,y,z,k in clock.RECORD.iter_unpack(records):
        if (x,y) in rows[z] or k >= len(palette):
            raise ValueError("invalid controller template entry")
        rows[z][x,y] = k
    if sum(map(len,rows.values())) != header["assigned"] or max(rows) != header["max"][2]:
        raise ValueError("incomplete controller template")

    result = bytearray()
    stats = Counter()
    cuts = []
    cursor = min(rows)
    def copy_until(end):
        for z in range(cursor,end):
            for (x,y),k in rows.get(z,{}).items():
                result.extend(clock.RECORD.pack(x,y,z-stats["depth_saved"],k))
    for start,end,count in CORRIDORS:
        copy_until(start)
        short, part = _channel(rows, start, end, count, palette)
        for (x,y),states in short.items():
            for i,state in enumerate(states):
                z = start+i-stats["depth_saved"]
                result.extend(clock.RECORD.pack(x,y-1,z,ids[SUPPORT]))
                result.extend(clock.RECORD.pack(x,y,z,ids[state]))
        cuts.append(dict(start=start, stop=end, **part))
        stats.update(part)
        cursor = end
    copy_until(header["max"][2]+1)
    header["max"][2] -= stats["depth_saved"]
    header["assigned"] -= stats["blocks_saved"]
    if len(result) != header["assigned"]*clock.RECORD.size:
        raise ValueError("shortened controller does not match its block count")
    header["corridors"] = dict(stats, cuts=cuts, source_sha256=clock.TEMPLATE_SHA)
    return json.dumps(header, separators=(",",":"),sort_keys=True).encode()+b"\n"+result, header


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",type=Path,required=True)
    args = parser.parse_args()
    if args.output.resolve() == clock.TEMPLATE.resolve():
        raise ValueError("preserve the original controller")
    raw, info = pack()
    packed = lzma.compress(raw,preset=3)
    args.output.write_bytes(packed)
    print(info["corridors"], info["max"], info["assigned"])
    print(sha256(packed).hexdigest(),len(packed))
