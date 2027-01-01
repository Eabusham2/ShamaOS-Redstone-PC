"""Compose the measured counter, reset receiver, startup and STEP island."""
from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass, field, replace
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
import json
import lzma
from pathlib import Path
from struct import Struct

from ..bounded_system import StartupPartition
from ..model import BlockState, Box, Placement, Vec3
from ..worldio import validate_position
from .clock import FAST_PERIOD, PROFILE_42, PROFILE_56, PROFILE_58, RAW_PERIOD, oscillator_half_period
from .interfaces import RoutingInterfaces
from .logic import template_for
from .memory import DUST, SUPPORT, repeater
from .partition_planner import load_mapped_module
from .pulse import rotate_point
from . import raw_counter, speed_selector
from .raw_counter import LITERAL_BLOCKS as COUNTER_BLOCKS, RawCounterPartition, _identity, place_counter_release


TOP = "shama_clock_control"
CHILD_TOPS = {
    "u_raw_counter": "shama_raw_counter",
    "u_counter_release": "shama_counter_release",
    "u_startup": "shama_startup_control",
    "u_step": "shama_step_control",
}
TEMPLATE = Path(__file__).with_name("data") / "clock_control.blocks.xz"
TEMPLATE_SHA = "900b82062f7d9675fd7f42891372c386205007c3289f258a610a7bbef7831149"
RECORD = Struct("<hhhH")
LITERAL_BLOCKS = 2401356
FOLDED_TEMPLATE = TEMPLATE.with_name("folded_clock_control.blocks.xz")
FOLDED_SHA = "0978c4eb8428cae821a7a8dc56d1aea4de0b60b5cdca6cfa2a59c4b204ef4870"
FOLDED_DEPTH_SAVED = 834
FOLDED_BLOCKS_SAVED = 37944
COMPACT_TEMPLATE = TEMPLATE.with_name("compact_clock_control.blocks.xz")
COMPACT_SHA = "d3898ab094fa7eacf7bec8e63caceaa294ee298cb01abad3d773521677390ff4"
COMPACT_DEPTH_SAVED = FOLDED_DEPTH_SAVED + 80
COMPACT_BLOCKS_SAVED = FOLDED_BLOCKS_SAVED + 128
# Seven returns over the controller add 532 wrapper blocks.
TALL_BLOCKS_SAVED = COMPACT_BLOCKS_SAVED - 532
TALL_TEMPLATE = TEMPLATE.with_name("tall_clock_control.blocks.xz")
TALL_SHA = "9f9312c57954c4fa29c16c1241e0730aef07956ae9815df011042f35e406a7f9"
RETURN_TEMPLATE = TEMPLATE.with_name("return_clock_control.blocks.xz")
RETURN_SHA = "a2f6302a697ef926dd4d10753aa97b8d0984e3a2d5bff349e2c697cea54c45da"
RETURN_BLOCKS_SAVED = 7072
RAISED_TEMPLATE = TEMPLATE.with_name("raised_clock_control.blocks.xz")
RAISED_SHA = "1ab6751b95634f61eabe69f252e07d166792dd66ad0ca4855230e1d265cef555"
RAISED_BLOCKS_SAVED = 8232
COUNTER_ACCESS = 128
# The compact western bay stays 15 blocks behind the receipt crossing
# at Z4600. East and uncovered taps still keep their full stair strip.
SHELF_ACCESS = 32


def _layout(folded, compact_clock, tall_clock=False, return_clock=False, raised_clock=False):
    if type(raised_clock) is not bool or (raised_clock and not return_clock):
        raise ValueError("raised rows require the return controller")
    if type(return_clock) is not bool or (return_clock and not tall_clock):
        raise ValueError("return routing requires the tall controller")
    if tall_clock:
        if not (folded and compact_clock):
            raise ValueError("tall clock requires the compact folded source")
        if raised_clock:
            return RAISED_TEMPLATE, RAISED_SHA
        if return_clock:
            return RETURN_TEMPLATE, RETURN_SHA
        return TALL_TEMPLATE, TALL_SHA
    if compact_clock:
        if not folded:
            raise ValueError("compact clock requires a folded controller")
        return COMPACT_TEMPLATE, COMPACT_SHA
    return (FOLDED_TEMPLATE, FOLDED_SHA) if folded else (TEMPLATE, TEMPLATE_SHA)


def _counter_offset(compact_clock,narrow_clock=False):
    if narrow_clock:
        if not compact_clock:
            raise ValueError("narrow clock requires the compact wrapper")
        return raw_counter.NARROW_WIDTH_SAVED, raw_counter.COMPACT_DEPTH_SAVED
    if compact_clock:
        return raw_counter.COMPACT_WIDTH_SAVED, raw_counter.COMPACT_DEPTH_SAVED
    return raw_counter.FOLDED_WIDTH_SAVED, raw_counter.FOLDED_DEPTH_SAVED


def _controller_rows(blob):
    header, records = lzma.decompress(blob).split(b"\n", 1)
    meta = json.loads(header)
    rows = {}
    for x,y,z,code in RECORD.iter_unpack(records):
        row = rows.setdefault(z,{})
        if (x,y) in row:
            raise ValueError("overlapping clock wrapper records")
        row[x,y] = code
    if sum(map(len,rows.values())) != meta["assigned"]:
        raise ValueError("truncated clock wrapper")
    return meta, rows


def _pulse_signature(rows, palette, first, last):
    """Reconstruct the driven part of each lane without using the converter."""
    columns = rows[first].keys()
    if any(rows[z].keys() != columns for z in range(first,last)):
        raise ValueError("branch in a straight STEP corridor")
    active = {}
    for p in columns:
        line = [palette[rows[z][p]] for z in range(first,last)]
        if all(state["name"] == "minecraft:stone" for state in line):
            continue
        refresh = [i for i,state in enumerate(line) if state["name"] != "minecraft:redstone_wire"]
        if (len(refresh) < 2 or any(not 2 <= b-a <= 14 for a,b in zip(refresh,refresh[1:]))
                or any(line[i]["name"] != "minecraft:repeater" for i in refresh)):
            raise ValueError("invalid STEP refresh spacing or device")
        active[p] = (refresh[0], len(line)-1-refresh[-1], [line[i] for i in refresh])
    if columns != active.keys() | {(x,y-1) for x,y in active}:
        raise ValueError("unmatched STEP support")
    return active


@lru_cache(maxsize=1)
def check_step_corridors(original, shorter):
    """Bind the STEP timing model to unchanged pins, logic and diode delays.

    No exterior route uses the shorter layout as a new native reference.
    Compare the two source-pinned assets once, before matching any shell
    clocks. Every row outside the three straight corridors is translated
    intact, including the reset wiring and every turn of the tall inputs.
    """
    if sha256(original).hexdigest() != TEMPLATE_SHA or sha256(shorter).hexdigest() != FOLDED_SHA:
        raise ValueError("unrecognized STEP timing source")
    old, left = _controller_rows(original)
    new, right = _controller_rows(shorter)
    receipt = new.pop("corridors")
    if (receipt["source_sha256"] != TEMPLATE_SHA or receipt["depth_saved"] != FOLDED_DEPTH_SAVED
            or receipt["blocks_saved"] != FOLDED_BLOCKS_SAVED):
        raise ValueError("unrecognized STEP corridor receipt")
    new["assigned"] += FOLDED_BLOCKS_SAVED
    new["max"][2] += FOLDED_DEPTH_SAVED
    if old != new:
        raise ValueError("the shortened STEP controller changed its interface")
    shift = 0
    for cut in receipt["cuts"]:
        a, b, length = cut["start"], cut["stop"], cut["depth_saved"]
        before = _pulse_signature(left,old["palette"],a,b)
        after = _pulse_signature(right,new["palette"],a-shift,b-shift-length)
        if before != after or len(before) != cut["lines"]:
            raise ValueError("STEP corridor changes a diode or terminal")
        for z in range(a,b):
            del left[z]
        for z in range(a-shift,b-shift-length):
            del right[z]
        shift += length
    for z, line in left.items():
        delta = sum(c["depth_saved"] for c in receipt["cuts"] if c["stop"] <= z)
        if right.pop(z-delta,None) != line:
            raise ValueError("STEP controller changed outside its flat corridors")
    if shift != FOLDED_DEPTH_SAVED or right:
        raise ValueError("unexpected STEP wrapper extent")
    return TEMPLATE_SHA


def check_detours(lines, blocks, *, axis, start, stop):
    """Follow physical neighbors, independent of the asset builder's paths."""
    directions = {(1,0):"east",(-1,0):"west",(0,1):"south",(0,-1):"north"}
    if axis not in (0,2) or stop<=start:
        raise ValueError("invalid compact corridor extent")
    advance = (1,0) if axis==0 else (0,1)
    wires = {p for p,b in blocks.items() if b!=SUPPORT}
    if len(blocks)!=2*len(wires) or any(blocks.get((x,y-1,z))!=SUPPORT for x,y,z in wires):
        raise ValueError("compact corridor has a missing or stray support")
    if any((x+dx,y+dy,z+dz) in wires for x,y,z in wires for dx,dz in directions for dy in (1,2)):
        raise ValueError("compact lanes cross without vertical clearance")
    covered, counts = set(), Counter()
    for (lane,y), old in lines.items():
        source = (start,y,lane) if axis==0 else (lane,y,start)
        end = (stop-1,y,lane) if axis==0 else (lane,y,stop-1)
        before = [i for i,b in enumerate(old) if b!=DUST]
        if len(before)<2:
            raise ValueError("a compact lane needs two anchored refreshes")
        dx,dz=advance
        forward = dict(old[before[0]].properties)["facing"] == directions[-dx,-dz]
        sign = 1 if forward else -1
        point, previous = source, None
        path = []
        while True:
            if point not in wires or point in covered:
                raise ValueError("disconnected, shared or cyclic compact lane")
            path.append(point)
            covered.add(point)
            x,y,z=point
            adjacent = [(x+dx,y,z+dz) for dx,dz in directions]
            choices = [p for p in adjacent if p in wires and p!=previous]
            if point==end and not choices:
                break
            if len(choices)!=1 or point==end:
                raise ValueError("compact lane has a branch or missing endpoint")
            previous,point=point,choices[0]

        after = [i for i,p in enumerate(path) if blocks[p]!=DUST]
        if (len(before)!=len(after) or before[0]!=after[0] or len(old)-before[-1]!=len(path)-after[-1]
                or any(not min(b-a,2)<=d-c<=14 for a,b,c,d in
                       zip(before,before[1:],after,after[1:]))):
            raise ValueError("compact line changed refresh spacing or stage count")
        for j,k in zip(before,after,strict=True):
            x,_,z = path[k]
            step = advance if k==0 else (x-path[k-1][0],z-path[k-1][2])
            out = advance if k+1==len(path) else (path[k+1][0]-x,path[k+1][2]-z)
            delay = int(dict(old[j].properties)["delay"])
            if (step!=out or old[j]!=repeater(directions[sign*advance[0],sign*advance[1]],delay=delay)
                    or blocks[path[k]]!=repeater(directions[sign*step[0],sign*step[1]],delay=delay)):
                raise ValueError("compact line changed diode order, direction or delay")
            counts.update(diodes=1,ticks=delay)
        for i,p in enumerate(path):
            if i<=after[0] or i>=after[-1]:
                coordinate = start+i if i<=after[0] else stop-len(path)+i
                if p[axis]!=coordinate or p[2-axis]!=lane:
                    raise ValueError("compact line moved a terminal segment")
        counts.update(lines=1,detours=int(len(path)>stop-start),blocks_saved=2*(len(old)-len(path)))
    if covered!=wires:
        raise ValueError("unconnected conductors in compact corridor")
    return dict(counts)


@lru_cache(maxsize=1)
def check_compact_step(folded, compact):
    """Require the original STEP source, then replay the final 14 bent lanes."""
    if sha256(folded).hexdigest()!=FOLDED_SHA or sha256(compact).hexdigest()!=COMPACT_SHA:
        raise ValueError("unrecognized compact STEP timing source")
    reference = check_step_corridors(TEMPLATE.read_bytes(),folded)
    old, left = _controller_rows(folded)
    new, right = _controller_rows(compact)
    proof = new.pop("compaction")
    first,last,end = 5862,5966,5886
    new["assigned"] += COMPACT_BLOCKS_SAVED-FOLDED_BLOCKS_SAVED
    new["max"][2] += last-end
    if (old!=new or proof.get("source_sha256")!=FOLDED_SHA or
            proof.get("cuts")!=[dict(axis=2,first=first,stop=last,width=end-first,lanes=14)]):
        raise ValueError("compact STEP controller changed its fixed interface")
    active = _pulse_signature(left,old["palette"],first,last)
    palette = [BlockState.of(p["name"],**p["properties"]) for p in old["palette"]]
    lines = {p:[palette[left[z][p]] for z in range(first,last)] for p in active}
    blocks = {(x,y,z):palette[k] for z in range(first,end) for (x,y),k in right[z].items()}
    counts = check_detours(lines,blocks,axis=2,start=first,stop=end)
    if len(lines)!=14 or any(n!=proof.get(k) for k,n in counts.items()):
        raise ValueError("compact STEP delay inventory changed")
    fixed = {z if z<last else z-(last-end):row for z,row in left.items() if not first<=z<last}
    if fixed!={z:row for z,row in right.items() if not first<=z<end}:
        raise ValueError("compact STEP changed outside the isolated corridor")
    return reference


@lru_cache(maxsize=1)
def _counter_profile(layout):
    """The high reset receipt stays west of the low, repeated counter cells."""
    digest = sha256(layout).hexdigest()
    if digest == raw_counter.NARROW_SHA:
        return raw_counter.NARROW_TOP, max(p.x for p in raw_counter.RECEIPT_PORTS.values())
    if digest in (raw_counter.FOLDED_SHA,raw_counter.COMPACT_SHA):
        # Only the western receipt rises above the flat counter.
        return 1, max(p.x for p in raw_counter.RECEIPT_PORTS.values())
    if digest != raw_counter.TEMPLATE_SHA:
        raise ValueError("unknown counter layout for vertical clearance")
    with lzma.open(BytesIO(layout), "rb") as stream:
        header = json.loads(stream.readline())
    overlay = raw_counter._receipt_states()
    if raw_counter._receipt_fingerprint(overlay) != raw_counter.RECEIPT_GEOMETRY_SHA256:
        raise ValueError("unrecognized counter receipt for vertical clearance")
    return header["max"][1], max(p.x for p in overlay)


@lru_cache(maxsize=2)
def _east_edge(layout):
    """Measure every wrapper block once in its pinned coordinate frame."""
    if sha256(layout).hexdigest() not in (TEMPLATE_SHA,FOLDED_SHA,COMPACT_SHA):
        raise ValueError("unknown clock layout for clearance measurement")
    with lzma.open(BytesIO(layout),"rb") as stream:
        header = json.loads(stream.readline())
        count, edge = 0,header["min"][0]
        while group := stream.read(RECORD.size*8192):
            edge = max(edge,max(row[0] for row in RECORD.iter_unpack(group)))
            count += len(group)//RECORD.size
    if count != header["assigned"]:
        raise ValueError("incomplete controller clearance measurement")
    return edge


@lru_cache(maxsize=2)
def _receipt_edge(layout, counter, last_z):
    """Measure the west edge occupied above the low counter north of the taps."""
    _counter_profile(counter)
    _east_edge(layout)
    high = [p.x for p in raw_counter._receipt_states() if p.z <= last_z]
    with lzma.open(BytesIO(layout),"rb") as stream:
        header = json.loads(stream.readline())
        edge = max([header["min"][0],*high])
        while rows := stream.read(RECORD.size*8192):
            for x,_,z,_ in RECORD.iter_unpack(rows):
                if z <= last_z:
                    edge = max(edge,x)
    return edge


class JoinedStartupPartition(StartupPartition):
    """Preserve a complete low phase when the joined divider returns to raw."""

    @property
    def expected_native_geometry_sha256(self):
        return "1bd5d4dd4cdcc1dd82408a7bb5cdccc626e72056ed6cde385d6c45190b1eb29d"

    def raw_join_repeater(self):
        module, _ = load_mapped_module(self.graph.source["path"], self.top)
        raw, join = (module["cells"][name] for name in ("raw_clock_path", "core_clock_join"))
        if (raw["type"] != "CLOCK_GUARD_ACK" or join["type"] != "CLOCK_OR"
                or raw["connections"]["Y"] != join["connections"]["A"]
                or raw["connections"]["Q"] == join["connections"]["A"]):
            raise ValueError("joined startup requires its separate raw pulse and inhibit acknowledgment")
        return self.exclusive_receiver_delay("core_clock_join", "A")

    def timing_overrides(self):
        return (*super().timing_overrides(), self.raw_join_repeater())

    def manifest(self):
        pos, old, new = self.raw_join_repeater()
        return {**super().manifest(),
                "planned_clock_matching_scope": "Original startup matching and private request-clock delay, plus the measured raw-to-core join delay. Qualified against replayed joined-island input waveforms; cold boot and complete-machine timing remain unverified.",
                "startup_raw_join_delay": {
                    "signal": "raw_pulse", "receiver": "core_clock_join", "pin": "A",
                    "position": asdict(pos), "before": dict(old.properties), "after": dict(new.properties),
                    "added_redstone_ticks": 3}}


class FastStartupPartition(JoinedStartupPartition):
    """Delay the divided-mode C pin by two ticks for the 64-tick ring."""

    @property
    def expected_native_geometry_sha256(self):
        return "1ba07d2554bf0fc9204ee725c877946931a92bd0410e95cb553ea6c253ef28c9"

    def mode_repeater(self):
        module, _ = load_mapped_module(self.graph.source["path"], self.top)
        mode = module["netnames"]["divided_clock_active"]["bits"]
        cell, = (name for name,row in module["cells"].items()
                 if template_for(row["type"]).cell_type=="DFF" and row["connections"]["Q"]==mode)
        # The inherited selector proves exclusive use of this delay-1
        # repeater on the final approach. Keep its direction and its state.
        point, old, _ = self.exclusive_receiver_delay(cell, "C")
        new = BlockState.of(old.name, **(dict(old.properties) | {"delay":"3"}))
        return point, old, new

    def _receiver_clock(self, role):
        """Find the private flat Z segment between the tap and the receiver."""
        module, _ = load_mapped_module(self.graph.source["path"], self.top)
        bits = module["netnames"][role]["bits"]
        cell, = (name for name,item in module["cells"].items()
                 if item["type"]=="DFF" and item["connections"]["Q"]==bits)
        tile, = (t for t in self.placed.all_modules().values() if cell in t.physical.cell_types)
        net, sink = next((n,end) for n in tile.physical.nets for end in n.sinks
                         if (end.name,end.pin)==(cell,"C"))
        trunk, blocks = tile.endpoint_route(net,sink)
        flat = {pos:tile.overrides.get(pos,op.block) for op in blocks
                if (pos:=op.pos).y==tile.branch_y}
        allowed = {pos for pos,_,_ in tile._clock_branch(sink,trunk,blocks)}
        return tile, net, sink, flat, allowed

    def handshake_repeaters(self):
        """Move request and receipt by the same eight ticks.

        The 64-tick reset guard has 28 possible transition phases. The
        request previously sampled one phase with only seven setup ticks.
        Moving only its clock would consume the receipt's setup margin.
        """
        edits = []
        for role in ("reset_pulse_request","reset_pulse_received"):
            tile, net, sink, flat, allowed = self._receiver_clock(role)
            if role=="reset_pulse_request":
                anchor,_,_ = self.request_clock_repeater()
                chosen = [anchor.offset(dz=i) for i in (2,4)]
                # The two sites retain a dust gap from each other and
                # the nearest diode. They sit on the same southbound run.
                if any(flat.get(p.offset(dz=j))!=DUST for p in chosen for j in (-1,0,1)):
                    raise ValueError("missing isolated clock refresh positions")
                updates = [(p,DUST,repeater("south",delay=4)) for p in chosen]
            else:
                chosen = [p for p in flat if p in allowed and flat[p]==repeater("south")][:3]
                if len(chosen)!=3:
                    raise ValueError("missing receipt delay capacity")
                updates = [(p,flat[p],repeater("south",delay=d)) for p,d in zip(chosen,(4,4,3),strict=True)]
            sites = set(chosen)
            if not sites<=allowed:
                raise ValueError("startup adjustment leaves the private clock branch")
            for n in tile.physical.nets:
                for end in (n.source,*n.sinks):
                    if (n.bit,end)==(net.bit,sink):
                        continue
                    if any(op.pos in sites for op in tile.endpoint_route(n,end)[1]):
                        raise ValueError("startup adjustment touches another endpoint")
            edits.extend(updates)
        return tuple(edits)

    def timing_overrides(self):
        return (*super().timing_overrides(), self.mode_repeater(), *self.handshake_repeaters())

    def manifest(self):
        p, old, new = self.mode_repeater()
        return {**super().manifest(),
            "planned_clock_matching_scope": "64-tick startup trial with private mode, request, receipt and raw join delays. Complete machine timing remains unverified.",
            "startup_handshake_delay": dict(request_extra_ticks=8, receipt_extra_ticks=8,
                positions=[asdict(tap) for tap,_,_ in self.handshake_repeaters()]),
            "startup_mode_delay": dict(receiver="divided_clock_active", pin="C", position=asdict(p),
                                       before=dict(old.properties), after=dict(new.properties),
                                       added_redstone_ticks=2)}


class Startup58Partition(FastStartupPartition):
    """Keep the request and sampled reply on isolated 58-tick clock branches."""

    @property
    def expected_native_geometry_sha256(self):
        return "02eb8a309d9c2173e949a4ee7985d261db37c98f9ca174aa3c12157dd8b0b0ac"

    def _clock_edits(self, role, extra):
        # Program the existing exclusive Z runs, never shared tracks.
        occupied = {p for p,_,_ in JoinedStartupPartition.timing_overrides(self)}
        tile,net,sink,flat,allowed = self._receiver_clock(role)
        origin,_,_ = self.exclusive_receiver_delay(sink.name, "C")
        candidates = [p for p,b in flat.items() if p in allowed and p not in occupied
                      and b in (DUST,repeater("south"))]
        if role=="reset_pulse_request":
            candidates = [p for p in candidates if p.z>origin.z]
        else:
            # Spend existing diode capacity before using alternate dust
            # sites. Use local parity so translation preserves the order.
            candidates.sort(key=lambda p:(flat[p]==DUST,(p.z-origin.z+1)%2))
        changes = []
        for p in candidates:
            if not extra:
                break
            old = flat[p]
            current = 0 if old==DUST else 1
            added = min(extra,4-current)
            changes.append((p,old,repeater("south",delay=current+added)))
            extra -= added
        if extra:
            raise ValueError("insufficient private 58-tick receiver delay")
        sites = {p for p,_,_ in changes}
        for other in tile.physical.nets:
            for end in (other.source,*other.sinks):
                if (other.bit,end)!=(net.bit,sink) and any(
                        op.pos in sites for op in tile.endpoint_route(other,end)[1]):
                    raise ValueError("shared 58-tick receiver adjustment")
        return tuple(changes)

    def mode_repeater(self):
        stage, = self._clock_edits("divided_clock_active",2)
        return stage

    def handshake_repeaters(self):
        return (*self._clock_edits("reset_pulse_request",22),
                *self._clock_edits("reset_pulse_received",30))

    def manifest(self):
        report = super().manifest()
        report["startup_handshake_delay"].update(request_extra_ticks=22,receipt_extra_ticks=30)
        report["planned_clock_matching_scope"] = (
            "58-tick local startup timing. Complete machine timing remains unverified.")
        return report


class Startup56Partition(Startup58Partition):
    """Allow the sampled reset request to complete in the shorter period."""

    @property
    def expected_native_geometry_sha256(self):
        return "73db627035f2887928b3a6af12c6060c1b263a2a13751ba438eab986263687f7"

    def handshake_repeaters(self):
        return (*self._clock_edits("reset_pulse_request",24),
                *self._clock_edits("reset_pulse_received",34))

    def manifest(self):
        data = super().manifest()
        data["startup_handshake_delay"].update(request_extra_ticks=24,receipt_extra_ticks=34)
        data["planned_clock_matching_scope"] = (
            "56-tick local startup timing. Complete machine timing remains unverified.")
        return data


def _startup_type(period):
    return {RAW_PERIOD:JoinedStartupPartition,FAST_PERIOD:FastStartupPartition,PROFILE_58:Startup58Partition,
            PROFILE_56:Startup56Partition}[period]


def _binding(module):
    expected_ports = {
        **{name: ("input", 1) for name in (
            "clk", "power_switch", "reset_button", "pause_switch", "step_button",
            "shutdown_ready", "step_delivered_ticket", *speed_selector.INPUTS)},
        **{name: ("output", 1) for name in ("clock_hold", "core_clk", "rst", "step_issue_ticket")},
        "time_counter": ("output", 64),
    }
    ports = module["ports"]
    if {name: (port["direction"], len(port["bits"])) for name, port in ports.items()} != expected_ports:
        raise ValueError("clock-control needs its complete original interface")
    terminals = [bit for port in ports.values() for bit in port["bits"]]
    if any(type(bit) is not int or bit < 0 for bit in terminals) or len(set(terminals)) != 78:
        raise ValueError("clock-control needs 78 distinct connected public terminals")
    if module.get("parameter_default_values") != {"CORE_DIV_BIT": "00000000000000000000000000010001"}:
        raise ValueError("the native clock-control island requires divider bit 17")
    cells = module["cells"]
    kinds = CHILD_TOPS | {
        "speed": "CLOCK_PROFILE",
        "reset_qualifier": "CLOCK_GUARD_ACK",
        "counter_reset_qualifier": "CLOCK_GUARD_ACK",
        "reset_request_join": "CLOCK_OR",
        "reset_hold_join": "CLOCK_OR",
    }
    if {name: cell["type"] for name, cell in cells.items()} != kinds or any(cell.get("parameters") for cell in cells.values()):
        raise ValueError("clock-control requires its exact four children and reset receivers")

    def scalar(name, pin):
        bits = cells[name]["connections"].get(pin)
        if not isinstance(bits, list) or len(bits) != 1 or type(bits[0]) is not int or bits[0] < 0:
            raise ValueError(f"unconnected clock-control pin {name}/{pin}")
        return bits[0]

    request = scalar("reset_request_join", "Y")
    held = scalar("u_counter_release", "reset")
    qualified = scalar("reset_qualifier", "Q")
    phase = scalar("reset_qualifier", "Y")
    counter_rst = scalar("counter_reset_qualifier", "Q")
    counter_phase = scalar("counter_reset_qualifier", "Y")
    startup_rst = scalar("u_startup", "rst")
    ticket = scalar("u_counter_release", "request_ticket")
    valid = scalar("u_raw_counter", "cleared_valid")
    returned = scalar("u_raw_counter", "cleared_ticket")
    released = scalar("u_counter_release", "released")
    core_gate = scalar("u_step", "core_gate")
    divider = scalar("speed", "Y")
    internal = (divider, request, held, qualified, phase, counter_rst, counter_phase,
                startup_rst, ticket, valid, returned, released, core_gate)
    if len(set(internal)) != len(internal) or set(internal).intersection(terminals):
        raise ValueError("clock-control internal signals alias another receiver or public terminal")
    public = {name: port["bits"][0] for name, port in ports.items() if len(port["bits"]) == 1}
    expected = {
        "speed": {"A": public["fast_tap"], "B": public["phase_tap"], "S": public["turbo_switch"], "Y": divider},
        "reset_request_join": {"A": startup_rst, "B": public["reset_button"], "Y": request},
        "reset_hold_join": {"A": request, "B": held, "Y": public["rst"]},
        "reset_qualifier": {"A": public["clk"], "B": public["reset_button"], "Y": phase, "Q": qualified},
        "counter_reset_qualifier": {"A": public["clk"], "B": public["rst"], "Y": counter_phase, "Q": counter_rst},
        "u_raw_counter": {"clk": public["clk"], "rst": counter_rst, "request_ticket": ticket,
                          "cleared_valid": valid, "cleared_ticket": returned,
                          "value": ports["time_counter"]["bits"]},
        "u_counter_release": {"raw": public["clk"], "local_reset": request, "cleared_valid": valid,
                              "cleared_ticket": returned, "request_ticket": ticket,
                              "reset": held, "released": released},
        "u_startup": {"clk": public["clk"], "power_switch": public["power_switch"],
                      "reset_button": qualified, "shutdown_ready": public["shutdown_ready"],
                      "divider_high": divider, "core_gate": core_gate,
                      "clock_hold": public["clock_hold"], "core_clk": public["core_clk"], "rst": startup_rst},
        "u_step": {"step_button": public["step_button"], "divider_high": divider,
                   "core_clk_issued": public["core_clk"],
                   "delivered_ticket": public["step_delivered_ticket"],
                   "issue_ticket": public["step_issue_ticket"],
                   "pause_switch": public["pause_switch"],
                   "power_switch": public["power_switch"], "rst": public["rst"], "core_gate": core_gate},
    }
    child_outputs = {
        "u_raw_counter": {"value", "cleared_valid", "cleared_ticket"},
        "u_counter_release": {"request_ticket", "reset", "released"},
        "u_startup": {"clock_hold", "core_clk", "rst"},
        "u_step": {"core_gate", "issue_ticket"},
    }
    for name, connections in expected.items():
        vectors = {pin: value if isinstance(value, list) else [value] for pin, value in connections.items()}
        if cells[name]["connections"] != vectors:
            raise ValueError(f"clock-control mapped connectivity differs at {name}")
        outputs = child_outputs.get(name, {"Y", "Q"})
        directions = {pin: "output" if pin in outputs else "input" for pin in vectors}
        if cells[name].get("port_directions", directions) != directions:
            raise ValueError(f"clock-control mapped pin directions differ at {name}")
    return len(set(terminals) | set(internal))


@dataclass(frozen=True)
class ClockControlPartition:
    mapped: Path
    source_digest: str
    source_identity: tuple
    children: tuple
    layout: bytes = field(repr=False)
    metadata: dict
    translation: Vec3
    surface_y: int
    maximum_y: int
    wrapper_net_count: int
    share_counter_space: bool = False
    counter_underpass: bool = False
    counter_shelf: bool = False
    folded: bool = False
    compact_clock: bool = False
    narrow_clock: bool = False
    tall_clock: bool = False
    raw_period_ticks: int = RAW_PERIOD
    stack_bay: bool = False
    east_stack_bay: bool = False
    return_clock: bool = False
    raised_clock: bool = False
    top = TOP

    @property
    def mapped_parameters(self):
        return {"CORE_DIV_BIT":format(17,"032b")}

    def point(self, coordinates):
        return self.translation.offset(*coordinates)

    @property
    def bounds(self):
        lower, upper = self.point(self.metadata["min"]), self.point(self.metadata["max"])
        if self.folded and not getattr(self,"tall_clock",False):
            dx, dz = _counter_offset(getattr(self,"compact_clock",False),getattr(self,"narrow_clock",False))
            lower = lower.offset(dz=dz)
            upper = upper.offset(dx=-dx)
        return Box(lower, upper)

    @property
    def origin(self):
        return self.bounds.min

    @property
    def collision_boxes(self):
        """Reserve the clock body and leave the eastern front corner clear.

        The counter spans most of X. The reset receiver, startup circuit,
        STEP and the connecting wires occupy only its west end. Keep a
        16-block tower margin and either a full-height terminal strip or
        an extended low corridor for the southbound counter wires. Both
        options still need the full endpoint and stair checks.
        """
        if getattr(self,"stack_bay",False):
            from .clock_bay import check_bay, protected_boxes
            check_bay(self)
            return protected_boxes(self.bounds,east=self.east_stack_bay)
        if getattr(self,"tall_clock",False):
            # The final digit occupies the area above the STEP circuit.
            return (self.bounds,)
        children = dict(self.children)
        raw = children.pop("u_raw_counter").bounds
        box = self.bounds
        east = max(self.translation.x+_east_edge(self.layout),
                   *(c.bounds.max.x for c in children.values())) + 16
        south = raw.max.z + COUNTER_ACCESS
        if east>=box.max.x or south>=box.max.z:
            return (box,)
        west = Box(box.min, Vec3(east,box.max.y,box.max.z))
        covered = getattr(self, "counter_underpass", False)
        if covered and not getattr(self, "share_counter_space", False):
            raise ValueError("a counter underpass requires a checked low counter")
        if not getattr(self, "share_counter_space", False):
            return (west, Box(Vec3(east+1,box.min.y,box.min.z), Vec3(box.max.x,box.max.y,south)))
        # Only the area above the bare counter can be occupied. Keep the
        # entire access strip, including both sides of its output contacts.
        core = dict(self.children)["u_raw_counter"]
        top, last_receipt = _counter_profile(core.layout)
        top += core.translation.y
        use_shelf = covered and getattr(self, "counter_shelf", False) and getattr(self, "folded", False)
        limit = raw.max.z - (SHELF_ACCESS if use_shelf else COUNTER_ACCESS)
        if last_receipt+core.translation.x >= east or not box.min.y <= top < box.max.y or limit <= box.min.z:
            raise ValueError("clock tower or counter does not fit its published envelope")
        if covered:
            # Every block above this level, including the reset receipt,
            # is in the west tower. Reserve the low outlet corridor all
            # the way to the front. No stair may rise through its roof.
            floor = Box(Vec3(east+1, box.min.y, box.min.z), Vec3(box.max.x, top, box.max.z))
            if getattr(self, "counter_shelf", False):
                if core.translation != self.translation:
                    raise ValueError("the counter and wrapper must use one coordinate frame")
                edge = self.translation.x + _receipt_edge(
                    self.layout,core.layout,limit-1-self.translation.z)
                for part in children.values():
                    if part.bounds.min.z < limit:
                        edge = max(edge,part.bounds.max.x)
                edge += 16
                if not raw.min.x <= edge < east:
                    return west,floor
                # Keep the tall western receipt and the southern control
                # tower. The remaining northern rectangle contains only
                # the low raw cells. Its front stays behind all 69 taps.
                rail = Box(box.min, Vec3(edge,box.max.y,limit-1))
                tower = Box(Vec3(box.min.x,box.min.y,limit),west.max)
                shelf = Box(Vec3(edge+1,box.min.y,box.min.z),Vec3(east,top,limit-1))
                return tower,floor,rail,shelf
            return west, floor
        low = Box(Vec3(east+1, box.min.y, box.min.z), Vec3(box.max.x, top, limit-1))
        strip = Box(Vec3(east+1, box.min.y, limit), Vec3(box.max.x, box.max.y, south))
        return west, low, strip

    def _counter_interfaces(self, child):
        """Match the routing obstacles to the verified occupied heights."""
        interface = child.routing_interfaces()
        if getattr(self,"stack_bay",False):
            from .clock_bay import check_bay, counter_interface
            rails = check_bay(self)
            return counter_interface(child,interface,east=self.east_stack_bay,rails=rails,
                                     return_clock=self.return_clock)
        if getattr(self,"tall_clock",False) or not self.share_counter_space:
            return interface
        raw = child.bounds
        if getattr(self, "counter_underpass", False):
            west, low, *corner = self.collision_boxes
            left = Box(Vec3(raw.min.x,raw.min.y,west.min.z),Vec3(west.max.x,raw.max.y,raw.max.z))
            faces = dict(zip(self.output_ports["time_counter"],
                             self.metadata["access"]["time_counter"], strict=True))
            owners = {}
            for p in interface.endpoint_bounds:
                if p.z != raw.max.z:
                    raise ValueError("counter underpass requires a clear south face")
                if p.x <= west.max.x:
                    owners[p] = left
                    continue
                if (p.y > low.max.y or tuple(faces.get(p, ())) != ("south",)
                        or interface.access[p] != ("south",)):
                    raise ValueError("counter outlet cannot run beneath a raised tier")
                # The normal escape planner uses this box to set minimum
                # flat run length. It still checks all blocks, live wire
                # halos, support, headroom and neighboring components.
                owners[p] = low
            return replace(interface, endpoint_bounds=owners, obstacle_bounds=(left,low,*corner))
        west, low, strip = self.collision_boxes
        # The routing volumes end at the actual terminal face. The extra
        # isolation reserved around that face is for the escaping stairs.
        left = Box(raw.min, Vec3(west.max.x, raw.max.y, raw.max.z))
        right = Box(Vec3(strip.min.x, raw.min.y, strip.min.z), raw.max)
        owners = {p: left if p.x <= west.max.x else right for p in interface.endpoint_bounds}
        if any(p.z != owner.max.z or p.y > owner.max.y for p,owner in owners.items()):
            raise ValueError("clock output outside its protected approach")
        return replace(interface, endpoint_bounds=owners, obstacle_bounds=(left, low, right))

    @property
    def input_ports(self):
        return {name: (self.point(point),) for name, point in (self.metadata["inputs"] | speed_selector.INPUTS).items()}

    @property
    def output_ports(self):
        result = {name: tuple(self.point(point) for point in points) for name, points in self.metadata["outputs"].items()}
        if getattr(self, "folded", False):
            # Eastern publications move with their digits. The original
            # tap is disconnected inside the pinned selector corridor.
            pins = dict(self.children)["u_raw_counter"].output_ports["value"]
            if getattr(self,"tall_clock",False) and pins != result["time_counter"]:
                raise ValueError("tall controller changed a timestamp contact")
            if pins[17] != result["time_counter"][17]:
                raise ValueError("counter divider tap moved off the clock island")
            result["time_counter"] = pins
        return result

    @property
    def cell_types(self):
        result = {f"{name}/{cell}": kind for name, child in self.children for cell, kind in child.cell_types.items()}
        result.update({name: cell["type"] for name, cell in self.metadata["wrapper_cells"].items()})
        result.update({key:kind for key,(kind,_) in speed_selector.CELLS.items()})
        return result

    @property
    def cell_origins(self):
        result = {f"{name}/{cell}": point for name, child in self.children for cell, point in child.cell_origins.items()}
        result.update({name: self.point(cell["origin"]) for name, cell in self.metadata["wrapper_cells"].items()})
        result.update({key:self.point(origin) for key,(_,origin) in speed_selector.CELLS.items()})
        return result

    def translated(self, offset):
        updated = replace(self, children=tuple((name, child.translated(offset)) for name, child in self.children),
                          translation=self.translation.offset(offset.x, offset.y, offset.z),
                          surface_y=self.surface_y+offset.y, maximum_y=self.maximum_y+offset.y)
        updated.audit()
        return updated

    def audit(self):
        if self.raw_period_ticks==PROFILE_56 and not self.return_clock:
            raise ValueError("56 ticks requires the return clock")
        if self.return_clock and (self.raw_period_ticks not in (PROFILE_58,PROFILE_56) or self.east_stack_bay):
            raise ValueError("return routing requires a 58- or 56-tick pose without the east stack bay")
        if (type(self.stack_bay) is not bool or type(self.east_stack_bay) is not bool
                or self.east_stack_bay and not self.stack_bay):
            raise ValueError("east stack bay requires the stack bay option")
        if self.stack_bay:
            from .clock_bay import check_bay
            check_bay(self)
        oscillator_half_period(self.raw_period_ticks)
        fast = self.raw_period_ticks in (FAST_PERIOD,PROFILE_58,PROFILE_56)
        if fast and not self.tall_clock:
            raise ValueError("short periods require the tall controller")
        startup = _startup_type(self.raw_period_ticks)
        parts = dict(self.children)
        if (len(self.children)!=len(CHILD_TOPS) or parts.keys()!=CHILD_TOPS.keys()
                or type(parts["u_startup"]) is not startup
                or type(parts["u_counter_release"]) is not raw_counter.CounterReleasePartition
                or parts["u_counter_release"].retimed_issue!=(self.raw_period_ticks==PROFILE_56)
                or parts["u_raw_counter"].raw_period_ticks!=self.raw_period_ticks):
            raise ValueError("clock period differs from its physical startup or raw counter")
        if sha256(self.layout).hexdigest() != _layout(self.folded,self.compact_clock,self.tall_clock,self.return_clock,self.raised_clock)[1]:
            raise ValueError("clock-control layout differs from its recorded placement")
        if self.compact_clock:
            with lzma.open(BytesIO(self.layout),"rb") as stream:
                if json.loads(stream.readline()) != self.metadata:
                    raise ValueError("compact clock descriptor changed")
        if (_identity(self.mapped) != self.source_identity
                or sha256(self.mapped.read_bytes()).hexdigest() != self.source_digest
                or _identity(self.mapped) != self.source_identity):
            raise ValueError("clock-control mapped source changed after placement")
        for name, child in self.children:
            child.audit()
            expected = self.point(self.metadata["child_origins"][name])
            if name == "u_raw_counter":
                if (child.folded != self.folded or child.compact_clock != self.compact_clock
                        or child.narrow_clock != self.narrow_clock
                        or child.tall_clock != self.tall_clock
                        or child.raised_clock != self.raised_clock
                        or child.translation != self.translation):
                    raise ValueError("different clock and counter coordinate frames")
                if self.folded and not getattr(self,"tall_clock",False):
                    expected = expected.offset(dz=_counter_offset(self.compact_clock,self.narrow_clock)[1])
            # The upright counter's south tile is above the STEP corridor.
            # Enforce the original depth limit for every lower volume.
            south = child.bounds.max.z
            if name=="u_raw_counter" and self.tall_clock:
                from .clock_height import counter_boxes
                low, *high = counter_boxes(child)
                if any(b.min.y <= self.translation.y+158 for b in high):
                    raise ValueError("upper digit intrudes into STEP wiring")
                south = low.max.z
            if self.folded and south+1 >= self.translation.z+self.metadata["corridors"]["cuts"][0]["start"]:
                raise ValueError("clock-control child crosses the folded wire corridor")
            if child.bounds.min != expected:
                raise ValueError(f"clock-control child {name} moved outside its recorded placement")
        box = self.bounds
        validate_position(box.min)
        validate_position(box.max)
        if not -64 <= self.surface_y < box.min.y <= box.max.y <= self.maximum_y <= 319:
            raise ValueError("clock-control leaves its above-grass routing envelope")
        points = [point for ports in (self.input_ports, self.output_ports) for vector in ports.values() for point in vector]
        if len(set(points)) != 78 or any(not (
                box.min.x <= p.x <= box.max.x and box.min.y <= p.y <= box.max.y
                and box.min.z <= p.z <= box.max.z) for p in points):
            raise ValueError("clock-control requires its 78 distinct exterior contacts")

    def _additional_placements(self, component):
        palette = [BlockState.of(entry["name"], **entry["properties"]) for entry in self.metadata["palette"]]
        box = self.bounds
        count = 0
        with lzma.open(BytesIO(self.layout), "rb") as stream:
            if json.loads(stream.readline()) != self.metadata:
                raise ValueError("inconsistent clock-control descriptor")
            while rows := stream.read(RECORD.size*8192):
                for x, y, z, pid in RECORD.iter_unpack(rows):
                    point = self.translation.offset(x, y, z)
                    if not (box.min.x <= point.x <= box.max.x and box.min.z <= point.z <= box.max.z
                            and self.surface_y < point.y <= self.maximum_y):
                        raise ValueError("clock-control block leaves its recorded envelope")
                    # The support below each old contact remains, so the packed
                    # X/Z projection still accounts for that exact position.
                    if (x,y,z) not in speed_selector.CUT:
                        yield Placement(point, palette[pid], component)
                    count += 1
        if count != self.metadata["assigned"]:
            raise ValueError("clock-control layout stream ended early")
        yield from speed_selector.extra_blocks(self.translation, component)

    def routing_interfaces(self):
        from ..bounded_system import merge_interfaces

        nested = merge_interfaces(*(self._counter_interfaces(child) if name == "u_raw_counter"
                                    else child.routing_interfaces() for name, child in self.children))
        access = {}
        for name, (point,) in self.input_ports.items():
            access[point] = tuple(self.metadata["access"].get(name, ("south",)))
        for name, points in self.output_ports.items():
            access.update((point, tuple(faces)) for point, faces in zip(points, self.metadata["access"][name]))
        return RoutingInterfaces(access, (*nested.obstacles, *self._additional_placements("clock-control-port")),
                                 {p: box for p, box in nested.endpoint_bounds.items() if p in access},
                                 nested.obstacle_bounds, self.surface_y+1)

    def add_footprint(self, footprint):
        self.audit()
        for _,child in self.children:
            footprint.add_component(child)
        footprint.add_packed(self.layout,self.metadata,self.translation,RECORD)
        for p,_ in speed_selector.states():
            footprint.point(self.translation.x+p.x,self.translation.z+p.z)

    def iter_placements(self, *, component="clock-control"):
        self.audit()
        for name, child in self.children:
            if isinstance(child, RawCounterPartition):
                yield from child.iter_placements(component=component)
                continue
            states = {}
            for block in child.iter_placements(component=component):
                if block.pos in states and states[block.pos] != block.block:
                    raise ValueError(f"conflicting clock-control child blocks in {name}")
                states[block.pos] = block.block
            if len(states) != self.metadata["child_blocks"][name]:
                raise ValueError(f"clock-control child geometry changed in {name}")
            for point, block in states.items():
                yield Placement(point, block, component)
        yield from self._additional_placements(component)
        self.audit()

    def _native_cell_inventory(self):
        positions = set()
        kinds = Counter()
        literal = 0
        for _, child in self.children:
            if isinstance(child, RawCounterPartition):
                points, types, count = child._native_cell_inventory()
                positions.update(points)
                kinds.update(types)
                literal += count
            else:
                for cell, kind in child.cell_types.items():
                    kinds[kind] += 1
                    for block in template_for(kind).emitter(child.cell_origins[cell], "clock-control-cell"):
                        positions.add(block.pos)
                        literal += 1
        for cell in self.metadata["wrapper_cells"].values():
            kinds[cell["type"]] += 1
            origin = self.point(cell["origin"])
            for block in template_for(cell["type"]).emitter(Vec3(0, 0, 0), "clock-control-cell"):
                point = rotate_point(block.pos, cell["rotation"])
                positions.add(origin.offset(-point.x if cell.get("mirror") else point.x, point.y, point.z))
                literal += 1
        for kind,origin in speed_selector.CELLS.values():
            kinds[kind] += 1
            for block in template_for(kind).emitter(self.point(origin), "clock-control-cell"):
                positions.add(block.pos)
                literal += 1
        return positions, kinds, literal

    def native_cell_counts(self):
        positions, kinds, literal = self._native_cell_inventory()
        return {"cells": len(self.cell_types), "cell_types": dict(kinds),
                "physical_native_cells": sum(kinds.values()), "literal_cell_placements": literal,
                "literal_unique_cell_blocks": len(positions)}

    def manifest(self):
        children = {name: child.manifest() for name, child in self.children}
        child_blocks = self.metadata["child_blocks"] | {"u_raw_counter": dict(self.children)["u_raw_counter"].literal_blocks}
        return {"top": self.top, "strategy": "native-clock-control-island", "bounds": asdict(self.bounds),
                "shared_counter_space": self.share_counter_space,
                **({"stack_bay": True, "east_stack_bay": self.east_stack_bay,
                    "collision_boxes": [asdict(b) for b in self.collision_boxes]}
                   if self.stack_bay else {}),
                **({"raised_clock":True,"raised_rows":self.metadata["raised_rows"]} if self.raised_clock else {}),
                **({"return_clock":True,"return_routing":self.metadata["return_routing"]}
                   if self.return_clock else {}),
                "compact_controller_corridors": self.metadata.get("corridors"),
                "compact_controller_runtime_verified": False,
                "counter_underpass": self.counter_underpass,
                "counter_shelf": self.counter_shelf,
                "cell_count": len(self.cell_types), "wrapper_net_count": self.wrapper_net_count,
                "net_count": self.wrapper_net_count+sum(child["net_count"] for child in children.values()),
                "routing_tracks": sum(child["routing_tracks"] for child in children.values())+len(self.metadata["external_routes"]),
                "mapped_source_sha256": self.source_digest, "layout_sha256": _layout(self.folded,self.compact_clock,self.tall_clock,self.return_clock,self.raised_clock)[1],
                **({"tall_clock":True,"counter_layout_sha256":children["u_raw_counter"]["layout_sha256"],
                    "control_overpass":self.metadata["overpass"]} if self.tall_clock else {}),
                **({"narrow_clock":True,"counter_layout_sha256":raw_counter.NARROW_SHA}
                   if self.narrow_clock else {}),
                **({"compact_clock":True,"compact_clock_routes":self.metadata["compaction"]}
                   if self.compact_clock else {}),
                "literal_blocks": sum(child_blocks.values())+self.metadata["assigned"]+speed_selector.NET_BLOCKS,
                "child_blocks": child_blocks,
                "additional_interface_blocks": self.metadata["assigned"]+speed_selector.NET_BLOCKS,
                "speed_selector": {"output": asdict(self.point(speed_selector.OUTPUT)),
                    "inputs": {k:asdict(self.point(p)) for k,p in speed_selector.INPUTS.items()},
                    "lead_ticks": list(speed_selector.lead_delays()), "runtime_verified": False}, "partitions": children,
                "input_ports": {name: [asdict(p) for p in points] for name, points in self.input_ports.items()},
                "output_ports": {name: [asdict(p) for p in points] for name, points in self.output_ports.items()},
                "wrapper_external_routes": {
                    name: {"source": list(vars(self.point(speed_selector.OUTPUT if name=="divider" else route["source"])).values()),
                           "sinks": [list(vars(self.point(p)).values()) for p in route["sinks"]]}
                    for name, route in self.metadata["external_routes"].items()},
                "reset_interface": {"minimum_console_pulse_rt": 94, "native_stretcher_taps": 160,
                                    "raw_period_rt": self.raw_period_ticks, "raw_high_rt": self.raw_period_ticks//2},
                "step_receipt": "step_issue_ticket publishes the actual source issued-register D; step_delivered_ticket returns the native tag sampled at the actual bus-owner clock receipt",
                "step_receipt_reference_fixture": {
                    "scope": "Fixed source-bound controller/owner/tag fixture with a declared finite bit-17 divider boundary; 13 named FFs and all 64 counter publications, not all raw-counter storage timing or the complete shell.",
                    "qualified_asset_sha256": "900b82062f7d9675fd7f42891372c386205007c3289f258a610a7bbef7831149",
                    "qualification_sha256": "c91b5b7fced09d64f018dca5c707d15134f269d6b0746ecf4e77c44a3ac8c465",
                    "pending_snapshot_sha256": "6749604c7193d8c61c7a4b40dce21bf7fee47dc35972c9a21ed2cfb6adf9e406",
                    "fresh_reopen_receipt_sha256": "c5f82c660251ec0639fe2e0467654f77197a44343fb09c4d6bfcef1160f6cfa2",
                    "disconnect_receipts_sha256": {
                        "forward": "9fc7410bea87c355e159d3ec0a4a03350ee4e0e12b8c7dcf12664f6982e3d12d",
                        "tag_clock": "1e8e22ce4940f84e9029cc0b5d89277803f4dd40ab6a3047f23b35adcabd8f89",
                        "data": "7f75a09ce83fab8e85fbcfc60abcdf4e5fd6e4282aa8452904fd363e656de3a0",
                        "return": "78a86a7a9eea5698f79a5e3f4e4554da421508e91ec72938c3af0d33cdf018ef"},
                    "source_to_tag_C_D_transport_rt": 1856,
                    "tag_Q_return_transport_rt": 1674,
                    "natural_default_divider_verified": False,
                    "cold_complete_machine_verified": False},
                "external_tag_transport_verified": False,
                "external_tag_transport_gate": "Final actual source/owner/tag C/D/Q routes must preserve the source sampling waveform and setup/hold. This local island does not qualify the complete shell transport.",
                "complete_machine_runtime_verified": False, "complete_machine_release_eligible": False}

    def resource_counts(self):
        positions, _, _ = self._native_cell_inventory()
        chunks = set()
        routes = total = 0
        for block in self.iter_placements():
            total += 1
            if block.pos not in positions:
                routes += 1
                chunks.add((block.pos.x//16, block.pos.z//16))
        expected = LITERAL_BLOCKS + speed_selector.NET_BLOCKS - COUNTER_BLOCKS + dict(self.children)["u_raw_counter"].literal_blocks
        if self.tall_clock:
            expected -= TALL_BLOCKS_SAVED + (RETURN_BLOCKS_SAVED if self.return_clock else 0)
            if self.raised_clock:
                expected -= RAISED_BLOCKS_SAVED
        elif self.folded:
            expected -= COMPACT_BLOCKS_SAVED if self.compact_clock else FOLDED_BLOCKS_SAVED
        if total != expected or routes+len(positions) != total:
            raise ValueError("native cell inventory differs from the literal clock-control layout")
        regions = {(x//32, z//32) for x, z in chunks}
        return {**self.manifest(), **self.native_cell_counts(), "exact_child_route_chunks": len(chunks),
                "routing": {"minimum_route_chunks": len(chunks),
                            "minimum_route_region_bytes": 4096*len(chunks)+8192*len(regions),
                            "minimum_emitted_route_placements": routes,
                            "maximum_single_net_delay_lower_bound_redstone_ticks": 0}}


def place_clock_control(mapped, children, *, origin=None, surface_y=-61, maximum_y=285,
                        folded=False, compact_clock=False, narrow_clock=False, tall_clock=False,
                        raw_period_ticks=RAW_PERIOD, return_clock=False, raised_clock=False):
    from ..bounded_system import place_startup_control, place_step_control

    oscillator_half_period(raw_period_ticks)
    if raw_period_ticks==PROFILE_42:
        raise ValueError("42 ticks requires the stacked binary clock")
    if raw_period_ticks in (FAST_PERIOD,PROFILE_58,PROFILE_56) and tall_clock is not True:
        raise ValueError("short periods require the tall controller")
    if type(tall_clock) is not bool or (tall_clock and narrow_clock):
        raise ValueError("select only one compact counter pose")
    if narrow_clock or tall_clock:
        folded = compact_clock = True
    if set(children) != set(CHILD_TOPS):
        raise ValueError("clock-control needs all four mapped child artifacts")
    source = Path(mapped).resolve()
    source_identity = _identity(source)
    module, description = load_mapped_module(source, TOP)
    net_count = _binding(module)
    template, digest = _layout(folded,compact_clock,tall_clock,return_clock,raised_clock)
    if raised_clock and raw_period_ticks!=PROFILE_56:
        raise ValueError("raised rows require the 56-tick return controller")
    if raw_period_ticks==PROFILE_56 and not return_clock:
        raise ValueError("56 ticks requires the return clock")
    if return_clock and raw_period_ticks not in (PROFILE_58,PROFILE_56):
        raise ValueError("return routing requires a 58- or 56-tick tall controller")
    layout = template.read_bytes()
    if sha256(layout).hexdigest() != digest:
        raise ValueError("clock-control layout differs from its recorded placement")
    if raised_clock:
        from .clock_raised import check_raised_step
        check_raised_step(RETURN_TEMPLATE.read_bytes(),layout)
    elif return_clock:
        from .clock_return import check_return_step
        check_return_step(TALL_TEMPLATE.read_bytes(),layout)
    elif tall_clock:
        from .clock_height import check_tall_step
        check_tall_step(COMPACT_TEMPLATE.read_bytes(),layout)
    elif compact_clock:
        check_compact_step(FOLDED_TEMPLATE.read_bytes(),layout)
    with lzma.open(BytesIO(layout), "rb") as stream:
        metadata = json.loads(stream.readline())
        palette = [BlockState.of(p["name"],**p["properties"]) for p in metadata["palette"]]
        speed_selector.audit_template(RECORD.iter_unpack(stream.read()), palette)
    if ((metadata["format"], metadata["top"], metadata["core_div_bit"]) != (2, TOP, 17)
            or metadata.get("ticket_contract") != "source-issued-D/actual-receipt-Q-v1"
            or metadata.get("step_native_geometry_sha256")
            != "8473f19ef769772302a1b1e6cd96e35524715104eb4ea4151ada2285a86b7e31"):
        raise ValueError("clock-control layout requires the qualified format-2 source/receipt ticket island at divider bit 17")
    counter_shift = _counter_offset(compact_clock,narrow_clock)[1] if folded and not tall_clock else 0
    lower = Vec3(*metadata["min"]).offset(dz=counter_shift)
    origin = origin or lower
    delta = Vec3(origin.x-lower.x, origin.y-lower.y, origin.z-lower.z)
    placed = []
    for name in CHILD_TOPS:
        point = delta.offset(*metadata["child_origins"][name])
        if name == "u_raw_counter":
            point = point.offset(dz=counter_shift)
            child = RawCounterPartition.from_mapped(children[name], origin=point, surface_y=surface_y,
                                                    maximum_y=maximum_y, folded=folded, compact_clock=compact_clock,
                                                    narrow_clock=narrow_clock, tall_clock=tall_clock,
                                                    raw_period_ticks=raw_period_ticks,raised_clock=raised_clock)
        elif name == "u_counter_release":
            child = place_counter_release(children[name], origin=point, surface_y=surface_y, maximum_y=maximum_y,
                                          retimed_issue=raw_period_ticks==PROFILE_56)
        else:
            factory = place_startup_control if name == "u_startup" else place_step_control
            child = factory(children[name], surface_y=surface_y, maximum_y=maximum_y)
            if name == "u_startup":
                receiver = _startup_type(raw_period_ticks)
                child = receiver(child.graph, child.plan, child.placed, child.surface_y, child.maximum_y)
            old = child.bounds.min
            child = child.translated(Vec3(point.x-old.x, point.y-old.y, point.z-old.z))
        placed.append((name, child))
    result = ClockControlPartition(source, description["container_sha256"], source_identity,
                                   tuple(placed), layout, metadata, delta, surface_y, maximum_y, net_count,
                                   folded=folded, compact_clock=compact_clock, narrow_clock=narrow_clock,
                                   tall_clock=tall_clock, raw_period_ticks=raw_period_ticks,
                                   return_clock=return_clock,raised_clock=raised_clock)
    result.audit()
    return result


def check_clock_rate(control, raw_period_ticks):
    """Check the actual startup placement and matching oscillator template.

    This check covers the local hardware. Board assembly must also re-evaluate
    the selected divider taps, input clocks, shell and all device timing.
    """
    from ..bounded_system import startup_geometry_fingerprint
    from .clock import clock_ports, iter_clock
    from .shell_clock import _check_step_source

    half = oscillator_half_period(raw_period_ticks)
    from .plate_clock import PlateClock, plate_digest
    if type(control) not in (ClockControlPartition,PlateClock) or control.raw_period_ticks!=raw_period_ticks:
        raise ValueError("oscillator and physical controller rates differ")
    control.audit()
    _check_step_source(control)
    origin = Vec3(0,0,0)
    states = {}
    for op in iter_clock(origin,raw_period_ticks=raw_period_ticks):
        if states.setdefault(op.pos,op.block)!=op.block:
            raise ValueError("conflicting oscillator states")
    stamp = startup_geometry_fingerprint(states,vars(clock_ports(origin)),schema="raw-oscillator-v1")
    expected = "02b605a18dc21a8a32ec9493a6e1b5bd2a947f3ca79cfa080a56485b25a8a1a9" if raw_period_ticks==FAST_PERIOD else "7485433256292721f32616c25c586c36ba2c56c38f596adfae9a67e3516798ee"
    if raw_period_ticks==PROFILE_58:
        expected = "bf413156d3cc1c8668a0bbed8535540daa9d10961d02787e030292c2e68bac6a"
    if raw_period_ticks==PROFILE_56:
        expected = "bd498ba75263cb90d0abd316edf83f024181451b1e5f07c34d7d1b01d0810bdf"
    if raw_period_ticks==PROFILE_42:
        expected = '6ee5612e04f0502fadf32412a7e1f2bfe70de221a231b405f35fccef0bd3df10'
    if stamp!=expected:
        raise ValueError("raw oscillator changed after timing review")
    return dict(raw_period_ticks=raw_period_ticks, half_period_ticks=half, oscillator_sha256=stamp,
                startup_sha256=(plate_digest(raw_period_ticks) if type(control) is PlateClock else
                                dict(control.children)["u_startup"].expected_native_geometry_sha256),
                complete_machine_runtime_verified=False)
