"""Portable, direct placement of complete, already routed logic partitions.

Each independently compressed record contains plain JSON. A chip carries just
one lowered map, the cuts and signal records that were actually routed, and a
postorder sequence of hierarchy and native wiring records. No class, function,
import, instruction or source pathname is provided by the file.

Only the exporter consumes existing, trusted, pinned placement checkpoints.
Replay uses the ordinary fresh graph, placement, I/O, clock and timing audits.
After sealing, the file *is* the geometry stream. A moved or recolored chip
still uses the versioned native gate, repeater and dust emitters.
"""
from __future__ import annotations

from dataclasses import fields, replace
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
from struct import Struct
from sys import intern
import tempfile
import zlib

from . import bounded_checkpoint as cp
from . import geometry_archive as archive
from . import placement_restart as restart
from .bounded_system import BoundedPartition
from .hardware.memory import repeater
from .hardware.partition_planner import Graph, load_mapped_module
from .machine_timing import component_timing_problem
from .model import Vec3

MAGIC = b"SHAMA-TEMPLATE\x00\x01"
_FRAME = Struct(">cII32s")
_LIMITS = {b"H": 32 << 10, b"M": 16 << 20, b"P": 6 << 20,
           b"N": 8 << 20, b"T": 8 << 20}
_MAX_STORED = 64 << 20
_MAX_EXPANDED = 192 << 20
_MAX_RECORDS = 4096
_PAGE = 384
_CLOCK_STATES = frozenset(repeater("south", delay=d) for d in range(1, 5))
_TABLES = archive._TABLES

# Fixed data schema. A document cannot supply constructor names or attributes.
# Dataclass field order is part of the emitter contract and the file identity.
_TYPES = {
    "chip": cp.EgressCluster, "tile": cp.LocalTile, "circuit": cp.PhysicalNetlist,
    "pin": cp.Endpoint, "wire": cp.RoutedNet, "arm": cp._Escape,
    "rise": cp._GateEscape, "box": cp.Box, "state": cp.BlockState,
}
_FIELDS = {kind: tuple(f.name for f in fields(kind)) for kind in _TYPES.values()}
_TAG = {kind: tag for tag, kind in _TYPES.items()}


def _digest(value):
    return sha256(value).hexdigest()


def _sha(value):
    if type(value) is not str or not re.fullmatch("[0-9a-f]{64}", value):
        raise ValueError("a pinned SHA-256 digest is required")
    return value


def _json(value, *, sort=False):
    return json.dumps(value, sort_keys=sort, separators=(",", ":"), allow_nan=False).encode("ascii")


def _unique(pairs):
    result = {}
    for k, v in pairs:
        if k in result:
            raise ValueError("duplicate template key")
        result[k] = v
    return result


def _number(value):
    raise ValueError("invalid numeric literal in circuit template")


def _parse(raw):
    return json.loads(raw.decode("ascii"), object_pairs_hook=_unique, parse_constant=_number)


def _contract():
    # Whole source bytes keep the template independent of Python's AST dump,
    # local installation directory, Yosys executable and build machine paths.
    files = (*cp._EMITTER_FILES, "hardware/partition_placement.py")
    contract = {name: cp.sha(cp.PACKAGE / name) for name in files}
    schema = {name: _FIELDS[kind] for name, kind in _TYPES.items()}
    return _digest(_json([contract, schema], sort=True))


def _pack(value):
    """Primitive records. Order matters for pins, routes and emitted blocks."""
    t = type(value)
    if t in (str, int, bool, float) or value is None:
        return value
    if t is Vec3:
        return ["p", value.x, value.y, value.z]
    if t is dict:
        if all(type(key) is str for key in value):
            return {key: _pack(v) for key, v in value.items()}
        return ["map", *([_pack(key), _pack(v)] for key, v in value.items())]
    if t is tuple:
        return ["tuple", *map(_pack, value)]
    if t is list:
        return ["list", *map(_pack, value)]
    if t in (set, frozenset):
        return ["set" if t is set else "frozen", *map(_pack, sorted(value))]
    if t in _TAG:
        return [_TAG[t], *(_pack(getattr(value, key)) for key in _FIELDS[t])]
    raise ValueError(f"unsupported circuit data: {t.__name__}")


# Many references name the same gate, and a contact is reused by its pin,
# escape and wire. Reuse immutable values without retaining an entire tree.
_point = lru_cache(maxsize=8192)(Vec3)


def _unpack(obj):
    kind = type(obj)
    if kind is dict:
        return {intern(key): _unpack(value) for key, value in obj.items()}
    if kind is str:
        return intern(obj)
    if kind is not list:
        return obj
    if not obj or type(obj[0]) is not str:
        raise ValueError("missing circuit record tag")
    tag = obj[0]
    if tag == "p":
        if (len(obj) != 4 or type(obj[1]) is not int or type(obj[2]) is not int
                or type(obj[3]) is not int or not -64 <= obj[2] <= 319
                or abs(obj[1]) > 30_000_000 or abs(obj[3]) > 30_000_000):
            raise ValueError("invalid circuit point")
        return _point(obj[1], obj[2], obj[3])
    if tag == "map":
        if any(type(p) is not list or len(p) != 2 for p in obj[1:]):
            raise ValueError("malformed circuit table")
        return _unique((_unpack(k), _unpack(v)) for k, v in obj[1:])
    if tag == "tuple":
        return tuple(map(_unpack, obj[1:]))
    if tag == "list":
        return list(map(_unpack, obj[1:]))
    if tag in ("set", "frozen"):
        values = (set if tag == "set" else frozenset)(map(_unpack, obj[1:]))
        if len(values) != len(obj) - 1:
            raise ValueError("duplicate circuit set member")
        return values
    cls = _TYPES.get(tag)
    if cls is None or len(obj) != len(_FIELDS[cls]) + 1:
        raise ValueError("unknown or malformed circuit declaration")
    value = cls(*map(_unpack, obj[1:]))
    if cls is cp._GateEscape:
        cp.checked_dataclass(value, cls)
    return value


def _record(stream, kind, raw):
    if not 0 < len(raw) <= _LIMITS[kind]:
        raise ValueError("circuit record exceeds its size budget")
    compressed = zlib.compress(raw, 6)
    stream.write(_FRAME.pack(kind, len(raw), len(compressed), sha256(raw).digest()))
    stream.write(compressed)


def _read(stream, size):
    block = stream.read(size)
    if len(block) != size:
        raise ValueError("truncated circuit template")
    return block


class _Records:
    def __init__(self, stream):
        self.stream = stream
        self.budget = _MAX_EXPANDED
        self.stored = _MAX_STORED - len(MAGIC)
        if _read(stream, len(MAGIC)) != MAGIC:
            raise ValueError("unsupported direct circuit format")

    def read(self, kind, *, skip=False):
        label, size, stored, signature = _FRAME.unpack(_read(self.stream, _FRAME.size))
        self.budget -= size
        self.stored -= stored + _FRAME.size
        if (label != kind or not 0 < size <= _LIMITS[kind] or not 0 < stored <= size + 32768
                or self.budget < 0 or self.stored < 0):
            raise ValueError("invalid circuit record kind or size")
        if skip:
            self.stream.seek(stored, 1)
            return
        compressed = _read(self.stream, stored)
        decoder = zlib.decompressobj()
        try:
            raw = decoder.decompress(compressed, size + 1)
        except zlib.error as exc:
            raise ValueError("invalid compressed circuit record") from exc
        if (not decoder.eof or decoder.unconsumed_tail or decoder.unused_data or
                len(raw) != size or sha256(raw).digest() != signature):
            raise ValueError("circuit record differs from the declared bytes")
        return raw

    def finish(self):
        if self.stream.read(1):
            raise ValueError("unexpected trailing circuit data")


def _spec(source_sha256, top, surface_y, maximum_y, period_ticks):
    if (type(top) is not str or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]{0,127}", top)
            or type(surface_y) is not int or type(maximum_y) is not int
            or not -64 <= surface_y < maximum_y <= 319
            or type(period_ticks) is not int or not 1 <= period_ticks < (1 << 53)):
        raise ValueError("invalid circuit top, envelope or clock budget")
    return dict(source_sha256=_sha(source_sha256), top=top, surface_y=surface_y,
                maximum_y=maximum_y, period_ticks=period_ticks, emitter_sha256=_contract())


def _header(records, expected=None):
    data = _parse(records.read(b"H"))
    if type(data) is not dict or set(data) != {
            "identity", "mapped_sha256", "map_sha256", "pages", "clusters", "inventory"}:
        raise ValueError("invalid circuit header")
    _sha(data["mapped_sha256"])
    _sha(data["map_sha256"])
    for key in ("pages", "clusters"):
        if type(data[key]) is not int or not 1 <= data[key] <= _MAX_RECORDS:
            raise ValueError("invalid circuit record count")
    if expected is not None and _json(data["identity"], sort=True) != _json(expected, sort=True):
        raise ValueError("circuit source, emitter, top, envelope or clock does not match")
    return data


def _inventory(part):
    """A recorded value is never a substitute for the live analysis."""
    timing = part.register_timing()
    owner = "u_" + part.top.removeprefix("shama_")
    if problem := component_timing_problem(owner, timing):
        raise ValueError(f"unqualified circuit timing for {part.top}: {problem}")
    manifests = part.manifest()
    proof = dict(
        inputs=manifests["input_ports"], outputs=manifests["output_ports"],
        clocks=sorted(part.input_clock_loads().items()), counts=part.native_cell_counts(),
        timing=timing, contours=part._proof.metadata["contours"], phases=part._proof.metadata["phases"],
    )
    return dict(cells=manifests["cell_count"], blocks=part.circuit_blocks,
                registers=timing["registers"], bounds=manifests["bounds"],
                minimum_ticks=timing.get("minimum_clock_period_ticks"),
                checks_sha256=_digest(_json(_pack(proof), sort=True)))


def _map_bytes(path, top):
    """Drop creator, filenames and unused modules. Preserve all directed pins."""
    module, _ = load_mapped_module(path, top)
    native = {name: {key: cell[key] for key in ("type", "connections", "port_directions")
                     if key in cell} for name, cell in module["cells"].items()}
    ports = {name: dict(direction=port["direction"], bits=port["bits"])
             for name, port in module["ports"].items()}
    # Capture and queue timing bind the public mailbox vectors to each
    # actual DFF Q. Retain those names and bit numbers, never source file
    # annotations or internal compiler-generated wires.
    labels = {name: dict(bits=net["bits"]) for name, net in module.get("netnames", {}).items()
              if not net.get("hide_name") and "/" not in name and "\\" not in name}
    return _json(dict(modules={top: dict(ports=ports, cells=native, netnames=labels)}))


def _pages(plan):
    # Entities are reconstructed by Graph.read. Bound the temporary tree for
    # signal records even when one plan describes an entire processor.
    for key, value in plan.items():
        if key in ("entities", "source"):
            continue
        if type(value) is list:
            for offset in range(0, max(1, len(value)), _PAGE):
                yield _json([key, offset, _pack(value[offset:offset+_PAGE])])
        else:
            yield _json([key, None, _pack(value)])


def _read_plan(records, count, graph):
    plan = dict(entities=graph.entities, source=dict(graph.source))
    for _ in range(count):
        key, offset, raw = _parse(records.read(b"P"))
        if type(key) is not str or key in ("entities", "source"):
            raise ValueError("invalid plan section")
        value = _unpack(raw)
        if offset is None:
            if key in plan or type(value) is list:
                raise ValueError("invalid single-page plan section")
            plan[key] = value
        else:
            if (type(offset) is not int or type(value) is not list or len(value) > _PAGE or
                    (offset == 0) == (key in plan) or offset < 0):
                raise ValueError("invalid plan page")
            output = plan.setdefault(key, [])
            if type(output) is not list or len(output) != offset:
                raise ValueError("incomplete plan pages")
            output.extend(value)
    return plan


def _input_nodes(stream):
    if stream.read(len(archive.MAGIC)) == archive.MAGIC:
        stream.seek(0)
        for children, inherited, node, _ in archive._records(stream):
            yield children, inherited, node
        return
    stream.seek(0)
    # Small trusted local checkpoints may predate the postorder format.
    node = cp.GeometryReader(stream).load()
    if stream.read(1):
        raise ValueError("trailing data in placement input")

    def emit(root):
        archive._check_node(root)
        for child in root.children:
            yield from emit(child)
        yield tuple(child.cluster_id for child in root.children), 0, replace(root, children=())

    yield from emit(node)


def _write_nodes(target, artifact, digest, count):
    written = 0
    with cp.checked_stream(artifact, digest) as stream:
        for children, inherited, node in _input_nodes(stream):
            # Contacts and hierarchy are needed only at seal. Subsequent
            # streamed placement can jump straight to the tile declaration.
            contacts = replace(node, modules={}, facade_modules={})
            _record(target, b"N", _json(_pack((children, inherited, contacts))))
            _record(target, b"T", _json(_pack((node.modules, node.facade_modules))))
            written += 1
    if written != count:
        raise ValueError("geometry does not cover the entire plan")


def _tiles(raw):
    pair = _unpack(_parse(raw))
    if type(pair) is not tuple or len(pair) != 2 or any(type(v) is not dict for v in pair):
        raise ValueError("invalid native tile set")
    for side in pair:
        for tile in side.values():
            cp.checked_dataclass(tile, cp.LocalTile)
            cp.checked_dataclass(tile.physical, cp.PhysicalNetlist)
            if (type(tile.overrides) is not dict or any(type(pt) is not Vec3 or state not in _CLOCK_STATES
                    for pt, state in tile.overrides.items())):
                raise ValueError("invalid native clock override")
            if (type(tile.escapes) is not dict or any(
                    type(point) is not Vec3 or type(arm) not in (cp._Escape, cp._GateEscape)
                    or arm.endpoint != point for point, arm in tile.escapes.items())):
                raise ValueError("invalid circuit wire escape")
    return pair


def _assemble(records, count):
    stack, seen = [], set()
    for _ in range(count):
        ids, mask, node = _unpack(_parse(records.read(b"N")))
        archive._check_node(node)
        if (node.children or node.modules or node.facade_modules or node.cluster_id in seen
                or type(mask) is not int or not 0 <= mask < 1 << len(_TABLES)
                or type(ids) is not tuple or len(ids) > len(stack) or (mask and not ids)
                or any(type(i) is not int for i in ids)):
            raise ValueError("invalid native cluster or inherited contacts")
        seen.add(node.cluster_id)
        start = len(stack) - len(ids)
        children = tuple(stack[start:])
        if tuple(child.cluster_id for child in children) != ids:
            raise ValueError("missing, shared or out-of-order circuit branches")
        del stack[start:]
        node.children = children
        for bit, table in enumerate(_TABLES):
            if mask & (1 << bit):
                inherited, size = {}, 0
                for child in (*children, node):
                    part = getattr(child, table)
                    size += len(part)
                    inherited.update(part)
                if len(inherited) != size:
                    raise ValueError("overlapping circuit contacts")
                setattr(node, table, inherited)
        node.modules, node.facade_modules = _tiles(records.read(b"T"))
        stack.append(node)
    records.finish()
    if len(stack) != 1:
        raise ValueError("a circuit needs exactly one root")
    return stack[0]


class TemplateReader:
    """Geometry reader selected by the sealed FileBackedPartition dispatcher."""
    def __init__(self, stream):
        self.stream = stream

    def _start(self):
        records = _Records(self.stream)
        header = _header(records)
        records.read(b"M", skip=True)
        for _ in range(header["pages"]):
            records.read(b"P", skip=True)
        return records, header["clusters"]

    def load(self):
        records, count = self._start()
        return _assemble(records, count)

    def iter_tiles(self):
        # The caller holds the same external digest and serial lease used by
        # the initial complete audit. The peak here is just one node's tiles.
        records, count = self._start()
        for _ in range(count):
            records.read(b"N", skip=True)
            cells, facades = _tiles(records.read(b"T"))
            for side, modules in ((False, cells), (True, facades)):
                for tile in modules.values():
                    yield side, tile
        records.finish()


def _checked_files(part, pins, spec):
    if type(part) is not cp.FileBackedPartition or part.offset != Vec3(0, 0, 0):
        raise ValueError("direct templates require an unshifted, freshly sealed partition")
    part.audit()
    if ((part.top, part.surface_y, part.maximum_y) !=
            (spec["top"], spec["surface_y"], spec["maximum_y"])):
        raise ValueError("seal and circuit identity differ")
    if any(part._proof.pins.get(p) != v for p, v in pins.items()):
        raise ValueError("the sealed circuit and supplied checkpoints differ")
    timing = part._proof.metadata.get("register_timing")
    if not timing or timing["period_ticks"] != spec["period_ticks"]:
        raise ValueError("the supplied seal has a different clock budget")


def _draft(destination, *, spec, pins, artifact, mapped, bundle, native, inventory, reserve):
    top = spec["top"]
    cp.verify_files(pins)
    graph, plan = restart.load_plan(mapped, pins[str(mapped)], top, bundle, pins[str(bundle)])
    canonical = _map_bytes(mapped, top)
    restart._publish(native, lambda out: out.write(canonical), reserve)
    lowered = Graph.read(native, top)
    # A smaller interchangeable container must preserve every entity,
    # signal, scalar pin, constant tie and port in original bit order.
    if (graph.entities != lowered.entities or graph.signals != lowered.signals
            or graph.constants != lowered.constants or graph.cell_count != lowered.cell_count
            or plan["entities"] != graph.entities):
        raise ValueError("portable map changed the original graph")
    del lowered, graph
    count = sum(max(1, (len(value)+_PAGE-1)//_PAGE) if type(value) is list else 1
                for key, value in plan.items() if key not in ("source", "entities"))
    header = dict(identity=spec, mapped_sha256=pins[str(mapped)], map_sha256=_digest(canonical),
                  pages=count, clusters=len(plan["clusters"]), inventory=inventory)
    if count > _MAX_RECORDS or not 0 < len(plan["clusters"]) <= _MAX_RECORDS:
        raise ValueError("too many circuit records")

    def write(stream):
        stream.write(MAGIC)
        _record(stream, b"H", _json(header, sort=True))
        _record(stream, b"M", canonical)
        for page in _pages(plan):
            _record(stream, b"P", page)
        _write_nodes(stream, artifact, pins[str(artifact)], header["clusters"])
        cp.verify_files(pins)

    restart._publish(destination, write, reserve)
    return header


def _seal(path, digest, expected, mapped, map_digest, cache, *, extra_pins=None):
    return cp._seal_component(
        path, expected_sha256=digest, mapped=mapped, mapped_sha256=map_digest,
        emitter_source_sha256=cp.emitter_source_pins(), cache=cache,
        load_part=lambda: _load(path, digest, expected, mapped), extra_pins=extra_pins,
        reuse_geometry=True, period_ticks=expected["period_ticks"])


def write_template(destination, *, source_sha256, artifact, expected_sha256,
                   mapped, mapped_sha256, graph_plan, graph_plan_sha256, top, surface_y,
                   maximum_y, emitter_source_sha256, period_ticks, sealed=None,
                   reserve_bytes=8 << 30):
    """Export a trusted local placement. A supplied current seal saves one audit.

    The caller pins the complete RTL, toolchain and options as source_sha256.
    Never use an archive's self-reported checksum as the replay authority.
    """
    destination = Path(destination).resolve()
    if destination.exists():
        raise FileExistsError(destination)
    spec = _spec(source_sha256, top, surface_y, maximum_y, period_ticks)
    artifact, mapped, bundle = (Path(path).resolve() for path in (artifact, mapped, graph_plan))
    pins = {str(artifact): _sha(expected_sha256), str(mapped): _sha(mapped_sha256),
            str(bundle): _sha(graph_plan_sha256)}
    cp.verify_producer(emitter_source_sha256)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent, prefix=".chip-") as directory:
        scratch = Path(directory)
        draft, native = scratch/"draft.chip", scratch/"native.json"
        with cp.serial_lease():
            cp.verify_loaded_sources()
            if sealed is not None:
                _checked_files(sealed, pins, spec)
            header = _draft(draft, spec=spec, pins=pins, artifact=artifact, mapped=mapped,
                            bundle=bundle, native=native, inventory=_inventory(sealed) if sealed else {},
                            reserve=reserve_bytes)
        result = draft
        if sealed is None:
            # Audit the compact form of the exact supplied graph, plan and
            # placement. This avoids assembling the full older archive and
            # its unpickler memo in addition to the portable declarations.
            digest = cp.sha(draft)
            part = _seal(draft, digest, spec, native, header["map_sha256"], scratch/"seal",
                         extra_pins=pins)
            try:
                header["inventory"] = _inventory(part)
            finally:
                part.close()

            def publish(stream):
                with cp.checked_stream(draft, digest) as source:
                    _header(_Records(source), spec)
                    stream.write(MAGIC)
                    _record(stream, b"H", _json(header, sort=True))
                    shutil.copyfileobj(source, stream, length=1 << 20)
            result = scratch/"complete.chip"
            restart._publish(result, publish, reserve_bytes)
        else:
            sealed.audit()
        size = result.stat().st_size
        if size > _MAX_STORED:
            raise ValueError("portable circuit exceeds compressed size limit")
        # A caller-supplied seal avoids the second full assembly. Still
        # enforce the same aggregate record budgets as a fresh installation.
        with result.open("rb") as stream:
            records, count = TemplateReader(stream)._start()
            for _ in range(count):
                records.read(b"N", skip=True)
                records.read(b"T", skip=True)
            records.finish()
        cp.verify_files({**pins, **cp.BOOT_SOURCES})
        digest = cp.sha(result)
        result.replace(destination)
    return dict(sha256=digest, source_sha256=source_sha256, top=top, bytes=size, **header)


def _load(path, digest, expected, mapped):
    with cp.checked_stream(path, digest) as stream:
        records = _Records(stream)
        header = _header(records, expected)
        with cp.checked_stream(mapped, header["map_sha256"]):
            graph = Graph.read(mapped, expected["top"])
        if graph.source["container_sha256"] != header["map_sha256"]:
            raise ValueError("circuit graph does not match the native map")
        records.read(b"M", skip=True)
        plan = _read_plan(records, header["pages"], graph)
        if len(plan["clusters"]) != header["clusters"]:
            raise ValueError("circuit plan and placement have different cluster counts")
        placed = _assemble(records, header["clusters"])
        return BoundedPartition(graph, plan, placed, expected["surface_y"], expected["maximum_y"])


def replay_template(path, *, expected_sha256, source_sha256, top, surface_y, maximum_y,
                    period_ticks, cache, reserve_bytes=8 << 30):
    """Open one pinned chip directly, with no Yosys, planner or router call.

    The caller owns the fresh cache directory until part.close(). Only the
    reduced native map and ordinary cell index need scratch space. The chip
    file stays pinned and is streamed directly during exterior assembly.
    """
    path, cache = Path(path).resolve(), Path(cache).resolve()
    expected = _spec(source_sha256, top, surface_y, maximum_y, period_ticks)
    digest = _sha(expected_sha256)
    if path.stat().st_size > _MAX_STORED:
        raise ValueError("oversize direct circuit")
    cache.mkdir(parents=True, exist_ok=False)
    mapped = cache/"native.json"
    part = None
    try:
        with cp.checked_stream(path, digest) as stream:
            records = _Records(stream)
            header = _header(records, expected)
            native = records.read(b"M")
            if not native.startswith(b'{"modules":{') or _digest(native) != header["map_sha256"]:
                raise ValueError("inconsistent direct circuit map")
            restart._publish(mapped, lambda out: out.write(native), reserve_bytes)
            del native
        part = _seal(path, digest, expected, mapped, header["map_sha256"], cache/"seal")
        if _json(_inventory(part), sort=True) != _json(header["inventory"], sort=True):
            raise ValueError("circuit inventory, ports or timing changed on replay")
        part.audit()
        return part
    except BaseException as error:
        if part is not None:
            part.close()
        shutil.rmtree(cache, ignore_errors=True)
        if isinstance(error, (KeyError, TypeError, IndexError, AttributeError,
                              OverflowError, RecursionError, UnicodeError)):
            raise ValueError("malformed direct circuit data") from error
        raise
