"""Retune ten existing private clock repeaters on the tall physical counter.

The first digit runs every raw tick. Its carry and ring clocks must
retain setup margin when the source moves from 64 to 58 ticks. Six ring
pins and the carry arm receive additional delay. No other driver, receiver,
cell, direction or conductor moves. The path audit walks every driver on
the actual two templates, independently of these edit coordinates.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
import lzma
from pathlib import Path

from shamaos.hardware import raw_counter as raw
from shamaos.hardware.clock import PROFILE_58


# (x, y, z, block facing, new delay). All ten begin at one tick.
_EDITS = (
    (6930, -59, 3792, "south", 4),  # ring 2, phase 0
    (6802, -59, 3792, "south", 4),  # ring 4, phase 0
    (6792, -49, 3792, "north", 2),
    (6706, -59, 3792, "south", 3),  # ring 4, phase 3
    (6674, -59, 3792, "south", 3),  # ring 4, phase 1
    (6450, -59, 3792, "south", 4),  # carry arm
    (6440, -49, 3792, "north", 4),
    (6440, -45, 3786, "north", 3),
    (6130, -59, 3792, "south", 2),  # ring 8, phase 0
    (6002, -59, 3792, "south", 4),  # ring 8, phase 7
)


def payload():
    """Return the canonical uncompressed record stream for reproducibility."""
    original = raw.TALL_TEMPLATE.read_bytes()
    if sha256(original).hexdigest()!=raw.TALL_SHA:
        raise ValueError("expected the original tall counter template")
    meta,records = lzma.decompress(original).split(b"\n",1)
    head = json.loads(meta)
    if len(records)!=raw.TALL_LITERAL_BLOCKS*raw.RECORD.size:
        raise ValueError("tall counter record count changed")
    edits = {(x,y,z):(facing,delay) for x,y,z,facing,delay in _EDITS}
    updated = bytearray(records)
    for index,(x,y,z,code) in enumerate(raw.RECORD.iter_unpack(records)):
        edit = edits.pop((x,y,z),None)
        if edit is None:
            continue
        facing,delay = edit
        attrs = dict(delay="1",facing=facing,locked="false",powered="false")
        if head["palette"][code]!=dict(name="minecraft:repeater",properties=attrs):
            raise ValueError(f"unrecognized receiver repeater at {(x,y,z)}")
        state = dict(name="minecraft:repeater",properties=dict(attrs,delay=str(delay)))
        if state not in head["palette"]:
            head["palette"].append(state)
        raw.RECORD.pack_into(updated,index*raw.RECORD.size,x,y,z,head["palette"].index(state))
    if edits:
        raise ValueError("missing private receiver repeater")
    head["private_timing"] = dict(source_sha256=raw.TALL_SHA,period_ticks=PROFILE_58,
                                  retimed_repeaters=len(_EDITS))
    return json.dumps(head,sort_keys=True,separators=(",",":")).encode()+b"\n"+updated


def verify_paths(prior,retimed):
    """Require one specific delay difference on each intended receiver pin."""
    if __package__:
        from .check_counter_levels import paths
    else:
        from check_counter_levels import paths
    before,base = paths(prior)
    after,now = paths(retimed)
    if (base!=now or now["pins"]!=2040 or now["drivers"]!=660
            or now["driven_contacts"]!=1364 or now["constant_inhibits"]!=16):
        raise ValueError("physical counter contact inventory changed")
    changes = {
        ("port/clk","digit0.carry.arm/C"):8,
        ("digit0.clock/Y","digit0.ring2.phase0/C"):3,
        ("digit0.clock/Y","digit0.ring4.phase0/C"):4,
        ("digit0.clock/Y","digit0.ring4.phase1/C"):2,
        ("digit0.clock/Y","digit0.ring4.phase3/C"):2,
        ("digit0.clock/Y","digit0.ring8.phase0/C"):1,
        ("digit0.clock/Y","digit0.ring8.phase7/C"):3,
    }
    for (driver,sink),delay in changes.items():
        before[driver][sink] += delay
    if before!=after:
        raise ValueError("a private timing adjustment reached an unintended receiver")
    return dict(**now,retimed_contacts=len(changes),
                driver_arrivals_sha256=sha256(json.dumps(after,sort_keys=True,separators=(",",":")).encode()).hexdigest())


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",type=Path,help="Optional new candidate file. Existing files are never overwritten.")
    args = parser.parse_args()
    body = payload()
    if args.output:
        compressed = lzma.compress(body,preset=3)
        with args.output.open("xb") as file:
            file.write(compressed)
    else:
        compressed = raw.TALL_58_TEMPLATE.read_bytes()
        if sha256(compressed).hexdigest()!=raw.TALL_58_SHA or lzma.decompress(compressed)!=body:
            raise ValueError("unreviewed 58-tick template")
    print(sha256(compressed).hexdigest())
