"""Lower-peak reader for large, trusted protocol-5 placement subtrees.

Use inside bounded_checkpoint.checked_stream. This is an opt-in tradeoff:
read the stream twice to avoid pinning every temporary BUILD state dict
and tuple in the C unpickler's memo. Keep ordinary small files on the
faster bounded_checkpoint.GeometryReader. Deserialization and class checks
remain wholly with that reader.
"""
from __future__ import annotations

from array import array
import io
import pickle
import struct

from .bounded_checkpoint import GeometryReader as _CheckedReader


# Only the binary geometry writer's opcodes are accepted. In particular, no
# explicit memo stores, extension registry, reducers or persistent references.
_STEP = [0] * 256
for _size, _ops in (
    (1, (pickle.NONE, pickle.NEWTRUE, pickle.NEWFALSE, pickle.EMPTY_LIST,
         pickle.APPEND, pickle.APPENDS, pickle.EMPTY_TUPLE, pickle.TUPLE,
         pickle.TUPLE1, pickle.TUPLE2, pickle.TUPLE3, pickle.EMPTY_DICT,
         pickle.SETITEM, pickle.SETITEMS, pickle.EMPTY_SET, pickle.ADDITEMS,
         pickle.FROZENSET, pickle.MARK, pickle.POP, pickle.POP_MARK,
         pickle.STACK_GLOBAL, pickle.BUILD, pickle.NEWOBJ)),
    (2, (pickle.BININT1, pickle.BINGET)),
    (3, (pickle.BININT2,)),
    (5, (pickle.BININT,)),
    (9, (pickle.BINFLOAT,)),
):
    for _opcode in _ops:
        _STEP[ord(_opcode)] = _size

_LENGTH = {
    ord(op): struct.Struct(fmt)
    for fmt, codes in (
        ("<B", (pickle.SHORT_BINUNICODE, pickle.SHORT_BINBYTES, pickle.LONG1)),
        ("<I", (pickle.BINUNICODE, pickle.BINBYTES, pickle.LONG4)),
        ("<Q", (pickle.BINUNICODE8, pickle.BINBYTES8, pickle.BYTEARRAY8)),
    ) for op in codes
}
_MEMO, _GET, _STOP = map(ord, (pickle.MEMOIZE, pickle.LONG_BINGET, pickle.STOP))
_INDEX = struct.Struct("<I")
_FRAME_SIZE = struct.Struct("<Q")
_PROTOCOL = pickle.PROTO + b"\x05"


def _read(stream, size):
    block = stream.read(size)
    if len(block) != size:
        raise ValueError("truncated geometry checkpoint")
    return block


def _rewrite(stream, used, offsets=None):
    """Mark all subsequent GET targets, or emit with the resulting dense IDs."""
    if _read(stream, 2) != _PROTOCOL:
        raise ValueError("expected protocol-5 geometry")
    writing = offsets is not None
    serial = 0
    while True:
        head = _read(stream, 1)
        if head == pickle.FRAME:
            size, = _FRAME_SIZE.unpack(_read(stream, 8))
            if not 0 < size <= 1 << 20:
                raise ValueError("invalid geometry frame size")
            frame = bytearray(_read(stream, size))
        elif ord(head) in _LENGTH:
            # Large UTF-8 and binary fields can fall outside frames. Never
            # scan their bytes as instructions or decode and re-encode them.
            fmt = _LENGTH[ord(head)]
            raw = _read(stream, fmt.size)
            remaining, = fmt.unpack(raw)
            if writing:
                yield head + raw
            while remaining:
                part = _read(stream, min(remaining, 65536))
                remaining -= len(part)
                if writing:
                    yield part
            continue
        else:
            # CPython may leave short runs around a large field unframed.
            code = ord(head)
            size = 5 if code == _GET else 1 if code in (_MEMO, _STOP) else _STEP[code]
            if not size:
                raise ValueError("unsupported geometry opcode")
            frame = bytearray(head + _read(stream, size - 1))

        out = bytearray()
        pos = start = 0
        done = False
        while pos < size:
            code = frame[pos]
            step = _STEP[code]
            if step:
                pos += step
            elif code == _MEMO:
                # Keep the first 256 slots to pass BINGET through unchanged.
                # All later IDs use a bit mask plus a prefix count per word.
                if not writing and serial % 32 == 0:
                    used.append(0xffffffff if serial < 256 else 0)
                if writing and not used[serial >> 5] & (1 << (serial & 31)):
                    out.extend(frame[start:pos])
                    start = pos + 1
                serial += 1
                pos += 1
            elif code == _GET:
                if pos + 5 > size:
                    raise ValueError("truncated geometry reference")
                old, = _INDEX.unpack_from(frame, pos + 1)
                if old >= serial:
                    raise ValueError("unknown geometry reference")
                word, bit = old >> 5, 1 << (old & 31)
                if writing:
                    if not used[word] & bit:
                        raise ValueError("geometry reference changed between passes")
                    new = offsets[word] + (used[word] & (bit - 1)).bit_count()
                    _INDEX.pack_into(frame, pos + 1, new)
                else:
                    used[word] |= bit
                pos += 5
            elif code in _LENGTH:
                fmt = _LENGTH[code]
                if pos + 1 + fmt.size > size:
                    raise ValueError("truncated geometry field")
                length, = fmt.unpack_from(frame, pos + 1)
                pos += 1 + fmt.size + length
            elif code == _STOP and pos + 1 == size:
                if stream.read(1):
                    raise ValueError("trailing checkpoint data")
                done = True
                pos += 1
            else:
                raise ValueError("unsupported geometry opcode or misplaced STOP")
        if pos != size:
            raise ValueError("geometry opcode crosses frame boundary")
        if writing:
            out.extend(frame[start:])
            if out:
                yield pickle.FRAME + _FRAME_SIZE.pack(len(out)) + out
        if done:
            return


class _Frames(io.RawIOBase):
    def __init__(self, frames):
        self.frames = frames
        self.pending = memoryview(_PROTOCOL)

    def readable(self):
        return True

    def readinto(self, buffer):
        if not self.pending:
            self.pending = memoryview(next(self.frames, b""))
        count = min(len(buffer), len(self.pending))
        buffer[:count] = self.pending[:count]
        self.pending = self.pending[count:]
        return count


class GeometryReader:
    """Read one authenticated, seekable stream with a compacted pickle memo."""

    def __init__(self, stream):
        self.stream = stream

    def load(self):
        start = self.stream.tell()
        used = array("I")
        # Pass one yields no data. Never materialize a rewritten checkpoint.
        for _ in _rewrite(self.stream, used):
            raise AssertionError("unexpected output during geometry scan")
        offsets = array("I")
        count = 0
        for mask in used:
            offsets.append(count)
            count += mask.bit_count()
        self.stream.seek(start)
        with io.BufferedReader(_Frames(_rewrite(self.stream, used, offsets))) as filtered:
            return _CheckedReader(filtered).load()
