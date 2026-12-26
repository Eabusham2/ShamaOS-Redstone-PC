"""Placement-independent bounds from existing coordinates, with no logic build."""
from __future__ import annotations

from collections import deque
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
import json
import lzma


def _phases(rows, west, width):
    """Count a sparse XZ footprint for all 256 possible chunk alignments.

    A point belongs to all 16x16 squares whose northwest corner lies in
    [x-15,x] by [z-15,z]. Union these possible corners as bit rows. Taking
    one residue class in each axis counts the occupied chunks for that
    particular alignment, even for negative world coordinates.
    """
    counts = [[0]*16 for _ in range(16)]
    period = ((1 << (((width+30)//16)*16))-1)//65535
    masks = [period << ((15-west-dx)%16) for dx in range(16)]
    span = deque([0]*15, maxlen=16)
    for z in range(min(rows),max(rows)+16):
        line = int.from_bytes(rows.get(z,b""),"little")
        for distance in (1,2,4,8):
            line |= line << distance
        span.append(line)
        cover = 0
        for strip in span:
            cover |= strip
        dz = (15-z)%16
        for dx,mask in enumerate(masks):
            counts[dx][dz] += (mask & cover).bit_count()
    return counts


def _extent(width,depth,height):
    return dict(blocks_x=width, blocks_y=height, blocks_z=depth,
                minimum_chunk_width=(width+15)//16,minimum_chunk_depth=(depth+15)//16,
                maximum_chunk_width=(width+30)//16,maximum_chunk_depth=(depth+30)//16)


@lru_cache(maxsize=2)
def _stored_clock(control, counter):
    from .hardware import clock_control,raw_counter
    rows = {}
    limits = None
    for packed,source in ((control,clock_control),(counter,raw_counter)):
        if sha256(packed).hexdigest() != source.TEMPLATE_SHA:
            raise ValueError("unrecognized clock data for size floor")
        with lzma.open(BytesIO(packed),"rb") as stream:
            header = json.loads(stream.readline())
            if limits is None:
                limits = header
                west,_,north = limits["min"]
                east,_,south = limits["max"]
                width = east-west+1
                row_bytes = (width+7)//8
            elif header["min"] != limits["child_origins"]["u_raw_counter"]:
                raise ValueError("counter and clock need a common translation")
            palette = [e["name"]!="minecraft:air" for e in header["palette"]]
            count = 0
            while block := stream.read(source.RECORD.size*8192):
                count += len(block)//source.RECORD.size
                for x,_,z,pid in source.RECORD.iter_unpack(block):
                    if not west<=x<=east or not north<=z<=south or pid>=len(palette):
                        raise ValueError("clock point outside recorded layout")
                    if not palette[pid]:
                        continue
                    if z not in rows:
                        rows[z] = bytearray(row_bytes)
                    k = x-west
                    rows[z][k>>3] |= 1 << (k&7)
            if count != header["assigned"]:
                raise ValueError("short clock template")
    counts = _phases(rows,west,width)
    return dict(_extent(width,south-north+1,limits["max"][1]-limits["min"][1]+1),
                counts=tuple(tuple(row) for row in counts),
                least_stored_chunks=min(map(min,counts)), greatest_stored_chunks=max(map(max,counts)),
                checked_alignments=256)


def clock_shift(translation):
    """Closest minimum, leaving the console clearance at least as large."""
    from .hardware import clock_control,raw_counter
    counts = _stored_clock(clock_control.TEMPLATE.read_bytes(),raw_counter.TEMPLATE.read_bytes())["counts"]
    _,_,_,x,z = min((counts[(translation.x+dx)%16][(translation.z+dz)%16],
                     abs(dx)-dz,abs(dz),dx,dz) for dx in range(-8,8) for dz in range(-15,1))
    return x,z


def minimum_machine_size(devices):
    """A lower bound for the compact command with the pinned clock island."""
    from .hardware import clock_control,raw_counter
    clock = dict(_stored_clock(clock_control.TEMPLATE.read_bytes(), raw_counter.TEMPLATE.read_bytes()))
    clock.pop("counts")
    # align_devices keeps the entire logic envelope at least 16 blocks
    # north of the fixed devices. Hence no clock column can count twice.
    return dict(
        clock_control=clock,
        minimum_occupied_chunks=devices["occupied_horizontal_chunks"]+clock["least_stored_chunks"],
        minimum_chunk_width=max(devices["chunk_width"],clock["minimum_chunk_width"]),
        minimum_chunk_depth=devices["chunk_depth"]+clock["minimum_chunk_depth"],
        scope="Lower bounds for the current layout. Occupancy includes the fixed devices and the two "
              "stored clock templates. Other logic, auxiliary clock blocks and system wiring are excluded.",
        measured_complete_machine=False)
