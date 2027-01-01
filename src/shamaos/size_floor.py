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


@lru_cache(maxsize=3)
def _stored_clock(control, counter):
    from .hardware import clock_control,raw_counter
    rows = {}
    limits = None
    digest = sha256(counter).hexdigest()
    raised = digest==raw_counter.RAISED_SHA
    tall = raised or digest in (raw_counter.TALL_SHA,raw_counter.TALL_58_SHA,raw_counter.TALL_56_SHA)
    narrow = digest == raw_counter.NARROW_SHA
    compact = tall or narrow or digest == raw_counter.COMPACT_SHA
    folded = compact or digest == raw_counter.FOLDED_SHA
    for packed,source in ((control,clock_control),(counter,raw_counter)):
        required = source.COMPACT_SHA if compact else source.FOLDED_SHA if folded else source.TEMPLATE_SHA
        if raised:
            required = source.RAISED_SHA
        elif tall:
            required = digest if source is raw_counter else source.TALL_SHA
            if (source is clock_control and digest in (raw_counter.TALL_58_SHA,raw_counter.TALL_56_SHA)
                    and sha256(control).hexdigest()==clock_control.RETURN_SHA):
                required = clock_control.RETURN_SHA
        elif narrow and source is raw_counter:
            required=raw_counter.NARROW_SHA
        if sha256(packed).hexdigest() != required:
            raise ValueError("unrecognized clock data for size floor")
        with lzma.open(BytesIO(packed),"rb") as stream:
            header = json.loads(stream.readline())
            if limits is None:
                limits = header
                west,_,north = limits["min"]
                east,_,south = limits["max"]
                if folded and not tall:
                    # The control tower keeps its own frame. Only the east
                    # and north limits of the counter change.
                    dx, dz = clock_control._counter_offset(compact,narrow)
                    east -= dx
                    north += dz
                    limits["child_origins"]["u_raw_counter"][2] += dz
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
    if folded:
        from .hardware.speed_selector import states
        # The removed stub still has its original supports at each X/Z.
        for p, _ in states():
            if not west <= p.x <= east or not north <= p.z <= south:
                raise ValueError("clock selector leaves the stored footprint")
            line = rows.setdefault(p.z, bytearray(row_bytes))
            k = p.x - west
            line[k>>3] |= 1 << (k & 7)
    counts = _phases(rows,west,width)
    return dict(_extent(width,south-north+1,limits["max"][1]-limits["min"][1]+1),
                counts=tuple(tuple(row) for row in counts),
                least_stored_chunks=min(map(min,counts)), greatest_stored_chunks=max(map(max,counts)),
                checked_alignments=256)


def clock_size(*, compact_clock=False,narrow_clock=False,tall_clock=False,return_clock=False,raised_clock=False):
    from .hardware import clock_control,raw_counter
    if type(tall_clock) is not bool or (tall_clock and narrow_clock):
        raise ValueError("select only one compact counter pose")
    if type(return_clock) is not bool or (return_clock and not tall_clock):
        raise ValueError("return routing requires the tall controller")
    if type(raised_clock) is not bool or raised_clock and not return_clock:
        raise ValueError("raised rows require the return controller")
    if raised_clock:
        return dict(_stored_clock(clock_control.RAISED_TEMPLATE.read_bytes(),raw_counter.RAISED_TEMPLATE.read_bytes()))
    if return_clock:
        return dict(_stored_clock(clock_control.RETURN_TEMPLATE.read_bytes(),raw_counter.TALL_58_TEMPLATE.read_bytes()))
    if tall_clock:
        return dict(_stored_clock(clock_control.TALL_TEMPLATE.read_bytes(),raw_counter.TALL_TEMPLATE.read_bytes()))
    if narrow_clock:
        if not compact_clock:
            raise ValueError("narrow clock needs compact clock")
        return dict(_stored_clock(clock_control.COMPACT_TEMPLATE.read_bytes(),raw_counter.NARROW_TEMPLATE.read_bytes()))
    prefix = "COMPACT_TEMPLATE" if compact_clock else "FOLDED_TEMPLATE"
    return dict(_stored_clock(*(getattr(m,prefix).read_bytes() for m in (clock_control, raw_counter))))


def clock_shift(translation, *, compact_clock=False,narrow_clock=False,tall_clock=False,return_clock=False,raised_clock=False):
    """Closest minimum, leaving the console clearance at least as large."""
    counts = clock_size(compact_clock=compact_clock,narrow_clock=narrow_clock,tall_clock=tall_clock,return_clock=return_clock,raised_clock=raised_clock)["counts"]
    _,_,_,x,z = min((counts[(translation.x+dx)%16][(translation.z+dz)%16],
                     abs(dx)-dz,abs(dz),dx,dz) for dx in range(-8,8) for dz in range(-15,1))
    return x,z


def minimum_machine_size(devices, *, compact_clock=False, narrow_clock=False, tall_clock=False,
                         interleaved=False, return_clock=False,raised_clock=False):
    """A lower bound for the compact command with the pinned clock island."""
    clock = clock_size(compact_clock=compact_clock,narrow_clock=narrow_clock,tall_clock=tall_clock,return_clock=return_clock,raised_clock=raised_clock)
    clock.pop("counts")
    # With embedded devices their envelope can contain the clock. Never
    # add a second footprint or depth without a separating chunk boundary.
    combine = max if interleaved else lambda a,b:a+b
    return dict(
        clock_control=clock,
        minimum_occupied_chunks=combine(devices["occupied_horizontal_chunks"],clock["least_stored_chunks"]),
        minimum_chunk_width=max(devices["chunk_width"],clock["minimum_chunk_width"]),
        minimum_chunk_depth=combine(devices["chunk_depth"],clock["minimum_chunk_depth"]),
        scope="Lower bounds for the current layout. Occupancy includes the fixed devices and the two "
              "stored clock templates with the profile selector. Other logic, auxiliary clock blocks and system wiring are excluded.",
        measured_complete_machine=False)


def planning_digest(root, geometry):
    """Bind a source-checkout estimate to its circuits, planner and configuration."""
    from dataclasses import asdict
    from .machine_build import _sources

    package = root / "src/shamaos"
    files = [*package.rglob("*.py"),*(package / "hardware/data").glob("*.blocks.xz"),
             *(root / "tools" / f for f in ("estimate_chunks.py","device_floorplan.py","check_compact_rtl.py"))]
    hashes = _sources(root)
    fixture = root / "docs/evidence/register-harness.json"
    if fixture.is_file():
        files.append(fixture)
    for path in files:
        hashes[path.relative_to(root).as_posix()] = sha256(path.read_bytes()).hexdigest()
    payload = dict(geometry=asdict(geometry),files=hashes)
    return sha256(json.dumps(payload,sort_keys=True,separators=(",",":")).encode()).hexdigest()


def current_estimate(geometry, *, profile=None):
    """Read the matching planning table without launching Yosys or the router."""
    from .system_build import _repo_root

    root = _repo_root()
    source = root / "docs/evidence/flash-chunk-estimate.json"
    try:
        data = json.loads(source.read_bytes())
        if profile is not None:
            mode = "balanced" if profile == "compare" else profile
            if mode != data.get("hierarchy",{}).get("architecture","reference"):
                return None
        if (data.get("measured_complete_machine") is not False or data.get("native_timing_verified") is not False
                or data.get("planning_digest") != planning_digest(root,geometry)):
            return None
        central = data["scenarios"]["central"]
        items = dict(central["modules"],internal_routes=central["internal_routes"],
                     external_routes=data["external_routes"],whole_pc=central["whole_pc"])
        if not all(type(row[k]) is int and row[k] > 0 for row in items.values() for k in ("x","z","occupied")):
            return None
        result = dict(scope=data["scope"],planning_digest=data["planning_digest"],
                      layout=central["layout"],components=items,space=central["space"],
                      measured_complete_machine=False,native_timing_verified=False)
        replacement = _paired_controller_estimate(root,data)
        if replacement is not None:
            result["with_routed_controllers"] = replacement
        return result
    except (OSError,ValueError,KeyError,TypeError,AttributeError):
        # A standalone installation or edited checkout can still report
        # the fixed geometry and the independent lower bound.
        return None


def _paired_controller_estimate(root,model):
    """Read a second projection only when its controller fixture still matches."""
    try:
        path = root / "docs/evidence/controller-routes.json"
        probe = json.loads(path.read_bytes())
        if (probe["complete_placement"] is not False or probe["native_timing_verified"] is not False
                or probe["planning_digest"]!=model["planning_digest"]
                or probe["source_digest"]!=model["hierarchy"]["source_digest"]
                or probe["device_fixture"]!=model["device_fixture"]
                or probe["tool_sha256"]!=sha256((root/"tools/measure_controller_routes.py").read_bytes()).hexdigest()
                or set(probe["controllers"])!={"cache","flash","ram","vram"}):
            return None
        row = probe["projected_with_measured_controllers"]
        parts = row["modules"]
        original = model["scenarios"]["central"]["modules"]
        if parts.keys()!=original.keys():
            return None
        for name,part in parts.items():
            key = name.removeprefix("u_")
            if key in probe["controllers"]:
                measured = probe["controllers"][key]["shape"]
                if any(part[k]!=measured[k] for k in ("x","z","occupied")):
                    return None
            elif part!=original[name]:
                return None
        total = row["whole_pc"]
        if (total["x"]*total["z"]!=row["space"]["bounding_rectangle"]
                or not 0<total["occupied"]<=total["x"]*total["z"]
                or sum(v for k,v in row["space"].items() if k.startswith("unused_"))!=
                   total["x"]*total["z"]-total["occupied"]):
            return None
        return dict(whole_pc=total,controller_shapes={k:v["shape"] for k,v in probe["controllers"].items()},
                    inter_module=row["internal_routes"],space=row["space"],
                    layout=row["layout"],measured_complete_machine=False,native_timing_verified=False)
    except (OSError,ValueError,KeyError,TypeError,AttributeError):
        return None
