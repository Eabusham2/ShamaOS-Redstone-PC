"""Postorder archive for one pinned, hierarchically placed component.

Each record is an independent zlib stream containing one restricted protocol-5
pickle. Its memo dies with the record. Two uint64 lengths describe the raw
and compressed data; a zero pair terminates the archive. Always use the
external checkpoint digest as the authority for the complete byte stream.
"""
from __future__ import annotations

from dataclasses import replace
from hashlib import sha256
import pickle
from struct import Struct
from tempfile import SpooledTemporaryFile
import zlib

from . import bounded_checkpoint as checkpoint
from .hardware.bounded_facade import EgressCluster
from .model import Box


MAGIC = b"SHAMA-GEOMETRY\x00\x01"
_HEADER = Struct("<QQ")
_TABLES = ("terminals", "ports", "shared_contacts", "facade_contacts")
_BLOCK = 1 << 16


def _check_node(node):
    checkpoint.checked_dataclass(node, EgressCluster)
    if (type(node.cluster_id) is not int or node.cluster_id < 0 or type(node.children) is not tuple
            or type(node.bounds) is not Box or type(node.unique_blocks) is not int or node.unique_blocks < 0
            or any(type(getattr(node, name)) is not dict
                   for name in (*_TABLES, "exposed_ports", "modules", "facade_modules", "packing"))):
        raise ValueError("invalid geometry node")


def _same(left, right):
    """Contact records can be equal as dictionaries but differ in field order."""
    if left is right:
        return True
    if type(left) is not type(right):
        return False
    if type(left) is dict:
        return len(left) == len(right) and all(
            _same(a, b) and _same(x, y) for (a, x), (b, y) in zip(left.items(), right.items()))
    if type(left) is tuple:
        return len(left) == len(right) and all(_same(a, b) for a, b in zip(left, right))
    return left == right


def _suffix(node, name):
    """Never infer an inherited prefix from the number of items alone."""
    table = getattr(node, name)
    inherited = sum(len(getattr(child, name)) for child in node.children)
    if not inherited or inherited > len(table):
        return None
    items = iter(table.items())
    for child in node.children:
        for key, value in getattr(child, name).items():
            actual_key, actual_value = next(items)
            if not _same(key, actual_key) or not _same(value, actual_value):
                return None
    return dict(items)


class _Compressed:
    """Feed the pickler straight into zlib, including on write-only sinks."""
    def __init__(self):
        self.encoder = zlib.compressobj(level=1)
        self.data = bytearray()
        self.size = 0

    def write(self, block):
        self.size += len(block)
        self.data.extend(self.encoder.compress(block))
        return len(block)


def _write_node(stream, node):
    changes, mask = {}, 0
    for bit, name in enumerate(_TABLES):
        suffix = _suffix(node, name)
        if suffix is not None:
            changes[name] = suffix
            mask |= 1 << bit
    ids = tuple(child.cluster_id for child in node.children)
    record = (ids, mask, replace(node, children=(), **changes))
    encoded = _Compressed()
    checkpoint.GeometryWriter(encoded, protocol=5).dump(record)
    encoded.data.extend(encoded.encoder.flush())
    stream.write(_HEADER.pack(encoded.size, len(encoded.data)))
    stream.write(encoded.data)


class ChunkedWriter:
    def __init__(self, stream, protocol=5):
        if type(protocol) is not int or protocol != 5:
            raise ValueError("geometry archives require protocol 5")
        self.stream = stream

    def dump(self, node):
        self.stream.write(MAGIC)
        pending, seen = [(node, False)], set()
        while pending:
            current, ready = pending.pop()
            if ready:
                _write_node(self.stream, current)
                continue
            _check_node(current)
            if current.cluster_id in seen:
                raise ValueError("duplicate geometry cluster ID")
            seen.add(current.cluster_id)
            pending.append((current, True))
            pending.extend((child, False) for child in reversed(current.children))
        self.stream.write(_HEADER.pack(0, 0))


def _read(stream, size):
    data = stream.read(size)
    if len(data) != size:
        raise ValueError("truncated geometry archive")
    return data


def _decode(stream, raw_size, remaining):
    # This reader filters protocol opcodes and verifies exact STOP placement
    # before delegating to bounded_checkpoint.GeometryReader.
    from .geometry_reader import GeometryReader

    decoder, digest = zlib.decompressobj(), sha256()
    with SpooledTemporaryFile(max_size=8 << 20) as raw:
        while remaining:
            block = _read(stream, min(remaining, _BLOCK))
            remaining -= len(block)
            digest.update(block)
            while block:
                output = decoder.decompress(block, min(_BLOCK, raw_size + 1))
                if decoder.unused_data or len(output) > raw_size:
                    raise ValueError("extra compressed geometry data")
                raw.write(output)
                raw_size -= len(output)
                block = decoder.unconsumed_tail
        if not decoder.eof or raw_size:
            raise ValueError("invalid geometry record length")
        raw.seek(0)
        record = GeometryReader(raw).load()
    if type(record) is not tuple or len(record) != 3:
        raise ValueError("invalid geometry record")
    ids, mask, node = record
    _check_node(node)
    if (node.children or type(ids) is not tuple or any(type(cid) is not int or cid < 0 for cid in ids)
            or type(mask) is not int or not 0 <= mask < 1 << len(_TABLES) or (mask and not ids)):
        raise ValueError("invalid geometry record children or tables")
    # Validate the local tile classes even on a projection-only pass.
    for _ in checkpoint.tiles(node):
        pass
    return ids, mask, node, digest.digest()


def _records(stream):
    if _read(stream, len(MAGIC)) != MAGIC:
        raise ValueError("unknown geometry archive")
    while True:
        raw, compressed = _HEADER.unpack(_read(stream, _HEADER.size))
        if not raw or not compressed:
            if raw or compressed or stream.read(1):
                raise ValueError("invalid geometry archive terminator or trailing data")
            return
        try:
            record = _decode(stream, raw, compressed)
        except (zlib.error, EOFError, pickle.UnpicklingError, AttributeError,
                TypeError, IndexError, KeyError, OverflowError) as error:
            raise ValueError("invalid geometry archive payload") from error
        yield record


def _assemble(stream, signatures=None):
    """Fold the postorder stack into a tree, or retain just keys for validation."""
    materialize = signatures is None
    stack, seen = [], set()
    for ids, mask, node, digest in _records(stream):
        if node.cluster_id in seen:
            raise ValueError("duplicate geometry cluster ID")
        seen.add(node.cluster_id)
        start = len(stack) - len(ids)
        if start < 0 or tuple(item[0] for item in stack[start:]) != ids:
            raise ValueError("missing, reused or out-of-order geometry child")
        children = stack[start:]
        del stack[start:]
        tables = []
        for bit, name in enumerate(_TABLES):
            own = getattr(node, name)
            if mask & (1 << bit):
                merged = {} if materialize else set()
                size = len(own)
                for _, _, child_tables in children:
                    merged.update(child_tables[bit])
                    size += len(child_tables[bit])
                merged.update(own)
                if len(merged) != size:
                    raise ValueError("overlapping inherited geometry table keys")
                if materialize:
                    setattr(node, name, merged)
                tables.append(merged)
            else:
                tables.append(own if materialize else set(own))
        if materialize:
            node.children = tuple(child[1] for child in children)
        else:
            signatures.append(digest)
        stack.append((node.cluster_id, node if materialize else None, tables))
    if len(stack) != 1:
        raise ValueError("geometry archive requires exactly one root")
    return stack[0][1]


class ChunkedReader:
    def __init__(self, stream):
        self.stream = stream

    def load(self):
        return _assemble(self.stream)

    def iter_tiles(self):
        """Yield (is_facade, tile) in emission order from a seekable archive.

        Check the entire hierarchy before exposing any tile. Retain compressed
        record digests so the second pass cannot substitute a different node.
        """
        start = self.stream.tell()
        signatures = []
        _assemble(self.stream, signatures)
        self.stream.seek(start)
        for expected, (_, _, node, digest) in zip(signatures, _records(self.stream), strict=True):
            if digest != expected:
                raise ValueError("geometry archive changed between passes")
            yield from checkpoint.tiles(node)
