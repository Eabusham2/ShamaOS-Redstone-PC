"""Experimental physical ROMs for fixed tables, separate from writable storage.

Both implementations have identical binary addresses and bit-order outputs.
The strength version uses dust length, never a preloaded comparator entity or
an unsupported container block, to encode each four-bit value.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property, lru_cache
import json
from pathlib import Path
import re
import subprocess
from typing import Iterator

from ..font5x7 import glyph_rows
from ..model import BlockState, Placement, Vec3
from .binary_row_decoder import binary_row_address_ports, binary_row_decoder_bounds, iter_binary_row_decoder
from .logic import REDSTONE_BLOCK
from .memory import DUST, SUPPORT, TORCH, TORCH_OFF, StaggeredMemoryBankSpec, comparator, repeater
from .memory_backbone import StackedMemoryTileSpec, decoder_offset, stacked_tile_ports


_TARGET = BlockState.of("minecraft:target", power="0")
_COMPARE_EAST = BlockState.of("minecraft:comparator", facing="west", mode="compare", powered="false")
_THRESHOLDS = ((8, 0), (4, 18), (2, 42))


def _cell(pos: Vec3, block: BlockState, component: str) -> Iterator[Placement]:
    yield Placement(pos.offset(dy=-1), SUPPORT, component)
    yield Placement(pos, block, component)


def _tap(pos: Vec3, component: str) -> Iterator[Placement]:
    for y, block in enumerate((_TARGET, TORCH, SUPPORT, TORCH_OFF)):
        yield Placement(pos.offset(dy=y), block, component)


def _adc(base: Vec3, component: str) -> Iterator[Placement]:
    """Successively compare against 8, 4, 2, subtract each set weight.

    The main comparator chain preserves strength across intervening solid
    blocks. A side comparator tests a constant dust reference. Its buffered
    output powers both the binary terminal and a calibrated dust path back
    to a subtract comparator. The remaining unit is the low output bit.
    """
    for z in range(55):
        point = base.offset(dz=z)
        if z & 1:
            yield from _cell(point, comparator("south"), component)
        else:
            yield Placement(point, SUPPORT, component)
    for threshold, z in _THRESHOLDS:
        at = base.offset(dz=z)
        yield from _cell(at.offset(dx=1), comparator("east"), component)
        yield Placement(at.offset(dx=2), SUPPORT, component)
        yield from _cell(at.offset(dx=3), _COMPARE_EAST, component)
        yield from _cell(at.offset(dx=4), repeater("east"), component)
        # The first wire next to a full source sees strength 15. Therefore
        # a path of 16 - threshold dust positions ends at that threshold.
        length = 16 - threshold
        yield Placement(at.offset(3, 0, -1 - length), REDSTONE_BLOCK, component)
        for d in range(1, length + 1):
            yield from _cell(at.offset(3, 0, -d), DUST, component)
        turn = length - 5
        for dz in range(turn + 1):
            yield from _cell(at.offset(5, 0, dz), DUST, component)
        for x in range(4, 0, -1):
            yield from _cell(at.offset(x, 0, turn), DUST, component)
    for x in range(1, 6):
        yield from _cell(base.offset(x, 0, 54), repeater("east") if x == 1 else DUST, component)
    for z in (0, 18, 42, 54):
        yield from _cell(base.offset(6, 0, z), repeater("east"), component)
        yield from _cell(base.offset(7, 0, z), DUST, component)


@dataclass(frozen=True)
class ConstantROM:
    """One fixed physical table. Missing upper addresses read as zero."""

    origin: Vec3
    words: tuple[int, ...]
    width: int
    address_bits: int
    signal_strength: bool = False
    stacked: bool = True

    def __post_init__(self):
        if (type(self.signal_strength) is not bool or type(self.stacked) is not bool
                or type(self.address_bits) is not int
                or not 1 <= self.address_bits <= 11 or type(self.width) is not int or not 1 <= self.width <= 35
                or type(self.words) is not tuple or not 1 <= len(self.words) <= 1 << self.address_bits
                or any(type(w) is not int or not 0 <= w < 1 << self.width for w in self.words)):
            raise ValueError("invalid constant ROM dimensions or word")
        top = 6 + 8 * ((self.width - 1) // 4) if self.stacked else 3
        if self.origin.y - 1 < -64 or self.origin.y + max(4, top, 12 * (self.address_bits - 1)) > 307:
            raise ValueError("constant ROM exceeds the Java routing envelope")

    @cached_property
    def _tile(self):
        # Reuse the physical row decoder and its real row contacts only.
        return StackedMemoryTileSpec(StaggeredMemoryBankSpec(words=1 << self.address_bits),
                                     1, 12, tail_words=len(self.words))

    @property
    def _decoder_origin(self):
        return self.origin.offset(dx=24)

    @property
    def _decoder_x(self):
        return self._decoder_origin.x + decoder_offset(self._tile.bank)

    @property
    def address(self) -> tuple[Vec3, ...]:
        return binary_row_address_ports(self._decoder_origin, self._tile, decoder_x=self._decoder_x,
                                        address_bits=self.address_bits)

    def _level(self, lane):
        return self.origin.offset(4, 3 + 8*lane, 0) if self.stacked else self.origin

    def _adc_base(self, lane):
        return self._level(lane).offset(18 if self.stacked else 18 + 20*lane, 3, 6*len(self.words) + 10)

    @property
    def outputs(self) -> tuple[Vec3, ...]:
        if self.signal_strength:
            return tuple(self._adc_base(bit // 4).offset(7, 0, (54, 42, 18, 0)[bit % 4])
                         for bit in range(self.width))
        return tuple(self._level(bit // 4).offset(3*(bit % 4 if self.stacked else bit) + 2, 3,
                                                 6*len(self.words) + 2) for bit in range(self.width))

    def _row(self, row: int, pin: Vec3, value: int, component: str) -> Iterator[Placement]:
        if not value:
            return
        # Bridge the decoder's alternating near and far terminals.
        for x in range(pin.x + 1, self.origin.x):
            block = repeater("east") if (x - pin.x - 1) % 14 == 0 else DUST
            yield from _cell(Vec3(x, pin.y, pin.z), block, component)
        if not self.stacked:
            yield from self._source(self.origin.offset(dz=3 + 6*row), value, component)
            return

        # Each nonempty nibble taps the same physical select at a different
        # height. Four inversions per eight-block step preserve polarity.
        root = self.origin.offset(dz=3 + 6*row)
        last = (value.bit_length() - 1) // 4
        yield Placement(root, _TARGET, component)
        for y in range(1, 4 + 8*last):
            state = (TORCH if y % 4 == 1 else TORCH_OFF) if y % 2 else SUPPORT
            yield Placement(root.offset(dy=y), state, component)
        for lane in range(last + 1):
            nibble = value >> (4*lane) & 15
            if nibble:
                start = self._level(lane).offset(dz=3 + 6*row)
                for dx in (-3, -2, -1):
                    yield from _cell(start.offset(dx=dx), repeater("east") if dx == -2 else DUST, component)
                yield from self._source(start, nibble, component)

    def _source(self, start, value, component):
        taps = []
        if self.signal_strength:
            for lane in range((value.bit_length() + 3) // 4):
                level = value >> (4*lane) & 15
                if not level:
                    continue
                x = 18 + 20*lane
                tap = x - 2 - (16 - level)
                taps.append(tap)
                for dx in range(tap + 1, x - 1):
                    yield from _cell(start.offset(dx, 3, 1), DUST, component)
                yield from _cell(start.offset(x - 1, 3, 1), comparator("east"), component)
        else:
            taps = [3*b + 1 for b in range(self.width) if value >> b & 1]
        for dx in range(max(taps) + 1):
            # Fifteen uninterrupted dust sites encode strengths 1..15.
            refresh = dx % 20 in (0, 16) if self.signal_strength else dx % 15 == 0
            yield from _cell(start.offset(dx=dx), repeater("east") if refresh else DUST, component)
        for dx in taps:
            yield from _tap(start.offset(dx=dx, dz=1), component)

    def iter_placements(self, component="table") -> Iterator[Placement]:
        yield from iter_binary_row_decoder(self._decoder_origin, self._tile, decoder_x=self._decoder_x,
                                           address_bits=self.address_bits, component=f"{component}:decoder")
        yield from self._data(component)

    def _data(self, component):
        pins = stacked_tile_ports(self._decoder_origin, self._tile).row_select
        for i, (pin, word) in enumerate(zip(pins, self.words, strict=True)):
            yield from self._row(i, pin, word, f"{component}:row")
        if self.signal_strength:
            for lane in range((self.width + 3) // 4):
                base = self._adc_base(lane)
                for z in range(self.origin.z + 4, base.z):
                    point = Vec3(base.x, base.y, z)
                    if (z - self.origin.z) & 1:
                        yield from _cell(point, comparator("south"), f"{component}:bus")
                    else:
                        yield Placement(point, SUPPORT, f"{component}:bus")
                yield from _adc(base, f"{component}:converter")
        else:
            for out in self.outputs:
                for z in range(self.origin.z + 4, out.z + 1):
                    refresh = z < out.z and (z - self.origin.z - 8) % 15 == 0
                    yield from _cell(Vec3(out.x, out.y, z), repeater("south") if refresh else DUST,
                                     f"{component}:bus")

    def profile(self):
        """Count the payload literally and the repeated decoder rows analytically."""
        from ..physical_resources import binary_row_resources
        from ..worldio import canonical_block_state

        count, decoder_chunks = binary_row_resources(self._decoder_origin, self._tile,
                                                     decoder_x=self._decoder_x)
        decoder = binary_row_decoder_bounds(self._decoder_origin, self._tile, decoder_x=self._decoder_x)
        chunks = set(decoder_chunks)
        xmax, ymax, zmax = decoder.max.x, decoder.max.y, decoder.max.z
        palette = set()
        payload = 0
        for p in self._data("rom"):
            x, y, z = p.pos.x, p.pos.y, p.pos.z
            xmax, ymax, zmax = max(xmax, x), max(ymax, y), max(zmax, z)
            chunks.add((x // 16, z // 16))
            palette.add(p.block)
            payload += 1
        for block in palette:
            if canonical_block_state(block) != block:
                raise ValueError("ROM payload needs a noncanonical block state")
            if block.name == "minecraft:comparator" and dict(block.properties)["powered"] != "false":
                raise ValueError("ROM constants must regenerate without analog initialization")
        rows = len(self.words)
        # Count the maximum serial path on each leg. The local allowance
        # covers mismatch, output bridge, rising select, taps and final ADC
        # compare/subtract logic, in addition to the counted straight runs.
        feedback = (3 * rows + 3 + 27 if self.signal_strength else
                    len(range(8, 6 * rows + 2, 15)))
        select = len(range(2, 6 * rows - 3, 15)) + 2 * (self.address_bits - 1)
        tower = 2 + 4 * ((self.width - 1) // 4) if self.stacked else 0
        return dict(width_blocks=xmax - decoder.min.x + 1, height_blocks=ymax - decoder.min.y + 1,
                    depth_blocks=zmax - decoder.min.z + 1, occupied_chunks=len(chunks),
                    nonair_blocks=count + payload, decoder_blocks=count, payload_blocks=payload,
                    address_inputs=len(self.address), binary_outputs=len(self.outputs),
                    logical_words=rows, parallel_read=True, writable=False,
                    return_chain_ticks=feedback, select_chain_ticks=select, tower_ticks=tower,
                    local_setup_reserve_ticks=select + tower + feedback + 96,
                    initial_comparator_strength=0 if self.signal_strength else None,
                    uses_container_entities=False, saved_world_verified=False)


def font_rom(origin: Vec3, *, signal_strength=False, stacked=True) -> ConstantROM:
    """Use the RTL address (ch_in << 3) | row. High-bit characters and row 7 read zero."""
    words = tuple(v for ch in range(128) for v in (*glyph_rows(ch), 0))
    return ConstantROM(origin, words, 5, 11, signal_strength, stacked)


def round_rom(origin: Vec3, *, signal_strength=False, stacked=True) -> ConstantROM:
    """Bind the immutable 64-word lookup to the checked-in RTL source."""
    source = (Path(__file__).resolve().parents[3] / "rtl/sha256_compress.sv").read_text()
    cases = re.findall(r"(\d+|default)\s*:\s*kval\s*=\s*32'h([0-9a-fA-F]{8})\s*;", source)
    if [a for a, _ in cases] != [str(i) for i in range(63)] + ["default"]:
        raise ValueError("round table no longer matches the RTL case contract")
    return ConstantROM(origin, tuple(int(v, 16) for _, v in cases), 32, 6, signal_strength, stacked)


def probe_constant_rom(rom: ConstantROM, runner: str, addresses: tuple[int, ...]) -> dict:
    """Exercise a real in-memory ROM, checking every output and its last transition."""
    if not addresses or any(type(v) is not int or not 0 <= v < 1 << rom.address_bits for v in addresses):
        raise ValueError("ROM probe requires valid binary addresses")
    if not Path(runner).is_file():
        raise ValueError("ROM probes require a native runner")
    pins = [*rom.address, *rom.outputs]
    if min(p.x for p in pins) < 1 or min(p.z for p in pins) < 2 or rom.origin.y < 1 or rom._decoder_x < 4:
        raise ValueError("provide nonnegative native ROM fixture coordinates")

    @lru_cache(maxsize=256)
    def suffix(block):
        return json.dumps(dict(name=block.name, properties=dict(block.properties)), separators=(",", ":"))[1:]

    def bits(prefix, number, width):
        return {f"{prefix}{i}": bool(number >> i & 1) for i in range(width)}

    def coords(p):
        return [p.x, p.y, p.z]

    profile = rom.profile()
    period = profile["local_setup_reserve_ticks"]
    steps = [dict(ticks=period, drive=bits("A", address, rom.address_bits),
                  expect=bits("Q", rom.words[address] if address < len(rom.words) else 0, rom.width))
             for address in addresses]
    payload = dict(inputs={f"A{i}": coords(p.offset(dz=-2)) for i, p in enumerate(rom.address)},
                   outputs={f"Q{i}": coords(p) for i, p in enumerate(rom.outputs)},
                   initial_ticks=period, steps=steps, capture_trace=True)
    count = 0
    with subprocess.Popen([str(runner)], text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE) as proc:
        proc.stdin.write('{"blocks":[')
        for placement in rom.iter_placements():
            p = placement.pos
            proc.stdin.write((',{' if count else '{') + f'"pos":[{p.x},{p.y},{p.z}],' + suffix(placement.block))
            count += 1
        proc.stdin.write('],' + json.dumps(payload)[1:])
        try:
            response, errors = proc.communicate(timeout=120)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            raise
    if proc.returncode or count != profile["nonair_blocks"]:
        raise ValueError("ROM probe failed or emitted count changed " + errors[-1000:])
    result = json.loads(response)
    if (result["status"] != "passed" or result["steps"] != len(steps)
            or result["has_pending_ticks_after_scenario"]):
        raise ValueError("ROM probe did not settle")
    traces = result["traces"]
    if set(traces) != set(payload["outputs"]) or any(len(t) != len(steps) * period for t in traces.values()):
        raise ValueError("incomplete native ROM observations")
    settled = []
    for i, step in enumerate(steps):
        wrong = (j for pin, expected in step["expect"].items()
                 for j, value in enumerate(traces[pin][i*period:(i+1)*period]) if value != expected)
        settled.append(max(wrong, default=-1) + 2)
    return dict(backend=result["backend"], revision=result["revision"], transitions=len(steps),
                addresses_tested=len(set(addresses)), worst_ticks=max(settled), mean_ticks=sum(settled)/len(steps),
                sample_ticks=period, stable_at_end=True)


def constant_rom_report(*, runner: str | None = None) -> dict:
    """Compare two immutable encodings without modifying the selected machine."""
    base = Vec3(96, 8, 16)
    tables = {}
    glyphs = ((32, 0), (33, 1), (35, 1), (65, 0), (65, 3), (109, 2), (109, 6), (45, 7),
              (90, 4), (126, 3), (127, 5), (128, 1), (193, 0), (255, 7), (0, 0))
    for name, factory, addresses in (("font5x7", font_rom, tuple(8 * c + r for c, r in glyphs)),
                                     ("round_constants", round_rom, tuple(range(64)))):
        table = {}
        for analog in (False, True):
            part = factory(base, signal_strength=analog)
            row = part.profile()
            if runner is not None:
                row["native"] = probe_constant_rom(part, runner, addresses)
            table["strength" if analog else "binary"] = row
        tables[name] = table
    return dict(tables=tables, connected=False, selected=False, native_tested=runner is not None,
                reason="Strength-preserving comparator returns and conversion exceed the binary timing reserve.",
                scope="Two new fixed-table emitters. Existing mapped logic and external connections excluded.")
