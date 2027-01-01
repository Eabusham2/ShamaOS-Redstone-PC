"""Add framed glass panels around completed circuits without touching their blocks."""
from __future__ import annotations

from collections import Counter, OrderedDict
from contextlib import closing
from dataclasses import dataclass
from functools import lru_cache
import sqlite3
import zlib

from ..model import BlockState, Box, Placement, Vec3
from .appearance import CONCRETE, PALETTE
from .controls import control_interaction_descriptor

STAGE = "component-casings"
TINT = BlockState.of("minecraft:tinted_glass")
STAINED = {color: BlockState.of(f"minecraft:{color}_stained_glass") for color in CONCRETE}

# One bit per original coordinate, including explicitly reserved air. Keep
# the same X, Z, Y ordering as the native writer's chunk ownership masks.
_PAGE = 384 * 32
_ALL = (1 << (8 * _PAGE)) - 1
_X0 = _ALL // 65535
_Z0 = _ALL // ((1 << 256) - 1) * 65535


class _Footprint:
    """Bounded write cache for the original circuit. Never index the new panels."""

    def __init__(self, db, capacity=512):
        self.db = db
        self.capacity = capacity
        self.pages = OrderedDict()
        db.execute("CREATE TABLE occupied (x INTEGER, z INTEGER, bits BLOB, PRIMARY KEY(x,z)) WITHOUT ROWID")

    def _read(self, key):
        row = self.db.execute("SELECT bits FROM occupied WHERE x=? AND z=?", key).fetchone()
        return zlib.decompress(row[0]) if row else None

    def _flush_one(self):
        key, bits = self.pages.popitem(last=False)
        self.db.execute("INSERT OR REPLACE INTO occupied VALUES (?,?,?)", (*key, zlib.compress(bits, 1)))

    def record(self, placements):
        last = None
        for block in placements:
            p = block.pos
            key = p.x >> 4, p.z >> 4
            if key != last:
                bits = self.pages.get(key)
                if bits is None:
                    if len(self.pages) >= self.capacity:
                        self._flush_one()
                    bits = self.pages[key] = bytearray(self._read(key) or _PAGE)
                else:
                    self.pages.move_to_end(key)
                last = key
            if not -64 <= p.y <= 319:
                raise ValueError("circuit leaves the Java build height")
            bits[((p.y + 64) << 5) | ((p.z & 15) << 1) | ((p.x & 15) >> 3)] |= 1 << (p.x & 7)
            yield block

    def chunks(self):
        while self.pages:
            self._flush_one()

        @lru_cache(maxsize=64)
        def mask(x, z):
            return int.from_bytes(self._read((x, z)) or b"", "little")

        @lru_cache(maxsize=32)
        def across(x, z):
            m = mask(x, z)
            return (m | ((m >> 1) & (_ALL ^ (_X0 << 15))) | ((m << 1) & (_ALL ^ _X0))
                    | ((mask(x - 1, z) >> 15) & _X0) | ((mask(x + 1, z) & _X0) << 15))

        # Each dilation includes its own chunk and both adjacent faces.
        # Applying all three also excludes every diagonal and chunk corner.
        for x, z in self.db.execute("SELECT x,z FROM occupied ORDER BY x,z"):
            m = across(x, z)
            ring = (m | ((m >> 16) & (_ALL ^ (_Z0 << 240))) | ((m << 16) & (_ALL ^ _Z0))
                    | ((across(x, z-1) >> 240) & _Z0) | ((across(x, z+1) & _Z0) << 240))
            yield x, z, ((ring | (ring >> 256) | (ring << 256)) & _ALL).to_bytes(_PAGE, "little")


@dataclass(frozen=True)
class _Case:
    name: str
    box: Box
    body: BlockState
    accent: BlockState
    band: BlockState
    open_front: bool
    console: bool
    bottom: bool

    @classmethod
    def around(cls, region, surface):
        a, b = region.box.min, region.box.max
        name = region.name.partition(":")[0]
        body, accent = PALETTE[region.palette]
        # Place skins two blocks out where there is room. Never round into
        # another chunk or below grass. The panel's viewing plane stays open.
        front = name in ("display", "debug-panel")
        lo = Vec3(max(a.x - 2, a.x & ~15), max(surface + 1, a.y - 2),
                  a.z if front else max(a.z - 2, a.z & ~15))
        hi = Vec3(min(b.x + 2, b.x | 15), min(319, b.y + 2), min(b.z + 2, b.z | 15))
        return cls(region.name, Box(lo, hi), CONCRETE[body], CONCRETE[accent],
                   STAINED[body], front, name == "input", a.y - 2 > surface)

    def panels(self, cx, cz, blocked, eye_z=None):
        lo, hi = self.box.min, self.box.max
        x0, z0 = cx * 16, cz * 16
        if hi.x < x0 or hi.z < z0 or lo.x > x0+15 or lo.z > z0+15:
            return
        for z in range(max(lo.z, z0), min(hi.z, z0+15)+1):
            if self.name=="u_registers:readout" and z==hi.z:
                # The local 16 by 32 lamp grid faces south. Keep the
                # opposite face and its color bands on the other sides.
                continue
            dz = min(z-lo.z, hi.z-z)
            for x in range(max(lo.x, x0), min(hi.x, x0+15)+1):
                dx = min(x-lo.x, hi.x-x)
                # Keep console stairs, overhead reach and the entire view
                # toward the screen clear. The console gets side skirts only.
                if self.console and (dx or dz < 4 or (eye_z is not None and z + 1 >= eye_z)):
                    continue
                if not dx or (not dz and not (self.open_front and z == lo.z)):
                    ys = range(lo.y, hi.y+1)
                else:
                    ys = (lo.y, hi.y) if self.bottom else (hi.y,)
                slot = ((z & 15) << 1) | ((x & 15) >> 3)
                bit = 1 << (x & 7)
                for y in ys:
                    if blocked[((y + 64) << 5) | slot] & bit:
                        continue
                    dy = min(y-lo.y, hi.y-y)
                    # Solid perimeter rails, bright corner caps, a narrow
                    # colored glass reveal and repeating ribs match the PCB.
                    distances = dx, dy, dz
                    edge = distances.count(0) >= 2
                    if edge:
                        state = self.accent if max(distances) <= 3 else self.body
                    elif 1 in distances:
                        state = self.band
                    else:
                        seams = [(v-a) % 64 for v, a, d in
                                 ((x,lo.x,dx), (y,lo.y,dy), (z,lo.z,dz)) if d]
                        state = self.body if 0 in seams else self.band if 1 in seams else TINT
                    yield (x, y, z), state


def cased_stages(stages, appearance, *, surface_y, report, spawn=None):
    """Pass through every original stage unchanged, then emit a disjoint final layer."""
    cases = [_Case.around(region, surface_y) for region in appearance.regions]
    if not cases:
        yield from stages
        return
    counts, materials = Counter(), Counter()
    eye_z = (control_interaction_descriptor(appearance.console_origin)["screen_viewing_eye"][2]
             if appearance.console_origin is not None else None)
    with closing(sqlite3.connect("")) as db:
        footprint = _Footprint(db)
        for name, placements in stages:
            if name == STAGE:
                raise ValueError("duplicate casing stage")
            yield name, footprint.record(placements)

        def finish():
            for cx, cz, blocked in footprint.chunks():
                # Overlapping component envelopes may share a seam. Prefer a
                # solid rail over a glass field. Resolve ties in plan order.
                pending = {}
                for case in cases:
                    for key, state in case.panels(cx, cz, blocked, eye_z):
                        if spawn is not None and abs(key[0]-spawn.x) <= 5 and abs(key[2]-spawn.z) <= 5:
                            continue
                        if key not in pending or (pending[key][1] == TINT and state != TINT):
                            pending[key] = case.name, state
                for key, (name, state) in pending.items():
                    counts[name] += 1
                    materials[state.name] += 1
                    yield Placement(Vec3(*key), state, f"casing:{name}")
            report.update(style="framed-tinted-glass-v1", added_blocks=sum(counts.values()),
                          moved_blocks=0, replaced_blocks=0, added_chunks=0, clearance_blocks=1,
                          region_blocks={case.name: counts[case.name] for case in cases},
                          materials=dict(materials))

        yield STAGE, finish()
