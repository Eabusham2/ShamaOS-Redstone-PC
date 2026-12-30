"""Bounded-memory assembly of trusted, complete local placement checkpoints.

Every process audits each complete graph before sealing a placement-only cache.
The facade releases that graph and permits one geometry stream at a time.
Neither cache files nor a persisted acceptance label can grant verification.
This adapter does not establish whole-machine timing or runtime acceptance.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import asdict, dataclass, fields, replace
import ast
import gc
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import pickle
import sqlite3
import sys
import threading
import weakref

PACKAGE = Path(__file__).resolve().parent


def sha(path):
    result = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            result.update(block)
    return result.hexdigest()


def _runtime_source_pins():
    # Broad superset of the ordinary bounded geometry emitter and its audits.
    # No revision-only/clean-tree shortcut, and no caller-provided file list.
    paths = sorted(PACKAGE.rglob("*.py"))
    return {str(path): sha(path) for path in paths}


# Pin actual emission dependencies independently of planner-only changes.
# In particular, a faster leaf envelope validator must not invalidate already
# emitted geometry when the cluster class and all route/native emitters agree.
_BASE_EMITTER_FILES = (
    "model.py", "synthesis.py", "hardware/bounded_facade.py",
    "hardware/bounded_interfaces.py", "hardware/interfaces.py",
    "hardware/local_router.py", "hardware/external_router.py",
    "hardware/logic.py", "hardware/memory.py", "hardware/routing.py",
)
_PAIR_EMITTER = "hardware/register_pair.py"
_BRIDGE_EMITTER = "hardware/leaf_bridges.py"
_EMITTER_FILES = (*_BASE_EMITTER_FILES, _PAIR_EMITTER, _BRIDGE_EMITTER)
_PLACEMENT_SYMBOLS = ("PlacementError", "_translate", "_box", "translate_tile", "PlacedCluster")


def _emission_files(package):
    # Preserve the order and exact file set of earlier frozen packages.
    # Their digests are still checked against the reviewed producer list.
    # The live reader always requires the complete dependency set.
    if package != PACKAGE and not (package / _BRIDGE_EMITTER).exists():
        if not (package / _PAIR_EMITTER).exists():
            return _BASE_EMITTER_FILES
        return (*_BASE_EMITTER_FILES, _PAIR_EMITTER)
    return _EMITTER_FILES


def emitter_source_pins(package=None):
    """Read the fixed emission contract from the producer's package tree.

    Pass its frozen ``src/shamaos`` directory when recovering older producer
    artifacts. Planner changes are compatible only when these exact native,
    routing and hierarchy emitters still agree. The caller cannot choose a
    smaller dependency set or override the subsequent whole-component audit.
    """
    package = PACKAGE if package is None else Path(package).resolve()
    pins = {relative: sha(package / relative) for relative in _emission_files(package)}
    relative = "hardware/partition_placement.py"
    tree = ast.parse((package / relative).read_text())
    definitions = {node.name: node for node in tree.body
                   if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))}
    for name in _PLACEMENT_SYMBOLS:
        if name not in definitions:
            raise ValueError(f"producer emission contract is missing {name}")
        node = ast.dump(definitions[name], include_attributes=False)
        pins[f"{relative}:{name}"] = hashlib.sha256(node.encode()).hexdigest()
    return pins


# Complete, ordered _EMITTER_FILES digests. The legacy Vec3 state is unchanged.
# Older PhysicalNetlist records have no narrow_gates field and resolve to
# False. Their original cells, pin coordinates and route emitters are unchanged.
# An unreviewed revision on either side cannot use this import path.
_REVIEWED_PRODUCERS = {
    "0f4bace507f651fcc9a7993229af60ca3ac800b4715185db0023ef9459374947",  # 11a6e27
    "04ea6e164c49ac776f44200c8d372d2b331e4388e045df4d63ec60b2f943de53",  # 503db14
    "35c7d1495bf3e32a4680ae900d90380d4e578b14da7505f7ceebebd5ed3e8126",  # 503db14
    "7638e249c88a16a3ffbbd0c3b1c48b4f49ba766402a0852f36297b39b2a12563",  # 9a18239
    "cdb8da0ff1515773661fce70a3d053314f86646ea67a7924672941c6a7010669",  # 661c6df
    "ade7dcbf57ce37aaaeb728bb095857392c4dca591d594674f7295c2c739a3bb7",  # 904c929
    "fd2ab5a275785e57af75197cc5173233072e2a8a347c0e6cf8323c9bf2ae362b",  # 5d0eab8
    "a7df13fc591d7a3e1d49129019df0329dab0e7208b512aa49b85aeed1f47e474",  # d409ad2
    "d0636191c5dd109caa0dc12e1409471670c24a4e3b4e12c7b2aba9ea62c2fec8",  # 3805719
    "99099b416d1ef6cf1c8012e4ce825de6d446bf1aa3e9ab35c7cdc2ae8fddc1d3",  # 41c7ec3
    "939680ef6b67c7bc94e0b2fb7f3f188ea727be0c487e29122c9cfa79df34a0ef",  # 2567a26
    "266b04e5f4bcb5db13f1a2b954db6db228274d8925fc159d1d0ac3a9a2684933",  # 3036f51
}
# The constant-high support and display probes are outside every partition. The external
# connections are always routed afresh after the component checks.
_REVIEWED_READER = "2527d4280318f79fef9683b3bbbeafda2279cb02e607720580f4bef0f0525f9a"


def _emitter_digest(pins):
    files = _EMITTER_FILES if _BRIDGE_EMITTER in pins else (
        (*_BASE_EMITTER_FILES, _PAIR_EMITTER) if _PAIR_EMITTER in pins else _BASE_EMITTER_FILES)
    return hashlib.sha256("".join(pins[name] for name in files).encode("ascii")).hexdigest()


def verify_producer(expected, producer_package=None):
    """Return source-file pins for one frozen producer, without importing its code."""
    current = emitter_source_pins()
    if producer_package is None:
        if expected != current:
            raise ValueError("producer geometry source pins differ from the current emission contract")
        return {}
    package = Path(producer_package).resolve()
    files = (*_emission_files(package), "hardware/partition_placement.py")
    pins = {str(package / name): sha(package / name) for name in files}
    actual = emitter_source_pins(package)
    verify_files(pins)
    if actual != expected:
        raise ValueError("producer package differs from its recorded source pins")
    if actual != current:
        # The five live placement definitions must still match verbatim
        # after AST normalization, including translation of all child ports.
        if (_emitter_digest(actual) not in _REVIEWED_PRODUCERS
                or _emitter_digest(current) != _REVIEWED_READER
                or any(actual[k] != current[k] for k in actual if k not in _EMITTER_FILES)):
            raise ValueError("unreviewed producer geometry change")
    return pins


BOOT_SOURCES = _runtime_source_pins()

from shamaos.bounded_system import BoundedPartition, _contains
from shamaos.hardware.bounded_facade import EgressCluster
from shamaos.hardware.external_router import _Escape, _GateEscape
from shamaos.hardware.interfaces import RoutingInterfaces
from shamaos.hardware.local_router import LocalTile
from shamaos.hardware.partition_planner import Graph, audit_plan
from shamaos.model import BlockState, Box, Placement, Vec3
from shamaos.resource_accounting import native_cell_inventory
from shamaos.synthesis import Endpoint, PhysicalNetlist, RoutedNet
from shamaos.worldio import validate_position

assert BOOT_SOURCES == _runtime_source_pins(), "source changed while loading emitter"

_TOKEN = object()
_GATE = threading.Lock()
COUNTERS = {"whole_loads": 0, "whole_released": 0, "geometry_loads": 0,
            "geometry_released": 0, "active": 0, "maximum_active": 0}


@contextmanager
def serial_lease():
    # A partially consumed iterator retains its component. Reject a second
    # loader rather than silently permitting two full components in memory.
    if not _GATE.acquire(blocking=False):
        raise ValueError("a whole component audit or placement stream is already active")
    COUNTERS["active"] += 1
    COUNTERS["maximum_active"] = max(COUNTERS["maximum_active"], COUNTERS["active"])
    try:
        yield
    finally:
        COUNTERS["active"] -= 1
        _GATE.release()


def verify_files(pins):
    for path, digest in pins.items():
        if not Path(path).is_file() or sha(path) != digest:
            raise ValueError(f"pinned component file/source changed: {path}")


def verify_loaded_sources():
    for name, module in tuple(sys.modules.items()):
        if name == "shamaos" or name.startswith("shamaos."):
            path = getattr(module, "__file__", None)
            if path is not None and str(Path(path).resolve()) not in BOOT_SOURCES:
                raise ValueError(f"loaded geometry/audit module is outside the pinned source tree: {name}")


@contextmanager
def checked_stream(path, digest):
    # Hash the SAME open file descriptor that will be decoded. A path swap is
    # rejected on return as well; no graph is loaded from an unchecked stream.
    with Path(path).open("rb") as stream:
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
        if actual != digest:
            raise ValueError(f"pinned component file/source changed: {path}")
        stream.seek(0)
        yield stream
        stream.seek(0)
        if hashlib.file_digest(stream, "sha256").hexdigest() != digest or sha(path) != digest:
            raise ValueError(f"pinned component file/source changed while reading: {path}")


def publish_pickle(path, value, *, pickler=pickle.Pickler):
    temporary = path.with_suffix(path.suffix + ".partial")
    with temporary.open("xb") as stream:
        pickler(stream, protocol=5).dump(value)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)
    # Python cannot open a Windows directory through os.open. The cache file
    # is still synced before atomic replacement; POSIX also syncs its directory.
    if sys.platform != "win32":
        descriptor = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def checked_dataclass(value, exact):
    if type(value) is not exact:
        raise ValueError(f"only ordinary {exact.__name__} data is supported")
    keys = {field.name for field in fields(exact)}
    if exact is LocalTile:
        if "row_offsets" not in vars(value):
            value.row_offsets = {}
        if "lower_bits" not in vars(value):
            value.lower_bits = frozenset()
        if type(value.lower_bits) is not frozenset or value.lower_bits:
            from .hardware.leaf_trunks import verify_lower_rows
            verify_lower_rows(value)
        shifts = value.row_offsets
        if (type(shifts) is not dict or any(
                type(bit) is not int or bit not in value.tracks or type(d) is not int or d <= 0
                or bit in value.clock_delays or bit in value._balanced_positions
                for bit,d in shifts.items())):
            raise ValueError("invalid local row adjustments")
    if exact is _GateEscape and (value.early_rise is not True or value.escape_x is not None
                                 or value.wall_lead_z is not None or value.branch_direction != -1):
        raise ValueError("invalid rising gate approach")
    if exact is PhysicalNetlist:
        if "cell_poses" not in vars(value):
            value.cell_poses = {}
        # Older archives had only the original gate shapes. An absent
        # selector means precisely that shape, never the current default.
        for field in ("narrow_gates","narrow_registers","narrow_drivers","packed_cells",
                      "folded_gates","folded_registers"):
            if field not in vars(value):
                setattr(value,field,False)
            if type(getattr(value,field)) is not bool:
                raise ValueError("invalid physical gate layout selection")
        if (value.folded_gates or value.folded_registers) and not value.packed_cells:
            raise ValueError("folded gates require the packed gate layout")
        value.check_poses()
    if set(vars(value)) != keys:
        raise ValueError(f"only ordinary {exact.__name__} data is supported")


def tiles(node):
    checked_dataclass(node, EgressCluster)
    for child in node.children:
        yield from tiles(child)
    for facade, modules in ((False, node.modules), (True, node.facade_modules)):
        for tile in modules.values():
            checked_dataclass(tile, LocalTile)
            checked_dataclass(tile.physical, PhysicalNetlist)
            yield facade, tile


_GEOMETRY_TYPES = (EgressCluster, LocalTile, PhysicalNetlist, Endpoint, RoutedNet,
                   _Escape, _GateEscape, Vec3, Box, BlockState)
_GEOMETRY_GLOBALS = {(kind.__module__, kind.__name__): kind for kind in _GEOMETRY_TYPES}


class GeometryWriter(pickle.Pickler):
    def reducer_override(self, value):
        if type(value) in _GEOMETRY_TYPES or any(value is kind for kind in _GEOMETRY_TYPES):
            return NotImplemented
        raise ValueError(f"non-geometry object in placement-only cache: {type(value).__name__}")


class GeometryReader(pickle.Unpickler):
    def find_class(self, module, name):
        # A projection cannot sneak a mapped Graph or plan-owning partition
        # back into the emission process. Primitive containers are pickle ops.
        kind = _GEOMETRY_GLOBALS.get((module, name))
        if kind is None:
            raise ValueError(f"non-geometry class in placement-only cache: {module}.{name}")
        return kind


_LARGE_GEOMETRY_BYTES = 128 << 20


def geometry_reader(size, path=None):
    """Use a second read for large subtrees to release single-use memo entries."""
    if path is not None:
        from .geometry_archive import ChunkedReader, MAGIC
        with Path(path).open("rb") as source:
            signature = source.read(len(MAGIC))
        if signature == MAGIC:
            return ChunkedReader
        if signature == b"SHAMA-TEMPLATE\x00\x01":
            from .direct_tiles import TemplateReader
            return TemplateReader
    if size >= _LARGE_GEOMETRY_BYTES:
        from .geometry_reader import GeometryReader as CompactReader
        return CompactReader
    return GeometryReader


def move(point, delta):
    return point.offset(delta.x, delta.y, delta.z)


def move_box(box, delta):
    return Box(move(box.min, delta), move(box.max, delta))


def move_contract(contract, delta):
    return RoutingInterfaces({move(p, delta): faces for p, faces in contract.access.items()},
        tuple(replace(block, pos=move(block.pos, delta)) for block in contract.obstacles),
        {move(p, delta): move_box(box, delta) for p, box in contract.endpoint_bounds.items()},
        tuple(move_box(box, delta) for box in contract.obstacle_bounds), contract.minimum_y + delta.y)


class CellIndex:
    def __init__(self, path):
        self.path = path
        self.connection = None
        self.verified_stat = stat_key(path)

    def db(self):
        if self.connection is None:
            self.connection = sqlite3.connect(self.path.as_uri() + "?mode=ro&immutable=1", uri=True)
            self.connection.execute("PRAGMA cache_size=-1024")
        return self.connection


class CellMap(Mapping):
    def __init__(self, facade, kinds):
        self.facade, self.kinds = facade, kinds

    def __len__(self):
        return self.facade._proof.metadata["counts"]["cells"]

    def __iter__(self):
        for name, _ in self.items():
            yield name

    def __getitem__(self, name):
        self.facade._quick_index_guard()
        row = self.facade._proof.index.db().execute("SELECT kind,x,y,z FROM cells WHERE name=?", (name,)).fetchone()
        if row is None:
            raise KeyError(name)
        return row[0] if self.kinds else move(Vec3(*row[1:]), self.facade.offset)

    def items(self):
        self.facade.audit()
        cursor = self.facade._proof.index.db().execute("SELECT name,kind,x,y,z FROM cells ORDER BY sequence")
        try:
            for name, kind, x, y, z in cursor:
                yield name, kind if self.kinds else move(Vec3(x, y, z), self.facade.offset)
        finally:
            cursor.close()
        self.facade.audit()


@dataclass(frozen=True)
class _Proof:
    token: object
    pins: dict
    metadata: dict
    index: CellIndex
    geometry: Path
    graph_ref: object
    verified_files: dict


def stat_key(path):
    value = path.stat()
    return value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns, value.st_ctime_ns


def _file_state(pins):
    """Only for repeated access to already-sealed, in-process metadata."""
    try:
        return {path: (digest, stat_key(Path(path))) for path,digest in pins.items()}
    except OSError as error:
        raise ValueError(f"pinned component file/source changed: {error.filename}") from error


@dataclass(frozen=True)
class FileBackedPartition:
    _proof: _Proof
    offset: Vec3 = Vec3(0, 0, 0)
    use_contours: bool = False

    def audit(self):
        self._check_identity()
        verify_files(self._proof.pins)

    def _check_identity(self):
        if type(self._proof) is not _Proof or self._proof.token is not _TOKEN:
            raise ValueError("component requires a fresh whole-component audit in this process")
        verify_loaded_sources()
        if self._proof.graph_ref() is not None:
            raise ValueError("mapped graph was unexpectedly retained by the facade")
        if not -64 <= self.surface_y < self.bounds.min.y <= self.bounds.max.y <= self.maximum_y <= 319:
            raise ValueError("bounded partition leaves its above-grass routing envelope")
        validate_position(self.bounds.min)
        validate_position(self.bounds.max)

    def _metadata_guard(self):
        # Port projections and rigid translations consume only the metadata
        # captured at sealing. Avoid hashing the entire geometry at every
        # such lookup. Explicit audits and streams still check actual bytes.
        self._check_identity()
        if _file_state(self._proof.pins) != self._proof.verified_files:
            verify_files(self._proof.pins)

    def _quick_index_guard(self):
        index = self._proof.index
        if stat_key(index.path) != index.verified_stat:
            # macOS can update metadata without changing content. A changed
            # signature forces the full exact digest, never silent acceptance.
            verify_files({str(index.path): self._proof.pins[str(index.path)]})
            index.verified_stat = stat_key(index.path)

    @property
    def top(self): return self._proof.metadata["manifest"]["top"]
    @property
    def surface_y(self): return self._proof.metadata["surface_y"]
    @property
    def maximum_y(self): return self._proof.metadata["maximum_y"]
    @property
    def bounds(self): return move_box(self._proof.metadata["bounds"], self.offset)
    @property
    def collision_boxes(self):
        if not self.use_contours:
            return (self.bounds,)
        return tuple(move_box(box, self.offset) for box in self._proof.metadata["contours"])
    @property
    def origin(self): return self.bounds.min
    @property
    def input_ports(self):
        return {name: tuple(move(p, self.offset) for p in pins)
                for name, pins in self._proof.metadata["input_ports"].items()}
    @property
    def output_ports(self):
        return {name: tuple(move(p, self.offset) for p in pins)
                for name, pins in self._proof.metadata["output_ports"].items()}
    @property
    def cell_origins(self): return CellMap(self, False)
    @property
    def cell_types(self): return CellMap(self, True)

    def native_cell_counts(self):
        self._metadata_guard()
        return deepcopy(self._proof.metadata["counts"])

    def input_clock_loads(self):
        self._metadata_guard()
        return dict(self._proof.metadata["clock_loads"])

    def register_timing(self):
        self._metadata_guard()
        return deepcopy(self._proof.metadata.get("register_timing"))

    @property
    def circuit_blocks(self):
        return self._proof.metadata["circuit_blocks"]

    def close(self):
        """Release this component's temporary read-only cell index."""
        index = self._proof.index
        if index.connection is not None:
            index.connection.close()
            index.connection = None

    def translated(self, offset):
        result = replace(self, offset=move(self.offset, offset))
        result._metadata_guard()
        return result

    def manifest(self):
        self._metadata_guard()
        result = deepcopy(self._proof.metadata["manifest"])
        if self.use_contours:
            result["collision_bands"] = [asdict(b) for b in self.collision_boxes]
        result.update(bounds=asdict(self.bounds),
            input_ports={name: [asdict(p) for p in pins] for name, pins in self.input_ports.items()},
            output_ports={name: [asdict(p) for p in pins] for name, pins in self.output_ports.items()})
        return result

    def routing_interfaces(self):
        self._metadata_guard()
        ports = replace(move_contract(self._proof.metadata["routing"], self.offset),
                        minimum_y=self.surface_y + 1)
        if not self.use_contours:
            return ports
        bands = self.collision_boxes
        owners = {}
        for pin in ports.access:
            matching = [box for box in bands if _contains(box, pin) and pin.z == box.max.z]
            if len(matching) != 1:
                raise ValueError("interlocked placement buried an original south-facing pin")
            owners[pin] = matching[0]
        return replace(ports, obstacle_bounds=bands, endpoint_bounds=owners)

    def add_footprint(self, footprint):
        with serial_lease():
            self.audit()
            source = self._proof.geometry
            with checked_stream(source, self._proof.pins[str(source)]) as stream:
                reader = geometry_reader(source.stat().st_size, source)(stream)
                if hasattr(reader, "iter_tiles"):
                    for _, tile in reader.iter_tiles():
                        footprint.add_tile(tile, self.offset)
                else:
                    tree = reader.load()
                    checked_dataclass(tree, EgressCluster)
                    footprint.add_cluster(tree, self.offset)
                    del tree
            self.audit()

    def iter_placements(self, *, component=None):
        with serial_lease():
            self.audit()
            envelope = self.bounds
            bands = self.collision_boxes if self.use_contours else ()
            component = component or f"bounded-{self.top}"
            tree = emitter = reader = None
            try:
                with checked_stream(self._proof.geometry, self._proof.pins[str(self._proof.geometry)]) as stream:
                    path = self._proof.geometry
                    reader = geometry_reader(path.stat().st_size, path)(stream)
                    if hasattr(reader, "iter_tiles"):
                        emitter = (block for _, tile in reader.iter_tiles() for block in tile.iter_placements())
                    else:
                        tree = reader.load()
                        checked_dataclass(tree, EgressCluster)
                        emitter = tree.iter_placements()
                    COUNTERS["geometry_loads"] += 1
                    reference = weakref.ref(tree if tree is not None else reader)
                    while True:
                        try:
                            block = next(emitter)
                        except StopIteration:
                            break
                        point = move(block.pos, self.offset)
                        if not _contains(envelope, point) or not self.surface_y < point.y <= self.maximum_y:
                            raise ValueError("bounded emitted block leaves the declared above-grass envelope")
                        if bands and not any(_contains(box, point) for box in bands):
                            raise ValueError("bounded block outside the verified collision bands")
                        validate_position(point)
                        yield replace(block, pos=point, component=f"{component}:{block.component}")
                self.audit()
            finally:
                if emitter is not None:
                    emitter.close()
                emitter = None
                reader = None
                tree = None
                gc.collect()
                if "reference" in locals():
                    if reference() is not None:
                        raise ValueError("placement tree retained after stream close")
                    COUNTERS["geometry_released"] += 1


def seal_partition(artifact, *, expected_sha256, mapped, mapped_sha256,
                   emitter_source_sha256, cache, producer_package=None):
    """Audit one whole retained component, then release its graph and plan.

    Expected hashes come from the producer handoff, never from an acceptance
    Boolean. Persisted proof reports cannot be loaded as sealed components.
    """
    artifact, mapped = Path(artifact).resolve(), Path(mapped).resolve()
    def load_part():
        with checked_stream(artifact, expected_sha256) as stream:
            part = pickle.load(stream)
        checked_dataclass(part, BoundedPartition)
        return part
    return _seal_component(artifact, expected_sha256=expected_sha256, mapped=mapped,
        mapped_sha256=mapped_sha256, emitter_source_sha256=emitter_source_sha256,
        cache=cache, load_part=load_part, producer_package=producer_package)


def seal_placement(artifact, *, expected_sha256, mapped, mapped_sha256,
                   graph_plan, graph_plan_sha256, top, surface_y, maximum_y,
                   emitter_source_sha256, cache, producer_package=None, reuse_geometry=False,
                   period_ticks=None):
    """Seal a pinned EgressCluster and separate pinned ``(Graph, plan)`` bundle.

    The bundle's cached Graph is discarded before rebuilding from the actual
    mapped bytes. Its path and claimed content identity cannot grant coverage.
    The complete retained plan and unchanged geometry must pass current audits;
    no whole-partition pickle or persisted acceptance label is produced.
    """
    if (graph_plan is None or not isinstance(graph_plan_sha256, str)
            or len(graph_plan_sha256) != 64
            or any(c not in "0123456789abcdef" for c in graph_plan_sha256)):
        raise ValueError("pinned graph/plan path and SHA256 pin are required together")
    if not isinstance(top, str) or not top:
        raise ValueError("an explicit mapped top is required")
    if (type(surface_y) is not int or type(maximum_y) is not int
            or not -64 <= surface_y < maximum_y <= 319):
        raise ValueError("an explicit valid above-grass world envelope is required")
    artifact, mapped = Path(artifact).resolve(), Path(mapped).resolve()
    graph_plan = Path(graph_plan).resolve()
    def load_part():
        from .placement_restart import _PlanReader, _read
        bundle = _read(graph_plan, graph_plan_sha256, _PlanReader)
        if type(bundle) is not tuple or len(bundle) != 2 or type(bundle[1]) is not dict:
            raise ValueError("ordinary complete (Graph, plan) bundle required")
        cached_graph, plan = bundle
        checked_dataclass(cached_graph, Graph)
        cached_ref = weakref.ref(cached_graph)
        bundle = cached_graph = None
        gc.collect()
        if cached_ref() is not None:
            raise ValueError("cached Graph retained by graph/plan bundle")
        # Hash before decoding and check both the open input and pathname again.
        # A relocated byte-identical map is the fresh graph's actual source.
        with checked_stream(mapped, mapped_sha256):
            graph = Graph.read(mapped, top)
        if graph.source["container_sha256"] != mapped_sha256 or graph.source["top"] != top:
            raise ValueError("fresh graph does not match pinned mapped source/top")
        try:
            source = plan["source"]
            if (type(source) is not dict or {k: v for k, v in source.items() if k != "path"}
                    != {k: v for k, v in graph.source.items() if k != "path"}):
                raise ValueError("retained plan provenance does not match actual pinned mapped source")
            audit_plan(graph, plan)
        except (KeyError, IndexError, TypeError) as error:
            raise ValueError("ordinary complete graph/plan records required") from error
        placed = _read(artifact, expected_sha256, geometry_reader(artifact.stat().st_size, artifact))
        checked_dataclass(placed, EgressCluster)
        return BoundedPartition(graph, plan, placed, surface_y, maximum_y)
    return _seal_component(artifact, expected_sha256=expected_sha256, mapped=mapped,
        mapped_sha256=mapped_sha256, emitter_source_sha256=emitter_source_sha256,
        cache=cache, load_part=load_part, extra_pins={str(graph_plan): graph_plan_sha256},
        producer_package=producer_package, reuse_geometry=reuse_geometry, period_ticks=period_ticks)


def _seal_component(artifact, *, expected_sha256, mapped, mapped_sha256,
                    emitter_source_sha256, cache, load_part, extra_pins=None, producer_package=None,
                    reuse_geometry=False, period_ticks=None):
    """Share the real whole-component audit and geometry-only projection."""
    producer_pins = verify_producer(emitter_source_sha256, producer_package)
    cache = Path(cache).resolve()
    pins = {**producer_pins, **BOOT_SOURCES, str(artifact): expected_sha256, str(mapped): mapped_sha256,
            **(extra_pins or {})}
    with serial_lease():
        verify_loaded_sources()
        verify_files(pins)
        cache.mkdir(parents=True, exist_ok=False)
        part = None
        try:
            part = load_part()
            checked_dataclass(part, BoundedPartition)
            if type(part.graph) is not Graph:
                raise ValueError("ordinary complete mapped Graph required")
            if (Path(part.graph.source["path"]).resolve() != mapped
                    or part.graph.source["container_sha256"] != mapped_sha256):
                raise ValueError("retained component does not match pinned mapped source")
            # Call the real class method, not any caller-supplied acceptance
            # method/flag. This includes all-root graph/plan/placement/egress
            # conservation, original port vectors, and exact fresh clock replay.
            BoundedPartition.audit(part)
            graph_ref = weakref.ref(part.graph)
            COUNTERS["whole_loads"] += 1
            index_path = cache / "cells.sqlite"
            kinds, count = Counter(), 0
            with sqlite3.connect(index_path) as database:
                database.execute("CREATE TABLE cells (sequence INTEGER PRIMARY KEY,name TEXT UNIQUE NOT NULL,kind TEXT NOT NULL,x INTEGER,y INTEGER,z INTEGER)")
                for facade, tile in tiles(part.placed):
                    if facade:
                        if tile.physical.cell_origins or tile.physical.cell_types:
                            raise ValueError("facade unexpectedly contains native cells")
                        continue
                    if tile.physical.cell_origins.keys() != tile.physical.cell_types.keys():
                        raise ValueError("native cell origin/type inventory differs")
                    for name, point in tile.physical.cell_origins.items():
                        kind = tile.physical.cell_types[name]
                        database.execute("INSERT INTO cells VALUES (?,?,?,?,?,?)", (count, name, kind, point.x, point.y, point.z))
                        kinds[tile.physical.cell_variant(name)] += 1
                        count += 1
            database.close()
            if count != part.graph.cell_count:
                raise ValueError("complete mapped/native cell inventory differs")
            from .hardware.contours import profile_boxes
            from .chunk_phases import profile_component
            metadata = deepcopy({"manifest": part.manifest(), "bounds": part.bounds,
                "contours": profile_boxes(part.placed, pockets=True),
                "phases": profile_component(part.placed),
                "circuit_blocks": part.placed.unique_blocks,
                "clock_loads": part.input_clock_loads(),
                "surface_y": part.surface_y, "maximum_y": part.maximum_y,
                "input_ports": part.input_ports, "output_ports": part.output_ports,
                "routing": part.routing_interfaces(),
                "counts": native_cell_inventory(kinds)})
            if period_ticks is not None:
                from .hardware.register_timing import analyze_register_timing
                metadata["register_timing"] = analyze_register_timing(
                    part.plan, part.placed, period_ticks=period_ticks, include_transfers=True)
                if part.top == "shama_input":
                    from .hardware.input_timing import analyze_input_timing, uses_core_ack
                    core_ack = uses_core_ack(metadata["register_timing"]["registers"])
                    metadata["register_timing"]["input_fifo"] = analyze_input_timing(
                        part.plan, part.placed, core_ack=core_ack, period_ticks=period_ticks)
                elif part.top == "shama_input_capture":
                    from .hardware.capture_timing import analyze_capture_timing
                    metadata["register_timing"]["mailboxes"] = analyze_capture_timing(part.plan, part.placed)
            if reuse_geometry:
                # A standalone geometry stream already passed the restricted
                # reader. Keep its original pin, never a second whole copy.
                geometry = artifact
            else:
                geometry = cache / "placements.pickle"
                publish_pickle(geometry, part.placed, pickler=GeometryWriter)
            # Both writing and later reading forbid Graph/partition classes.
            # No second placement tree is loaded while the whole part lives.
            if not reuse_geometry:
                pins[str(geometry)] = sha(geometry)
            pins[str(index_path)] = sha(index_path)
            verified = _file_state(pins)
            verify_files(pins)
            if _file_state(pins) != verified:
                raise ValueError("pinned component file/source changed during sealing")
        finally:
            part = tile = None
            gc.collect()
        if graph_ref() is not None:
            raise ValueError("mapped Graph retained after serial audit")
        COUNTERS["whole_released"] += 1
    result = FileBackedPartition(_Proof(_TOKEN, pins, metadata, CellIndex(index_path), geometry, graph_ref, verified))
    result._metadata_guard()
    return result

