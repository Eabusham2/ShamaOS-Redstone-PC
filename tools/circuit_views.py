"""Produce a self-contained inspector directly from physical redstone emitters.

The samples are controller hardware, a cropped set of input layers, and
individual complete gate rows decoded from checked processor archives.
This is a geometry tool. It never creates, imports or writes a world.
"""

from __future__ import annotations

import argparse
from base64 import b64encode
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from struct import Struct
import zlib

from shamaos import bounded_checkpoint as checkpoint, circuit_library, direct_tiles
from shamaos.hardware.capture_matrix import place_capture_matrix
from shamaos.hardware.leaf_bridges import is_bridge
from shamaos.hardware.plate_clock import place_plate_clock
from shamaos.hardware.register_panel import with_register_panel
from shamaos.hardware.register_partition import place_register_bank
from shamaos.system_build import clock_control_artifacts


RECORD = Struct("<HHHBB")
MATERIALS = (
    "stone",
    "redstone_wire",
    "repeater",
    "comparator",
    "redstone_torch",
    "redstone_wall_torch",
    "redstone_block",
    "redstone_lamp",
    "target",
)
DIRECTIONS = ("north", "east", "south", "west")


def _kind(state):
    code = MATERIALS.index(state.name.removeprefix("minecraft:"))
    attrs = dict(state.properties)
    flags = 0
    if code == 1:
        flags = sum(1 << i for i, key in enumerate(DIRECTIONS) if attrs.get(key) == "up")
    elif code in (2, 3, 5):
        flags = DIRECTIONS.index(attrs["facing"]) | ((int(attrs.get("delay", "1")) - 1) << 2)
        flags |= 16 * (attrs.get("locked") == "true")
    return code, flags


def _section(title, scope, description, source, body, placements, *, cut=None):
    blocks = {}
    for op in placements:
        p = op.pos.x, op.pos.y, op.pos.z
        if cut is not None and not cut(*p):
            continue
        if blocks.setdefault(p, op.block) != op.block:
            raise ValueError(f"conflicting placement in {title} at {p}")
    if not blocks:
        raise ValueError("empty circuit sample")
    low = tuple(map(min, zip(*blocks)))
    high = tuple(map(max, zip(*blocks)))
    size = [b - a + 1 for a, b in zip(low, high, strict=True)]
    data = bytearray()
    totals = Counter()
    states = {value: _kind(value) for value in set(blocks.values())}
    for (x, y, z), state in sorted(blocks.items(), key=lambda v: v[0][::-1]):
        code, flags = states[state]
        data.extend(RECORD.pack(x - low[0], y - low[1], z - low[2], code, flags))
        totals[MATERIALS[code]] += 1
    return dict(
        title=title,
        scope=scope,
        note=description,
        source=source,
        theme=body,
        origin=low,
        size=size,
        sites=len(blocks),
        counts=totals,
        geometry=sha256(data).hexdigest(),
        data=b64encode(zlib.compress(data, 8)).decode("ascii"),
    )


def _leaf(name, title, color):
    """Find a complete gate row with many short crossings. Do not trim its wires."""
    folder = circuit_library.FOLDER
    entry = json.loads((folder / "index.json").read_bytes())["circuits"][name]
    choice = None
    groups = 0
    with checkpoint.checked_stream(folder / (name + ".chip"), entry["sha256"]) as stream:
        for exposed, tile in direct_tiles.TemplateReader(stream).iter_tiles():
            f = tile.physical
            if exposed or not f.top.startswith("leaf-"):
                continue
            groups += 1
            score = (sum(is_bridge(tile, net) for net in f.nets), len(f.cell_types), len(f.nets))
            if choice is None or score > choice[0]:
                choice = (score, tile)
    if not choice:
        raise ValueError(f"no gate rows for {name}")
    (direct, cells, nets), tile = choice
    return _section(
        title,
        "One gate row",
        f"{cells} cells, {nets} signals and {direct} short bridges. This row has the most local bridges among {groups} gate rows. Its inter-group lines are outside the sample.",
        name + " / " + tile.physical.top,
        color,
        tile.iter_placements(),
    )


def samples(clock_map, capture_map, period):
    clock = place_plate_clock(clock_map, clock_control_artifacts(clock_map), raw_period_ticks=period)
    yield _section(
        "Clock",
        "Full controller",
        "Two mirrored 32-stage columns publish one 64-bit word. The shelves underneath handle startup, reset and single-step control. The separate oscillator and motherboard leads are outside this circuit.",
        "u_clock_control / " + str(period) + " RT",
        "clock",
        clock.iter_placements(),
    )
    yield _section(
        "Timer bits",
        "Eight stages",
        "Eight consecutive bit slices on the ascending side. The cut exposes carry and reset forwarding beside each storage register. The far ends of the delay lines are outside the view.",
        "u_raw_counter / bits 0–7",
        "clock",
        clock.counter.iter_placements(),
        cut=lambda x, y, z: (
            x < 81 and clock.counter.origin.y + 8 <= y < clock.counter.origin.y + 72 and z < 80
        ),
    )
    bank = with_register_panel(place_register_bank())
    yield _section(
        "Registers",
        "Full register file",
        "Three simultaneous read ports share the write circuit. The 512 lamps sit directly beside the bit outputs. Clearing supports reveals the clock distribution and independent write towers.",
        "u_registers / 16 × 32 bits",
        "cpu",
        bank.iter_placements(),
    )
    capture = place_capture_matrix(capture_map)
    yield _section(
        "Input",
        "Capture cutaway",
        "The first eight layers of the capture ring, cropped to the connector end. Each held sample stays live until the reader acknowledges it.",
        "u_input_capture / connector side",
        "input",
        capture.iter_placements(),
        cut=lambda x, y, z: x < 164 and y < capture.origin.y + 72,
    )
    for k, t, c in (
        ("u_cpu", "CPU", "cpu"),
        ("u_gpu", "GPU", "gpu"),
        ("u_input", "Queue", "input"),
        ("u_display_bridge", "Display", "display"),
    ):
        yield _leaf(k, t, c)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--clock-map", required=True, type=Path)
    parser.add_argument("--capture-map", required=True, type=Path)
    parser.add_argument("--raw-period", choices=(42, 56), type=int, default=42)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--audit", type=Path)
    args = parser.parse_args()
    records = list(samples(args.clock_map, args.capture_map, args.raw_period))
    for r in records:
        print(r["title"], r["sites"], r["size"], r["geometry"][:12])
    if args.audit:
        summary = [{k: v for k, v in r.items() if k != "data"} for r in records]
        args.audit.write_text(
            json.dumps(summary, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf8"
        )
    template = Path(__file__).with_name("circuit_views.html").read_text(encoding="utf8")
    payload = json.dumps(records, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    args.output.write_text(template.replace("__GEOMETRY__", payload), encoding="utf8")


if __name__ == "__main__":
    main()
