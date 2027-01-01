from __future__ import annotations

from dataclasses import dataclass, fields, replace
from functools import lru_cache
import math

from .hardware.display import LampPanelSpec, panel_bounds, panel_route_access
from .hardware.clock import CLOCK_BOUNDS, system_clock_origin
from .hardware.debug import DEBUG_BOUNDS,CONSOLE_BOUNDS
from .hardware.controls import control_bounds, control_collision_bounds, control_interaction_descriptor
from .hardware.memory import MemoryBankSpec, MemoryFabricSpec, StaggeredMemoryBankSpec, bank_ports
from .hardware.memory_backbone import BINARY_ROW_X_OFFSET, StackedMemoryFabricSpec, decoder_offset
from .machine_spec import VRAM_BYTES
from .model import Box, BuildPlan, ComponentPlan, Vec3


@dataclass(frozen=True)
class MachineGeometry:
    origin: Vec3
    ram_bytes: int
    cache_bytes: int
    flash_bytes: int
    display_width: int
    display_height: int
    vram_bytes: int = VRAM_BYTES
    bank_words: int = 1024
    bank_word_bits: int = 32
    banks_per_row: int = 16
    memory_layers: int | None = None
    memory_layer_pitch: int = 12
    memory_base_y: int | None = None
    surface_y: int = -61
    memory_control_ceiling: int = 307
    memory_binary_rows: bool = True
    memory_share_small_tile: bool = True
    pixel_pitch_x: int = 5
    pixel_pitch_y: int = 4
    display_orientation: str = "horizontal"
    compact_regular_layout: bool = False
    memory_across: bool = False
    memory_staggered: bool = False
    memory_decoder_branches: int = 1

    def __post_init__(self) -> None:
        if type(self.compact_regular_layout) is not bool:
            raise ValueError("generator.compact_regular_layout must be a boolean")
        if type(self.memory_staggered) is not bool:
            raise ValueError("memory.staggered must be a boolean")
        if type(self.memory_decoder_branches) is not int or self.memory_decoder_branches not in (1, 16, 32):
            raise ValueError("memory.decoder_branches must be 1, 16 or 32")
        if not self.memory_staggered and self.memory_decoder_branches != 1:
            raise ValueError("hierarchical memory.decoder_branches requires memory.staggered")
        if self.memory_staggered and (not self.memory_binary_rows or
                (self.bank_words, self.bank_word_bits, self.memory_layer_pitch) != (1024, 32, 12)):
            raise ValueError("staggered production memory needs binary 1024 by 32 banks on 12-block layers")
        if type(self.memory_across) is not bool:
            raise ValueError("generator.memory_across must be a boolean")
        if not -64 <= self.surface_y <= 314:
            raise ValueError("surface_y leaves no valid above-ground Java build area")
        if self.origin.y - 3 < self.minimum_build_y:
            raise ValueError("component origin would place display supports below the grass surface")
        if self.origin.y - 4 < self.minimum_build_y:
            raise ValueError("component origin would place console stair supports below the grass surface")
        if self.origin.y + DEBUG_BOUNDS[1][1] > 319:
            raise ValueError("component origin would place the debug wall above Java build height")
        if self.display_orientation not in ("horizontal", "upright"):
            raise ValueError("display orientation must be 'horizontal' or 'upright'")
        if self.display_orientation == "upright":
            if (self.pixel_pitch_x, self.pixel_pitch_y) != (3, 2):
                raise ValueError("upright display requires the validated 3 by 2 pixel pitch")
            highest_pixel = self.origin.y + 2 + 2 * (self.display_height - 1)
            if highest_pixel > 319:
                raise ValueError(
                    f"upright display reaches Y{highest_pixel}, above Java build height Y319; "
                    "use the classic superflat grass surface at Y-61 for the full 320x180 computer"
                )
        if self.memory_layer_pitch < 12 or self.memory_layer_pitch % 4:
            raise ValueError("memory layer pitch must be at least 12 and divisible by 4")
        if self.storage_origin_y - 4 < self.minimum_build_y:
            raise ValueError("storage base would place supports below the grass surface")
        if self.memory_control_ceiling > 307:
            raise ValueError("memory controls must leave the global routing canopy above Y307")
        decoder_height = max(4, 12 * max(0, (self.bank_words - 1).bit_length() - 1))
        if self.memory_binary_rows and self.storage_origin_y + decoder_height > self.memory_control_ceiling:
            raise ValueError("binary row decoder exceeds the memory routing canopy")
        if self.maximum_memory_layers < 1:
            raise ValueError("grass surface leaves no memory layer below the routing canopy")
        if self.memory_layers is not None and not 1 <= self.memory_layers <= self.maximum_memory_layers:
            raise ValueError(f"requested memory layers exceed the above-ground routing limit of {self.maximum_memory_layers}")

    @property
    def storage_bank(self) -> MemoryBankSpec:
        if self.memory_staggered:
            return StaggeredMemoryBankSpec(words=self.bank_words, word_bits=self.bank_word_bits,
                                           decoder_branches=self.memory_decoder_branches)
        return MemoryBankSpec(words=self.bank_words, word_bits=self.bank_word_bits)

    @property
    def decoder_lane(self) -> int:
        # The high-bit helix and the extra address rails occupy sixteen
        # more blocks than the ordinary thirteen-block decoder column.
        return 32 if self.memory_decoder_branches > 1 else 16

    @property
    def minimum_build_y(self) -> int:
        return self.surface_y + 1

    @property
    def storage_origin_y(self) -> int:
        return self.surface_y + 5 if self.memory_base_y is None else self.memory_base_y

    @property
    def maximum_memory_layers(self) -> int:
        return min(32, (self.memory_control_ceiling - self.storage_origin_y - 7) // self.memory_layer_pitch + 1)

    @property
    def resolved_memory_layers(self) -> int:
        return self.maximum_memory_layers if self.memory_layers is None else self.memory_layers


@dataclass(frozen=True, kw_only=True)
class OutletGeometry(MachineGeometry):
    """Local cache and VRAM with explicit corners in the transverse layout."""
    memory_outlets: tuple[tuple[int, int], tuple[int, int]]
    stacked_outlets: bool = False
    processor_ram: bool = False
    processor_flash: bool = False
    graphics_socket: bool = False
    register_panel: bool = False
    column_decoder: bool = False

    def __post_init__(self):
        super().__post_init__()
        if type(self.register_panel) is not bool or self.register_panel and not self.graphics_socket:
            raise ValueError('the local register panel needs the integrated graphics layout')
        if type(self.column_decoder) is not bool or self.column_decoder and not (
                self.processor_flash and self.memory_decoder_branches == 1):
            raise ValueError("column_decoder needs processor flash and a single binary row decoder")
        from .storage_stacks import validate_outlets
        validate_outlets(self)


def _geometry_fields(g):
    return {field.name: getattr(g, field.name) for field in fields(MachineGeometry)}


def with_memory_outlets(g: MachineGeometry, *, cache, vram, stacked=False, processor_ram=False,
                        processor_flash=False,graphics_socket=False,register_panel=False,column_decoder=False) -> OutletGeometry:
    """Use (minimum X, minimum Z) offsets from g.origin for the two low stacks."""
    return OutletGeometry(**_geometry_fields(g), memory_outlets=(cache, vram),stacked_outlets=stacked,
                          processor_ram=processor_ram,processor_flash=processor_flash,
                          graphics_socket=graphics_socket,register_panel=register_panel,
                          column_decoder=column_decoder)


def geometry_from_hardware(hardware: dict) -> MachineGeometry:
    """Restore a saved geometry while retaining the base layout's exact schema."""
    data = dict(hardware)
    if not isinstance(data["origin"], Vec3):
        data["origin"] = Vec3(**data["origin"])
    if "memory_outlets" not in data:
        return MachineGeometry(**data)
    offsets = data.pop("memory_outlets")
    if (type(offsets) not in (tuple, list) or len(offsets) != 2
            or any(type(p) not in (tuple, list) for p in offsets)):
        raise ValueError("expected two memory outlet coordinates")
    return OutletGeometry(**data, memory_outlets=(tuple(offsets[0]), tuple(offsets[1])))


def memory_placement_options(config: dict) -> dict[str, int | None]:
    """Use the detected/declared grass surface as the placement authority."""
    memory = config["memory"]
    if memory.get("row_decoder", "binary") != "binary":
        raise ValueError("production memory requires the binary row-address decoder")

    staggered = memory.get("staggered", False)
    for key, pitch in (("bit_pitch", 3 if staggered else 4), ("word_pitch", 6)):
        for option in (key, "bank_" + key):
            value = memory.get(option, pitch)
            if type(value) is not int or value != pitch:
                raise ValueError(f"memory.{option} must be {pitch} for the selected storage layout")

    def optional_int(key: str) -> int | None:
        value = memory.get(key, "auto")
        if value == "auto" or value is None:
            return None
        if type(value) is not int:
            raise ValueError(f"memory.{key} must be an integer or 'auto'")
        return value

    return {"surface_y": config["world"].get("surface_y", -61),
            "memory_layers": optional_int("stack_layers"),
            "memory_staggered": staggered,
            "memory_decoder_branches": memory.get("decoder_branches", 1),
            "memory_layer_pitch": memory.get("stack_layer_pitch", 12),
            "memory_base_y": optional_int("storage_base_y"),
            "memory_control_ceiling": memory.get("control_ceiling_y", 307),
            "memory_binary_rows": memory.get("row_decoder", "binary") == "binary",
            "memory_share_small_tile": memory.get("share_small_memory_tile", True),
            "compact_regular_layout": config.get("generator", {}).get("compact_regular_layout", False),
            "memory_across": config.get("generator", {}).get("memory_across", False)}

@dataclass(frozen=True)
class PhysicalOrigins:
    cpu: Vec3
    gpu: Vec3
    control: Vec3
    cache: Vec3
    ram: Vec3
    flash: Vec3
    vram: Vec3
    input: Vec3
    display: Vec3


@dataclass(frozen=True)
class StackedBankPacking:
    """Compare layer counts while preserving every complete physical bank."""

    fabric: MemoryFabricSpec
    layers: int = 16
    layer_pitch: int = 16

    def __post_init__(self) -> None:
        _ = self.stacked

    @property
    def stacked(self) -> StackedMemoryFabricSpec:
        return StackedMemoryFabricSpec(self.fabric.total_bytes, self.fabric.bank,
                                      self.fabric.banks_per_row, self.fabric.bank_gap_x,
                                      self.fabric.bank_gap_z, self.layers, self.layer_pitch)

    @property
    def groups(self) -> int:
        return self.stacked.group_count

    def bank_origin(self, origin: Vec3, bank_index: int) -> Vec3:
        return self.stacked.bank_origin(origin, bank_index)

    def bounds(self, origin: Vec3, *, local_controls: bool = False) -> Box:
        return self.stacked.bounds(origin, local_controls=local_controls)


def shared_end_stacks(g: MachineGeometry) -> bool:
    """Pack the RAM and flash tails in the 106-bank profile.

    Two full flash columns leave four banks in a third. RAM fills its
    upper 26 layers. Cache and VRAM flank the six-bank RAM tail in the
    fourth column. Each vertical boundary keeps four empty blocks.
    OutletGeometry uses the same full profile with a shorter shared
    RAM/flash column and separate cache and VRAM stacks.
    """
    return (g.memory_share_small_tile and g.memory_binary_rows
            and (g.bank_words, g.bank_word_bits, g.memory_layer_pitch) == (1024, 32, 12)
            and (g.cache_bytes, g.ram_bytes, g.flash_bytes, g.vram_bytes)
            == (8 << 10, 128 << 10, 256 << 10, 32 << 10)
            and g.banks_per_row >= 3 and g.resolved_memory_layers >= 30
            and g.storage_origin_y + 359 <= g.memory_control_ceiling
            and g.storage_origin_y == g.origin.y and g.origin.y + 359 <= 307)


def raised_wall(g: MachineGeometry) -> bool:
    return (shared_end_stacks(g) and g.compact_regular_layout
            and g.display_orientation == "upright" and g.origin.y + 359 <= 307)


def diagnostic_origin(console: Vec3, *, raised: bool) -> Vec3:
    """Leave the console and screen fixed while clearing the nearest bank."""
    return console.offset(dy=148, dz=-128) if raised else console.offset(dz=-224)


def debug_origin(g: MachineGeometry, console: Vec3) -> Vec3:
    return diagnostic_origin(console, raised=raised_wall(g))


def _end_origins(g, flash_origin, fabrics):
    # Give the flash address column, RAM address column and upper RAM
    # storage a separate approach. Two lanes inset the RAM column and
    # keep one lane clear between the independent decoder spines.
    shared = shared_memory_tile(g)
    ram_origin = fabrics["flash"].group_origin(flash_origin, 2).offset(dx=2 * g.decoder_lane, dy=shared["ram"][0])
    end = fabrics["ram"].group_origin(ram_origin, 1)
    return dict(flash=flash_origin, ram=ram_origin,
                cache=replace(end, y=g.storage_origin_y),
                vram=replace(end, y=g.storage_origin_y + shared["vram"][0]))


def default_origins(g: MachineGeometry) -> PhysicalOrigins:
    if isinstance(g, OutletGeometry):
        from .storage_stacks import separate_origins
        return separate_origins(g)
    if g.memory_across:
        return _across_origins(replace(g, memory_across=False))
    ox, oy, oz = g.origin.x, g.origin.y, g.origin.z
    cache, ram, flash = memory_specs(g)
    memory_origins: dict[str, Vec3] = {}
    # Adjacent fabrics share a compact horizontal district. Keep a real 512
    # block routing corridor between exact local-control/return envelopes.
    # The screen ends at X+1599; X+2400 reserves an 800-block clear approach
    # before the first memory envelope. The console sits in the north gap.
    left = ox + 2_400
    fabrics = {"cache": cache, "vram": vram_spec(g), "ram": ram, "flash": flash}
    shared = shared_memory_tile(g)
    if shared_end_stacks(g):
        # A complete unturned layout uses the same layer ownership.
        base = Vec3(left - flash.decoder_x_offset + 4, g.storage_origin_y, oz)
        memory_origins = _end_origins(g, base, fabrics)
    elif shared:
        # Independently controlled cache/VRAM/RAM share X/Z only after their
        # full native banks, four-block separators and decoder columns fit.
        x = left - min(fabrics[name].bounds(Vec3(0, g.storage_origin_y + dy, 0)).min.x
                       for name, (dy, _) in shared.items())
        for name, (dy, _) in shared.items():
            memory_origins[name] = Vec3(x, g.storage_origin_y + dy, oz)
        left = max(fabrics[name].bounds(memory_origins[name]).max.x for name in shared) + 1 + 512
    for name, fabric in fabrics.items():
        if name in memory_origins:
            continue
        relative_bounds = fabric.bounds(Vec3(0, g.storage_origin_y, 0))
        base = Vec3(left - relative_bounds.min.x, g.storage_origin_y, oz)
        box = fabric.bounds(base)
        memory_origins[name] = base
        left = box.max.x + 1 + 512
    original = PhysicalOrigins(
        cpu=Vec3(ox, oy, oz - 600_000),
        gpu=Vec3(ox, oy, oz - 500_000),
        control=Vec3(ox, oy, oz - 400_000),
        cache=memory_origins["cache"],
        ram=memory_origins["ram"],
        flash=memory_origins["flash"],
        vram=memory_origins["vram"],
        input=Vec3(ox + 900, oy, oz - 8),
        display=(Vec3(ox + 489, oy + 2, oz + 512)
                 if g.display_orientation == "upright" else Vec3(ox, oy, oz + 400)),
    )
    if not g.compact_regular_layout:
        return original
    return _compact_regular(g, original, fabrics, shared)


@lru_cache(maxsize=16)
def _across_origins(longitudinal):
    """Turn storage behind the controls and leave the viewing side open."""
    origins = default_origins(longitudinal)
    names = ("cache", "ram", "flash", "vram")
    fabrics = (*memory_specs(longitudinal), vram_spec(longitudinal))
    return _turn_stacks(longitudinal, origins, names, fabrics)


def _turn_stacks(longitudinal, origins, names, fabrics):
    """Retain the same control and wall clearance for the specified stacks."""
    from .hardware.memory_frame import across
    boxes = [f.bounds(getattr(origins, key)) for key, f in zip(names, fabrics, strict=True)]
    # Preserve the exact chunk phase of every bank. The west and east
    # terminals flank the screen. Use each tile's actual top so that
    # the debug stairs can pass over a shorter outer stack.
    center = (min(b.min.z for b in boxes) + max(b.max.z for b in boxes)) // 2
    dx = ((origins.input.x + center + 8) // 16) * 16
    if raised_wall(longitudinal):
        # Four staggered native faces use three more 16-block turns.
        # Keep the east and west shell contacts within every memory face.
        dx += 3 * 16
    clearance = _stair_run(longitudinal.minimum_build_y - 1) + 16
    dz = ((origins.input.z - 224 - clearance - max(b.max.x for b in boxes)) // 16) * 16
    if (longitudinal.compact_regular_layout and longitudinal.memory_binary_rows
            and longitudinal.display_orientation == "upright"):
        # The lowest wall contact rises farthest. Each wire first runs
        # six blocks south, then turns north on its own column. Keep two
        # blocks for the halo until it is three above the obstructing tile.
        # The real router checks all stair steps, turns and timing again.
        wall = debug_origin(longitudinal, origins.input)
        y = wall.y + 1
        front = wall.z
        limits = []
        # East- and west-facing controller contacts turn at ground level,
        # then climb north. Their first rise has no six-block wall lead.
        # A narrower tile can pull the first VRAM bank into this riser even
        # when the higher debug wall still clears it.
        from .hardware.controls import control_route_access
        turns = [point for point,modes in control_route_access(origins.input).items()
                 if modes in (("east",),("west",))]
        controls = []
        for name, fabric in zip(names, fabrics, strict=True):
            for box in fabric.collision_bounds(getattr(origins,name)):
                rise = max(0, box.max.y+3-y)
                run = rise+2*max(0,(rise-1)//10)
                # Never move the bank into the panel itself, even for a
                # custom-height tile below the first horizontal lead.
                limit = min(front-8, front+6-run-2)
                limits.append(limit - box.max.x)
                for p in turns:
                    rise = max(0, box.max.y+3-p.y)
                    run = rise+2*max(0,(rise-1)//10)
                    controls.append(p.z-run-2-box.max.x)
        dz = max(dz, (min(limits)//16)*16)
        if longitudinal.memory_staggered:
            # Keep the repeating return rails together in a chunk. Phase
            # four saves four occupied device columns on the 106-bank board.
            # Always round away from the control approaches.
            safe = min(dz,*controls)
            dz = safe - (safe-4)%16
        else:
            dz = min(dz, (min(controls)//16)*16)
    return replace(origins, **{key: across(getattr(origins, key)).offset(dx=dx, dz=dz) for key in names})


def _first_aligned(start: int, lower: int) -> int:
    """Smallest translation by whole chunks reaching the given lower bound."""
    return lower + (start - lower) % 16


def _stair_run(y: int) -> int:
    # The external branch at Y314 has a Y310 landing. A stair refresh adds
    # two horizontal steps between each ten-block climb (routing.iter_stair).
    rise = abs(310 - y)
    return rise + 2 * max(0, (rise - 1) // 10)


def _operator_origins(g, original, panel):
    """Center the complete visible lamp grid at the actual standing eye."""
    from .hardware.viewing import OperatorCamera

    if panel.width < 1 or panel.height < 1:
        raise ValueError("compact layout requires a positive display size")
    zero = g.origin.x
    if panel.orientation == "horizontal":
        # Standalone panels take data from the north and row selects from
        # the west. Keep their northern corridor beside the operator area.
        console = replace(original.input, x=_first_aligned(original.input.x, zero))
        bounds = panel_bounds(original.display, panel)
        left = console.x + 300 + 16
        front = control_bounds(console).max.z + 16
        display = original.display.offset(_first_aligned(bounds.min.x, left) - bounds.min.x,
                                          0, _first_aligned(bounds.min.z, front) - bounds.min.z)
        return console, display

    eye_x = control_interaction_descriptor(original.input)["screen_viewing_eye"][0]
    centered = math.ceil(eye_x - panel.physical_width / 2)
    # Keep the whole district east of the spawn platform at X-16. The debug
    # wall, clock, keyboard and rear stair exits translate with the console.
    left = min(centered, original.input.x)
    shift = _first_aligned(left, zero) - left
    console = original.input.offset(dx=shift)
    eye = tuple(control_interaction_descriptor(console)["screen_viewing_eye"])
    x, y = centered + shift, original.display.y
    z = _first_aligned(original.display.z, control_bounds(console).max.z + 16)
    # Move south in whole chunks until every lamp corner fits in the same
    # 16:9 camera used by viewing.screen_projection.
    while True:
        pitch = math.degrees(math.atan2(y + panel.physical_height / 2 - eye[1], z - eye[2]))
        camera = OperatorCamera(eye, pitch)
        corners = (camera.project((xx, yy, z)) for xx in (x, x + panel.physical_width)
                   for yy in (y, y + panel.physical_height))
        if all(p and 0 <= p[0] <= camera.width and 0 <= p[1] <= camera.height for p in corners):
            return console, Vec3(x, y, z)
        z += 16


def _compact_regular(g, original, fabrics, shared):
    """Leave real stair approaches, preserving each group's native alignment."""
    panel = LampPanelSpec(g.display_width, g.display_height, g.pixel_pitch_x, g.pixel_pitch_y,
                          g.display_orientation)
    console, display = _operator_origins(g, original, panel)
    # The complete computer's constant-high terminal is the easternmost
    # console outlet. Include the panel's diagonal row leads as well as the
    # visible grid. Beyond their climbs the flat wires clear the Y307 canopy.
    right = max(panel_bounds(display, panel).max.x, console.x + 300 + _stair_run(console.y + 1),
                *(pin.x + _stair_run(pin.y) for pin in panel_route_access(display, panel)))
    if shared_end_stacks(g):
        # The first flash decoder occupies the west edge of the group.
        # Preserve its chunk phase when rotating behind the console.
        edge = _first_aligned(0, right + 17)
        base = Vec3(edge - fabrics["flash"].decoder_x_offset + 4,
                    g.storage_origin_y, g.origin.z + (4 - g.origin.z) % 16)
        return replace(original, input=console, display=display, **_end_origins(g, base, fabrics))
    groups = ([tuple(shared)] if shared else []) + [(key,) for key in fabrics if key not in shared]
    # Full-depth rows can send their north inputs and south read returns past
    # the neighboring faces. A short tail or extra row instead needs room for
    # an entire climb before the next group.
    common_faces = all(fabric.group_count <= fabric.banks_per_row and
                       fabric.tile_spec(fabric.group_count - 1).words == g.bank_words
                       for fabric in fabrics.values())
    moved = {}
    for index, group in enumerate(groups):
        boxes = [fabrics[name].bounds(getattr(original, name)) for name in group]
        left = min(box.min.x for box in boxes)
        # One empty chunk allows two six-block escape lanes plus the electrical
        # halo at either side. Decoder columns count as occupied geometry.
        # Align the outer decoder and the north control edge with actual
        # chunk boundaries. The bank and every local route move together.
        align = common_faces and g.memory_binary_rows and g.bank_words == 1024 and g.bank_word_bits == 32
        shift = _first_aligned(0 if align else left, right + 17) - left
        dz = 16*index if common_faces else 0
        if align:
            dz += (-min(box.min.z for box in boxes)) % 16
        # West-facing read enables turn north, climb, then turn east at
        # Y310. Stagger their landings to keep those east runs independent.
        for name in group:
            moved[name] = getattr(original, name).offset(dx=shift, dz=dz)
        right = max(box.max.x for box in boxes) + shift
        if not common_faces:
            right += _stair_run(min(box.min.y for box in boxes))
    return replace(original, input=console, display=display, **moved)


def _box_from_size(origin: Vec3, sx: int, sy: int, sz: int) -> Box:
    return Box(
        origin,
        Vec3(origin.x + sx - 1, origin.y + sy - 1, origin.z + sz - 1),
    )


def _fabric_dimensions(fabric: MemoryFabricSpec) -> tuple[int, int, int]:
    count = fabric.bank_count
    columns = min(fabric.banks_per_row, count)
    rows = math.ceil(count / fabric.banks_per_row)
    width = columns * fabric.bank.width + max(0, columns - 1) * fabric.bank_gap_x
    depth = rows * fabric.bank.depth + max(0, rows - 1) * fabric.bank_gap_z
    return width, fabric.bank.height, depth


def shared_memory_tile(g: MachineGeometry) -> dict[str, tuple[int, int]]:
    """Safe Y/decoder-X offsets for complete small fabrics in a shared tile.

    Higher grass presets or explicit lower layer limits fall back to separate
    tiles. Each fabric keeps its own bank/address/data/enable/return circuits.
    """
    base = decoder_offset(g.storage_bank)
    if isinstance(g, OutletGeometry):
        from .storage_stacks import ram_rise
        if g.column_decoder:
            # The ten-bit lower address helices rise past the RAM floor.
            # Keep those columns west of the upper bank-control towers.
            return {"flash":(0,-36), "ram":(8*g.memory_layer_pitch+4,-36),
                    "cache":(0,-56), "vram":(0,-56)}
        if g.processor_ram:
            # Align both sixteen-bank RAM columns. One sits above the
            # display store, the other above the executable cache. The
            # low decoders have their own vertical address corridors.
            return {"flash":(0,base), "ram":(8*g.memory_layer_pitch+4,base),
                    "cache":(0,base-g.decoder_lane), "vram":(0,base-g.decoder_lane)}
        result = {"flash": (0, base), "ram": (ram_rise(g), base)}
        if g.stacked_outlets:
            # The lower helix runs outside the upper one. Their return
            # and select apertures remain on distinct vertical planes.
            result.update(cache=(0,base-g.decoder_lane),vram=(2*g.memory_layer_pitch+4,base))
        return result
    if shared_end_stacks(g):
        # Offsets relative to the storage floor. The RAM tail sits between
        # cache and VRAM. The first RAM group also covers the flash tail.
        return {"cache": (0, base - 2 * g.decoder_lane), "ram": (52, base - g.decoder_lane),
                "vram": (128, base)}
    if not g.memory_share_small_tile or not g.memory_binary_rows:
        return {}
    bank = g.storage_bank
    sizes = {"cache": g.cache_bytes, "vram": g.vram_bytes, "ram": g.ram_bytes}
    if any(size % bank.bytes for size in sizes.values()):
        return {}
    counts = {name: size // bank.bytes for name, size in sizes.items()}
    if any(not 1 <= count <= g.resolved_memory_layers for count in counts.values()):
        return {}
    if sum(counts.values()) > g.resolved_memory_layers:
        return {}
    offsets = {}
    layers = 0
    decoder_height = max(4, 12 * max(0, (g.bank_words - 1).bit_length() - 1))
    for index, (name, banks) in enumerate(counts.items()):
        dy = layers * g.memory_layer_pitch + index * 4
        highest = g.storage_origin_y + dy + max((banks - 1) * g.memory_layer_pitch + 7, decoder_height)
        if highest > g.memory_control_ceiling:
            return {}
        offsets[name] = (dy, base - g.decoder_lane * (len(counts) - index - 1))
        layers += banks
    return offsets


def _stacked_fabric(g: MachineGeometry, total_bytes: int, *, decoder_x_offset: int = BINARY_ROW_X_OFFSET) -> StackedMemoryFabricSpec:
    bank = g.storage_bank
    banks = (total_bytes + bank.bytes - 1) // bank.bytes
    layers = min(g.resolved_memory_layers, banks)
    if isinstance(g, OutletGeometry):
        from .storage_stacks import split_layers
        layers = split_layers(g, total_bytes)
    elif shared_end_stacks(g) and total_bytes == g.ram_bytes:
        layers = 26
    if getattr(g,"column_decoder",False):
        from .hardware.column_memory import ColumnFabric
        return ColumnFabric(total_bytes=total_bytes,bank=bank,layers=layers,
                            banks_per_row=min(g.banks_per_row,max(1,math.ceil(banks/layers))),
                            decoder_x_offset=decoder_x_offset,across=g.memory_across)
    fabric = StackedMemoryFabricSpec(total_bytes=total_bytes, bank=bank,
                                  banks_per_row=min(g.banks_per_row, max(1, math.ceil(banks / max(1, layers)))),
                                  layers=layers, layer_pitch=g.memory_layer_pitch, binary_rows=g.memory_binary_rows,
                                  decoder_x_offset=decoder_x_offset, across=g.memory_across)
    if shared_end_stacks(g) and fabric.group_count > 1:
        # Each column gets a distinct approach for the read-enable stair.
        # The ordinary front stack has two extra interleaved decoder lanes.
        if g.memory_staggered:
            pitch = 208 + g.decoder_lane
            if isinstance(g,OutletGeometry) and g.processor_ram and total_bytes==g.ram_bytes:
                pitch += g.decoder_lane
            if not isinstance(g, OutletGeometry) and total_bytes != g.flash_bytes:
                pitch += 2 * g.decoder_lane
        else:
            pitch = 280 if total_bytes == g.flash_bytes else 312
        return replace(fabric, bank_gap_x=pitch-bank.width, column_stagger_z=16)
    if g.compact_regular_layout and fabric.banks_per_row > 1:
        if (fabric.group_count == fabric.banks_per_row == 2 and fabric.binary_rows
                and fabric.tile_spec(1).words == bank.words and decoder_x_offset == decoder_offset(bank)):
            # A one-chunk Z offset separates the two same-height read
            # enable turns. Each tile retains identical local geometry.
            pitch = _first_aligned(0, bank.width+160)
            return replace(fabric, bank_gap_x=pitch-bank.width, column_stagger_z=16)
        # Within one fabric all tiles on a row have identical read-enable Y/Z.
        # Their west turns extend 18 blocks (10 inside the box, three clear,
        # rounded to a six-block lane). Leave an extra lane and the wire halo.
        pitch = _stair_run(g.storage_origin_y + 4) + 18 + 6 + 2
        if pitch > fabric.group_stride_x:
            extra = _first_aligned(fabric.group_stride_x, pitch) - fabric.group_stride_x
            fabric = replace(fabric, bank_gap_x=fabric.bank_gap_x + extra)
    return fabric


def memory_specs(g: MachineGeometry) -> tuple[StackedMemoryFabricSpec, StackedMemoryFabricSpec, StackedMemoryFabricSpec]:
    shared = shared_memory_tile(g)
    return tuple(_stacked_fabric(g, size, decoder_x_offset=shared.get(name, (0, decoder_offset(g.storage_bank)))[1])
                 for name, size in (("cache", g.cache_bytes), ("ram", g.ram_bytes), ("flash", g.flash_bytes)))


def vram_spec(g: MachineGeometry) -> StackedMemoryFabricSpec:
    return _stacked_fabric(g, g.vram_bytes, decoder_x_offset=shared_memory_tile(g).get("vram", (0, decoder_offset(g.storage_bank)))[1])


def memory_approach(g: MachineGeometry) -> int:
    """Start the shell outside the northernmost transverse bus stair."""
    if not g.memory_across:
        return 16
    from .hardware.memory_backbone import fabric_tile_ports
    origins = default_origins(g)
    bodies, landings = [], []
    for key, fabric in zip(("cache","ram","flash","vram"), (*memory_specs(g), vram_spec(g)), strict=True):
        base = getattr(origins, key)
        bodies.append(fabric.bounds(base).min.z)
        for pins in fabric_tile_ports(base, fabric):
            taps = (*pins.bank_select, *pins.write_data, pins.write_enable, *pins.row_address, *pins.selected_word)
            # _stair_run measures a Y310 landing. The compact bus lands at Y311.
            landings.extend(p.z - _stair_run(p.y-1) for p in taps)
    return max(16, ((min(bodies) - min(landings) + 8 + 15) // 16) * 16)


def plan_machine(g: MachineGeometry, *, origins: PhysicalOrigins | None = None) -> BuildPlan:
    """Coarse floorplan using the real physical memory/display dimensions."""
    origins = default_origins(g) if origins is None else origins
    cache_spec, ram_spec, flash_spec = memory_specs(g)
    vram_fabric = vram_spec(g)

    panel = LampPanelSpec(
        width=g.display_width,
        height=g.display_height,
        pixel_pitch_x=g.pixel_pitch_x,
        pixel_pitch_y=g.pixel_pitch_y,
        orientation=g.display_orientation,
    )

    plan = BuildPlan()

    # Compact logic acquires its exact boxes from the routed partitions.
    # Keep legacy planning reservations only for callers using the flat model.
    if not g.compact_regular_layout:
        plan.add(ComponentPlan(
            "cpu",
            _box_from_size(origins.cpu, 2_000_000, 16, 50_000),
            "synthesized-logic",
            metadata={"word_bits": 32, "native_sha": True},
        ))
        plan.add(ComponentPlan(
            "gpu",
            _box_from_size(origins.gpu, 2_000_000, 16, 50_000),
            "synthesized-logic",
            metadata={"command_processor": True},
        ))
        plan.add(ComponentPlan(
            "control",
            _box_from_size(origins.control, 1_000_000, 16, 50_000),
            "synthesized-logic",
            metadata={"input": True, "memory_controller": True, "display_bridge": True},
        ))

    plan.add(ComponentPlan(
        "cache",
        cache_spec.bounds(origins.cache),
        "physical-memory",
        metadata={"bytes": g.cache_bytes, "banks": cache_spec.bank_count, "layers": cache_spec.layers, "tiles": cache_spec.group_count},
        collision_boxes=cache_spec.collision_bounds(origins.cache),
    ))
    plan.add(ComponentPlan(
        "ram",
        ram_spec.bounds(origins.ram),
        "physical-memory",
        metadata={"bytes": g.ram_bytes, "banks": ram_spec.bank_count, "layers": ram_spec.layers, "tiles": ram_spec.group_count},
        collision_boxes=ram_spec.collision_bounds(origins.ram),
    ))
    plan.add(ComponentPlan(
        "flash",
        flash_spec.bounds(origins.flash),
        "physical-memory",
        metadata={"bytes": g.flash_bytes, "banks": flash_spec.bank_count, "layers": flash_spec.layers, "tiles": flash_spec.group_count, "persistent": True},
        collision_boxes=flash_spec.collision_bounds(origins.flash),
    ))
    plan.add(ComponentPlan(
        "vram",
        vram_fabric.bounds(origins.vram),
        "physical-memory",
        metadata={"bytes": g.vram_bytes, "banks": vram_fabric.bank_count, "layers": vram_fabric.layers, "tiles": vram_fabric.group_count, "gpu": True},
        collision_boxes=vram_fabric.collision_bounds(origins.vram),
    ))

    plan.add(ComponentPlan(
        "input",
        control_bounds(origins.input),
        "physical-input",
        metadata={"keyboard": "8x8 with Shift", "controller": True, "power": True,
                  "pause": True, "manual_step": True,
                  "player_interaction": control_interaction_descriptor(origins.input)},
        collision_boxes=control_collision_bounds(origins.input),
    ))

    plan.add(ComponentPlan(
        "display",
        panel_bounds(origins.display, panel),
        "physical-display",
        metadata={
            "width": panel.width,
            "height": panel.height,
            "bits_per_pixel": 1,
            "pixel_pitch_x": panel.pixel_pitch_x,
            "pixel_pitch_y": panel.pixel_pitch_y,
            "orientation": ("upright-xy-viewed-from-north" if panel.orientation == "upright"
                            else "horizontal-xz-viewed-from-above"),
        },
    ))

    for name, origin, bounds in (
        ("debug-panel", debug_origin(g, origins.input),
         CONSOLE_BOUNDS if getattr(g,"register_panel",False) else DEBUG_BOUNDS),
        ("clock", system_clock_origin(origins.input), CLOCK_BOUNDS),
    ):
        plan.add(ComponentPlan(name, Box(origin.offset(*bounds[0]), origin.offset(*bounds[1])),
                               "physical-diagnostics" if name == "debug-panel" else "physical-clock"))

    return plan
