"""Repack the straight delay lines in the recorded 64-bit counter template.

This is an offline asset conversion. The generator reads the pinned output
directly. The control tower stays fixed. No CPU, world or game is needed.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
import lzma
from pathlib import Path

from shamaos.hardware import raw_counter as raw
from shamaos.hardware.memory import DUST, SUPPORT, repeater
from shamaos.model import BlockState, Vec3


# Only the last eleven gaps have no western clock/STEP taps. The cut
# endpoints are on the three eastbound wires, clear of all digit cells.
PITCH = 1504
FIRST, STOP = 1148, 1433
START, END = 656, 4480
DX, DZ = 240, 3689
GAPS = range(4, 15)
CARDINAL = {(1, 0): "east", (-1, 0): "west", (0, 1): "south", (0, -1): "north"}


# Short straight channels between the native cells in digits 4..15.
# Preserve the first and last blocks on every lane. All interior cells
# here are dust except for at most one diode per lane.
_DIGIT_SPANS = ((251,5), (281,7), (377,7), (409,7), (443,5), (763,5),
                (795,5), (825,7), (857,7), (891,5), (923,5), (955,5),
                (985,7), (1081,7), (1113,7))
_STRIPS = {d*PITCH+a: width for d in range(4,16) for a,width in _DIGIT_SPANS}
_STRIP_AT = {x+i:x for x, width in _STRIPS.items() for i in range(width)}
X_SAVED = DX*len(GAPS) + sum(n-3 for n in _STRIPS.values())


def _column_offsets():
    # The same offset table moves every pin, native gate and wire.
    delta = 0
    ends = {x+width:width-3 for x,width in _STRIPS.items()}
    ends.update({d*PITCH+STOP:DX for d in GAPS})
    values = []
    for x in range(16*PITCH):
        delta += ends.get(x,0)
        values.append(delta)
    return tuple(values)


_OFFSETS = _column_offsets()


def _shift(x):
    return x - _OFFSETS[x] if x >= 0 else x


def _contract(old):
    """Only delete dust. No new diode, polarity, tap or direction is allowed."""
    for b in old:
        if b == DUST:
            continue
        props = dict(b.properties)
        if (b.name != "minecraft:repeater" or props["facing"] not in ("east","west")
                or props["locked"] != "false" or props["powered"] != "false"):
            raise ValueError("a digit gap contains a non-horizontal component")
    middle = [b for b in old[1:-1] if b != DUST]
    if len(middle) > 1:
        raise ValueError("digit gap would lose a repeater")
    return [old[0], middle[0] if middle else DUST, old[-1]]


def _shrink_digits(strips, result, ids, stats):
    """Prove every crossing has identical support and endpoints."""
    palette = list(ids)
    for left, plane in sorted(strips.items()):
        width = _STRIPS[left]
        if any(255 in v for v in plane.values()):
            raise ValueError("a branch starts inside a digit gap")
        active = {key for key,row in plane.items() if row[0] != ids[SUPPORT]}
        if set(plane) != active | {(y-1,z) for y,z in active}:
            raise ValueError("a digit gap has incomplete or stray supports")
        for y,z in sorted(active):
            if any((y+dy,z+dz) in active for dy in (-1,0,1) for dz in (-1,0,1) if dy or dz):
                raise ValueError("data lanes could connect inside a digit gap")
            if plane[y-1,z] != bytes([ids[SUPPORT]])*width:
                raise ValueError("non-flat support in a digit gap")
            old = [palette[i] for i in plane[y,z]]
            short = _contract(old)
            for j,b in enumerate(short):
                x = _shift(left)+j
                new_z = z+DZ if z<START else z
                result.extend(raw.RECORD.pack(x,y-1,new_z,ids[SUPPORT]))
                result.extend(raw.RECORD.pack(x,y,new_z,ids[b]))
            stats["blocks_saved"] += 2*(width-len(short))
            stats["internal_links"] += 1
            for b in short:
                if b != DUST:
                    stats["diodes"] += 1
                    stats["ticks"] += int(dict(b.properties)["delay"])
        stats["internal_gaps"] += 1


def _move(point):
    x, y, z = point
    if x in _STRIP_AT or START <= z < END or (x//PITCH in GAPS and FIRST <= x%PITCH < STOP):
        raise ValueError("a logic pin lies inside a counter wire channel")
    return [_shift(x), y, z+DZ if z < START else z]


def _trace(length, across, turns, depth):
    """Ordered trace in local (lateral, longitudinal) coordinates."""
    if not turns:
        return [(0, j) for j in range(length)]
    # An even number of hairpins leaves the signal pointing south. Bring
    # it home across a clear row past every turn, then resume its old axis.
    front = length-17
    high = front-3
    low = high-depth
    x = 0
    corners = [(0, 0), (0, high)]
    for i in range(turns):
        x += across
        corners.append((x, corners[-1][1]))
        corners.append((x, low if i % 2 == 0 else high))
    corners.extend(((x, front), (0, front), (0, length-1)))
    line = [corners[0]]
    for x, z in corners[1:]:
        a, b = line[-1]
        dx, dz = (x>a)-(x<a), (z>b)-(z<b)
        for j in range(1, 1+abs(x-a)+abs(z-b)):
            line.append((a+j*dx, b+j*dz))
    return line


def _positions(trace, first, last, count):
    # The old dust prefixes/suffixes connect to unchanged neighboring lines.
    # Leave them exactly intact. Every bend is dust, every diode is straight.
    slots = [j for j in range(first, len(trace)-last)
             if j in (0, len(trace)-1) or trace[j-1][0] == trace[j+1][0]
             or trace[j-1][1] == trace[j+1][1]]
    if len(slots) < count:
        raise ValueError("delay line lacks enough straight positions")
    positions = [slots[round(i*(len(slots)-1)/(count-1))] for i in range(count)]
    if (positions[0] != first or positions[-1] != len(trace)-1-last or
            any(not 0 < b-a <= 14 for a, b in zip(positions, positions[1:]))):
        raise ValueError("counter line exceeds the redstone strength budget")
    return positions


def _fold(states, *, horizontal, direction):
    """Keep every diode in its original order, including the reset taps."""
    nominal = (1, 0) if horizontal else (0, 1)
    entries = []
    reverse = set()
    for i, block in enumerate(states):
        if block == DUST:
            continue
        props = dict(block.properties)
        if block.name != "minecraft:repeater" or props["locked"] != "false" or props["powered"] != "false":
            raise ValueError("only flat passive dust and unpowered repeaters can move")
        if props["facing"] not in (CARDINAL[nominal], CARDINAL[-nominal[0], -nominal[1]]):
            raise ValueError("counter line has a lateral connection")
        reverse.add(props["facing"] == CARDINAL[nominal])
        entries.append((i, int(props["delay"])))
    if len(reverse) != 1 or len(entries) < 2:
        raise ValueError("reversing or interrupted delay line")
    first = entries[0][0]
    last = len(states)-1-entries[-1][0]
    length = len(states)-(DX if horizontal else DZ)
    count = len(entries)
    # Each transverse step adds two positions and consumes two bends.
    # The final crossing contributes two positions per step less its ends.
    turns = depth = 0
    if count+first+last > length:
        if horizontal:
            raise ValueError("no space to join the counter digits")
        capacity = length-36+2
        if capacity <= 0:
            raise ValueError("insufficient room for a return path")
        turns = 2
        while turns*capacity < count+first+last+2-length:
            turns += 2
        if turns > 32:
            raise ValueError("the return path would leave the reserved strip")
        depth = max(3, (count+first+last+2-length+turns-1)//turns - 2)
    trace = _trace(length, 2*direction, turns, depth)
    hot = _positions(trace, first, last, count)
    new = [DUST]*len(trace)
    sign = -1 if reverse.pop() else 1
    if horizontal:
        trace = [(z, x) for x, z in trace]
    for j, (_, delay) in zip(hot, entries, strict=True):
        if j == 0:
            dx, dz = nominal
        else:
            dx, dz = trace[j][0]-trace[j-1][0], trace[j][1]-trace[j-1][1]
        new[j] = repeater(CARDINAL[sign*dx, sign*dz], delay=delay)
    return trace, new, count, sum(d for _, d in entries)


def _check_line(old, trace, states, horizontal):
    """Read the proposed chain separately and compare it to the source."""
    begin = (1, 0) if horizontal else (0, 1)
    def diode(state):
        return state.name == "minecraft:repeater"
    def settings(line):
        return [int(dict(b.properties)["delay"]) for b in line if diode(b)]
    if settings(old) != settings(states):
        raise ValueError("incorrect counter delay sequence")
    prior = next(b for b in old if diode(b))
    sign = -1 if dict(prior.properties)["facing"] == CARDINAL[begin] else 1
    cells = set()
    distance = 0
    for i, ((x, z), state) in enumerate(zip(trace, states, strict=True)):
        before = trace[i-1] if i else (x-begin[0],z-begin[1])
        after = trace[i+1] if i+1 < len(trace) else (x+begin[0],z+begin[1])
        step = x-before[0], z-before[1]
        if ((x, z) in cells or step not in CARDINAL or
                any((x+u,z+v) in cells and (x+u,z+v) != before for u,v in CARDINAL)):
            raise ValueError("delay chain crosses or touches itself")
        cells.add((x, z))
        if diode(state):
            facing = CARDINAL[-sign*step[0], -sign*step[1]]
            if (dict(state.properties)["facing"] != facing or
                    (after[0]-x, after[1]-z) != step):
                raise ValueError("incorrect repeater facing or diode on a turn")
            distance = 0
        elif state != DUST:
            raise ValueError("unsupported intermediate block")
        else:
            distance += 1
            if distance > 14:
                raise ValueError("signal may die inside the new wire")
    for a, b in ((old, states), (old[::-1], states[::-1])):
        edge = next(j for j, block in enumerate(a) if diode(block))
        if a[:edge+1] != b[:edge+1]:
            raise ValueError("changed first or last refresh")


def pack():
    """Return a complete packed counter with its reset receipt included once."""
    if sha256(raw.TEMPLATE.read_bytes()).hexdigest() != raw.TEMPLATE_SHA:
        raise ValueError("unexpected counter source")
    receipt = raw._receipt_states()
    if raw._receipt_fingerprint(receipt) != raw.RECEIPT_GEOMETRY_SHA256:
        raise ValueError("unexpected reset receipt")
    with lzma.open(raw.TEMPLATE, "rb") as f:
        header = json.loads(f.readline())
        palette = [BlockState.of(v["name"], **v["properties"]) for v in header["palette"]]
        ids = {b: i for i, b in enumerate(palette)}
        support = ids[SUPPORT]
        channels = {}
        strips = defaultdict(dict)
        result = bytearray()
        seen = 0
        def write(x, y, z, pid):
            nonlocal seen
            seen += 1
            if x in _STRIP_AT:
                if START <= z < END:
                    raise ValueError("digit gap intersects a vertical path")
                left = _STRIP_AT[x]
                plane = strips[left]
                if (y,z) not in plane:
                    plane[y,z] = bytearray([255])*_STRIPS[left]
                if plane[y,z][x-left] != 255:
                    raise ValueError("duplicate block in digit gap")
                plane[y,z][x-left] = pid
                return
            horizontal = x//PITCH in GAPS and FIRST <= x%PITCH < STOP
            if horizontal or START <= z < END:
                if horizontal and START <= z < END:
                    raise ValueError("channels overlap")
                key = (x//PITCH, z, y) if horizontal else (-1, x, y)
                width = STOP-FIRST if horizontal else END-START
                if key not in channels:
                    channels[key] = bytearray([255])*width
                lane = channels[key]
                i = x%PITCH-FIRST if horizontal else z-START
                if lane[i] != 255:
                    raise ValueError("duplicate position in original wire")
                lane[i] = pid
            else:
                result.extend(raw.RECORD.pack(_shift(x), y, z+DZ if z < START else z, pid))

        while rows := f.read(raw.RECORD.size*8192):
            for x, y, z, pid in raw.RECORD.iter_unpack(rows):
                if x <= 3500 and y >= -60 and (p := Vec3(x,y,z)) in receipt:
                    if receipt.pop(p) != palette[pid]:
                        raise ValueError("reset receipt conflicts with native counter")
                write(x, y, z, pid)
        if seen != header["assigned"]:
            raise ValueError("counter template length changed")
        for p, state in sorted(receipt.items(),key=lambda entry: tuple(vars(entry[0]).values())):
            write(p.x, p.y, p.z, ids.setdefault(state,len(ids)))
        if seen != raw.LITERAL_BLOCKS:
            raise ValueError("incorrect total inventory")
    palette = list(ids)
    rectangles = []
    stats = Counter()
    _shrink_digits(strips, result, ids, stats)
    for (group, line, y), codes in sorted(channels.items()):
        if codes == bytes([support])*len(codes):
            if (group, line, y+1) not in channels:
                raise ValueError("stray support")
            continue
        if 255 in codes or channels.get((group, line, y-1)) != bytes([support])*len(codes):
            raise ValueError("incomplete straight channel or missing support")
        horizontal = group >= 0
        old = [palette[i] for i in codes]
        # The counter's two publications on Y=-43 use separate strips.
        # Lanes on different levels stay at least four blocks apart.
        direction = 1 if ((line%PITCH >= PITCH-32 and y<0) or
                          (line in (-124,-110) and y==-59)) else -1
        trace, new, count, ticks = _fold(old, horizontal=horizontal, direction=direction)
        # Keep the second Y=-43 line east of its neighbor even when
        # its long delay needs more than eleven passes through the strip.
        if not horizontal and line%PITCH == 24 and min(x for x,_ in trace) <= -23:
            trace, new, count, ticks = _fold(old, horizontal=False, direction=1)
        _check_line(old, trace, new, horizontal)
        if horizontal:
            x0 = _shift(group*PITCH + FIRST)
            z0 = line+DZ if line < START else line
        else:
            x0, z0 = _shift(line), START+DZ
        xs, zs = zip(*trace)
        box = (x0+min(xs), x0+max(xs), z0+min(zs), z0+max(zs), y)
        for w, e, n, s, level in rectangles:
            if (abs(level-y) < 3 and box[0] <= e+1 and box[1]+1 >= w and
                    box[2] <= s+1 and box[3]+1 >= n):
                raise ValueError("independent delay lines could connect")
        rectangles.append(box)
        for (x, z), state in zip(trace, new, strict=True):
            result.extend(raw.RECORD.pack(x0+x,y-1,z0+z,support))
            result.extend(raw.RECORD.pack(x0+x,y,z0+z,ids.setdefault(state,len(ids))))
        stats["digit_links" if horizontal else "delay_lines"] += 1
        stats["diodes"] += count
        stats["ticks"] += ticks
        stats["blocks_saved"] += 2*(len(old)-len(trace))
    if (stats["digit_links"] != 3*len(GAPS) or stats["delay_lines"] != 117 or
            stats["internal_gaps"] != len(_STRIPS) or
            len(result) != (seen-stats["blocks_saved"])*raw.RECORD.size):
        raise ValueError("counter wire inventory mismatch")
    for field in ("source", "source_tag", "binary", "logical_cell_origins"):
        header[field] = {k:_move(v) for k,v in header[field].items()}
    for gate in header["auxiliary"]:
        gate["origin"] = _move(gate["origin"])
    header["min"] = _move(header["min"])
    header["max"] = _move(header["max"])
    header["max"][1] = 37
    header["assigned"] = len(result)//raw.RECORD.size
    header["palette"] = [{"name":b.name,"properties":dict(b.properties)} for b in ids]
    header["folded"] = dict(stats, source_sha256=raw.TEMPLATE_SHA, receipt_sha256=raw.RECEIPT_GEOMETRY_SHA256,
                            depth_saved=DZ, width_saved=X_SAVED, original=seen)
    data = json.dumps(header, separators=(",",":"),sort_keys=True).encode()+b"\n"+result
    return data, header


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.resolve() == raw.TEMPLATE.resolve():
        raise ValueError("keep the source template")
    data, header = pack()
    compressed = lzma.compress(data, preset=3)
    args.output.write_bytes(compressed)
    print(header["folded"],header["min"],header["max"],header["assigned"])
    print(sha256(compressed).hexdigest(), len(compressed))


if __name__ == "__main__":
    main()
