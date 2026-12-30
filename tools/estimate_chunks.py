"""Planning estimates from ShamaOS operator widths and buses. No technology map or world.

This is the same density model used to compare the accelerator and flash
designs. Coordinates of the CPU and other logic are unknown until routing.
Keep estimates out of the generator's placement receipts and release gates.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import lru_cache
import json
import math
from statistics import median_low
from pathlib import Path
from types import SimpleNamespace

from shamaos import system_build as system
from shamaos.cli import _planning_geometry
from shamaos.band_placement import band_offsets
from shamaos.cluster_placement import pack_columns, tighten_columns
from shamaos.clock_placement import counter_offsets
from shamaos.compact_placement import _shelf_stacks, _stacks, handoff_trials, video_trials
from shamaos.generator import geometry_from_config, load_config
from shamaos.hardware.fabric_routes import _assign
from shamaos.hardware.bundle_routes import bundled_rows
from shamaos.hardware.compact_links import _nearest_rows
from shamaos.infill_placement import gpu_shelf, overpass_offsets
from shamaos.hardware.device_columns import device_columns
from shamaos.hardware.cross_row import _positions
from shamaos.model import Box, Vec3
from shamaos.physical_resources import regular_fabric_resources
from shamaos.shell_placement import _owner_order
from shamaos.size_floor import planning_digest

if __package__:
    from .check_compact_rtl import ROOT, read_hierarchy
    from .device_floorplan import port_positions, measure_devices
else:
    from check_compact_rtl import ROOT, read_hierarchy
    from device_floorplan import port_positions, measure_devices


@dataclass(frozen=True)
class Estimate:
    x: int
    z: int
    occupied: int
    height: int = 0

    def report(self):
        result = {"x": self.x, "z": self.z, "occupied": self.occupied}
        if self.height:
            result["assumed_height_blocks"] = self.height
        return result


# Earlier isolated controller and logic layouts, including local routes.
# These are scale assumptions, not physical limits on new logic.
CONTROLLER_RATE = 34.98614441345878
LOGIC_RATE = math.sqrt(CONTROLLER_RATE * 57.12388116807737)
CONTROLLER_SHAPE = 1.9360703812316715, 0.5435512115869576  # aspect, fill
LOGIC_SHAPE = 3.428733459357278, 0.6033285040748022
FIFO_CELLS = 10_882
# Normalize against the previously measured FIFO, even as its RTL changes.
REFERENCE_FIFO_WEIGHT = 10_409


def _template_size(part):
    from shamaos.placement_footprint import ChunkFootprint
    footprint = ChunkFootprint()
    part.add_footprint(footprint)
    r = footprint.report()
    return Estimate(r["chunk_width"],r["chunk_depth"],r["occupied_horizontal_chunks"],part.bounds.size.y)


@lru_cache(maxsize=4)
def _private_store(staggered=False, decoder_branches=1):
    from shamaos.hardware.stack_bank import place_stack_bank
    return _template_size(place_stack_bank(staggered=staggered, decoder_branches=decoder_branches))


def _pulse_bank():
    from shamaos.hardware.input_latch_bank import place_input_latch_bank
    from shamaos.input_schedule import RAW
    return _template_size(place_input_latch_bank(period_ticks=RAW))


PRIVATE_STORE = _private_store()
PULSE_BANK = _pulse_bank()
# Same 1,189 chunks of allowance over the stored templates and the new selector.
# The folded template also includes its reset receipt. The controller's
# three other children are placed only when a real build is requested.
CLOCK_ALLOWANCE = Estimate(1296, 146, 16785 + 1189, 213)


@lru_cache(maxsize=1)
def _clock_candidate():
    from shamaos.size_floor import clock_size
    measured = clock_size(compact_clock=True)
    return Estimate(measured["maximum_chunk_width"], measured["maximum_chunk_depth"],
                    measured["least_stored_chunks"]+1189, measured["blocks_y"])

def _memory_cost(module):
    """Charge only storage still abstract in this particular elaborated instance."""
    cost = 0
    for name, memory in module.get("memories", {}).items():
        bits = memory["width"] * memory["size"]
        if name == "regs":  # Legacy three-port CPU register array
            cost += 3 * bits * 4
        elif name == "w":  # Legacy indexed schedule with five read paths
            cost += (4 + 5*3) * bits
        elif name.startswith("$auto$proc_rom"):
            cost += (0.45 if memory["width"] == 35 else 1.3) * bits
        else:
            raise ValueError(f"unmodeled storage in compact hierarchy: {name}")
    return cost


def _weight(cell):
    """Heuristic gate equivalents of one pre-mapping operation."""
    kind = cell["type"].lstrip("$")
    q = cell["connections"]
    a, b = q.get("A", ()), q.get("B", ())
    width = len(q.get("Y", q.get("Q", ())))
    na, nb = (sum(type(bit) is int for bit in word) for word in (a, b))
    bits = max(na, nb)
    if "dff" in kind:
        return width * (1 + 3*("e" in kind) + ("s" in kind)) + ("e" in kind)
    if kind in ("mux", "pmux"):
        cost = 1
        for i, right in enumerate(b):
            left = a[i % len(a)]
            if kind == "pmux":
                if right != "x":
                    cost += 2 if type(right) is int else 0.3
            elif left != right and "x" not in (left, right):
                cost += (0.35, 1, 3)[(type(left) is int) + (type(right) is int)]
        return cost + (1.5*na + len(q["S"]) if kind == "pmux" else 0)
    if kind in ("add", "sub", "neg"):
        return max(1, min(width, bits)) * (8 if na and nb else 4)
    if kind in ("eq", "ne"):
        return max(1, bits) * (5.2 if na and nb else 1.25)
    if kind in ("ge", "gt", "le", "lt"):
        return max(1, bits) * (5.8 if na and nb else 2)
    if kind in ("xor", "xnor", "or", "and", "not"):
        return min(width, bits) * (3.8 if kind in ("xor", "xnor") else 1.2)
    if kind in ("shl", "shr", "shift", "shiftx"):
        stages = min(nb, math.ceil(math.log2(max(width, len(a), 2))))
        return max(width, na) * 3 * stages
    if kind == "mul":
        factor = min(na, nb)*4.5 if na and nb else max(1, (b if na else a).count("1")-1)*6
        return min(na or nb, width)*factor
    if kind in ("div", "mod"):
        return bits*bits*5
    if kind.startswith("mem"):
        return 0
    if kind.startswith(("reduce", "logic")):
        return max(1, na+nb-1)*1.1
    return 1


def _graph(modules, *, signals=None):
    top = modules["shama_soc"]

    def total(module, descend=True):
        costs = Counter()
        costs["memory"] = _memory_cost(module)
        for instance,cell in module["cells"].items():
            kind = cell["type"]
            if kind in modules and modules[kind]["cells"]:
                if descend:
                    costs[kind] += total(modules[kind])
            elif ((kind.startswith("$") and not kind.startswith("$paramod")) or
                  kind in ("WRITE_GUARD", "CLOCK_OR", "CLOCK_GUARD", "CLOCK_GUARD_ACK",
                           "CLOCK_PROFILE", "DFF_CLOCK_RECEIPT", "AO21", "AO22", "BUF",
                           "CARRY_JOIN", "OR4", "OR8")):
                costs[kind] += _weight(cell)
            elif kind not in ("shama_stack_bank","shama_input_latch_bank","shama_register_bank") and (descend or instance not in names):
                raise ValueError(f"unmodeled physical instance in compact hierarchy: {kind}")
        return sum(costs.values())

    names, weights = [], {}
    for name, _ in system.PARTITION_SPECS + system.INPUT_HELPERS:
        names.append(name)
        names.extend(system.PRIVATE_BANKS.get(name, ()))
        if name != "u_clock_control":
            weights[name] = total(modules[top["cells"][name]["type"]])
    weights["u_shell_logic"] = total(top, False)
    names.extend(("u_shell_logic", "u_panel_pulse", None))
    # Keep one route per signal bit. A broadcast has one trunk and a
    # branch to every owner. Constant and single-owner signals are local.
    from shamaos.shell_partition import meter_bits
    counters = meter_bits(top)
    links = defaultdict(set)
    drivers = {}
    for name, cell in top["cells"].items():
        # The alternate three-port file is part of the CPU in this
        # projection. Its private harness is charged separately. The full
        # router keeps the actual 849-pin component distinct throughout.
        owner = "u_cpu" if name=="u_registers" else name
        if owner not in names:
            q = cell["connections"].get("Q", ())
            meter = (cell["type"]=="$dff" and q and counters.issuperset(q))
            outer = cell["type"] in ("$dff", "$sdff", "DFF_CLOCK_RECEIPT") and not meter
            owner = None if outer else "u_shell_logic"
        for pin,word in cell["connections"].items():
            for bit in word:
                if type(bit) is int:
                    links[bit].add(owner)
                    if cell.get("port_directions", {}).get(pin) == "output":
                        drivers[bit] = owner
    for port in top["ports"].values():
        for bit in port["bits"]:
            if type(bit) is int:
                links[bit].add(None)
                if port.get("direction") == "input":
                    drivers[bit] = None
    index = {k: i for i,k in enumerate(names)}
    # Preserve the source for checking the distance to every fanout.
    nets = [tuple(sorted(group, key=lambda n: -1 if n == drivers.get(bit, "") else index[n]))
            for bit,group in links.items() if len(group) > 1]
    if signals is not None:
        signals.extend(bit for bit,group in links.items() if len(group)>1)
    return names, weights, nets


def _register_charge(hierarchy):
    """Count the full-width register connection fixture once, without scaling it."""
    if hierarchy.get("register_file")!="shared_write":
        return None
    report = json.loads((ROOT/"docs/evidence/register-harness.json").read_bytes())
    row = report["with_sha_and_r15"]
    if (report["source"]!=hierarchy["source_digest"] or row["physical_paths"]!=1201
            or row["interface"]["storage_bits"]!=480 or not row["matched_peer"]["hold_ok"]
            or not row["matched_peer"]["setup_ok"]):
        raise ValueError("refresh the complete register interface before estimating its CPU")
    # Include both the full wire union and the full body, allowing room
    # even where the two overlap. The routed position may differ.
    return dict(bank_chunks=row["bank_footprint"]["occupied_horizontal_chunks"],
                wire_chunks=row["wires"]["exact_chunk_count"],
                method="Full register-file fixture with SHA, trap taps and a terminal strip inside CPU projection")


def _sizes(names, weights, pins, scale, aspect, levels, *, geometry=None, compact_clock=False,
           register_charge=None):
    unit = FIFO_CELLS / REFERENCE_FIFO_WEIGHT
    values = {None: Estimate(math.ceil(pins/4), 4, 0, 20),
              "u_panel_pulse": PULSE_BANK,
              "u_clock_control": _clock_candidate() if compact_clock else CLOCK_ALLOWANCE}
    bank = (_private_store(True, geometry.memory_decoder_branches)
            if geometry is not None and geometry.memory_staggered else PRIVATE_STORE)
    for group in system.PRIVATE_BANKS.values():
        values.update(dict.fromkeys(group, bank))
    for name, weight in weights.items():
        controller = name in system.MEMORY_ADAPTERS or name == "u_panel_sample"
        rate = CONTROLLER_RATE if controller else LOGIC_RATE
        ratio, fill = CONTROLLER_SHAPE if controller else LOGIC_SHAPE
        ratio *= aspect
        occupied = weight*rate*unit*scale
        if name=="u_cpu" and register_charge:
            occupied += register_charge["bank_chunks"] + register_charge["wire_chunks"]
        area = occupied/fill
        height = levels[2] if name == "u_panel_sample" else levels[int(controller)]
        if name=="u_cpu" and register_charge:
            height = max(height,279)
        values[name] = Estimate(round(math.sqrt(area*ratio)), round(math.sqrt(area/ratio)),
                                round(occupied), height)
    if set(values) != set(names):
        raise ValueError("hardware and estimation inventory differ")
    return values


def _pin_columns(geometry,ports,signals):
    """Use the actual top-level vector order for the old and direct strips."""
    inputs,outputs = port_positions(ports)
    slots = device_columns(geometry,inputs,outputs)
    plain, aligned = {},{}
    for bank in (inputs,outputs):
        for name,points in bank.items():
            for p,bit in zip(points,ports[name]["bits"],strict=True):
                if type(bit) is int:
                    plain[bit],aligned[bit] = p.x,slots[p]
    def pins(order):
        center = (max(order.values())+min(order.values()))//2
        return tuple(order[s]-center if s in order else None for s in signals)
    return {4:pins(plain),3:pins(aligned)}


def _contacts(sizes, position, nets, pitch, port_x=None, *, align=True):
    counts = Counter(n for net in nets for n in net)
    ranks = Counter()
    def terminal(owner):
        x, z = position[owner]
        a = x - sizes[owner].x//2
        b = a + sizes[owner].x
        spacing = pitch if owner is None else 4
        dx = spacing*(2*ranks[owner]-counts[owner]+1)//2
        ranks[owner] += 1
        return max(16*a+2, min(16*b-2, 16*x+dx)), z*16
    points = [[terminal(n) for n in net] for net in nets]
    if port_x is None:
        return points
    # Local wrapper cells share the shell owner with the actual I/O
    # bank. They stay at the gate row when its external pins shift.
    anchors, external = [],[]
    for net,group,slot in zip(nets,points,port_x,strict=True):
        if None not in net:
            continue
        index = net.index(None)
        if slot is None:
            group[index] = (0,0)
            continue
        xs = [x for j,(x,z) in enumerate(group) if j != index]
        anchors.extend((min(xs)-slot,max(xs)-slot))
        external.append((group,index,slot))
    if external:
        offset = median_low(anchors) if align else 0
        half = sizes[None].x*8
        left = -half-min(slot for _,_,slot in external)
        right = half-1-max(slot for _,_,slot in external)
        offset = max(left,min(right,offset))
        for group,index,slot in external:
            group[index] = slot+offset,0
    return points


def _counter_leads(module, *, compact_clock=False):
    """Charge the added delivery runs to all live eastern counter outputs."""
    from shamaos.hardware import clock_control, raw_counter
    import lzma
    wrapper = clock_control.COMPACT_TEMPLATE if compact_clock else clock_control.FOLDED_TEMPLATE
    divider = raw_counter.COMPACT_TEMPLATE if compact_clock else raw_counter.FOLDED_TEMPLATE
    with lzma.open(wrapper) as stream:
        header = json.loads(stream.readline())
    edge = clock_control._east_edge(wrapper.read_bytes()) + 16
    with lzma.open(divider) as stream:
        counter = json.loads(stream.readline())
    pins = [counter["binary"][str(i)] for i in range(64)]
    used = {v for n, cell in module["cells"].items() if n != "u_clock_control"
            for bus in cell["connections"].values() for v in bus if type(v) is int}
    used.update(v for bus in module["ports"].values() for v in bus["bits"] if type(v) is int)
    bits = module["cells"]["u_clock_control"]["connections"]["time_counter"]
    _, _, south = header["max"]
    right = counter["max"][0]
    return tuple((x-right, south-z) for bit,(x,_,z) in zip(bits,pins,strict=True)
                 if x > edge and bit in used)


def _layouts(names, nets, sizes, port_x=None):
    """Use the generator's owner order, vertical stacker and packing search."""
    index = {name: i for i,name in enumerate(names)}
    widths = [sizes[key].x * 16 - 1 for key in names]
    contacts = [tuple((index[n], widths[index[n]]//2, widths[index[n]]//2) for n in net)
                for net in nets]
    _, order = _owner_order(names, widths, contacts, 16)
    ordered = tuple(names[i] for i in order if names[i] is not None)
    bodies = {
        k: SimpleNamespace(bounds=Box(Vec3(0, -60, 0), Vec3(v.x*16-1, v.height-61, v.z*16-1)),
                           top="shama_clock_control" if k == "u_clock_control" else "other", maximum_y=287)
        for k,v in sizes.items() if k is not None
    }
    stacks = _stacks(ordered, bodies, -60, 287)
    yield from _stack_layouts(ordered, stacks, sizes, nets, port_x)
    video = _shelf_stacks(stacks, bodies)
    if video != stacks:
        # The grounded and deck candidates keep their short original row.
        for label, position, raised in _stack_layouts(ordered, video, sizes, nets, port_x):
            if label.startswith("counter-") and label != "counter-deck":
                yield label, position, raised


def _stack_layouts(ordered, stacks, sizes, nets, port_x):
    # Reserve twelve central chunks for the local gate ends. Assume
    # central contact strips until the actual pin coordinates are known.
    def front(split):
        cursor = -sum(col.width + 4 for col in stacks[:split]) - 96
        pos = {None: (0, 0)}
        for i, col in enumerate(stacks):
            if i == split:
                cursor = 96
            for name in col.members:
                pos[name] = round((cursor + col.width/2)/16), 0
            cursor += col.width + 4
        cost = sum(max(pos[n][0] for n in net)-min(pos[n][0] for n in net) for net in nets)
        return cost, pos

    _, straight = min((front(i) for i in range(len(stacks)+1)), key=lambda row: row[0])
    owner = {n: i for i,col in enumerate(stacks) for n in col.members}
    owner[None] = -1
    spans = []
    for net in nets:
        grouped = defaultdict(list)
        for name in net:
            grouped[owner[name]].append(straight[name][0]*16)
        if len(grouped) > 1:
            spans.append(tuple((i, min(xs), max(xs), 0, 0, len(xs)) for i,xs in grouped.items()))
    columns = []
    for col in stacks:
        center = straight[col.members[0]][0]*16
        extent = max(sizes[n].z for n in col.members)*16
        columns.append((center-col.width//2, center+col.width//2-1, 1-extent,
                        max(12, 6*len(col.members)+3)))
    offsets = pack_columns(columns, (-96, 95, -64), 0, spans)
    clock = owner["u_clock_control"]
    if offsets is None:
        yield "row", straight, []
    else:
        adjusted = tighten_columns(columns, (-96,95,-64), 0, spans, offsets, clock=clock)
        bands = band_offsets(columns, (-96,95,-64), 0, spans, adjusted, clock=clock)
        for label, shifts in (("cluster", offsets), ("neighbors", adjusted), ("bands", bands)):
            if shifts is None or (label == "neighbors" and shifts == offsets):
                continue
            yield label, {
                name: (round(cx + shifts[owner[name]][0]/16), round(shifts[owner[name]][1]/16))
                for name,(cx, _) in straight.items()
            }, []
    # Remove every shortened chunk from the earlier conservative eastern
    # shelf. Its western limit and the 128-block terminal strip stay put.
    from shamaos.hardware import raw_counter, clock_control
    compact = sizes["u_clock_control"] != CLOCK_ALLOWANCE
    dx = raw_counter.COMPACT_WIDTH_SAVED-raw_counter.FOLDED_WIDTH_SAVED if compact else 0
    dz = raw_counter.COMPACT_DEPTH_SAVED-raw_counter.FOLDED_DEPTH_SAVED if compact else 0
    front = clock_control.COMPACT_DEPTH_SAVED-clock_control.FOLDED_DEPTH_SAVED if compact else 0
    east = columns[clock][1]
    low = Box(Vec3(east-892*16+1+dx,-60,-2313+dz+front), Vec3(east,1,-1478+front))
    heights = [(-60, -61+sum(sizes[n].height for n in s.members)+2*(len(s.members)-1), 287)
               for s in stacks]
    moves = counter_offsets(columns, heights, (-96,95,-64), 0, spans, clock, low)
    if moves is not None:
        packed = {None:(0,0)}
        raised = []
        for name in ordered:
            move = moves[owner[name]]
            packed[name] = (round(straight[name][0]+move.x/16), round(move.z/16))
            if move.y:
                raised.append(name)
        yield "counter", packed, raised


    # With the flat time outputs extended, the raised stack can reach
    # the south edge of the counter. Use the same conservative width.
    low = Box(low.min, low.max.offset(dz=-low.max.z))
    contacts = _contacts(sizes,straight,nets,3,port_x,align=False)
    pin_spans = []
    for net,points in zip(nets,contacts,strict=True):
        grouped = defaultdict(list)
        for n,(x,z) in zip(net,points,strict=True):
            grouped[owner[n]].append(x)
        if len(grouped) > 1:
            pin_spans.append(tuple((i,min(xs),max(xs),0,0,len(xs)) for i,xs in grouped.items()))
    # Use only 368 of the measured western chunks to allow for the
    # reset path and for phase rounding. The generator uses exact boxes.
    start = columns[clock][0]+14*16
    from shamaos.hardware.clock_control import SHELF_ACCESS
    shelf = Box(Vec3(start,-60,low.min.z),Vec3(start+368*16-1,1,-1350+front-SHELF_ACCESS))
    fixed = gpu_shelf(columns,heights,0,shelf,owner,extend=True)
    for label,shelves in (("counter-deck",None),("counter-shelf",fixed)):
        if label == "counter-shelf" and not shelves:
            continue
        moves = overpass_offsets(columns, heights, (-96,95,-64), 0, pin_spans, clock, low,
                                 shelf_moves=shelves)
        if moves is None:
            continue
        packed = {None:(0,0)}
        raised = []
        for name in ordered:
            move = moves[owner[name]]
            packed[name] = (round(straight[name][0]+move.x/16), round(move.z/16))
            if move.y:
                raised.append(name)
        yield label, packed, raised
        if shelves:
            bounds = {}
            for name, (x,z) in packed.items():
                if name is None:
                    continue
                west = (x-sizes[name].x//2)*16
                bounds[name] = (west, west+sizes[name].x*16-1, (z-sizes[name].z)*16, z*16-1)
            taps = _contacts(sizes,packed,nets,3,port_x)
            links = [tuple((k,point[0]) for k,point in zip(net,terminals,strict=True))
                     for net,terminals in zip(nets,taps,strict=True)]
            for name,offsets in video_trials(bounds,links):
                yield "counter-"+name, {k:(x+round(offsets.get(k,0)/16),z)
                                        for k,(x,z) in packed.items()}, raised
            # Same intact GPU banks, translated by whole chunks only.
            clearance = max(16, columns[owner["u_gpu"]][3])
            queue = {owner[n] for n in system.PRIVATE_BANKS["u_gpu"]}
            bank_gap = max(16, sum(columns[i][3]-3 for i in queue) + 3)
            stripe = (shelf.min.x+moves[clock].x, shelf.max.x+moves[clock].x)
            for name, delta in handoff_trials(bounds, links, clearance, shelf=stripe, bank_gap=bank_gap):
                yield "counter-"+name, {
                    k: (x + delta[k].x//16, z + delta[k].z//16) if k in delta else (x,z)
                    for k,(x,z) in packed.items()}, raised


def _trunks(contact_groups, *, pitch=4, from_east=False):
    spans = []
    for i, group in enumerate(contact_groups):
        xs, zs = zip(*group)
        spans.append((min(xs), max(xs), min(zs)-12, i))
    rows = (_assign(spans,4) if pitch == 4 else
            _nearest_rows(spans,[len(points) for points in contact_groups],pitch,from_east=from_east))
    return [(left, right, track) for (left,right,_,_),track in zip(spans,rows,strict=True)]


def _project(sizes, position, nets, *, interior=False, metrics=None, pitch=4, bundle=False,
             counter_leads=(), port_x=None, from_east=False, layered=False, wire_rows=None):
    """Union trunk/branch chunk rows with the estimated stack densities."""
    rects = {}
    for n,(x,z) in position.items():
        v = sizes[n]
        lo = x - v.x//2
        rects[n] = (lo, lo+v.x, z-v.z, z, v.occupied/(v.x*v.z))
    west = min(a for a, *_ in rects.values())
    east = max(b for _, b, *_ in rects.values())

    def mask(a, b):
        return ((1 << (b-a))-1) << (a-west)

    points = _contacts(sizes,position,nets,pitch,port_x)
    tracks = _trunks(points,pitch=pitch,from_east=from_east)
    if interior or layered:
        protected = {"u_clock_control", "u_panel_pulse", "u_panel_sample", "u_input_capture", "u_input"}
        keep = {i for i, n in enumerate(nets) if protected.intersection(n)}
        spans = [(a, b, [z for _,z in ends]) for (a,b,_),ends in zip(tracks,points,strict=True)]
        original = [z for _,_,z in tracks]
        rows = _positions(spans,original,keep,pitch=pitch) if interior else original
        if bundle:
            rows = bundled_rows(points,rows,keep,pitch=pitch,prior=original)
        if layered:
            from shamaos.hardware.layered_trunks import stack_rows
            north = min(z for group in points for _,z in group)
            rows,lowered = stack_rows([(a,b) for a,b,_ in spans],rows,keep,north-14,pitch)
            if metrics is not None:
                metrics["lower_data_trunks"] = len(lowered)
        tracks = [(a,b,row) for (a,b,_),row in zip(tracks,rows,strict=True)]
    if metrics is not None:
        metrics["wire_steps"] = sum(b-a+sum(abs(z-row) for _,z in ends)
                                    for (a,b,row),ends in zip(tracks,points,strict=True))
        metrics["interior_trunks"] = sum(any(z<row for _,z in ends)
                                         for (_,_,row),ends in zip(tracks,points,strict=True))
        if counter_leads:
            metrics["underpass_steps"] = sum(length for dx,length in counter_leads)
            metrics["wire_steps"] += metrics["underpass_steps"]
    north = min(z for _,_,z,_,_ in rects.values())
    trunks = defaultdict(int)
    events = defaultdict(Counter)
    for (lo, hi, track), ends in zip(tracks, points, strict=True):
        z = track//16
        trunks[z] |= mask(lo//16, hi//16+1)
        for x, end in ends:
            start, stop = sorted((z, end//16))
            events[start][x//16] += 1
            events[stop+1][x//16] -= 1

    if counter_leads:
        _,right,_,front,_ = rects["u_clock_control"]
        for dx,length in counter_leads:
            column = (right*16-1+dx)//16
            events[front-math.ceil(length/16)][column] += 1
            events[front+1][column] -= 1

    # A column occupied at several heights counts only once. In a logic
    # envelope assume independent fill, discounting wires over that logic.
    del rects[None]
    xs = sorted({x for a,b,*_ in rects.values() for x in (a,b)})
    zs = sorted({z for _,_,a,b,_ in rects.values() for z in (a,b)} | {min(trunks), 0, 1})
    active = Counter()
    vertical = wiring = component_area = inside_wires = 0
    bodies = extra = 0.0
    for low, high in zip(zs, zs[1:]):
        strips = []
        for a,b in zip(xs, xs[1:]):
            fill = 1-math.prod(1-density for x0,x1,z0,z1,density in rects.values()
                               if x0 <= a and b <= x1 and z0 <= low and high <= z1)
            if fill:
                strips.append((mask(a,b), fill))
                bodies += (high-low)*(b-a)*fill
                component_area += (high-low)*(b-a)
        for z in range(low, high):
            for x, delta in events[z].items():
                active[x] += delta
                bit = 1 << (x-west)
                vertical = vertical | bit if active[x] else vertical & ~bit
            row = trunks.get(z, 0) | vertical
            if wire_rows is not None and row:
                wire_rows[z] = row
            wiring += row.bit_count()
            extra += row.bit_count()
            for cover,p in strips:
                hits = (row & cover).bit_count()
                inside_wires += hits
                extra -= hits*p
    if metrics is not None:
        metrics.update(component_envelopes=component_area,
                       wires_outside_envelopes=wiring-inside_wires,
                       unused_inside_envelopes=component_area-round(bodies+extra)+wiring-inside_wires)
    first_x = min(lo for lo,_,_ in tracks)//16
    last_x = max(hi for _,hi,_ in tracks)//16
    first_z = min(trunks)
    if counter_leads:
        first_x = min(first_x, (right*16-1+min(dx for dx,_ in counter_leads))//16)
        last_x = max(last_x, (right*16-1+max(dx for dx,_ in counter_leads))//16)
        first_z = min(first_z,front-math.ceil(max(length for _,length in counter_leads)/16))
    bridge = Estimate(last_x-first_x+1,1-first_z,wiring)
    return Estimate(east-west, -min(north, min(trunks)), round(bodies+extra)), bridge, round(extra)


def _bounds(points):
    xs, zs = zip(*points)
    return Estimate(max(xs)-min(xs)+1, max(zs)-min(zs)+1, len(points))


def _devices(footprints):
    devices = {name: _bounds(points) for name,points in footprints.items()}
    all_points = set().union(*footprints.values())
    devices["union"] = _bounds(all_points)
    devices["shared_memory"] = _bounds(set().union(*(footprints[n] for n in ("cache", "ram", "vram"))))
    devices["all_memory"] = _bounds(set().union(*(footprints[n] for n in ("cache", "ram", "vram", "flash"))))
    return devices


def _choose_layout(names,nets,sizes,leads,pin_orders):
    """Keep the old selection reproducible and compare complete alternatives to it."""
    trials = {}
    def score(label,placement,elevated,interior,pitch,bundle=False,layered=False):
        metrics = {}
        trial = label + ("-bundled" if bundle else "-interior" if interior else "")
        if layered:
            trial += "-layered"
        projection = _project(sizes, placement, nets, interior=interior, metrics=metrics,
                              pitch=pitch, bundle=bundle, layered=layered,
                              port_x=pin_orders[pitch], from_east=label.endswith("-east"),
                              counter_leads=leads if label.startswith("counter-") else ())
        logic,wiring,_ = projection
        trials[trial] = dict(**metrics,**logic.report(),raised=elevated,track_pitch=pitch,
                             wire_chunks=wiring.occupied,wire_width=wiring.x,wire_depth=wiring.z)
        costs = (logic.occupied,metrics["wire_steps"],logic.x*logic.z,wiring.occupied)
        return costs,trial,placement,projection

    chosen, decks = None, []
    for layout,placement,elevated in _layouts(names,nets,sizes,pin_orders[3]):
        if layout.startswith("counter-"):
            decks.append((layout,placement,elevated))
            if layout == "counter-paired":
                decks.append((layout+"-east",placement,elevated))
            continue
        for interior in (False,True):
            option = score(layout,placement,elevated,interior,4)
            if chosen is None or (option[0][:3] < chosen[0][:3] and
                    all(x <= y for x,y in zip(option[0][:3],chosen[0][:3],strict=True))):
                chosen = option
    reference,kind,positions,_ = chosen
    candidates = [(kind.removesuffix("-interior")+"-close",positions,trials[kind]["raised"])]
    candidates.extend(decks)
    def rank(cost):
        occupied,length,area,wires = cost
        return max(1,wires)*max(1,length)*area,occupied,wires,length,area
    for layout,placement,elevated in candidates:
        for interior,bundle in ((False,False),(True,False),(True,True)):
            option = score(layout,placement,elevated,interior,3,bundle)
            if (all(x<=y for x,y in zip(option[0],reference,strict=True))
                    and rank(option[0]) < rank(chosen[0])):
                chosen = option
    if sizes["u_clock_control"] != CLOCK_ALLOWANCE:
        # Model the same second plane only on the selected layout. Do not
        # infer real pin access, hold margins or unmeasured gate savings.
        cost,selected,placement,_ = chosen
        trial = trials[selected]
        base = selected.removesuffix("-bundled").removesuffix("-interior")
        layered = score(base,placement,trial["raised"],selected!=base,trial["track_pitch"],
                        selected.endswith("-bundled"),layered=True)
        if all(a<=b for a,b in zip(layered[0],cost,strict=True)) and rank(layered[0])<rank(cost):
            chosen = layered
    return trials,kind,chosen[1],chosen[2],chosen[3]


def _scenario(names, sizes, pin_orders, result, devices, external, added, extra_clearance, scale, ratio):
    trials, reference, kind, positions, (logic, connections, added_internal) = result
    fixed = devices["union"]
    # Reserve the gap at the contact strip. Count only new device-wire
    # chunks outside the fixed bodies. Actual crossings may overlap more.
    slots = [x for x in pin_orders[3] if x is not None]
    strip = Estimate(math.ceil((max(slots)-min(slots)+1)/16),sizes[None].z,0)
    total = Estimate(max(logic.x, fixed.x, external.x),
                     max(logic.z + strip.z + fixed.z + extra_clearance, external.z),
                     logic.occupied + fixed.occupied + added + strip.x*strip.z)
    covered = trials[kind]
    inside = covered["unused_inside_envelopes"]
    logic_gaps = logic.x*logic.z - logic.occupied - inside
    area = total.x*total.z
    return {
        "area_scale": scale, "aspect_scale": ratio, "layout": kind,
        "layout_trials": trials, "wiring_reference": reference, "contact_pitch": 3,
        "external_routes": external.report(), "external_routes_outside_devices": added,
        "modules": {key: sizes[key].report() for key in names if key is not None},
        "estimated_centers_x_and_fronts_z": {k: list(v) for k,v in positions.items() if k is not None},
        "internal_routes": connections.report(), "internal_routes_outside_logic": added_internal,
        "logic_with_routes": logic.report(), "whole_pc": total.report(),
        "space": {
            "bounding_rectangle": area,
            "component_bodies_with_internal_wiring": logic.occupied - added_internal,
            "extra_inter_component_routes": added_internal,
            "fixed_devices": fixed.occupied,
            "extra_device_routes": added,
            "contact_strip_allowance": strip.x*strip.z,
            "unused_inside_component_envelopes": inside,
            "unused_between_logic_components": logic_gaps,
            "unused_in_device_and_clearance_rows": area - total.occupied - inside - logic_gaps,
        },
    }


def controller_projection(estimate, modules, geometry, controllers):
    """Change only the four independently routed controller sizes and replan.

    The stored devices, contact pitch and unmeasured logic keep the central
    assumptions. Internal logic pin locations are still approximate.
    """
    if {"u_"+k for k in controllers} != set(system.MEMORY_ADAPTERS):
        raise ValueError("the controller projection requires all four adapters")
    signals = []
    names, weights, nets = _graph(modules, signals=signals)
    ports = modules["shama_soc"]["ports"]
    pin_orders = _pin_columns(geometry, ports, signals)
    compact = estimate.get("compact_clock",False)
    sizes = _sizes(names, weights, estimate["hierarchy"]["external_bits"], 1., 1., (266, 278, 110),
                   geometry=geometry, compact_clock=compact,register_charge=estimate.get("register_charge"))
    for name, record in controllers.items():
        row = record["shape"]
        sizes["u_"+name] = Estimate(row["x"], row["z"], row["occupied"], row["max_y"]-row["min_y"]+1)
    result = _choose_layout(names, nets, sizes, _counter_leads(modules["shama_soc"],compact_clock=compact), pin_orders)
    devices = {"union": Estimate(**estimate["fixed_devices"]["union"])}
    return _scenario(names, sizes, pin_orders, result, devices, Estimate(**estimate["external_routes"]),
                     estimate["external_routes_outside_devices"], estimate["additional_approach_chunks"], 1., 1.)


def estimate(hierarchy, modules, *, memory=None):
    config = load_config(ROOT / "configs/default.toml")
    if memory is not None:
        config["memory"].update(memory)
    _planning_geometry(config,hierarchy.get("architecture","reference"))
    geometry = geometry_from_config(config)
    source = planning_digest(ROOT,geometry)
    footprints = {}
    regular_fabric_resources(geometry, footprints=footprints)
    devices = _devices(footprints)
    compact = hierarchy.get("architecture")=="balanced"
    register_charge = _register_charge(hierarchy)
    leads = _counter_leads(modules["shama_soc"],compact_clock=compact)
    device_fixture = None
    signals = []
    names, weights, nets = _graph(modules,signals=signals)
    pin_orders = _pin_columns(geometry,modules['shama_soc']['ports'],signals)
    profiles = {
        "central": (1.0, 1.0, (266, 278, 110)),
        "dense": (0.65, 0.75, (128, 128, 96)),
        "spread": (1.40, 1.25, (334, 334, 140)),
    }
    scenarios = {}
    for profile, (scale, ratio, heights) in profiles.items():
        sizes = _sizes(names, weights, hierarchy["external_bits"], scale, ratio, heights, geometry=geometry,
                       compact_clock=compact,register_charge=register_charge)
        result = _choose_layout(names, nets, sizes, leads, pin_orders)
        trials, _, kind, _, (logic, _, _) = result
        if device_fixture is None:
            # Keep one calibrated connector layout across all density
            # scenarios. The device capacity and ABI are invariant.
            high = max(sizes[n].height + (6 if n in trials[kind]["raised"] else -60) - 1
                       for n in names if n is not None)
            device_fixture = measure_devices(geometry,modules["shama_soc"]["ports"],footprints,
                contact_y=high+8,width=logic.x,depth=logic.z)
            routed = device_fixture["selected"]
            external = Estimate(routed["x"],routed["z"],routed["occupied"])
            added = routed["extra"]
            extra_clearance = max(0,math.ceil((device_fixture["approach_blocks"]-16)/16))
        scenarios[profile] = _scenario(
            names, sizes, pin_orders, result,
            devices, external, added, extra_clearance, scale, ratio)
    if source != planning_digest(ROOT,geometry):
        raise ValueError("geometry or planner changed during estimation")
    return {
        "planning_digest":source, "register_charge":register_charge,
        "scope": "Source-based planning estimate using approximate logic sizes and contacts.",
        "measured_complete_machine": False, "native_timing_verified": False,
        "units": {"x": "chunks", "z": "chunks", "occupied": "horizontal chunks"},
        "notes": [
            "Operator weights use the original 10882-cell FIFO divided by its fixed reference weight of 10409.",
            "Each abstract memory is charged once per live instance. Explicit register logic is already counted.",
            "Component sizes depend on assumed layout density, height, terminal positions and clock clearance.",
            "No savings from isolated native gate mapping or local wire tests are extrapolated to the full machine.",
            "The counter deck includes its extended lower leads. Internal module pins use estimated center strips.",
            "I/O columns use the device pin order. All three profiles reuse the central connector fixture.",
            "The fixture has no synthesized logic. Device wiring may overlap the logic further in a real layout.",
            "Empty positions inside a component outline are a fill estimate. Individual gaps may be needed for wiring.",
            "The projected internal and device routes overlap components. The component rows cannot be added.",
            "The three scenarios measure sensitivity to assumptions. Actual sizes can fall outside the range.",
        ],
        "hierarchy": hierarchy, "operator_weights": weights, "internal_nets": len(nets),
        "fixed_devices": {key: v.report() for key,v in devices.items()},
        "external_routes": external.report(), "external_routes_outside_devices": added,
        "storage_turned": geometry.memory_across, "additional_approach_chunks": extra_clearance,
        "compact_clock":compact,
        "storage_profile": dict(staggered=geometry.memory_staggered,
                                decoder_branches=geometry.memory_decoder_branches),
        "device_fixture": device_fixture,
        "scenarios": scenarios,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--yosys", default="yosys")
    parser.add_argument("--profile", choices=("reference","balanced"))
    parser.add_argument("--register-bank",action="store_true",
                        help="estimate the alternate shared-write CPU including its full fixture")
    parser.add_argument("--storage", choices=("reference","1","16","32"),
                        help="override fixed geometry with a specific memory candidate")
    parser.add_argument("--report", type=Path, default=Path("build/chunk-estimate.json"))
    args = parser.parse_args()
    profile = args.profile or load_config(ROOT/"configs/default.toml")["generate"].get("profile","reference")
    memory = None
    if args.storage:
        staggered = args.storage!="reference"
        memory = dict(staggered=staggered, decoder_branches=int(args.storage) if staggered else 1)
    report = estimate(*read_hierarchy(args.yosys, optimize=True, balanced=profile!="reference",
                                      register_bank=args.register_bank), memory=memory)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2, sort_keys=True)+"\n")
    print(report["scope"])
    for name, row in report["scenarios"].items():
        total = row["whole_pc"]
        print(f"{name:8s} ~{total['x']:,} x {total['z']:,} chunks, ~{total['occupied']/1e6:.2f} million occupied")


if __name__ == "__main__":
    main()
