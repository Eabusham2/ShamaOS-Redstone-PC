"""Read only block statistics from the creators' public layout archives.

The user supplies the original ZIPs. No assets are downloaded, extracted,
executed, saved as a world, or redistributed by this tool.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
from zipfile import ZipFile
import zlib

import nbtlib
import numpy as np

ARCHIVES = {
    "IRIS": (
        "ebcedf4f814a48bc052410084b45da4aab5537a69397a295720a01567c3a912c",
        "https://drive.google.com/file/d/1ty4R3TPPf4gbtWCKj2QRdHJr5MXafZWi/view",
    ),
    "AMOGUS": (
        "8767d1e8d962e49721fccd30423eee35e96980e36e0c5a7225efd2c555c6a09a",
        "https://www.mediafire.com/file/fbkuwo2aqg8gigj/3D+Minecraft+in+Minecraft.zip/file",
    ),
}
SIGNALS = frozenset(
    (
        "redstone_wire",
        "repeater",
        "comparator",
        "redstone_torch",
        "redstone_wall_torch",
        "redstone_lamp",
        "redstone_block",
        "target",
        "observer",
        "sticky_piston",
        "piston",
        "iron_trapdoor",
    )
)


def _chunks(archive):
    for member in archive.infolist():
        path = member.filename
        if not re.search(r"(?:^|/)region/r\.-?\d+\.-?\d+\.mca$", path):
            continue
        if re.search(r"(?:^|/)(?:DIM-?1|poi|entities)/", path):
            continue
        blob = archive.read(member)
        for i in range(0, 4096, 4):
            start = int.from_bytes(blob[i : i + 3], "big") * 4096
            if not start:
                continue
            size = int.from_bytes(blob[start : start + 4], "big")
            codec = blob[start + 4]
            data = blob[start + 5 : start + 4 + size]
            if codec in (1, 2):
                data = zlib.decompress(data, 31 if codec == 1 else 15)
            elif codec != 3:
                raise ValueError("unsupported reference region")
            if not any(
                k in data
                for k in (
                    b"redstone",
                    b"repeater",
                    b"comparator",
                    b"trapdoor",
                    b"piston",
                    b"observer",
                    b"target",
                )
            ):
                continue
            tag = nbtlib.File.parse(BytesIO(data))
            yield tag.get("Level", tag)


def _indices(palette, data):
    if len(palette) == 1:
        return np.zeros(4096, dtype=np.uint64)
    bits = max(4, (len(palette) - 1).bit_length())
    stride = 64 // bits
    words = np.asarray(data, dtype=np.uint64)
    if len(words) != (4095 + stride) // stride:
        raise ValueError("unexpected padded section length")
    shifts = np.arange(stride, dtype=np.uint64) * bits
    return ((words[:, None] >> shifts) & ((1 << bits) - 1)).reshape(-1)[:4096]


def _repetition(columns):
    pairs = 0
    runs = Counter()
    for mask in columns.values():
        pairs += (mask & (mask >> 2)).bit_count()
        starts = mask & ~(mask << 2)
        while starts:
            first = starts & -starts
            starts ^= first
            n = 1
            while (first << (2 * n)) & mask:
                n += 1
            runs[n] += 1
    return dict(same_facing_two_above=pairs, runs_at_pitch_two={str(n): runs[n] for n in sorted(runs)})


def measure(key, filename):
    expected, url = ARCHIVES[key]
    content = Path(filename).read_bytes()
    if sha256(content).hexdigest() != expected:
        raise ValueError("expected the exact public layout archive documented in REFERENCE_LAYOUTS.md")
    lanes = {k: defaultdict(int) for k in ("repeater", "comparator")}
    counts = Counter()
    chunks = set()
    low = [10**9] * 3
    high = [-(10**9)] * 3
    with ZipFile(BytesIO(content)) as source:
        for chunk in _chunks(source):
            x, z = int(chunk["xPos"]), int(chunk["zPos"])
            for section in chunk.get("sections", chunk.get("Sections", ())):
                row = section.get("block_states", section)
                palette = row.get("palette", row.get("Palette", ()))
                if not palette:
                    continue
                names = [str(n["Name"]).split(":")[-1] for n in palette]
                if not SIGNALS.intersection(names):
                    continue
                occupied = _indices(palette, row.get("data", row.get("BlockStates", ())))
                ys = 16 * int(section["Y"])
                for i, name in enumerate(names):
                    if name not in SIGNALS:
                        continue
                    offsets = np.flatnonzero(occupied == i)
                    if not len(offsets):
                        continue
                    chunks.add((x, z))
                    counts[name] += len(offsets)
                    places = (16 * x + (offsets & 15), ys + offsets // 256, 16 * z + ((offsets // 16) & 15))
                    for axis, coords in enumerate(places):
                        low[axis] = min(low[axis], int(coords.min()))
                        high[axis] = max(high[axis], int(coords.max()))
                    if name in lanes:
                        facing = str(palette[i]["Properties"]["facing"])
                        for a, b, c in zip(*map(np.ndarray.tolist, places), strict=True):
                            lanes[name][a, c, facing] |= 1 << (b + 64)
    return dict(
        archive=expected,
        source=url,
        minimum=low,
        maximum=high,
        size=[b - a + 1 for a, b in zip(low, high, strict=True)],
        occupied_active_chunks=len(chunks),
        blocks=dict(counts),
        repetitions={k: _repetition(v) for k, v in lanes.items()},
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--iris", type=Path, required=True)
    parser.add_argument("--amogus", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    stats = {k: measure(k, getattr(args, k.lower())) for k in ARCHIVES}
    args.output.write_text(json.dumps(stats, indent=2, sort_keys=True) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
