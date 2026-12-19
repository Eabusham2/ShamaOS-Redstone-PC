"""Tests for reading earlier geometry checkpoints with a compact memo."""
from dataclasses import make_dataclass
import io
import pickle
import struct

import pytest

from shamaos import model
from shamaos.bounded_checkpoint import GeometryReader as StandardReader, checked_stream, sha
from shamaos.geometry_reader import GeometryReader
from shamaos.model import Box, Vec3


def read(data):
    return GeometryReader(io.BytesIO(data)).load()


def test_legacy_aliases_cross_frames_and_survive_compaction(monkeypatch):
    legacy = make_dataclass("Vec3", [(k, int) for k in "xyz"], frozen=True, order=True)
    legacy.__module__ = model.__name__
    points = [legacy(i, -60, i * 700) for i in range(5000)]
    duplicate = legacy(4999, -60, 4999 * 700)
    # Include shared entries below and above 255, duplicate (equal but
    # distinct) values, an aliased tuple and a recursive primitive list.
    ends = (points[0], points[4999])
    cycle = []
    cycle.append(cycle)
    with monkeypatch.context() as patch:
        patch.setattr(model, "Vec3", legacy)
        data = pickle.dumps([points, points[127:257], ends, ends, duplicate, cycle], protocol=5)
    restored = read(data)
    points, selected, a, b, different, cycle = restored
    assert type(points[-1]) is Vec3
    assert a is b and a[0] is points[0] and a[1] is points[4999]
    assert all(selected[i] is points[127+i] for i in range(len(selected)))
    assert different == points[-1] and different is not points[-1]
    assert cycle is cycle[0]
    assert pickle.dumps(restored, protocol=5) == data


@pytest.mark.parametrize("length", [1, 400, 65536])
def test_binary_unicode_and_lengths_are_never_opcodes(length):
    # UTF-8 for U+0094 contains the MEMOIZE byte. Binary fields also include
    # frame, get and stop bytes, including in large unframed fields.
    text = "Δ\u0094⭐\ud800" * length
    raw = b"\x94j.\x95h\x80" * length
    values = [text, raw, text, raw, bytearray(raw), 2**6000, 1.5, frozenset([1, 3])]
    restored = read(pickle.dumps(values, protocol=5))
    assert restored == values
    assert restored[0] is restored[2] and restored[1] is restored[3]


def test_checked_stream_and_ordinary_reader_agree(tmp_path):
    path = tmp_path / "geometry.pickle"
    values = [Box(Vec3(i, i, i), Vec3(i, i + 1, i)) for i in range(2000)]
    path.write_bytes(pickle.dumps(values, protocol=5))
    with checked_stream(path, sha(path)) as stream:
        restored = GeometryReader(stream).load()
        assert stream.read(1) == b""
    with path.open("rb") as stream:
        assert restored == StandardReader(stream).load()
    with pytest.raises(ValueError, match="pinned"):
        with checked_stream(path, "0" * 64) as stream:
            GeometryReader(stream).load()


def test_rejects_forbidden_classes_and_noncanonical_opcodes():
    with pytest.raises(ValueError, match="non-geometry class"):
        read(pickle.dumps(model.BuildPlan(), protocol=5))
    for opcode in (pickle.EXT1, pickle.EXT2, pickle.EXT4, pickle.BINPUT,
                   pickle.LONG_BINPUT, pickle.REDUCE, pickle.BINPERSID):
        with pytest.raises(ValueError, match="unsupported"):
            read(b"\x80\x05" + opcode + b"\x00\x00\x00\x00.")


def test_truncated_corrupt_and_concatenated_streams_rejected():
    data = pickle.dumps(Vec3(1, 2, 3), protocol=5)
    frame = b"\x80\x05\x95"
    for malformed in (
        data[:-1], data + data, data + b"x", data[:4], data[1:],
        frame + struct.pack("<Q", 1 << 40),
        frame + struct.pack("<Q", 2) + b"j.",
        frame + struct.pack("<Q", 2) + b"X.",
        frame + struct.pack("<Q", 2) + b"K\x01",
        frame + struct.pack("<Q", 2) + b"M\x01",
        frame + struct.pack("<Q", 6) + b"j\x00\x00\x00\x00.",
        frame + struct.pack("<Q", 3) + b"N.0",
    ):
        with pytest.raises(ValueError):
            read(malformed)
