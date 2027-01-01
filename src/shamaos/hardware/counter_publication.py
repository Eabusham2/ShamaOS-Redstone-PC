"""Trace the relative arrival of all 64 divider and timestamp outputs.

The raw counter publishes an entire word on one matched clock. The delay
from the incoming pulse to that publication is common to the selector
and the timestamp. Only the measured difference between their arrivals
enters either half-cycle check. The separate reset receipt remains intact.
"""
from __future__ import annotations

from collections import deque
from dataclasses import asdict, dataclass
from functools import lru_cache
from hashlib import sha256
import json
import lzma

from ..model import Vec3
from . import raw_counter
from .logic import template_for
from .memory import SUPPORT
from .pulse import rotate_point
from .register_timing import _Q


@dataclass(frozen=True)
class Publication:
    layout: str
    registers: int
    source_to_clock_ticks: int
    register_ticks: int
    output_ticks: int
    latency_ticks: int
    skew_ticks: int
    traced_positions: int
    longest_dust_run: int
    runtime_verified: bool = False


# The pinned counter stream has signed 16-bit coordinates. Leave two
# guard values in every field for the neighbor and headroom tests.
_X, _Y = 1 << 34, 1 << 17
_DIRECTIONS = dict(west=-_X, east=_X, north=-1, south=1)


def _key(x,y,z):
    return x*_X + y*_Y + z


def _network(header,records):
    """Use the actual diode direction, programmed delay, support and headroom."""
    table = []
    support = None
    for code,item in enumerate(header["palette"]):
        kind = item["name"]
        if kind == SUPPORT.name:
            support = code
        if kind == "minecraft:redstone_wire":
            table.append((0,0))
        elif kind == "minecraft:repeater":
            props = item["properties"]
            delay = int(props["delay"])
            if delay not in (1,2,3,4):
                raise ValueError("invalid publication repeater")
            table.append((_DIRECTIONS[props["facing"]],delay))
        else:
            table.append(None)
    blocks = {}
    for x,y,z,code in raw_counter.RECORD.iter_unpack(records):
        index = _key(x,y,z)
        if index in blocks:
            raise ValueError("duplicated counter position")
        blocks[index] = code
    if len(blocks)!=header["assigned"] or support is None:
        raise ValueError("incomplete counter template")
    return blocks, table, support


def _walk(network, start, stops):
    """Stop at native pins. Reject reconvergence with unequal arrival times."""
    blocks, table, support = network
    todo = deque([(start,0,15,None)])
    times = {start:0}
    longest = 0
    received = {}
    while todo:
        p,ticks,power,last = todo.popleft()
        if blocks.get(p-_Y)!=support:
            raise ValueError("unsupported counter route")
        if p!=start and p in stops:
            received[p] = ticks
            continue
        backwards,_ = table[blocks[p]]
        for step in ((-backwards,) if backwards else _DIRECTIONS.values()):
            for dy in ((0,) if backwards else (0,_Y,-_Y)):
                q = p+step+dy
                if q==last or q not in blocks:
                    continue
                entry = table[blocks[q]]
                if entry is None:
                    continue
                direction,delay = entry
                if direction and (dy or direction!=-step):
                    continue
                if (dy>0 and p+_Y in blocks) or (dy<0 and q+_Y in blocks):
                    continue
                arrival = ticks+delay
                if q in times:
                    if times[q]!=arrival:
                        raise ValueError("ambiguous counter publication delay")
                    continue
                strength = 15 if direction or backwards else power-1
                if strength<=0:
                    raise ValueError("counter publication wire lost power")
                longest = max(longest,15-strength)
                times[q] = arrival
                todo.append((q,arrival,strength,p))
    return received, times.keys(), longest


def _pins(header,roles):
    pins = {}
    mirrored=header.get("stacking",{}).get("mirrored_digits",())
    flips=header.get("raised_rows",{}).get("role_flips",())
    def register(name,origin,kind,turn=0,mirror=False):
        for key,point in template_for(kind).pins.items():
            p = rotate_point(point,turn)
            pins[name,key] = _key(origin[0]+(-p.x if mirror else p.x),origin[1]+p.y,origin[2]+p.z)
    for name,kind in roles:
        register(name,header["logical_cell_origins"][name],kind,mirror=(name.partition(".")[0] in mirrored)!=(name in flips))
    for i,row in enumerate(header["auxiliary"]):
        register(i,row["origin"],row["type"],row["rotation"],row.get("mirror",False))
    for k,point in header["source"].items():
        pins["port",k] = _key(*point)
    for i in range(64):
        pins["value",i] = _key(*header["binary"][str(i)])
    if len(set(pins.values()))!=len(pins):
        raise ValueError("aliased counter terminals")
    return pins


@lru_cache(maxsize=3)
def _trace(blob,roles):
    digest = sha256(blob).hexdigest()
    if digest not in (raw_counter.FOLDED_SHA, raw_counter.COMPACT_SHA, raw_counter.NARROW_SHA, raw_counter.TALL_SHA, raw_counter.TALL_58_SHA, raw_counter.TALL_56_SHA, raw_counter.RAISED_SHA):
        raise ValueError("unrecognized counter publication circuit")
    data,records = lzma.decompress(blob).split(b"\n",1)
    header = json.loads(data)
    if len(header["auxiliary"])!=85 or any(a["type"]!="DFF" for a in header["auxiliary"][21:]):
        raise ValueError("expected one publication register per counter bit")
    network = _network(header,records)
    pins = _pins(header,roles)
    stops = set(pins.values())
    clock,seen,longest = _walk(network,pins["port","clk"],stops)
    clocks = {pins[i,"C"] for i in range(21,85)}
    extra = {pins["digit0.clock","A"], pins["digit0.carry.clock","A"],
             pins["digit0.carry.arm","C"], pins[0,"C"]}
    if clock.keys()!=clocks|extra:
        raise ValueError("disconnected counter clock tap")
    shared = set(seen)
    arrivals = []
    for bit in range(64):
        i = bit+21
        outputs,sites,run = _walk(network,pins[i,"Q"],stops)
        if outputs.keys()!={pins["value",bit]} or not shared.isdisjoint(sites):
            raise ValueError("counter bit lost its isolated publication path")
        shared.update(sites)
        longest = max(longest,run)
        arrivals.append((clock[pins[i,"C"]],outputs[pins["value",bit]]))
    if len(set(arrivals))!=1:
        raise ValueError("unmatched counter publication")
    common,tail = arrivals[0]
    return Publication(digest,len(arrivals),common,_Q,tail,common+_Q+tail,0,len(shared),longest)


def publication(control):
    """Only the live, audited counter can supply a matched time base."""
    from .clock_control import ClockControlPartition
    from .plate_clock import PlateClock
    if type(control) is PlateClock:
        control.audit()
        if control.counter.output_ports["value"] != control.output_ports["time_counter"]:
            raise ValueError("binary timer publication order changed")
        return control.counter.publication()
    if type(control) is not ClockControlPartition or not control.folded:
        return None
    control.audit()
    counter = dict(control.children)["u_raw_counter"]
    if (type(counter) is not raw_counter.RawCounterPartition
            or counter.output_ports["value"] != control.output_ports["time_counter"]):
        raise ValueError("clock control changed the publication contacts")
    roles = tuple(sorted((role,counter.cell_types[entity])
                         for role,entity in counter.role_to_cell.items()
                         if role not in ("cleared_valid","cleared_ticket")))
    return asdict(_trace(counter.layout,roles))
