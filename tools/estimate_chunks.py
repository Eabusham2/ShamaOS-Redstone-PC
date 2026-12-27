"""Planning estimates from ShamaOS operator widths and buses. No technology map or world.

This is the same density model used to compare the accelerator and flash
designs. Coordinates of the CPU and other logic are unknown until routing.
Keep estimates out of the generator's placement receipts and release gates.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
import json
import math
from pathlib import Path
from types import SimpleNamespace

from shamaos import system_build as system
from shamaos.cli import _use_compact_geometry
from shamaos.cluster_placement import pack_columns
from shamaos.compact_placement import _stacks
from shamaos.generator import geometry_from_config, load_config
from shamaos.hardware.fabric_routes import _assign
from shamaos.model import Box, Vec3
from shamaos.physical_resources import regular_fabric_resources
from shamaos.shell_placement import _owner_order
from shamaos.system_compaction import _alignment

if __package__:
    from .check_compact_rtl import ROOT, read_hierarchy
else:
    from check_compact_rtl import ROOT, read_hierarchy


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
PRIVATE_STORE = Estimate(18, 98, 1662, 89)
PULSE_BANK = Estimate(1, 1, 1, 106)
CLOCK_ALLOWANCE = Estimate(1495, 429, 30000, 213)
# Explicit allowances for registers and queue control that survive proc
# as memory operators with no per-bit implementation in the input graph.
MEMORY_WEIGHTS = {
    "u_cpu": 3*512*4 + 2*(4*512 + 5*3*512 + 1.3*2048),
    "u_gpu": 0.45*4480,
}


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


def _graph(modules):
    top = modules["shama_soc"]

    def operations(module, descend=True):
        for cell in module["cells"].values():
            kind = cell["type"]
            if kind in modules and modules[kind]["cells"]:
                if descend:
                    yield from operations(modules[kind])
            elif ((kind.startswith("$") and not kind.startswith("$paramod")) or
                  kind in ("WRITE_GUARD", "CLOCK_OR", "DFF_CLOCK_RECEIPT")):
                yield cell

    def total(module, descend=True):
        costs = Counter()
        for cell in operations(module, descend):
            costs[cell["type"]] += _weight(cell)
        return sum(costs.values())

    names, weights = [], {}
    for name, _ in system.PARTITION_SPECS + system.INPUT_HELPERS:
        names.append(name)
        names.extend(system.PRIVATE_BANKS.get(name, ()))
        if name != "u_clock_control":
            weights[name] = total(modules[top["cells"][name]["type"]]) + MEMORY_WEIGHTS.get(name, 0)
    weights["u_shell_logic"] = total(top, False)
    names.extend(("u_shell_logic", "u_panel_pulse", None))
    # Keep one route per signal bit. A broadcast has one trunk and a
    # branch to every owner. Constant and single-owner signals are local.
    links = defaultdict(set)
    for name, cell in top["cells"].items():
        owner = name
        if name not in names:
            owner = None if cell["type"] in ("$dff", "$sdff", "DFF_CLOCK_RECEIPT") else "u_shell_logic"
        for word in cell["connections"].values():
            for bit in word:
                if type(bit) is int:
                    links[bit].add(owner)
    for port in top["ports"].values():
        for bit in port["bits"]:
            if type(bit) is int:
                links[bit].add(None)
    index = {k: i for i,k in enumerate(names)}
    nets = [tuple(sorted(group, key=index.get)) for group in links.values() if len(group) > 1]
    return names, weights, nets


def _sizes(names, weights, pins, scale, aspect, levels):
    unit = FIFO_CELLS / weights["u_input"]
    values = {None: Estimate(math.ceil(pins/4), 4, 0, 20),
              "u_panel_pulse": PULSE_BANK, "u_clock_control": CLOCK_ALLOWANCE}
    for group in system.PRIVATE_BANKS.values():
        values.update(dict.fromkeys(group, PRIVATE_STORE))
    for name, weight in weights.items():
        controller = name in system.MEMORY_ADAPTERS or name == "u_panel_sample"
        rate = CONTROLLER_RATE if controller else LOGIC_RATE
        ratio, fill = CONTROLLER_SHAPE if controller else LOGIC_SHAPE
        ratio *= aspect
        occupied = weight*rate*unit*scale
        area = occupied/fill
        height = levels[2] if name == "u_panel_sample" else levels[int(controller)]
        values[name] = Estimate(round(math.sqrt(area*ratio)), round(math.sqrt(area/ratio)),
                                round(occupied), height)
    if set(values) != set(names):
        raise ValueError("hardware and estimation inventory differ")
    return values


def _layout(names, nets, sizes):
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
    if offsets is None:
        return "row", straight
    return "cluster", {
        name: (round(cx + offsets[owner[name]][0]/16), round(offsets[owner[name]][1]/16))
        for name,(cx, _) in straight.items()
    }


def _trunks(contact_groups):
    spans = []
    for i, group in enumerate(contact_groups):
        xs, zs = zip(*group)
        spans.append((min(xs), max(xs), min(zs)-12, i))
    return [(left, right, track) for (left,right,_,_),track in
            zip(spans, _assign(spans, 4), strict=True)]


def _project(sizes, position, nets):
    """Union trunk/branch chunk rows with the estimated stack densities."""
    counts = Counter(n for net in nets for n in net)
    ranks = Counter()
    rects = {}
    for n,(x,z) in position.items():
        v = sizes[n]
        lo = x - v.x//2
        rects[n] = (lo, lo+v.x, z-v.z, z, v.occupied/(v.x*v.z))
    west = min(a for a, *_ in rects.values())
    east = max(b for _, b, *_ in rects.values())

    def terminal(owner):
        x, z = position[owner]
        a, b, *_ = rects[owner]
        dx = 4*ranks[owner] - 2*(counts[owner]-1)
        ranks[owner] += 1
        return max(16*a+2, min(16*b-2, 16*x+dx)), z*16

    def mask(a, b):
        return ((1 << (b-a))-1) << (a-west)

    points = [[terminal(n) for n in net] for net in nets]
    tracks = _trunks(points)
    north = min(z for _,_,z,_,_ in rects.values())
    trunks = defaultdict(int)
    events = defaultdict(Counter)
    for (lo, hi, track), ends in zip(tracks, points, strict=True):
        z = track//16
        trunks[z] |= mask(lo//16, hi//16+1)
        for x, end in ends:
            events[z][x//16] += 1
            events[end//16+1][x//16] -= 1

    # A column occupied at several heights counts only once. In a logic
    # envelope assume independent fill, discounting wires over that logic.
    del rects[None]
    xs = sorted({x for a,b,*_ in rects.values() for x in (a,b)})
    zs = sorted({z for _,_,a,b,_ in rects.values() for z in (a,b)} | {min(trunks), 0, 1})
    active = Counter()
    vertical = wiring = 0
    bodies = extra = 0.0
    for low, high in zip(zs, zs[1:]):
        strips = []
        for a,b in zip(xs, xs[1:]):
            fill = 1-math.prod(1-density for x0,x1,z0,z1,density in rects.values()
                               if x0 <= a and b <= x1 and z0 <= low and high <= z1)
            if fill:
                strips.append((mask(a,b), fill))
                bodies += (high-low)*(b-a)*fill
        for z in range(low, high):
            for x, delta in events[z].items():
                active[x] += delta
                bit = 1 << (x-west)
                vertical = vertical | bit if active[x] else vertical & ~bit
            row = trunks.get(z, 0) | vertical
            wiring += row.bit_count()
            extra += row.bit_count()-sum((row & cover).bit_count()*p for cover,p in strips)
    bridge = Estimate(max(hi for _,hi,_ in tracks)//16 - min(lo for lo,_,_ in tracks)//16 + 1,
                      1-min(trunks), wiring)
    return Estimate(east-west, -min(north, min(trunks)), round(bodies+extra)), bridge, round(extra)


def _bounds(points):
    xs, zs = zip(*points)
    return Estimate(max(xs)-min(xs)+1, max(zs)-min(zs)+1, len(points))


def _devices(geometry, ports):
    footprints = {}
    regular_fabric_resources(geometry, footprints=footprints)
    devices = {name: _bounds(points) for name,points in footprints.items()}
    all_points = set().union(*footprints.values())
    devices["union"] = _bounds(all_points)
    devices["shared_memory"] = _bounds(set().union(*(footprints[n] for n in ("cache", "ram", "vram"))))
    devices["all_memory"] = _bounds(set().union(*(footprints[n] for n in ("cache", "ram", "vram", "flash"))))

    # Use every declared bit and the regular device contacts. The starting
    # logic strip, alignment and four-block-pitch routes remain forecasts.
    signals = []
    pins = set()
    i = 0
    for direction in ("input", "output"):
        bank = {}
        for name,port in sorted(ports.items()):
            if port["direction"] == direction:
                bank[name] = tuple(Vec3((i+j)*4, 295, -251) for j in range(len(port["bits"])))
                pins.update(bank[name])
                i += len(bank[name])
        signals.append(bank)
    nets = system._device_netlist(geometry, *signals)[0]
    delta = _alignment(nets, pins)
    shifted = [{k: tuple(v.offset(delta) for v in values) for k,values in bank.items()} for bank in signals]
    nets = system._device_netlist(geometry, *shifted)[0]
    if len(nets) != i or len(pins) != i:
        raise ValueError("missing external connections in size estimate")
    groups = [[(p.x,p.z) for p in (net.source, *net.sinks)] for net in nets]
    routes = set()
    for (left,right,track),ends in zip(_trunks(groups), groups, strict=True):
        routes.update((x, track//16) for x in range(left//16, right//16+1))
        for x,end in ends:
            routes.update((x//16, z) for z in range(track//16, end//16+1))
    return devices, _bounds(routes), len(routes-all_points)


def estimate(hierarchy, modules):
    config = load_config(ROOT / "configs/default.toml")
    _use_compact_geometry(config)
    geometry = geometry_from_config(config)
    devices, external, added = _devices(geometry, modules["shama_soc"]["ports"])
    names, weights, nets = _graph(modules)
    profiles = {
        "central": (1.0, 1.0, (266, 278, 110)),
        "dense": (0.65, 0.75, (128, 128, 96)),
        "spread": (1.40, 1.25, (334, 334, 140)),
    }
    scenarios = {}
    for profile, (scale, ratio, heights) in profiles.items():
        sizes = _sizes(names, weights, hierarchy["external_bits"], scale, ratio, heights)
        kind, positions = _layout(names, nets, sizes)
        logic, connections, added_internal = _project(sizes, positions, nets)
        fixed = devices["union"]
        # Reserve the gap at the contact strip. Count only new device-wire
        # chunks outside the fixed bodies. Actual crossings may overlap more.
        strip = sizes[None]
        total = Estimate(max(logic.x, fixed.x, external.x),
                         max(logic.z + strip.z + fixed.z, external.z),
                         logic.occupied + fixed.occupied + added + strip.x*strip.z)
        scenarios[profile] = {
            "area_scale": scale, "aspect_scale": ratio, "layout": kind,
            "modules": {key: sizes[key].report() for key in names if key is not None},
            "estimated_centers_x_and_fronts_z": {k: list(v) for k,v in positions.items() if k is not None},
            "internal_routes": connections.report(), "internal_routes_outside_logic": added_internal,
            "logic_with_routes": logic.report(), "whole_pc": total.report(),
        }
    return {
        "scope": "Source-based planning estimate using approximate logic sizes and contacts.",
        "measured_complete_machine": False, "native_timing_verified": False,
        "units": {"x": "chunks", "z": "chunks", "occupied": "horizontal chunks"},
        "notes": [
            "Logic costs are operator-width estimates normalized to the isolated 10882-cell input FIFO.",
            "Component sizes depend on assumed layout density, height, terminal positions and clock clearance.",
            "The projected internal and device routes overlap components. The component rows cannot be added.",
            "The three scenarios measure sensitivity to assumptions. Actual sizes can fall outside the range.",
        ],
        "hierarchy": hierarchy, "operator_weights": weights, "internal_nets": len(nets),
        "fixed_devices": {key: v.report() for key,v in devices.items()},
        "external_routes": external.report(), "external_routes_outside_devices": added,
        "scenarios": scenarios,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--yosys", default="yosys")
    parser.add_argument("--report", type=Path, default=Path("build/chunk-estimate.json"))
    args = parser.parse_args()
    report = estimate(*read_hierarchy(args.yosys, optimize=True))
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2, sort_keys=True)+"\n")
    print(report["scope"])
    for name, row in report["scenarios"].items():
        total = row["whole_pc"]
        print(f"{name:8s} ~{total['x']:,} x {total['z']:,} chunks, ~{total['occupied']/1e6:.2f} million occupied")


if __name__ == "__main__":
    main()
