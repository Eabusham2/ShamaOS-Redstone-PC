"""Recover the sixteen counter digits and their carry links from mapped pins."""
from collections import Counter
from dataclasses import asdict, dataclass, field, replace
from hashlib import sha256
from io import BytesIO
import json
import lzma
from pathlib import Path
from struct import Struct

from ..model import BlockState, Box, Placement, Vec3
from ..worldio import validate_position
from .clock import FAST_PERIOD, PROFILE_56, PROFILE_58, RAW_PERIOD, oscillator_half_period
from .interfaces import RoutingInterfaces
from .logic import template_for
from .memory import DUST, SUPPORT, repeater
from .pulse import rotate_point
from .routing import _wire_for_point
from .vertical_wiring import helical_wire_points, iter_helical_wire

from .partition_planner import load_mapped_module


PINS = {
    "DFF": ("Q", {"C", "D", "Q"}),
    "CLOCK_GUARD": ("Y", {"A", "B", "Y"}),
    "WRITE_GUARD": ("Y", {"A", "B", "Y"}),
    "$_NOR_": ("Y", {"A", "B", "Y"}),
}


def _is_wire(bit):
    return type(bit) is int and bit >= 0


def _initial_storage(module, registers):
    """Yosys init strings list the MSB first and their net bits list the LSB first."""
    for net in module.get("netnames", {}).values():
        initial = net.get("attributes", {}).get("init")
        bits = net["bits"]
        if initial is None or not registers.intersection(bits):
            continue
        if not isinstance(initial, str) or len(initial) != len(bits) or set(initial) - set("01x"):
            raise ValueError("invalid initialization on a raw counter register")
        if any(bit in registers and state == "1" for bit, state in zip(bits, reversed(initial))):
            raise ValueError("the cold counter template cannot implement a register initialized high")


def _counter_cells(module):
    cells = module["cells"]
    ports = module["ports"]
    expected = {"clk": ("input", 1), "rst": ("input", 1), "request_ticket": ("input", 1),
                "value": ("output", 64), "cleared_valid": ("output", 1), "cleared_ticket": ("output", 1)}
    actual = {name: (port["direction"], len(port["bits"])) for name, port in ports.items()}
    if actual != expected:
        raise ValueError("the raw counter needs one clock, one reset, a receipt ticket and all 64 binary bits")
    terminals = [bit for port in ports.values() for bit in port["bits"]]
    if not all(_is_wire(bit) for bit in terminals) or len(set(terminals)) != 69:
        raise ValueError("raw counter ports require 69 distinct connected signal bits")
    clock, reset = ports["clk"]["bits"][0], ports["rst"]["bits"][0]
    ticket = ports["request_ticket"]["bits"][0]
    value = ports["value"]["bits"]
    drivers = {}
    registers = set()
    for name, cell in cells.items():
        kind = cell["type"]
        if kind not in PINS or cell.get("parameters"):
            raise ValueError("unsupported counter primitive or cell parameters")
        output, pins = PINS[kind]
        wires = cell["connections"]
        if set(wires) != pins or any(not isinstance(bits, list) or len(bits) != 1 for bits in wires.values()):
            raise ValueError(f"{kind} needs its exact scalar native pins")
        directions = {pin: "output" if pin == output else "input" for pin in pins}
        if cell.get("port_directions", directions) != directions:
            raise ValueError(f"wrong pin directions on {kind}")
        for bits in wires.values():
            bit = bits[0]
            if not _is_wire(bit) and bit not in ("0", "1"):
                raise ValueError(f"invalid signal or constant on {kind}")
        driven = wires[output][0]
        if not _is_wire(driven) or driven in drivers or driven in (clock, reset, ticket):
            raise ValueError("each counter cell needs a unique driven internal signal")
        drivers[driven] = name
        if kind == "DFF":
            registers.add(driven)
    _initial_storage(module, registers)
    roles = {}

    def bind(bit, kind, role):
        name = drivers.get(bit)
        if name is None or cells[name]["type"] != kind or name in roles.values():
            raise ValueError(f"wrong or shared native driver for {role}")
        roles[role] = name
        return {pin: bits[0] for pin, bits in cells[name]["connections"].items()}

    for role, data in (("cleared_valid", reset), ("cleared_ticket", ticket)):
        receipt = bind(ports[role]["bits"][0], "DFF", role)
        if receipt["C"] != clock or receipt["D"] != data:
            raise ValueError(f"incorrect sampled reset receipt at {role}")

    incoming = []
    phases = []
    for digit in range(16):
        clocks = set()
        digit_phases = []
        for bit in range(4):
            size = 1 << bit
            tail = value[4*digit+bit]
            current = tail
            ring = [None] * size
            for i in reversed(range(size)):
                prefix = f"digit{digit}.ring{size}.phase{i}"
                ring[i] = current
                ff = bind(current, "DFF", prefix)
                clocks.add(ff["C"])
                gate = bind(ff["D"], "WRITE_GUARD" if i else "$_NOR_", prefix+".shift")
                if i:
                    if gate["B"] != reset:
                        raise ValueError(f"wrong data reset at {prefix}")
                    current = gate["A"]
                elif {gate["A"], gate["B"]} != {tail, reset}:
                    raise ValueError(f"wrong inverted ring return at {prefix}")
            digit_phases.extend(ring)
        if len(clocks) != 1:
            raise ValueError(f"mixed phase clocks in counter digit {digit}")
        storage_gate = bind(clocks.pop(), "CLOCK_GUARD", f"digit{digit}.clock")
        if storage_gate["B"] != "0":
            raise ValueError("the direct binary rings need every admitted pulse")
        incoming.append(storage_gate["A"])
        phases.append(digit_phases)
    if incoming[0] != clock:
        raise ValueError("digit zero does not consume the exterior raw clock")
    for index in range(15):
        prefix = f"digit{index}.carry"
        outgoing = bind(incoming[index+1], "CLOCK_GUARD", prefix+".clock")
        inhibit = bind(outgoing["B"], "$_NOR_", prefix+".inhibit")
        candidates = [inhibit[pin] for pin in ("A", "B") if inhibit[pin] != reset]
        if len(candidates) != 1:
            raise ValueError(f"the outgoing carry must forward reset at {prefix}")
        arm = bind(candidates[0], "DFF", prefix+".arm")
        cancel = bind(arm["D"], "WRITE_GUARD", prefix+".cancel")
        four = bind(cancel["A"], "WRITE_GUARD", prefix+".fourteen")
        if (outgoing["A"] != incoming[index] or arm["C"] != incoming[index]
                or cancel["B"] != reset or four["A"] != phases[index][13]
                or four["B"] != phases[index][12]):
            raise ValueError(f"incorrect sampled forecast or carry pulse at {prefix}")
    if set(roles.values()) != set(cells):
        raise ValueError("the measured digit implementation leaves other mapped logic uncovered")
    return roles


def counter_cells(mapped: Path) -> dict[str, str]:
    """Bind each original mapped cell to one logical role independently of its name."""
    module, _ = load_mapped_module(mapped, "shama_raw_counter")
    return _counter_cells(module)


def _identity(path):
    info = path.stat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


TEMPLATE = Path(__file__).with_name("data") / "raw_counter.blocks.xz"
TEMPLATE_SHA = "018a575ea3350c70955753d920954f24a2a3b2c13451f8c680856210645cc5f7"
# The original counter is retained for source-bound timing fixtures.
# tools/fold_counter.py packs its straight wires and includes the reset
# receipt in the same stream. Western clock and ticket contacts stay put.
FOLDED_TEMPLATE = TEMPLATE.with_name("folded_counter.blocks.xz")
FOLDED_SHA = "969d47d63eb833d4206cc9be7bf34e0a61b13b6894d09b1a624256e28ed37ca8"
FOLDED_DEPTH_SAVED = 3689
FOLDED_WIDTH_SAVED = 3192
FOLDED_LITERAL_BLOCKS = 1683254
# The second pass moves the north edge and the last eleven digits.
# The reset receipt and divider are still in the first fold's frame.
COMPACT_TEMPLATE = TEMPLATE.with_name("compact_counter.blocks.xz")
COMPACT_SHA = "59fe1955e386bb44cc864245f40aa57c26a2c225338d9d609665a041a59fd02a"
COMPACT_DEPTH_SAVED = FOLDED_DEPTH_SAVED + 64
COMPACT_WIDTH_SAVED = FOLDED_WIDTH_SAVED + 319
COMPACT_LITERAL_BLOCKS = FOLDED_LITERAL_BLOCKS - 17034
# An additional three-tier layout retains the compact STEP and receipt
# frame. Width savings, like COMPACT_WIDTH_SAVED, use the original east edge.
NARROW_TEMPLATE = TEMPLATE.with_name("narrow_counter.blocks.xz")
NARROW_SHA = "02934188f5b618f2fee3bfcdb09e874832209fb66c1d3ff6652e175cbfd15c76"
NARROW_WIDTH_SAVED = 16234
NARROW_LITERAL_BLOCKS = 1663218
NARROW_TOP = 137
TALL_TEMPLATE = TEMPLATE.with_name("tall_counter.blocks.xz")
TALL_SHA = "09ee1a202b4b81b1ea95fe0ffa0d76a709d5195b24fe6bbd4c56ec3b43782359"
TALL_LITERAL_BLOCKS = 1660938
RAISED_SHIFT = 588
RAISED_LITERAL_BLOCKS = 1615594
RAISED_TEMPLATE = TEMPLATE.with_name("raised_56_counter.blocks.xz")
RAISED_SHA = "2cd2216116855b1a63f8824904e1b147fa229248e830ef44a74aab3538026da5"
TALL_56_TEMPLATE = TEMPLATE.with_name("tall_56_counter.blocks.xz")
TALL_56_SHA = "6c46d2c6fa03c13f887d54395ff382d9853926e3a3ccad1d9fee13a7669459a2"
TALL_58_TEMPLATE = TEMPLATE.with_name("tall_58_counter.blocks.xz")
TALL_58_SHA = "a65cd9a8cae008be41e6514fbdad6a627b324723ebb0d9e82d643d897ba4aeb5"
RECORD = Struct("<hhhH")
RECEIPT_CLOCK = Vec3(-42,-59,412)
RECEIPT_VALID = Vec3(-32,-59,412)
TICKET_ORIGIN = Vec3(-50,20,410)
RECEIPT_PORTS = {
    "request_ticket":Vec3(-110,21,4617),
    "cleared_valid":Vec3(3500,37,4617),
    "cleared_ticket":Vec3(3500,21,4617),
}
RECEIPT_GEOMETRY_SHA256 = "081edb318c4a56844159205cc31a941190f6abbeacc0560a3fbc1c171ee7fec4"
RELEASE_56_SHA = "2c56d4eb8ed6c67be93749dbf3e16e5149370e51f04810724171440ee2f2158a"
RELEASE_GEOMETRY_SHA256 = "6862df7f4b29ac6fbb5e3d5a7b05615ab39adf403c1bbb7c936a0ccc41732c47"
LITERAL_BLOCKS = 2088968


def _layout(folded, compact_clock, narrow_clock=False, tall_clock=False, raw_period_ticks=RAW_PERIOD, raised_clock=False):
    if raw_period_ticks not in (RAW_PERIOD,FAST_PERIOD,PROFILE_58,PROFILE_56):
        raise ValueError("unqualified raw clock for the phase-digit counter")
    if type(raised_clock) is not bool or raised_clock and (not tall_clock or raw_period_ticks!=PROFILE_56):
        raise ValueError("raised rows require the 56-tick tall counter")
    if tall_clock:
        if not (folded and compact_clock) or narrow_clock:
            raise ValueError("tall clock requires its matching folded controller")
        if raised_clock:
            return RAISED_TEMPLATE, RAISED_SHA
        if raw_period_ticks==PROFILE_56:
            return TALL_56_TEMPLATE, TALL_56_SHA
        if raw_period_ticks==PROFILE_58:
            return TALL_58_TEMPLATE, TALL_58_SHA
        return TALL_TEMPLATE, TALL_SHA
    if narrow_clock:
        if not (folded and compact_clock):
            raise ValueError("narrow clock requires the compact folded controller")
        return NARROW_TEMPLATE, NARROW_SHA
    if compact_clock:
        if not folded:
            raise ValueError("compact clock requires the folded counter")
        return COMPACT_TEMPLATE, COMPACT_SHA
    return (FOLDED_TEMPLATE, FOLDED_SHA) if folded else (TEMPLATE, TEMPLATE_SHA)


def _receipt_route(corners, *, delay_line=False):
    points = [corners[0]]
    for target in corners[1:]:
        previous = points[-1]
        if target.y != previous.y or (target.x != previous.x and target.z != previous.z):
            raise ValueError("counter receipt routes require level cardinal segments")
        dx = (target.x > previous.x)-(target.x < previous.x)
        dz = (target.z > previous.z)-(target.z < previous.z)
        while points[-1] != target:
            points.append(points[-1].offset(dx=dx,dz=dz))
    straight = {i for i in range(1,len(points)-1)
                if (points[i].x-points[i-1].x,points[i].z-points[i-1].z)
                == (points[i+1].x-points[i].x,points[i+1].z-points[i].z)}
    refresh = set()
    last = 0
    while len(points)-1-last > 12:
        candidates = [i for i in range(last+1,min(last+12,len(points)-2)+1) if i in straight]
        if not candidates:
            raise ValueError("counter receipt route has no refresh aperture")
        last = min(candidates,key=lambda i:(abs(i-last-10),i))
        refresh.add(last)
    facing = {(1,0):"east",(-1,0):"west",(0,1):"south",(0,-1):"north"}
    for i,point in enumerate(points):
        state = _wire_for_point(points,i)
        if i in straight and (delay_line or i in refresh):
            previous = points[i-1]
            state = repeater(facing[(point.x-previous.x,point.z-previous.z)],delay=4 if delay_line else 1)
        yield Placement(point.offset(dy=-1),SUPPORT,"counter-receipt")
        yield Placement(point,state,"counter-receipt")


def _receipt_placements():
    # A separate delayed valid return arrives after the coherent word and
    # after its ticket. The two elevated lanes share no circuit blocks.
    clock_end = helical_wire_points(RECEIPT_CLOCK,80)[-1]
    valid_end = helical_wire_points(RECEIPT_VALID,96)[-1]
    yield from iter_helical_wire(RECEIPT_CLOCK,80,signal_upward=True)
    yield from iter_helical_wire(RECEIPT_VALID,96,signal_upward=True)
    yield from template_for("DFF").emitter(TICKET_ORIGIN,"counter-receipt")
    yield from _receipt_route([clock_end,TICKET_ORIGIN.offset(6,1,0)])
    yield from _receipt_route([RECEIPT_PORTS["request_ticket"],Vec3(-110,21,410),TICKET_ORIGIN.offset(0,1,0)])
    for name,start,delay_end in (("cleared_ticket",TICKET_ORIGIN.offset(16,1,0),3400),
                               ("cleared_valid",valid_end,3420)):
        y = start.y
        yield from _receipt_route([start,Vec3(-20,y,410),Vec3(-20,y,4600),Vec3(0,y,4600)])
        yield from _receipt_route([Vec3(0,y,4600),Vec3(delay_end,y,4600)],delay_line=True)
        yield from _receipt_route([Vec3(delay_end,y,4600),Vec3(3500,y,4600),RECEIPT_PORTS[name]])


def _receipt_states():
    states = {}
    for block in _receipt_placements():
        if states.setdefault(block.pos,block.block) != block.block:
            raise ValueError("conflicting counter receipt block states")
    return states


def _receipt_fingerprint(states):
    from ..bounded_system import startup_geometry_fingerprint

    points = RECEIPT_PORTS | {"sample_clock":RECEIPT_CLOCK,"sample_valid":RECEIPT_VALID}
    points.update({f"ticket/{pin}":TICKET_ORIGIN.offset(p.x,p.y,p.z) for pin,p in template_for("DFF").pins.items()})
    return startup_geometry_fingerprint(states,points,schema="shama-counter-receipt-native-v2")


def _receipt_point(counter, point):
    """The two returned signals stay on the X=3500 reflection axis."""
    if getattr(counter,"tall_clock",False):
        trim = RAISED_SHIFT if getattr(counter,"raised_clock",False) and point.x<0 else 0
        return Vec3(7000-point.x-trim,point.y,point.z)
    return point


@dataclass(frozen=True)
class RawCounterPartition:
    mapped: Path
    source_digest: str
    source_identity: tuple
    layout: bytes = field(repr=False)
    metadata: dict
    role_to_cell: dict
    cell_types: dict
    net_count: int
    translation: Vec3
    surface_y: int
    maximum_y: int
    folded: bool = False
    compact_clock: bool = False
    narrow_clock: bool = False
    tall_clock: bool = False
    raw_period_ticks: int = RAW_PERIOD
    raised_clock: bool = False
    top = "shama_raw_counter"

    @property
    def literal_blocks(self):
        if self.raised_clock:
            return RAISED_LITERAL_BLOCKS
        if self.tall_clock:
            return TALL_LITERAL_BLOCKS
        if self.narrow_clock:
            return NARROW_LITERAL_BLOCKS
        if self.compact_clock:
            return COMPACT_LITERAL_BLOCKS
        return FOLDED_LITERAL_BLOCKS if self.folded else LITERAL_BLOCKS

    @classmethod
    def from_mapped(cls, mapped, *, origin, surface_y, maximum_y, folded=False, compact_clock=False, narrow_clock=False, tall_clock=False,
                    raw_period_ticks=RAW_PERIOD,raised_clock=False):
        source = Path(mapped).resolve()
        source_identity = _identity(source)
        module, description = load_mapped_module(source, cls.top)
        roles = _counter_cells(module)
        template, digest = _layout(folded, compact_clock, narrow_clock, tall_clock, raw_period_ticks,raised_clock)
        layout = template.read_bytes()
        if sha256(layout).hexdigest() != digest:
            raise ValueError("raw counter layout differs from its recorded placement")
        with lzma.open(BytesIO(layout), "rb") as file:
            header = json.loads(file.readline())
        if (header["format"], header["bits"], header["digits"]) != (1,64,16):
            raise ValueError("raw counter layout needs all sixteen four-bit digits")
        if roles.keys() - {"cleared_valid", "cleared_ticket"} != header["logical_cell_origins"].keys():
            raise ValueError("counter placement does not cover exactly the mapped register and gate roles")
        lower = Vec3(*header["min"])
        translation = Vec3(origin.x-lower.x, origin.y-lower.y, origin.z-lower.z)
        types = {name: module["cells"][name]["type"] for name in roles.values()}
        paths = {bit for cell in module["cells"].values()
                 for pins in cell["connections"].values() for bit in pins if type(bit) is int}
        result = cls(source, description["container_sha256"], source_identity, layout, header,
                     roles, types, len(paths), translation, surface_y, maximum_y, folded, compact_clock, narrow_clock,
                     tall_clock, raw_period_ticks,raised_clock)
        result.audit()
        return result

    def point(self, coordinates):
        return self.translation.offset(coordinates.x, coordinates.y, coordinates.z) if isinstance(coordinates, Vec3) else self.translation.offset(*coordinates)

    @property
    def bounds(self):
        if getattr(self, "tall_clock", False):
            return Box(self.point(self.metadata["min"]), self.point(self.metadata["max"]))
        return Box(self.point(self.metadata["min"]), self.point((self.metadata["max"][0], NARROW_TOP if getattr(self,"narrow_clock",False) else 37, self.metadata["max"][2])))

    @property
    def origin(self):
        return self.bounds.min

    @property
    def input_ports(self):
        request = _receipt_point(self,RECEIPT_PORTS["request_ticket"])
        return {name: (self.point(xyz),) for name,xyz in (self.metadata["source"] | {"request_ticket":request}).items()}

    @property
    def output_ports(self):
        return {"value": tuple(self.point(self.metadata["binary"][str(i)]) for i in range(64)),
                **{name:(self.point(_receipt_point(self,RECEIPT_PORTS[name])),) for name in ("cleared_valid","cleared_ticket")}}

    @property
    def cell_origins(self):
        places = self.metadata["logical_cell_origins"] | {"cleared_valid":self.metadata["auxiliary"][0]["origin"],
                                                         "cleared_ticket":_receipt_point(self,TICKET_ORIGIN).offset(dz=FOLDED_DEPTH_SAVED if self.folded else 0)}
        return {cell: self.point(places[role]) for role,cell in self.role_to_cell.items()}

    def translated(self, offset):
        updated = replace(self,translation=self.translation.offset(offset.x,offset.y,offset.z),
                          surface_y=self.surface_y+offset.y, maximum_y=self.maximum_y+offset.y)
        updated.audit()
        return updated

    def audit(self):
        oscillator_half_period(self.raw_period_ticks)
        if self.raw_period_ticks in (FAST_PERIOD,PROFILE_58,PROFILE_56) and not self.tall_clock:
            raise ValueError("short periods require the tall raw counter")
        if sha256(self.layout).hexdigest() != _layout(self.folded, self.compact_clock, self.narrow_clock, self.tall_clock, self.raw_period_ticks, self.raised_clock)[1]:
            raise ValueError("raw counter layout differs from its recorded placement")
        if (_identity(self.mapped) != self.source_identity
                or sha256(self.mapped.read_bytes()).hexdigest() != self.source_digest
                or _identity(self.mapped) != self.source_identity):
            raise ValueError("mapped counter source changed after placement")
        box = self.bounds
        validate_position(box.min)
        validate_position(box.max)
        if not -64 <= self.surface_y < box.min.y <= box.max.y <= self.maximum_y <= 319:
            raise ValueError("counter leaves its build-height envelope")
        terminals = [pin for ports in (self.input_ports,self.output_ports)
                     for vector in ports.values() for pin in vector]
        if getattr(self, "tall_clock", False):
            from .clock_height import counter_faces
            counter_faces(self, terminals)
        elif len(set(terminals)) != 69 or any(p.z != box.max.z for p in terminals):
            raise ValueError("the measured counter requires 69 distinct contacts on its open face")
        if self.folded:
            info = self.metadata["folded"]
            if (info["source_sha256"] != TEMPLATE_SHA or info["receipt_sha256"] != RECEIPT_GEOMETRY_SHA256
                    or info["depth_saved"] != FOLDED_DEPTH_SAVED or info["width_saved"] != FOLDED_WIDTH_SAVED
                    or self.metadata["assigned"] != self.literal_blocks):
                raise ValueError("inconsistent folded counter receipt")
            if self.compact_clock:
                extra = self.metadata.get("compaction", {})
                lower, upper = [-124,-60,3717], [20195,37,4617]
                if self.tall_clock:
                    stacked = self.metadata.get("stacking", {})
                    if (stacked.get("source_sha256") != COMPACT_SHA
                            or stacked.get("blocks_saved") != COMPACT_LITERAL_BLOCKS-TALL_LITERAL_BLOCKS
                            or stacked.get("bridge_count") != 24):
                        raise ValueError("inconsistent tall counter binding")
                    lower, upper = [3275,-60,3717], [7124,281,5533]
                    if self.raised_clock:
                        upper[0] -= RAISED_SHIFT
                        receipt = self.metadata.get("raised_rows",{})
                        if (receipt.get("original_sha")!=TALL_56_SHA or receipt.get("trim")!=RAISED_SHIFT
                                or receipt.get("saved")!=TALL_LITERAL_BLOCKS-RAISED_LITERAL_BLOCKS):
                            raise ValueError("unexpected raised counter binding")
                elif self.narrow_clock:
                    stacked = self.metadata.get("stacking", {})
                    if (stacked.get("source_sha256") != COMPACT_SHA
                            or stacked.get("blocks_saved") != COMPACT_LITERAL_BLOCKS-NARROW_LITERAL_BLOCKS
                            or stacked.get("bridge_count") != 6):
                        raise ValueError("inconsistent three-tier counter binding")
                    upper = [23706-NARROW_WIDTH_SAVED,NARROW_TOP,4617]
                if (extra.get("source_sha256") != FOLDED_SHA
                        or extra.get("blocks_saved") != FOLDED_LITERAL_BLOCKS-COMPACT_LITERAL_BLOCKS
                        or self.metadata["min"] != lower or self.metadata["max"] != upper):
                    raise ValueError("inconsistent compact counter receipt")
                # No role or external contact may be silently relocated by
                # changing the metadata after binding the compressed stream.
                with lzma.open(BytesIO(self.layout), "rb") as stream:
                    if json.loads(stream.readline()) != self.metadata:
                        raise ValueError("compact counter descriptor changed")
        elif _receipt_fingerprint(_receipt_states()) != RECEIPT_GEOMETRY_SHA256:
            raise ValueError("counter receipt differs from the measured native geometry; requalification is required")

    def routing_interfaces(self):
        points = [p for ports in (self.input_ports,self.output_ports) for vector in ports.values() for p in vector]
        blocks = tuple(block for p in points for block in (
            Placement(p.offset(dy=-1),SUPPORT,"raw-counter-port"),
            Placement(p,DUST,"raw-counter-port")))
        if getattr(self, "tall_clock", False):
            from .clock_height import counter_faces
            owners, boxes = counter_faces(self, points)
        else:
            owners, boxes = dict.fromkeys(points,self.bounds),(self.bounds,)
        return RoutingInterfaces(dict.fromkeys(points,("south",)),blocks,owners,boxes,self.surface_y+1)

    def add_footprint(self, footprint):
        self.audit()
        footprint.add_packed(self.layout,self.metadata,self.translation,RECORD)
        if not getattr(self, "folded", False):
            for p in _receipt_states():
                footprint.point(p.x+self.translation.x,p.z+self.translation.z)

    def iter_placements(self, *, component="raw-counter"):
        self.audit()
        palette = [BlockState.of(entry["name"],**entry["properties"]) for entry in self.metadata["palette"]]
        count = 0
        overlay = {} if self.folded else _receipt_states()
        with lzma.open(BytesIO(self.layout),"rb") as file:
            if json.loads(file.readline()) != self.metadata:
                raise ValueError("inconsistent raw counter descriptor")
            while rows := file.read(RECORD.size * 8192):
                for x,y,z,pid in RECORD.iter_unpack(rows):
                    point = Vec3(x,y,z)
                    if point in overlay and overlay.pop(point) != palette[pid]:
                        raise ValueError("counter receipt conflicts with the recorded counter layout")
                    yield Placement(self.translation.offset(x,y,z),palette[pid],component)
                    count += 1
        if count != self.metadata["assigned"]:
            raise ValueError("raw counter layout stream ended early")
        for point, state in overlay.items():
            yield Placement(self.point(point),state,component)
        if count+len(overlay) != self.literal_blocks:
            raise ValueError("counter receipt block inventory changed")
        self.audit()

    def manifest(self):
        return {"top":self.top,"cell_count":len(self.role_to_cell),
                "net_count":self.net_count,"routing_tracks":16*self.metadata["digit_router_tracks"],
                "strategy":"native-zero-initialized-binary-counter",
                "bounds":asdict(self.bounds),"literal_blocks":self.literal_blocks,
                "mapped_source_sha256":self.source_digest,"layout_sha256":_layout(self.folded,self.compact_clock,self.narrow_clock,self.tall_clock,self.raw_period_ticks,self.raised_clock)[1],
                **({"raised_rows":self.metadata["raised_rows"]} if self.raised_clock else {}),
                **({"counter_levels":self.metadata["stacking"]} if self.narrow_clock or self.tall_clock else {}),
                **({"compact_routes":self.metadata["compaction"]} if self.compact_clock else {}),
                **({"folded_routes":self.metadata["folded"], "folded_native_runtime_verified":False}
                   if self.folded else {"receipt_native_geometry_sha256":RECEIPT_GEOMETRY_SHA256}),
                "additional_native_cells":len(self.metadata["auxiliary"])-1,
                "native_timing":{"raw_period_redstone_ticks":self.raw_period_ticks,
                    "raw_high_redstone_ticks":self.raw_period_ticks//2,
                    "scope":(f"Isolated {self.raw_period_ticks}-tick counter trial. Full system timing remains unverified."
                             if self.raw_period_ticks in (FAST_PERIOD,PROFILE_58,PROFILE_56) else
                             "Original timing reference only. Folded wires preserve diode order and static delay. Native timing is unverified." if self.folded else
                             "Routed warm-island observations; the direct-counter reference uses the retained cold fixture"),
                    "sample_clock_anchor":"cleared_valid/C",
                    "sample_clock_relative_redstone_ticks":{
                        "cleared_ticket/C":15,"value":13911,"cleared_valid":14130,"cleared_ticket":14051},
                    "routed_warm_raw_counter_input_redstone_ticks":{
                        "cleared_valid/C":402,"value":14313,"cleared_valid":14532,"cleared_ticket":14453},
                    "direct_counter_reference_redstone_ticks":{"cleared_valid/C":401,"value":14312}},
                "input_ports":{name:[asdict(p) for p in v] for name,v in self.input_ports.items()},
                "output_ports":{name:[asdict(p) for p in v] for name,v in self.output_ports.items()},
                "complete_machine_runtime_verified":False}

    def _native_cell_inventory(self):
        local = set()
        kinds = Counter()
        literal_cells = 0
        mirrors = self.metadata.get("stacking", {}).get("mirrored_digits", ())
        flips = self.metadata.get("raised_rows",{}).get("role_flips",())
        reflected = {cell for role,cell in self.role_to_cell.items()
                     if (role.partition(".")[0] in mirrors)!=(role in flips)}
        if self.tall_clock:
            reflected.update(self.role_to_cell[k] for k in ("cleared_valid","cleared_ticket"))
        def count_cell(kind, origin, rotation=0, mirror=False):
            nonlocal literal_cells
            kinds[kind] += 1
            for block in template_for(kind).emitter(Vec3(0,0,0),"counter-cell"):
                point = rotate_point(block.pos,rotation) if rotation else block.pos
                local.add(origin.offset(-point.x if mirror else point.x,point.y,point.z))
                literal_cells += 1
        for name,origin in self.cell_origins.items():
            count_cell(self.cell_types[name],origin,mirror=name in reflected)
        for item in self.metadata["auxiliary"][1:]:
            count_cell(item["type"],self.point(item["origin"]),item["rotation"],item.get("mirror",False))
        return local, kinds, literal_cells

    def native_cell_counts(self):
        """Include the reset tags and publication registers in both backends."""
        local, kinds, literal_cells = self._native_cell_inventory()
        return {"cells":len(self.role_to_cell), "cell_types":dict(kinds),
                "physical_native_cells":sum(kinds.values()),
                "literal_cell_placements":literal_cells,
                "literal_unique_cell_blocks":len(local)}

    def resource_counts(self):
        local, kinds, literal_cells = self._native_cell_inventory()
        chunks = set()
        routes = 0
        for block in self.iter_placements():
            if block.pos not in local:
                routes += 1
                chunks.add((block.pos.x//16,block.pos.z//16))
        if routes + len(local) != self.literal_blocks:
            raise ValueError("native cell inventory differs from the literal counter layout")
        regions = {(x//32,z//32) for x,z in chunks}
        return {**self.manifest(),"cells":len(self.role_to_cell),"cell_types":dict(kinds),
                "physical_native_cells":sum(kinds.values()),
                "literal_cell_placements":literal_cells,"literal_unique_cell_blocks":len(local),
                "exact_child_route_chunks":len(chunks),
                "routing":{"minimum_route_chunks":len(chunks),
                           "minimum_route_region_bytes":4096*len(chunks)+8192*len(regions),
                           "minimum_emitted_route_placements":routes,
                           "maximum_single_net_delay_lower_bound_redstone_ticks":0}}


def place_raw_counter(mapped, *, origin=None, surface_y=-61, maximum_y=285):
    return RawCounterPartition.from_mapped(mapped,origin=origin or Vec3(-124,-60,-36),
                                          surface_y=surface_y,maximum_y=maximum_y)


from ..bounded_system import BoundedPartition


@dataclass(frozen=True)
class CounterReleasePartition(BoundedPartition):
    retimed_issue: bool = False

    def _issue_data(self,placements):
        """Shorten private feedback and output data, preserving every clock.

        Three redundant refreshes lie on the final NOR-to-issue/D run and
        one on its released feedback arm. On the ticket output, 40 spans of
        13 blocks replace 52 spans of 10. Both boundary diodes stay fixed.
        The geometry fingerprint includes the actual states and all pins.
        """
        if not self.retimed_issue:
            yield from placements
            return
        origin = self.origin
        arms = {
            origin.offset(346,15,53):(repeater("north"),DUST),
            origin.offset(299,19,48):(repeater("west"),DUST),
            origin.offset(298,15,62):(repeater("south"),DUST),
            origin.offset(370,11,71):(repeater("north"),DUST),
        }
        diode = repeater("west")
        for offset in range(521):
            old = diode if offset%10==0 else DUST
            new = diode if offset%13==0 else DUST
            arms[origin.offset(579-offset,61,36)] = old,new
        for op in placements:
            pair = arms.pop(op.pos,None)
            if pair is not None:
                old,new = pair
                if op.block!=old:
                    raise ValueError("unrecognized release data stage")
                op = replace(op,block=new)
            yield op
        if arms:
            raise ValueError("missing release data stage")

    def iter_placements(self, *, component=None):
        yield from self._issue_data(super().iter_placements(component=component))

    def native_geometry_fingerprint(self):
        from ..bounded_system import startup_geometry_fingerprint

        module,_ = load_mapped_module(self.graph.source["path"],self.top)
        registers = {cell["connections"]["Q"][0] for cell in module["cells"].values() if cell["type"] == "DFF"}
        _initial_storage(module,registers)
        points = {name:point for name,(point,) in (self.input_ports | self.output_ports).items()}
        for role in ("issue","request_ticket","released"):
            bits = module["netnames"][role]["bits"]
            cell, = (name for name,cell in module["cells"].items()
                     if cell["type"] == "DFF" and cell["connections"]["Q"] == bits)
            for pin,offset in template_for("DFF").pins.items():
                points[f"{role}/{pin}"] = self.cell_origins[cell].offset(offset.x,offset.y,offset.z)
        states = {}
        for block in self._issue_data(self.placed.iter_placements()):
            if states.setdefault(block.pos,block.block) != block.block:
                raise ValueError("conflicting counter-release block states")
        return startup_geometry_fingerprint(states,points,schema="shama-counter-release-native-v1")

    def audit(self):
        super().audit()
        expected = RELEASE_56_SHA if self.retimed_issue else RELEASE_GEOMETRY_SHA256
        if type(self.retimed_issue) is not bool or self.native_geometry_fingerprint()!=expected:
            raise ValueError("counter release differs from the measured native geometry; requalification is required")

    def manifest(self):
        return {**super().manifest(),"native_geometry_sha256":self.native_geometry_fingerprint(),
                **({"issue_feedback_data_ticks_saved":4,"ticket_output_data_ticks_saved":12} if self.retimed_issue else {}),
                "complete_machine_runtime_verified":False}


def place_counter_release(mapped, *, origin=None, surface_y=-61, maximum_y=285,retimed_issue=False):
    from .partition_planner import Graph,build_plan
    from .bounded_facade import place_with_egress

    graph = Graph.read(mapped,"shama_counter_release")
    plan = build_plan(graph,cell_budget=64,boundary_budget=128,domain_budget=128,arity=4)
    placed = place_with_egress(graph,plan,surface_y=surface_y,maximum_y=maximum_y)
    if type(retimed_issue) is not bool:
        raise ValueError("invalid issue clock option")
    result = CounterReleasePartition.from_placed(mapped,"shama_counter_release",plan,placed,
                                                 origin=origin,surface_y=surface_y,maximum_y=maximum_y)
    if retimed_issue:
        result = replace(result,retimed_issue=True)
        result.audit()
    return result
