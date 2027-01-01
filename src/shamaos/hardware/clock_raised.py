"""Bind all seven shifted controller spans to the verified return wiring."""
from __future__ import annotations

from functools import lru_cache
from hashlib import sha256
import json
import lzma

from ..model import BlockState, Vec3
from .memory import SUPPORT
from .clock_height import _signature


def _source(blob,expected):
    from .clock_control import RECORD

    if sha256(blob).hexdigest()!=expected:
        raise ValueError("unreviewed raised controller source")
    meta,records = lzma.decompress(blob).split(b"\n",1)
    head = json.loads(meta)
    palette = [BlockState.of(row["name"],**row["properties"]) for row in head["palette"]]
    blocks = {(x,y,z):palette[k] for x,y,z,k in RECORD.iter_unpack(records)}
    if len(blocks)!=head["assigned"] or len(records)!=len(blocks)*RECORD.size:
        raise ValueError("missing or conflicting controller block")
    return head,blocks


def _lead(blocks,z,end):
    path = []
    for x in range(5600,end+1):
        if blocks.pop((x,145,z),None)!=SUPPORT:
            raise ValueError("unsupported controller lead")
        path.append((Vec3(x,146,z),blocks.pop((x,146,z))))
    return _signature(path,1)


@lru_cache(maxsize=1)
def check_raised_step(returned,raised):
    from . import clock_control as clock,raw_counter as raw
    from .clock_return import check_return_step

    source = check_return_step(clock.TALL_TEMPLATE.read_bytes(),returned)
    base,before = _source(returned,clock.RETURN_SHA)
    result,after = _source(raised,clock.RAISED_SHA)
    for z in (5064,5072,5088,5096,5104,5112,5120):
        if _lead(before,z,6540)!=_lead(after,z,6540-raw.RAISED_SHIFT):
            raise ValueError("shifted controller lead changed its programmed delays")
    for (x,y,z),state in before.items():
        if after.pop((x-raw.RAISED_SHIFT if x>6540 else x,y,z),None)!=state:
            raise ValueError("unexpected edit outside the controller lead cut")
    if after or result["raised_rows"]!=dict(original_sha=clock.RETURN_SHA,trim=raw.RAISED_SHIFT,
                                            saved=clock.RAISED_BLOCKS_SAVED,rails=7):
        raise ValueError("unaccounted controller conductor or source")
    for key in ("ticket_contract","step_native_geometry_sha256","return_routing","source_maps","child_origins"):
        if base[key]!=result[key]:
            raise ValueError("controller changed the STEP circuit or a child origin")
    return source
