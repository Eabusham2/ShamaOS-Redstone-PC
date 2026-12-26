"""Strict, bounded-memory reading of pinned native tick observations.

Samples are provisional until the iterator reaches and verifies its footer,
EOF, complete file digest and identity. This module grants no physical timing,
whole-machine or release qualification.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import stat
from types import MappingProxyType

SCHEMA = "shama-mchprs-trace-jsonl-v1"
ENGINE_REVISION = "f9e10d2572116bf5dcb9a36a305f28e40641a61a"
TERRAIN_PATCH = "8ebd0e097d07e93a6b2b158e08ad19c2660b0b7e2521c6b6d34a4583a10bfbdc"
CASED_PATCH = "a02e52d085ea8515e513097a3b81260be96d1aa792a4866213270c4229a7fa5f"
OWNED_PATCH = "e83b3c24aac0bec97195972cf7e77ff23b3fd7748b36f6d8bb9b65c60af554a2"
_U64 = (1 << 64) - 1
_HEADER = frozenset(("kind", "schema", "encoding", "source", "imported_stream_sha256",
    "scenario_sha256", "runner_source_sha256", "runner_source_kind", "engine_revision",
    "engine_registry", "engine_registry_patch_sha256", "owned_compiler_patch_sha256",
    "owned_sparse_runtime_source_sha256", "requested_backend", "backend",
    "native_to_runtime_translation_y", "trace_mode", "declared_outputs", "initial_ticks",
    "sample_count", "contacts"))
_FOOTER = frozenset(("kind", "samples", "contacts", "observations", "ticks", "backend",
    "pending_ticks_after_scenario", "has_pending_ticks_after_scenario", "scheduled_ticks_total",
    "peak_pending_ticks", "compiler", "snapshot_requested"))


class TraceError(ValueError):
    """A trace is incomplete, unpinned, changed or inconsistent."""


def _json_equal(left, right):
    """Compare JSON values without Python's bool/int/float coercive equality."""
    kind = type(left)
    if kind is not type(right):
        return False
    if kind is dict:
        if (any(type(key) is not str for key in left) or any(type(key) is not str for key in right)
                or left.keys() != right.keys()):
            return False
        return all(_json_equal(value, right[key]) for key, value in left.items())
    if kind is list:
        return len(left) == len(right) and all(_json_equal(a, b) for a, b in zip(left, right))
    if kind is float:
        return math.isfinite(left) and math.isfinite(right) and left == right
    if kind is type(None) or kind is bool or kind is int or kind is str:
        return left == right
    return False


def _keys(value, expected, label):
    if type(value) is not dict or set(value) != expected:
        raise TraceError(f"{label} has missing, duplicate or unknown fields")


def _integer(value, label, minimum=0):
    if type(value) is not int or not minimum <= value <= _U64:
        raise TraceError(f"{label} must be an exact bounded nonnegative integer")
    return value


def _hash(value, label, optional=False):
    if optional and value is None:
        return
    if (type(value) is not str or len(value) != 64
            or any(c not in "0123456789abcdef" for c in value)):
        raise TraceError(f"{label} requires a lowercase SHA256 pin")


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise TraceError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _invalid_constant(value):
    raise TraceError(f"non-finite JSON number: {value}")


def _decode(raw):
    try:
        return json.loads(raw, object_pairs_hook=_unique, parse_constant=_invalid_constant)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as error:
        raise TraceError("invalid JSONL trace record") from error


def _freeze(value):
    if type(value) is dict:
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if type(value) is list:
        return tuple(_freeze(item) for item in value)
    return value


def _header(value):
    _keys(value, _HEADER, "trace header")
    if value["kind"] != "header" or value["schema"] != SCHEMA or value["encoding"] != "lsb0-hex":
        raise TraceError("unsupported trace schema or bit encoding")
    if value["runner_source_kind"] != "named-sparse-harness-v1":
        raise TraceError("unsupported runner source binding")
    if type(value["source"]) is not dict or not value["source"]:
        raise TraceError("trace requires the exact native world source object")
    for field in ("imported_stream_sha256", "scenario_sha256", "runner_source_sha256"):
        _hash(value[field], field)
    if value["engine_revision"] != ENGINE_REVISION:
        raise TraceError("trace is not from the pinned native engine")
    registry = value["engine_registry"]
    if registry == "unmodified pinned registry":
        if value["engine_registry_patch_sha256"] is not None:
            raise TraceError("unmodified registry cannot claim a terrain patch")
    elif registry == "pinned registry plus explicit native bedrock/dirt/grass states":
        if value["engine_registry_patch_sha256"] != TERRAIN_PATCH:
            raise TraceError("terrain registry patch pin differs")
    elif registry == "pinned registry plus native terrain and tinted glass":
        if value["engine_registry_patch_sha256"] != CASED_PATCH:
            raise TraceError("tinted glass registry patch pin differs")
    else:
        raise TraceError("unsupported native registry")
    if value["owned_compiler_patch_sha256"] not in (None, OWNED_PATCH):
        raise TraceError("owned compiler patch pin differs")
    _hash(value["owned_sparse_runtime_source_sha256"], "owned runtime source", optional=True)
    modes = {"interpreted": "interpreted", "compiled": "compiled_direct"}
    if value["requested_backend"] not in modes or value["backend"] != modes[value["requested_backend"]]:
        raise TraceError("requested and actual trace backend differ")
    if value["backend"] == "compiled_direct" and (value["owned_compiler_patch_sha256"] != OWNED_PATCH
            or value["owned_sparse_runtime_source_sha256"] is None):
        raise TraceError("compiled trace requires prepared owned engine/source pins")
    if type(value["native_to_runtime_translation_y"]) is not int or value["native_to_runtime_translation_y"] != 64:
        raise TraceError("native coordinate translation differs")
    initial = _integer(value["initial_ticks"], "initial ticks")
    samples = _integer(value["sample_count"], "sample count", 1)
    if initial + samples > _U64:
        raise TraceError("total trace tick count overflows")
    declared = _integer(value["declared_outputs"], "declared output count", 1)
    contacts = value["contacts"]
    if type(contacts) is not list or not contacts or len(contacts) > declared:
        raise TraceError("trace contact inventory is incomplete or invalid")
    if value["trace_mode"] not in ("all", "selected") or (value["trace_mode"] == "all" and len(contacts) != declared):
        raise TraceError("trace mode does not match the contact inventory")
    if len(contacts) * samples > _U64:
        raise TraceError("trace observation count overflows")
    names = set()
    for contact in contacts:
        _keys(contact, {"name", "pos"}, "trace contact")
        name, point = contact["name"], contact["pos"]
        if type(name) is not str or not name or name in names:
            raise TraceError("duplicate or invalid trace contact name")
        names.add(name)
        if type(point) is not list or len(point) != 3 or any(type(n) is not int for n in point):
            raise TraceError("trace contact requires exact native integer coordinates")
        if not (-64 <= point[1] <= 319 and -29_999_984 <= point[0] <= 29_999_983
                and -29_999_984 <= point[2] <= 29_999_983):
            raise TraceError("trace contact is outside native world coordinates")


def _compiler(value, backend, snapshot):
    required = {"compile_seconds", "publication_seconds"}
    if backend == "compiled_direct":
        required |= {"finalized_for_snapshot", "domain_chunks", "domain_native_sections",
            "domain_nonempty_sections", "background", "optimize", "io_only", "update"}
    _keys(value, required, "trace backend state")
    for field in ("compile_seconds", "publication_seconds"):
        number = value[field]
        if type(number) not in (int, float) or not math.isfinite(number) or number < 0:
            raise TraceError("invalid native backend duration")
        if backend == "interpreted" and number != 0:
            raise TraceError("interpreted backend cannot claim compiler work")
    if backend == "compiled_direct":
        if type(value["finalized_for_snapshot"]) is not bool or value["finalized_for_snapshot"] != snapshot:
            raise TraceError("compiled snapshot/backend state differs")
        chunks = _integer(value["domain_chunks"], "compiled domain chunks", 1)
        sections = _integer(value["domain_native_sections"], "compiled native sections", 1)
        nonempty = _integer(value["domain_nonempty_sections"], "compiled nonempty sections")
        if sections != chunks * 24 or nonempty > sections:
            raise TraceError("compiled backend changed complete native height inventory")
        if value["background"] != "complete native inert terrain retained in World":
            raise TraceError("compiled backend background contract differs")
        if any(type(value[field]) is not bool or value[field] for field in ("optimize", "io_only", "update")):
            raise TraceError("compiled backend changed native execution rules")


def _identity(value):
    return value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns, value.st_ctime_ns


@dataclass(frozen=True, slots=True)
class TraceSample:
    sequence: int
    tick: int
    bits: bytes
    _indices: object

    def value(self, name):
        index = self._indices[name]
        return bool(self.bits[index // 8] & (1 << (index % 8)))


class TraceReader:
    """Consume a caller-pinned trace with O(contact-count) memory.

    ``expected_header`` must come from independently checked world, scenario,
    runner and engine provenance, never from trusting this file's labels.
    Leaving a context before complete consumption raises ``TraceError``.
    """

    def __init__(self, path, *, expected_sha256, expected_bytes, expected_header):
        self._verified = False
        self._footer = None
        self._stream = None
        self._done = False
        _hash(expected_sha256, "trace file")
        _integer(expected_bytes, "trace byte count", 1)
        try:
            if not _json_equal(expected_header, expected_header):
                raise TraceError("expected header must contain only valid JSON value types")
            encoded = json.dumps(expected_header, allow_nan=False, separators=(",", ":")).encode()
            expected = _decode(encoded)
            _header(expected)
            self.path = Path(path).absolute()
            self._resolved = self.path.resolve(strict=True)
            self._stream = self.path.open("rb")
            info = os.fstat(self._stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size != expected_bytes:
                raise TraceError("trace is not a regular file with the pinned byte count")
            self._initial = _identity(info)
            # Windows CPython 3.12 exposes change time through fstat but creation
            # time through stat as ctime. Retain both complete API snapshots;
            # device, inode, size and mtime must still agree across the APIs.
            self._path_initial = _identity(self.path.stat())
            self._check_identity()
            self._expected_sha256, self._expected_bytes = expected_sha256, expected_bytes
            self._digest, self._bytes, self._samples = hashlib.sha256(), 0, 0
            # Malformed input cannot force an unbounded readline. Legitimate
            # header/contact size comes from the independently supplied binding.
            self._line_limit = max(4096, len(encoded) * 2 + 4096)
            actual = self._record()
            _header(actual)
            if not _json_equal(actual, expected):
                raise TraceError("trace header differs from pinned source/scenario/contacts/backend")
            self._header = _freeze(actual)
            self._contacts = tuple((c["name"], tuple(c["pos"])) for c in actual["contacts"])
            self._indices = MappingProxyType({name: i for i, (name, _) in enumerate(self.contacts)})
            self._packed_bytes = (len(self.contacts) + 7) // 8
        except Exception as error:
            self.close()
            if isinstance(error, TraceError):
                raise
            raise TraceError("cannot open or validate pinned trace header") from error

    @property
    def header(self):
        return self._header

    @property
    def contacts(self):
        return self._contacts

    @property
    def footer(self):
        return self._footer

    @property
    def verified(self):
        return self._verified

    def _check_identity(self):
        try:
            if (self._stream is None or self._stream.closed
                    or self._path_initial[:-1] != self._initial[:-1]
                    or _identity(os.fstat(self._stream.fileno())) != self._initial
                    or _identity(self.path.stat()) != self._path_initial
                    or _identity(self._resolved.stat()) != self._path_initial):
                raise TraceError("trace file identity changed while reading")
        except OSError as error:
            raise TraceError("trace file identity changed while reading") from error

    def _record(self):
        raw = self._stream.readline(self._line_limit + 1)
        if not raw:
            raise TraceError("truncated trace: missing complete footer")
        if len(raw) > self._line_limit or not raw.endswith(b"\n"):
            raise TraceError("oversized or truncated trace record")
        self._bytes += len(raw)
        if self._bytes > self._expected_bytes:
            raise TraceError("trace exceeds pinned byte count")
        self._digest.update(raw)
        value = _decode(raw)
        if type(value) is not dict:
            raise TraceError("trace record is not an object")
        return value

    def __iter__(self):
        return self

    def __next__(self):
        if self._done:
            raise StopIteration
        try:
            if self._stream is None or self._stream.closed:
                raise TraceError("trace reader is closed before verification")
            row = self._record()
            if row.get("kind") == "complete":
                self._finish(row)
                raise StopIteration
            _keys(row, {"kind", "sequence", "tick", "bits"}, "trace sample")
            sequence = _integer(row["sequence"], "sample sequence")
            tick = _integer(row["tick"], "sample tick", 1)
            if (row["kind"] != "sample" or sequence != self._samples
                    or sequence >= self.header["sample_count"]
                    or tick != self.header["initial_ticks"] + sequence + 1):
                raise TraceError("duplicate, missing or reordered actual tick sample")
            encoded = row["bits"]
            if (type(encoded) is not str or len(encoded) != self._packed_bytes * 2
                    or any(c not in "0123456789abcdef" for c in encoded)):
                raise TraceError("invalid packed trace bit length or hexadecimal payload")
            bits = bytes.fromhex(encoded)
            unused = len(self.contacts) % 8
            if unused and bits[-1] >> unused:
                raise TraceError("nonzero unused trace bits")
            self._samples += 1
            return TraceSample(sequence, tick, bits, self._indices)
        except StopIteration:
            raise
        except Exception as error:
            self._verified = False
            self.close()
            if isinstance(error, TraceError):
                raise
            raise TraceError("invalid or changed native trace") from error

    def _finish(self, footer):
        _keys(footer, _FOOTER, "trace footer")
        for field in ("samples", "contacts", "observations", "ticks", "pending_ticks_after_scenario",
                      "scheduled_ticks_total", "peak_pending_ticks"):
            _integer(footer[field], "footer " + field)
        expected = self.header["sample_count"]
        if (self._samples != expected or footer["samples"] != expected
                or footer["contacts"] != len(self.contacts)
                or footer["observations"] != expected * len(self.contacts)
                or footer["ticks"] != self.header["initial_ticks"] + expected
                or footer["backend"] != self.header["backend"]):
            raise TraceError("trace footer dropped contacts, ticks or complete samples")
        pending = footer["pending_ticks_after_scenario"]
        if (type(footer["has_pending_ticks_after_scenario"]) is not bool
                or footer["has_pending_ticks_after_scenario"] != (pending != 0)
                or pending > footer["peak_pending_ticks"]
                or footer["peak_pending_ticks"] > footer["scheduled_ticks_total"]):
            raise TraceError("trace footer pending native backend state differs")
        snapshot = footer["snapshot_requested"]
        if type(snapshot) is not bool or (snapshot and pending):
            raise TraceError("snapshot trace cannot discard active pending work")
        _compiler(footer["compiler"], footer["backend"], snapshot)
        if self._stream.read(1):
            raise TraceError("duplicate footer or trailing trace records")
        if self._bytes != self._expected_bytes or self._digest.hexdigest() != self._expected_sha256:
            raise TraceError("trace whole-file byte count or SHA256 differs from expected pin")
        self._check_identity()
        self._footer = _freeze(footer)
        self._verified = self._done = True

    def close(self):
        if self._stream is not None and not self._stream.closed:
            try:
                if self.verified:
                    self._check_identity()
            except Exception:
                self._verified = False
                raise
            finally:
                self._stream.close()

    def __enter__(self):
        return self

    def __exit__(self, kind, value, traceback):
        self.close()
        if kind is None and not self.verified:
            raise TraceError("trace must be fully consumed and verified before use")

    def __del__(self):
        if self._stream is not None and not self._stream.closed:
            self._stream.close()
