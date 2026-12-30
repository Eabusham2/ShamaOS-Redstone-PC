"""One private CPU stack in a locked-repeater bank with binary row decode.

The CPU owns the address/data setup, write pulse and hold phases. No stack
operation runs in the generator. The two constant feeds keep this single
bank selected and its independent read path enabled.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from functools import cached_property
from itertools import chain
from typing import Iterator

from ..model import Box, Placement, Vec3
from ..worldio import validate_position
from .binary_row_decoder import binary_row_obstacle_bounds, iter_binary_row_terminal_keepouts
from .interfaces import RoutingInterfaces
from .logic import REDSTONE_BLOCK, emit_and
from .memory import MemoryBankSpec, StaggeredMemoryBankSpec
from .memory_backbone import (
    StackedMemoryFabricSpec, decoder_offset, fabric_tile_ports, iter_memory_backbone,
    iter_stacked_memory_tile, iter_stacked_tile_terminal_keepouts, stacked_tile_bounds,
)
from .memory_streaming import _one_row_placements, _trunk_placements


# Static budget at the bank pins, in redstone ticks. For <=256 rows, at
# most two long Z paths (address/enable then return) cross <=156 repeaters
# each. The decoder helices and optional branch chain are checked against
# the same budget by stack_links. Allow 128 for local gates, towers,
# horizontal buses, comparator, lock and return taps. External route skew
# and CPU sampling margins are additional. Native qualification is pending.
STACK_PHASE_TICKS = 512


@dataclass(frozen=True)
class StackBank:
    """A complete physical child. base anchors the storage, origin the box."""

    base: Vec3
    words: int
    surface_y: int
    maximum_y: int
    staggered: bool = False
    decoder_branches: int = 1
    top = "shama_stack_bank"

    def __post_init__(self):
        if type(self.words) is not int or not 2 <= self.words <= 256 or self.words & (self.words - 1):
            raise ValueError("stack depth must be a power of two from 2 through 256 words")
        if type(self.staggered) is not bool or type(self.decoder_branches) is not int:
            raise ValueError("private stack geometry requires a boolean stagger and integer branch count")
        if not self.staggered and self.decoder_branches != 1:
            raise ValueError("hierarchical private stacks require staggered geometry")
        self.audit()

    @cached_property
    def fabric(self):
        bank = (StaggeredMemoryBankSpec(words=self.words, decoder_branches=self.decoder_branches)
                if self.staggered else MemoryBankSpec(words=self.words))
        return StackedMemoryFabricSpec(total_bytes=bank.bytes, bank=bank, banks_per_row=1,
                                       layers=1, binary_rows=True, decoder_x_offset=decoder_offset(bank))

    @cached_property
    def _pins(self):
        return fabric_tile_ports(self.base, self.fabric)[0]

    @property
    def _decoder_x(self):
        return self.base.x + self.fabric.decoder_x_offset

    @cached_property
    def bounds(self) -> Box:
        # Both constant blocks lie within the tile's existing front margin.
        return self.fabric.bounds(self.base)

    @property
    def origin(self):
        return self.bounds.min

    @cached_property
    def collision_boxes(self):
        # The decoder's tall address columns and its low row bridges have
        # different clearances. The storage tile includes both constant feeds.
        return self.fabric.collision_bounds(self.base)

    def isolated_from(self, other):
        """Leave two empty blocks between the actual circuits of private banks."""
        if type(other) is not StackBank:
            return not self.bounds.intersects(other.bounds)
        for box in self.collision_boxes:
            margin = Box(box.min.offset(-2,-2,-2), box.max.offset(2,2,2))
            if any(margin.intersects(volume) for volume in other.collision_boxes):
                return False
        return True

    @property
    def input_ports(self):
        p = self._pins
        return {"row_address": p.row_address, "write_data": p.write_data,
                "write_commit": (p.write_enable,)}

    @property
    def output_ports(self):
        return {"selected_word": self._pins.selected_word}

    def _feeds(self, component):
        yield Placement(self._pins.bank_select[0].offset(dz=-1), REDSTONE_BLOCK, component)
        read = self._pins.read_enable
        yield Placement(read.offset(dz=-1) if self.staggered else read.offset(dx=-1), REDSTONE_BLOCK, component)

    def audit(self):
        box = self.bounds
        if (type(self.surface_y) is not int or type(self.maximum_y) is not int or
                not -64 <= self.surface_y < box.min.y <= box.max.y <= self.maximum_y <= 319):
            raise ValueError("stack bank leaves its above-grass routing envelope")
        validate_position(box.min)
        validate_position(box.max)
        pins = self._pins
        points = (*pins.row_address, *pins.write_data, pins.write_enable, *pins.selected_word,
                  *pins.bank_select, pins.read_enable, *(p.pos for p in self._feeds("stack-feed")))
        if (len(set(points)) != len(points) or len(pins.row_address) != self.words.bit_length() - 1
                or len(pins.write_data) != 32 or len(pins.selected_word) != 32
                or len(pins.bank_select) != 1 or pins.row_select):
            raise ValueError("stack bank requires distinct full-width terminals and binary row decode")
        for p in points:
            if not (box.min.x <= p.x <= box.max.x and box.min.y <= p.y <= box.max.y
                    and box.min.z <= p.z <= box.max.z):
                raise ValueError("stack bank contact leaves the memory envelope")

    def translated(self, offset: Vec3):
        # Raised tiers still share the original grass and the shell roof.
        return replace(self, base=self.base.offset(offset.x, offset.y, offset.z))

    def routing_interfaces(self):
        tile = self.fabric.tile_spec(0)
        body = stacked_tile_bounds(self.base, tile)
        decoder = binary_row_obstacle_bounds(self.base, tile, decoder_x=self._decoder_x)
        pins = self._pins
        # Each address bit owns its narrow front bus, not the whole decoder.
        # This leaves open air for the staggered escape stairs. The write
        # strobe approaches from the north to avoid crossing address bit 0.
        access = dict.fromkeys((*pins.write_data, pins.write_enable), ("north",))
        access.update(dict.fromkeys(pins.selected_word, ("south",)))
        owners = dict.fromkeys(access, body)
        for pin, bus in zip(pins.row_address, decoder[1:1 + len(pins.row_address)], strict=True):
            access[pin] = ("north",)
            owners[pin] = bus
        obstacles = (*iter_stacked_tile_terminal_keepouts(self.base, tile),
                     *iter_binary_row_terminal_keepouts(self.base, tile, decoder_x=self._decoder_x),
                     *self._feeds("stack-feed"))
        return RoutingInterfaces(access, obstacles, owners, (body, *decoder), self.surface_y + 1)

    def iter_placements(self, *, component=None) -> Iterator[Placement]:
        self.audit()
        label = component or self.top
        # Same two phases as generator._memory_sections plus the fabric
        # backbone. Shared terminal supports and dust keep their exact states.
        blocks = chain(
            iter_stacked_memory_tile(self.base, tile=self.fabric.tile_spec(0), include_backbone=False,
                                     component=f"{label}:storage"),
            iter_memory_backbone(self.base, fabric=self.fabric, component=f"{label}:backbone"),
            self._feeds(f"{label}:constant"),
        )
        lo, hi = self.bounds.min, self.bounds.max
        for block in blocks:
            p = block.pos
            if not (lo.x <= p.x <= hi.x and lo.y <= p.y <= hi.y and lo.z <= p.z <= hi.z):
                raise ValueError("stack bank emitted a block outside its declared bounds")
            yield block

    @property
    def cell_origins(self):
        # Actual native AND anchors, including the mirrored read gates.
        # Locked repeater bits are storage, not clocked DFF templates.
        controls = self.base.offset(dx=self.fabric.tile_spec(0).control_shift)
        origins = {"bank_write": controls.offset(-119, 2, -16),
                   "bank_read": controls.offset(-119, 6, -16)}
        for row in range(self.words):
            x = -96 if row % 2 else -64
            z = 3 + row * self.fabric.bank.word_pitch
            origins[f"write[{row}]"] = controls.offset(x, 2, z - 2)
            origins[f"read[{row}]"] = controls.offset(x, 6, z + 2)
        return origins

    @property
    def cell_types(self):
        return dict.fromkeys(self.cell_origins, "AND")

    def native_cell_counts(self):
        gates = len(self.cell_origins)
        bits = self.words * self.fabric.bank.word_bits
        # Each stored bit has two four-block risers and four supported
        # devices (storage, lock, comparator, read mask). These locations
        # and the qualifier gate interiors are disjoint.
        literal = gates * sum(1 for _ in emit_and(Vec3(0, 0, 0), "stack-gate")) + 16 * bits
        return {"cells": gates, "cell_types": {"AND": gates, "LOCKED_REPEATER_BIT": bits},
                "physical_native_cells": gates + bits, "literal_cell_placements": literal,
                "literal_unique_cell_blocks": literal}

    @property
    def routing_tracks(self):
        # Z spines for address, write data, read return and qualified
        # read/write. Each row adds decode, write-mask and read-mask buses.
        address_bits = len(self._pins.row_address)
        # Each branch adds isolated low-address rails and an inhibit rail.
        local = (self.decoder_branches * (address_bits - (self.decoder_branches.bit_length() - 1) + 1)
                 if self.decoder_branches > 1 else 0)
        return address_bits + local + 2 * self.fabric.bank.word_bits + 2 + 3 * self.words

    @property
    def net_count(self):
        # Two permanently enabled inputs and the write strobe feed the spines.
        return self.routing_tracks + 3

    @cached_property
    def _decoder_resources(self):
        from ..physical_resources import binary_row_resources
        return binary_row_resources(self.base, self.fabric.tile_spec(0), decoder_x=self._decoder_x)

    @cached_property
    def emitted_placements(self):
        """Emission count before identical terminal placements coalesce."""
        from ..physical_resources import _control_placement_count
        bank = self.fabric.bank
        storage = _trunk_placements(bank) + self.words * (_one_row_placements(bank) + 4)
        return storage + _control_placement_count(self.fabric.tile_spec(0)) + self._decoder_resources[0] + 2

    @property
    def literal_blocks(self):
        # All joins repeat a dust/diode and its support. Three joins per
        # data input, five per bank qualifier, and seven per row on average
        # (the alternating gate columns add two extra joins on odd rows).
        joins = 3 * self.fabric.bank.word_bits + 2 * 5 + 7 * self.words
        return self.emitted_placements - 2 * joins

    @property
    def circuit_blocks(self):
        return self.literal_blocks

    def add_footprint(self, footprint):
        from ..generator import _bank_chunk_footprint
        from ..physical_resources import tile_control_chunks
        x, z = self.base.x, self.base.z
        for cx, cz in _bank_chunk_footprint(self.fabric.bank, x & 15, z & 15):
            footprint.point(x + 16 * cx - (x & 15), z + 16 * cz - (z & 15))
        for cx, cz in self._decoder_resources[1] | tile_control_chunks(self.base, self.fabric.tile_spec(0)):
            footprint.point(cx * 16, cz * 16)
        for feed in self._feeds("stack-feed"):
            footprint.point(feed.pos.x, feed.pos.z)

    def manifest(self):
        return {"top": self.top, "strategy": "private-binary-row-locked-repeater-stack",
                "bounds": asdict(self.bounds), "words": self.words, "word_bits": self.fabric.bank.word_bits,
                "staggered": self.staggered, "decoder_branches": self.decoder_branches,
                "bit_pitch": self.fabric.bank.bit_pitch,
                "storage_bytes": self.fabric.total_bytes, "cell_count": len(self.cell_origins),
                "net_count": self.net_count, "routing_tracks": self.routing_tracks,
                "emitted_placements": self.emitted_placements, "literal_blocks": self.literal_blocks,
                "input_ports": {k: [asdict(p) for p in v] for k, v in self.input_ports.items()},
                "output_ports": {k: [asdict(p) for p in v] for k, v in self.output_ports.items()},
                "constant_high": {k: asdict(p.pos) for k, p in zip(
                    ("bank_select", "read_enable"), self._feeds("stack-feed"), strict=True)},
                "timing": {"local_phase_redstone_ticks": STACK_PHASE_TICKS,
                           "phases": ["settle_address_and_data", "assert_commit", "release_and_hold"],
                           "external_route_delay_included": False, "native_runtime_verified": False},
                "complete_machine_runtime_verified": False, "electrical_route_isolation_verified": False}

    def resource_counts(self):
        # Decoder wiring alone gives a proven route chunk lower bound.
        # add_footprint() covers the exact union of this entire child.
        chunks = self._decoder_resources[1]
        regions = {(x // 32, z // 32) for x, z in chunks}
        cells = self.native_cell_counts()
        return {**self.manifest(), **cells, "routing": {
            "minimum_route_chunks": len(chunks),
            "minimum_route_region_bytes": 4096 * len(chunks) + 8192 * len(regions),
            "minimum_emitted_route_placements": self.literal_blocks - cells["literal_unique_cell_blocks"],
            "maximum_single_net_delay_lower_bound_redstone_ticks": 0,
            "chunk_bound_method": "binary decoder only"}}


def place_stack_bank(*, surface_y=-61, maximum_y=287, words=256,
                     staggered=False, decoder_branches=1) -> StackBank:
    # The write-data tower support is four blocks below the storage origin.
    # Align the enclosing box, including the decoder, to the X/Z origin.
    part = StackBank(Vec3(0, surface_y + 5, 0), words, surface_y, maximum_y,
                     staggered=staggered, decoder_branches=decoder_branches)
    return part.translated(Vec3(-part.bounds.min.x, 0, -part.bounds.min.z))
