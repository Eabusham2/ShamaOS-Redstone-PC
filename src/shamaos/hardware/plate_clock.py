"""Phase-preserving clock controller using stacked local rows and one binary timer."""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass, replace
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path

from ..model import Box, Placement, Vec3
from ..worldio import validate_position
from .binary_counter import BinaryCounterPartition, place_binary_counter
from .clock import PROFILE_42, PROFILE_56
from .clock_taps import TIMING
from .clock_binding import bind_row, verify_phases
from .clock_control import CHILD_TOPS, TOP, _binding
from .clock_shelves import FACE, SHELVES, TOP as TIMER_FLOOR, unit
from .interfaces import RoutingInterfaces
from .memory import DUST, SUPPORT
from .partition_planner import load_mapped_module
from .raw_counter import _identity

SIZE = Vec3(253, 310, FACE + 1)
PLATE_SHA = "925ca1dcd4eee6f6e8d6e870606f49f074fe57f1040e530759ad62ee70486adf"
PLATE_42_SHA = "382a366c358f06a3e66c0ccfc2a7524b5112188a80efcfbad44b7eeff6997883"
HEIGHT_SPLIT = TIMER_FLOOR + 3


def plate_digest(period):
    if type(period) is not int or period not in (PROFILE_42, PROFILE_56):
        raise ValueError("unsupported clock shelf timing")
    return PLATE_42_SHA if period == PROFILE_42 else PLATE_SHA


@dataclass(frozen=True)
class _Rows:
    records: tuple
    contacts: tuple
    gates: tuple
    native: frozenset
    digest: str
    branches: int
    pins: int
    conductors: int
    longest: int


@lru_cache(maxsize=2)
def _rows(period):
    """Check the emitted blocks and all phase contracts before exposing the pins."""
    board = unit(period)
    conductors, longest = board.check()
    pins = verify_phases(board, period)
    if len(board.templates) != 79 or pins != 148:
        raise ValueError("incomplete clock-controller gates")
    shared = {q for k, q in board.contacts.items() if k.startswith("u_raw_counter.")}
    if len(shared) != 5:
        raise ValueError("missing binary timer links")
    shared.update((x, y - 1, z) for x, y, z in tuple(shared))
    if len(shared) != 10:
        raise ValueError("overlapping binary timer contacts")
    for (x, y, z), block in board.blocks.items():
        if not (0 <= x < SIZE.x and 0 <= z < SIZE.z and 0 <= y < HEIGHT_SPLIT):
            raise ValueError("controller shelf leaves its assigned volume")
        if y >= TIMER_FLOOR and z <= 216 and x <= 168 and (x, y, z) not in shared:
            raise ValueError("unassigned controller link enters binary timer")
    for p in shared:
        if board.blocks.pop(p) != (DUST if p[1] == TIMER_FLOOR + 1 else SUPPORT):
            raise ValueError("the timer owns both blocks of each contact")
    records = tuple(sorted(board.blocks.items()))
    digest = sha256()
    for q, b in records:
        digest.update(f"{q}:{b.name}:{b.properties}\n".encode())
    for inventory in (board.templates, board.contacts, board.proof):
        digest.update(json.dumps(inventory, sort_keys=True, separators=(",", ":")).encode())
    if digest.hexdigest() != plate_digest(period):
        raise ValueError(f"unexpected controller geometry {digest.hexdigest()}")
    return _Rows(
        records,
        tuple(board.contacts.items()),
        tuple(board.templates.items()),
        frozenset(board.native),
        digest.hexdigest(),
        len(board.tracks),
        pins,
        conductors,
        longest,
    )


@dataclass(frozen=True)
class _Source:
    path: Path
    identity: tuple
    digest: str

    def check(self):
        if (
            _identity(self.path) != self.identity
            or sha256(self.path.read_bytes()).hexdigest() != self.digest
            or _identity(self.path) != self.identity
        ):
            raise ValueError("mapped control source changed after layout")


def _bind(path, name=None):
    path = Path(path).resolve()
    identity = _identity(path)
    module, description = load_mapped_module(path, CHILD_TOPS[name] if name else TOP)
    source = _Source(path, identity, description["container_sha256"])
    source.check()
    if name:
        bind_row(name, module)
        return source
    return source, _binding(module)


@dataclass(frozen=True)
class PlateClock:
    """One physical island. All external timing uses the fixed terminal coordinates."""

    source: _Source
    rows: tuple
    counter: BinaryCounterPartition
    wrapper_net_count: int
    origin: Vec3
    surface_y: int
    maximum_y: int
    top = TOP

    @property
    def raw_period_ticks(self):
        return self.counter.raw_period_ticks

    plate_clock = True

    @property
    def mapped_parameters(self):
        return {"CORE_DIV_BIT": format(17, "032b")}

    @property
    def bounds(self):
        return Box(self.origin, self.origin.offset(SIZE.x - 1, SIZE.y - 1, SIZE.z - 1))

    @property
    def collision_boxes(self):
        return (
            Box(self.origin, self.origin.offset(SIZE.x - 1, HEIGHT_SPLIT - 1, FACE)),
            Box(self.origin.offset(dy=HEIGHT_SPLIT), self.counter.bounds.max),
        )

    @property
    def probes(self):
        return {name: self.origin.offset(*pt) for name, pt in _rows(self.raw_period_ticks).contacts}

    @property
    def input_ports(self):
        return {name[3:]: (p,) for name, p in self.probes.items() if name.startswith("in.")}

    @property
    def output_ports(self):
        result = {name[4:]: (p,) for name, p in self.probes.items() if name.startswith("out.")}
        result["time_counter"] = self.counter.output_ports["value"]
        return result

    @property
    def cell_types(self):
        kinds = {"u_raw_counter/" + name: kind for name, kind in self.counter.cell_types.items()}
        kinds.update({name: record[0] for name, record in _rows(self.raw_period_ticks).gates})
        return kinds

    @property
    def cell_origins(self):
        origins = {"u_raw_counter/" + k: p for k, p in self.counter.cell_origins.items()}
        origins.update(
            {
                name: self.origin.offset(x, y - 1, z)
                for name, (_, x, y, z, *_) in _rows(self.raw_period_ticks).gates
            }
        )
        return origins

    def audit(self):
        self.source.check()
        if tuple(n for n, _ in self.rows) != tuple(SHELVES):
            raise ValueError("incomplete clock control rows")
        for _, child in self.rows:
            child.check()
        if (
            type(self.counter) is not BinaryCounterPartition
            or self.counter.origin != self.origin.offset(dy=TIMER_FLOOR)
            or self.counter.maximum_y != self.maximum_y
            or self.counter.surface_y != self.surface_y
        ):
            raise ValueError("counter detached from startup, reset or STEP")
        self.counter.audit()
        validate_position(self.origin)
        validate_position(self.bounds.max)
        if not (-64 <= self.surface_y < self.origin.y and self.bounds.max.y <= self.maximum_y <= 319):
            raise ValueError("clock island leaves build limits")
        rows = _rows(self.raw_period_ticks)
        if rows.digest != plate_digest(self.raw_period_ticks):
            raise ValueError("unrecognized controller timing")
        pins = self.probes
        for name, bus in (self.counter.input_ports | self.counter.output_ports).items():
            if name != "value" and (pins["u_raw_counter." + name],) != bus:
                raise ValueError("detached reset or raw clock line")
        contacts = [q for row in (self.input_ports | self.output_ports).values() for q in row]
        if len(contacts) != 78 or len(set(contacts)) != 78:
            raise ValueError("expected all controller contacts")

    def translated(self, offset):
        here = self.origin.offset(offset.x, offset.y, offset.z)
        surface = self.surface_y + offset.y
        maximum = self.maximum_y + offset.y
        # The counter is above the control rows. Its ground and world roof
        # always refer to the same physical system as the rows below.
        result = replace(
            self, origin=here, counter=self.counter.translated(offset), surface_y=surface, maximum_y=maximum
        )
        result.audit()
        return result

    def routing_interfaces(self):
        self.audit()
        low, upper = self.collision_boxes
        owners = {
            p: (upper if pin == "time_counter" else low)
            for pin, row in (self.input_ports | self.output_ports).items()
            for p in row
        }
        if any(p.z != box.max.z or not box.min.y < p.y <= box.max.y for p, box in owners.items()):
            raise ValueError("controller pin outside its protected face")
        blocks = tuple(
            op
            for p in owners
            for op in (
                Placement(p.offset(dy=-1), SUPPORT, "controller-port"),
                Placement(p, DUST, "controller-port"),
            )
        )
        return RoutingInterfaces(
            dict.fromkeys(owners, ("south",)), blocks, owners, (low, upper), self.surface_y + 1
        )

    def iter_placements(self, *, component="clock-control"):
        self.audit()
        for pt, b in _rows(self.raw_period_ticks).records:
            yield Placement(self.origin.offset(*pt), b, component)
        yield from self.counter.iter_placements(component=component)
        self.audit()

    def add_footprint(self, footprint):
        self.audit()
        self.counter.add_footprint(footprint)
        for (x, _, z), _ in _rows(self.raw_period_ticks).records:
            footprint.point(self.origin.x + x, self.origin.z + z)

    def _native_cell_inventory(self):
        cells, kinds, _ = self.counter._native_cell_inventory()
        rows = _rows(self.raw_period_ticks)
        cells.update(self.origin.offset(*p) for p in rows.native)
        kinds.update(rec[0] for _, rec in rows.gates)
        return cells, kinds, len(cells)

    def native_cell_counts(self):
        native = self.counter.native_cell_counts()["literal_unique_cell_blocks"] + len(
            _rows(self.raw_period_ticks).native
        )
        kinds = Counter(self.cell_types.values())
        return dict(
            cells=sum(kinds.values()),
            cell_types=dict(kinds),
            physical_native_cells=sum(kinds.values()),
            literal_cell_placements=native,
            literal_unique_cell_blocks=native,
        )

    def manifest(self):
        self.audit()
        rows = _rows(self.raw_period_ticks)
        counter = self.counter.manifest()
        return dict(
            top=TOP,
            strategy="stacked-binary-clock",
            plate_clock=True,
            bounds=asdict(self.bounds),
            mapped_source_sha256=self.source.digest,
            layout_sha256=rows.digest,
            cell_count=len(self.cell_types),
            wrapper_net_count=self.wrapper_net_count,
            net_count=self.wrapper_net_count
            + counter["net_count"]
            + sum(len(v["wires"]) for k, v in TIMING.items() if k != "control"),
            routing_tracks=counter["net_count"] + rows.branches,
            counter_layout_sha256=counter["layout_sha256"],
            row_sources={name: s.digest for name, s in self.rows},
            collision_boxes=[asdict(b) for b in self.collision_boxes],
            literal_blocks=len(rows.records) + self.counter.literal_blocks,
            additional_interface_blocks=len(rows.records),
            partitions={"u_raw_counter": counter},
            control_rows=dict(
                gates=len(rows.gates),
                timed_paths=rows.pins,
                wire_positions=rows.conductors,
                longest_dust_run=rows.longest,
            ),
            reset_interface=dict(
                minimum_console_pulse_rt=94,
                native_stretcher_taps=40,
                raw_period_rt=self.raw_period_ticks,
                raw_high_rt=self.raw_period_ticks // 2,
            ),
            step_receipt=dict(issued_clock_offset=609, issue_data_offset=146),
            input_ports={n: [asdict(p) for p in bus] for n, bus in self.input_ports.items()},
            output_ports={n: [asdict(p) for p in bus] for n, bus in self.output_ports.items()},
            complete_machine_runtime_verified=False,
            complete_machine_release_eligible=False,
        )

    def resource_counts(self):
        cells, _, _ = self._native_cell_inventory()
        chunks = set()
        routes = total = 0
        for item in self.iter_placements():
            total += 1
            if item.pos not in cells:
                chunks.add((item.pos.x // 16, item.pos.z // 16))
                routes += 1
        data = self.manifest()
        if total != routes + len(cells) or data["literal_blocks"] != total:
            raise ValueError("controller block inventory changed")
        regions = {(x // 32, z // 32) for x, z in chunks}
        return {
            **data,
            **self.native_cell_counts(),
            "exact_child_route_chunks": len(chunks),
            "routing": dict(
                minimum_route_chunks=len(chunks),
                minimum_route_region_bytes=len(chunks) * 4096 + len(regions) * 8192,
                minimum_emitted_route_placements=routes,
                maximum_single_net_delay_lower_bound_redstone_ticks=0,
            ),
        }


def place_plate_clock(
    mapped, children, *, origin=Vec3(0, -60, 0), surface_y=-61, maximum_y=285, raw_period_ticks=PROFILE_56
):
    if set(children) != set(CHILD_TOPS):
        raise ValueError("need the complete mapped clock controller")
    source, count = _bind(mapped)
    rows = tuple((name, _bind(children[name], name)) for name in SHELVES)
    timer = place_binary_counter(
        children["u_raw_counter"],
        origin=origin.offset(dy=TIMER_FLOOR),
        raw_period_ticks=raw_period_ticks,
        surface_y=surface_y,
        maximum_y=maximum_y,
    )
    controller = PlateClock(source, rows, timer, count, origin, surface_y, maximum_y)
    controller.audit()
    return controller
