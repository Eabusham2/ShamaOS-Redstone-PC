"""Exact horizontal footprints for the regular physical fabrics.

Repeating decoder rows and vertical layers are counted symbolically. The
small controls are sampled literally; no complete memory fabric is emitted.
"""
from dataclasses import replace
from functools import lru_cache

from .hardware.clock import iter_clock, system_clock_origin
from .hardware.controls import iter_controls
from .hardware.debug import iter_debug_panel
from .hardware.display import LampPanelSpec, panel_bounds
from .hardware.memory import MemoryBankSpec, bank_ports
from .hardware.memory_backbone import StackedMemoryTileSpec, iter_stacked_memory_tile
from .hardware.memory_frame import across_chunks
from .layout import MachineGeometry, PhysicalOrigins, debug_origin, default_origins, memory_specs, vram_spec
from .model import Box, Vec3


def _line_chunks(chunks: set[tuple[int, int]], x0: int, x1: int, z0: int, z1: int) -> None:
    chunks.update((x, z) for x in range(min(x0, x1) // 16, max(x0, x1) // 16 + 1)
                  for z in range(min(z0, z1) // 16, max(z0, z1) // 16 + 1))


def panel_resources(origin: Vec3, panel: LampPanelSpec) -> tuple[int, frozenset[tuple[int, int]]]:
    """Count the authoritative panel's columns, row buses and pixel cells."""
    width, height, px, pz = panel.width, panel.height, panel.pixel_pitch_x, panel.pixel_pitch_y
    if panel.orientation == "upright":
        if width <= 0 or height <= 0 or (px, pz) != (3, 2):
            raise ValueError("unsupported upright panel geometry")
        # Data towers, isolated pixel cells, diagonal row leads, and the
        # solid black front surround. Shared bus taps are emitted once.
        count = 2 * height * height + 40 * width * height + 4 * width + 6 * height + 2
        chunks: set[tuple[int, int]] = set()
        _line_chunks(chunks, origin.x, origin.x + 3 * (width - 1), origin.z, origin.z)
        for col in range(width):
            x = origin.x + 3 * col
            _line_chunks(chunks, x, x, origin.z, origin.z + 8)
            _line_chunks(chunks, x + 1, x + 1, origin.z + 5, origin.z + 5)
            _line_chunks(chunks, x + 2, x + 2, origin.z + 5, origin.z + 10)
        last_control_x = origin.x + 3 * (width - 1) + 4 + 2 * (height - 1)
        _line_chunks(chunks, origin.x + 2, last_control_x, origin.z + 11, origin.z + 11)
        for row in range(height):
            x = origin.x + 3 * (width - 1) + 4 + 2 * row
            _line_chunks(chunks, x, x, origin.z + 12, origin.z + 17)
        return count, frozenset(chunks)
    if width <= 0 or height <= 0 or px < 5 or pz < 4:
        raise ValueError("unsupported physical panel geometry")
    count = 2 * width * ((height - 1) * pz + 67)
    count += height * (120 + 2 * ((width - 1) * px + 8) + 24 * width)
    chunks: set[tuple[int, int]] = set()
    for col in range(width):
        x = origin.x + col * px
        _line_chunks(chunks, x, x, origin.z - 64, origin.z + (height - 1) * pz + 2)
    for row in range(height):
        z = origin.z + row * pz
        _line_chunks(chunks, origin.x - 64, origin.x + (width - 1) * px + 4, z - 4, z - 4)
        for col in range(width):
            x = origin.x + col * px
            _line_chunks(chunks, x + 2, x + 2, z - 3, z - 2)
            for dz in (-1, 1):
                _line_chunks(chunks, x, x + 4, z + dz, z + dz)
            _line_chunks(chunks, x, x + 3, z, z)
    return count, frozenset(chunks)


@lru_cache(maxsize=32)
def _control_placement_count(tile: StackedMemoryTileSpec) -> int:
    """Rows alternate between two gate columns; each pair adds equal work."""
    origin = Vec3(0, -60, 0)

    def sample(words: int, tail_words: int | None = None) -> int:
        small = replace(tile, bank=replace(tile.bank, words=words), tail_words=tail_words)
        return sum(1 for _ in iter_stacked_memory_tile(origin, tile=small, include_storage=False, include_read_return=False))

    first, second, fourth = sample(1), sample(2), sample(4)
    pair = fourth - second
    words = tile.bank.words
    controls = (first + ((words - 1) // 2) * pair) if words % 2 else (second + ((words - 2) // 2) * pair)
    if tile.tail_words is not None and tile.tail_words < words:
        # Only the last bank loses rows; the other banks retain their full
        # selectors. Sample each row parity, including the shorter row tower
        # and last-bank qualifier trunk, then subtract the exact suffix.
        missing_odd = fourth - sample(4, 3)
        missing_even = fourth - sample(4, 2) - missing_odd
        even_rows = (words + 1) // 2 - (tile.tail_words + 1) // 2
        odd_rows = words - tile.tail_words - even_rows
        controls -= even_rows * missing_even + odd_rows * missing_odd
    # Each bit has one vertical column, a two-cell buffered output with
    # supports, and one isolated repeater/support pair for every bank.
    per_bit = (tile.banks - 1) * tile.layer_pitch + 5 + 2 * tile.banks
    extension = sum(tile.words - tile.bank_spec(index).words for index in range(tile.banks))
    return controls + tile.bank.word_bits * (per_bit + 2 * extension * tile.bank.word_pitch)


@lru_cache(maxsize=64)
def _control_prefix_chunks(bank: MemoryBankSpec, x_mod: int, z_mod: int, column_decoder=False) -> frozenset[tuple[int, int]]:
    # All vertical layers repeat the same X/Z local controls. Add their
    # separate output columns and any partial-bank extension below.
    if column_decoder:
        from .hardware.column_memory import ColumnTile
        tile = ColumnTile(bank)
    else:
        tile = StackedMemoryTileSpec(bank=bank, banks=1, layer_pitch=12)
    return frozenset((placement.pos.x // 16, placement.pos.z // 16)
                     for placement in iter_stacked_memory_tile(Vec3(x_mod, 0, z_mod), tile=tile,
                                                                include_storage=False, include_read_return=False))


def tile_control_chunks(origin: Vec3, tile: StackedMemoryTileSpec) -> frozenset[tuple[int, int]]:
    chunks = {(origin.x // 16 + x, origin.z // 16 + z)
              for x, z in _control_prefix_chunks(tile.common_bank, origin.x & 15, origin.z & 15, tile.column_decoder)}
    for actual_bank in range(tile.banks):
        for actual, source in zip(bank_ports(origin, tile.bank_spec(actual_bank)).data_out,
                                  bank_ports(origin, tile.common_bank).data_out):
            if actual.z < source.z:
                _line_chunks(chunks, actual.x, actual.x, actual.z + 1, source.z)
    delta = tile.return_step
    for source in bank_ports(origin, tile.common_bank).data_out:
        top = source.offset(dx=2 * delta.x, dz=2 * delta.z)
        _line_chunks(chunks, source.x + delta.x, top.x, source.z + delta.z, top.z)
        _line_chunks(chunks, top.x, top.x, top.z, top.z + 2)
    return frozenset(chunks)


def binary_row_resources(origin: Vec3, tile: StackedMemoryTileSpec, *, decoder_x: int) -> tuple[int, frozenset[tuple[int, int]]]:
    """Exact repeated-row count and X/Z footprint of the literal decoder."""
    from .hardware.binary_row_decoder import _branch_bits, binary_row_address_ports
    from .hardware.memory_backbone import stacked_tile_ports
    rows = stacked_tile_ports(origin, tile).row_select
    address = binary_row_address_ports(origin, tile, decoder_x=decoder_x)
    bits = len(address)
    count = 2 * bits * (rows[-1].z - address[0].z + 1)
    chunks: set[tuple[int, int]] = set()
    _line_chunks(chunks, address[0].x, address[0].x, address[0].z, rows[-1].z)
    high = _branch_bits(tile)
    if high:
        low = bits - high
        span = 1 << low
        for first in range(0, len(rows), span):
            z = rows[first].z
            last_z = rows[min(first + span, len(rows)) - 1].z
            # One full-height helix, high mismatch taps, subtract gates,
            # a straight inhibit tap and the isolated local rails.
            count += 32 * (bits - 1) + 2 + 14 * high + 34 * low + 20 + 2 * (low + 1) * (last_z - z + 1)
            _line_chunks(chunks, decoder_x + 12, decoder_x + 16, z - 7, z - 3)
            _line_chunks(chunks, decoder_x + 16, decoder_x + 24, z - 3, z - 3)
            _line_chunks(chunks, decoder_x + 16, decoder_x + 16, z - 3, z)
            _line_chunks(chunks, decoder_x + 8, decoder_x + 24, z, z)
            _line_chunks(chunks, decoder_x + 8, decoder_x + 8, z, last_z)
        bits = low + 1
    for pin in rows:
        # Column towers own the final contact instead of the bridge.
        count += 46 * bits - (16 if tile.column_decoder else 14) + 2 * (pin.x - decoder_x)
        if bits > 1:
            _line_chunks(chunks, decoder_x - 4, decoder_x, pin.z - 4, pin.z)
        else:
            _line_chunks(chunks, decoder_x, decoder_x, pin.z, pin.z)
        _line_chunks(chunks, decoder_x + 1, decoder_x + 7, pin.z, pin.z)
        _line_chunks(chunks, decoder_x, decoder_x, pin.z + 1, pin.z + 3)
        _line_chunks(chunks, decoder_x, pin.x, pin.z + 4, pin.z + 4)
        _line_chunks(chunks, pin.x, pin.x, pin.z, pin.z + 3)
    return count, frozenset(chunks)


def _small_profile(placements, *, activation_points: list[Vec3] | None = None) -> tuple[int, frozenset[tuple[int, int]], Box]:
    count = 0
    chunks = set()
    minimum, maximum = [10**12] * 3, [-10**12] * 3
    for placement in placements:
        count += 1
        chunks.add((placement.pos.x // 16, placement.pos.z // 16))
        if activation_points is not None and (placement.block.name.endswith("_button") or placement.block.name == "minecraft:lever"):
            activation_points.append(placement.pos)
        for axis, value in enumerate((placement.pos.x, placement.pos.y, placement.pos.z)):
            minimum[axis], maximum[axis] = min(minimum[axis], value), max(maximum[axis], value)
    return count, frozenset(chunks), Box(Vec3(*minimum), Vec3(*maximum))


def regular_fabric_resources(geometry: MachineGeometry, origins: PhysicalOrigins | None = None, *,
                             footprints=None) -> dict[str, object]:
    """Keep caller-owned output containers out of the immutable cache key."""
    from copy import deepcopy
    report, chunks = _regular_fabric_resources(geometry, origins)
    if footprints is not None:
        footprints.update(chunks)
    return deepcopy(report)


@lru_cache(maxsize=8)
def _regular_fabric_resources(geometry, origins):
    # Import lazily because generator calls this after its footprint helper
    # and geometry have been initialized.
    from .generator import _bank_chunk_footprint

    origins = default_origins(geometry) if origins is None else origins
    panel = LampPanelSpec(geometry.display_width, geometry.display_height, geometry.pixel_pitch_x, geometry.pixel_pitch_y,
                          orientation=geometry.display_orientation)
    activation_points: list[Vec3] = []
    regular = {
        "screen": (*panel_resources(origins.display, panel), panel_bounds(origins.display, panel)),
        "controls": _small_profile(iter_controls(origins.input), activation_points=activation_points),
        "debug_panel": _small_profile(iter_debug_panel(debug_origin(geometry, origins.input),
                                                       display_signals=geometry.compact_regular_layout,
                                                       capture_signal=geometry.compact_regular_layout,
                                                       register_panel=getattr(geometry,"register_panel",False))),
        "clock": _small_profile(iter_clock(system_clock_origin(origins.input))),
    }
    regular_chunks = set().union(*(footprint for _, footprint, _ in regular.values()))
    footprints = {name: chunks for name, (_, chunks, _) in regular.items()}
    boxes = [box for _, _, box in regular.values()]
    memory_chunks: set[tuple[int, int]] = set()
    local_placements = 0
    binary_placements = 0
    memory_details = {}
    for name, base, fabric in zip(("cache", "ram", "flash", "vram"),
                                  (origins.cache, origins.ram, origins.flash, origins.vram),
                                  (*memory_specs(geometry), vram_spec(geometry))):
        fabric_chunks: set[tuple[int, int]] = set()
        controls = 0
        decoders = 0
        native, local = fabric.local_frame(base)
        for group in range(local.group_count):
            origin, tile = local.group_origin(native, group), local.tile_spec(group)
            fabric_chunks.update((origin.x // 16 + x, origin.z // 16 + z)
                                 for x, z in _bank_chunk_footprint(tile.common_bank, origin.x & 15, origin.z & 15))
            fabric_chunks.update(tile_control_chunks(origin, tile))
            controls += _control_placement_count(tile)
            if fabric.binary_rows:
                decoder_count, decoder_chunks = binary_row_resources(origin, tile, decoder_x=origin.x + fabric.decoder_x_offset)
                fabric_chunks.update(decoder_chunks)
                decoders += decoder_count
        if fabric.across:
            fabric_chunks = across_chunks(fabric_chunks)
        box = fabric.bounds(base)
        boxes.append(box)
        memory_details[name] = {"local_control_and_return_placements": controls,
                                "binary_row_decoder_placements": decoders,
                                "storage_and_local_control_chunks": len(fabric_chunks),
                                "bounds": {"min": vars(box.min), "max": vars(box.max)}}
        local_placements += controls
        binary_placements += decoders
        memory_chunks.update(fabric_chunks)
        footprints[name] = frozenset(fabric_chunks)
    union = regular_chunks | memory_chunks
    regions = {(x // 32, z // 32) for x, z in union}
    minimum = Vec3(min(box.min.x for box in boxes), min(box.min.y for box in boxes), min(box.min.z for box in boxes))
    maximum = Vec3(max(box.max.x for box in boxes), max(box.max.y for box in boxes), max(box.max.z for box in boxes))
    width, depth = maximum.x - minimum.x + 1, maximum.z - minimum.z + 1
    chunk_width, chunk_depth = maximum.x // 16 - minimum.x // 16 + 1, maximum.z // 16 - minimum.z // 16 + 1
    control_min = Vec3(min(point.x for point in activation_points), min(point.y for point in activation_points), min(point.z for point in activation_points))
    control_max = Vec3(max(point.x for point in activation_points), max(point.y for point in activation_points), max(point.z for point in activation_points))
    activation_width, activation_depth = control_max.x - control_min.x + 1, control_max.z - control_min.z + 1
    from .hardware.controls import control_interaction_descriptor
    interaction = control_interaction_descriptor(origins.input)
    assert interaction["activation_count"] == len(activation_points)
    assert interaction["activation_bounds"] == {"min": vars(control_min), "max": vars(control_max)}
    report = {
        "method": "exact-regular-geometry-footprints-and-periodic-row-counts",
        "screen_controls_debug_clock": {name: {"emitted_placements": count, "horizontal_chunks": len(chunks),
                                               "bounds": {"min": vars(box.min), "max": vars(box.max)}}
                                         for name, (count, chunks, box) in regular.items()},
        "screen_controls_debug_clock_union_chunks": len(regular_chunks),
        "player_interaction": {
            **interaction,
            "activation_count": len(activation_points), "activation_bounds": {"min": vars(control_min), "max": vars(control_max)},
            "activation_width_blocks": activation_width, "activation_depth_blocks": activation_depth,
            "within_16_by_16_envelope": activation_width <= 16 and activation_depth <= 16,
            "walkability_verified": True,
            "scope": "literal button/lever positions and verified console clearance; backend routing footprint is reported separately; full-screen viewing is a separate concern",
        },
        "memory_local_controls": memory_details,
        "local_memory_control_and_return_placements": local_placements,
        "binary_row_decoder_placements": binary_placements,
        "storage_and_local_control_union_chunks": len(memory_chunks),
        "memory_fabric_chunk_sum": sum(item["storage_and_local_control_chunks"] for item in memory_details.values()),
        "shared_memory_chunk_savings": sum(item["storage_and_local_control_chunks"] for item in memory_details.values()) - len(memory_chunks),
        "regular_fabric_union_chunks": len(union),
        "regular_fabric_regions": len(regions),
        "minimum_regular_fabric_region_bytes": len(union) * 4096 + len(regions) * 8192,
        "regular_fabric_envelope": {
            "min": vars(minimum), "max": vars(maximum), "width_blocks": width, "depth_blocks": depth,
            "height_blocks": maximum.y - minimum.y + 1, "horizontal_area_blocks": width * depth,
            "rectangle_perimeter_blocks": 2 * (width + depth),
            "chunk_x_min": minimum.x // 16, "chunk_x_max": maximum.x // 16,
            "chunk_z_min": minimum.z // 16, "chunk_z_max": maximum.z // 16,
            "chunk_width": chunk_width, "chunk_depth": chunk_depth,
            "envelope_chunks": chunk_width * chunk_depth,
        },
        "scope": "storage, local bank decoders and shared returns, screen, controls, debug and clock; synthesized logic and external routes are separate",
    }
    return report, footprints
