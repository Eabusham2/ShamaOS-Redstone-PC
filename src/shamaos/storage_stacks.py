"""Pack 106 complete 1,024-row by 32-bit banks in horizontal columns.

In the processor layout two 16-bank RAM tiles stand over cache and VRAM
and only flash remains on the outer edge. A second layout leaves the
first RAM tile over the flash tail. Both preserve the same bank order.
"""
from __future__ import annotations

from dataclasses import replace
from functools import lru_cache

from .model import Box, Vec3


# With three flash tiles and two RAM tiles, at least one RAM tile needs
# 16 layers. For F layers per flash tile, 64 - 2*F remain in the last one.
# F=27 minimizes max(F, 64 - 2*F + 16) with a common RAM base.
_FLASH_LAYERS = 27
_RAM_LAYERS = 16


def validate_outlets(g):
    from .layout import shared_end_stacks

    pairs = g.memory_outlets
    if (type(pairs) is not tuple or len(pairs)!=2
            or any(type(p) is not tuple or len(p)!=2 or any(type(v) is not int for v in p)
                   for p in pairs)):
        raise ValueError("memory outlets require cache and VRAM (x,z) integer offsets")
    if not (g.memory_across and g.memory_staggered and g.compact_regular_layout
            and g.display_orientation=="upright" and shared_end_stacks(g)):
        raise ValueError("separate memory outlets require the transverse staggered 106-bank layout")
    if type(g.stacked_outlets) is not bool or (g.stacked_outlets and
            pairs[1]!=(pairs[0][0],pairs[0][1]+g.decoder_lane)):
        raise ValueError("stacked outlets require coincident banks and separate decoder lanes")
    stride = 160 if g.column_decoder else 208+2*g.decoder_lane
    if type(g.graphics_socket) is not bool or g.graphics_socket and (
            not g.processor_flash or pairs[0][1]-pairs[1][1]<=stride):
        raise ValueError("a graphics socket requires VRAM beside the GPU")
    if type(g.processor_ram) is not bool or g.processor_ram and (
            g.stacked_outlets or not g.graphics_socket and
            pairs[0]!=(pairs[1][0]-16,pairs[1][1]+stride)):
        raise ValueError("processor RAM requires a separate low store beneath each RAM column")
    if type(g.processor_flash) is not bool or g.processor_flash and not g.processor_ram:
        raise ValueError("processor flash requires both processor RAM columns")


def split_layers(g, size):
    if g.processor_flash and size==g.flash_bytes:
        # Three almost even columns. The highest storage must stay
        # below the shared local address and return planes.
        return (g.flash_bytes//g.storage_bank.bytes+2)//3
    return {g.flash_bytes:_FLASH_LAYERS, g.ram_bytes:_RAM_LAYERS,
            g.cache_bytes:2, g.vram_bytes:8}[size]


def ram_rise(g):
    # The lower decoder reaches Y+108. Ten layers end at Y+115,
    # then four air blocks separate them from the upper supports.
    tail = g.flash_bytes // g.storage_bank.bytes - 2*_FLASH_LAYERS
    return tail*g.memory_layer_pitch + 4


def _near(a: Box, b: Box):
    # Allow the empty bay below the second RAM stack. Two horizontal
    # neighbors need one free block, vertical neighbors four empty layers.
    return (a.min.x<=b.max.x+1 and b.min.x<=a.max.x+1
            and a.min.z<=b.max.z+1 and b.min.z<=a.max.z+1
            and a.min.y<=b.max.y+4 and b.min.y<=a.max.y+4)


@lru_cache(maxsize=16)
def _rear(normal, ram, flash):
    """Keep the static banks fixed while comparing low stack positions."""
    from .layout import _turn_stacks, default_origins

    old = default_origins(normal)
    rear = (replace(ram, across=False), replace(flash, across=False))
    tail = rear[1].group_origin(old.flash, 2)
    base = replace(old, ram=tail.offset(dy=ram_rise(normal)))
    turned = _turn_stacks(normal, base, ("ram", "flash"), rear)
    occupied = tuple(box for name, spec in (("ram", ram), ("flash", flash))
                     for box in spec.collision_bounds(getattr(turned, name)))
    return turned, occupied


@lru_cache(maxsize=16)
def _extent(spec, y):
    return spec.bounds(Vec3(0, y, 0))


def _processor_origins(g, normal, cache, ram, flash, video):
    """Place both RAM columns nearest the CPU, with optional flash beyond them."""
    from .layout import default_origins, shared_memory_tile, _turn_stacks
    from .worldio import validate_position

    operator = default_origins(normal)
    (cx,cz),(vx,vz) = g.memory_outlets
    b = _extent(video,g.storage_origin_y)
    video_base = g.origin.offset(vx-b.min.x,0,vz-b.min.z)
    base = video_base
    if g.graphics_socket:
        # Keep the RAM bank numbers and column pitch identical while
        # moving only the graphics store to the GPU side of flash.
        base = g.origin.offset(cx+ram.column_stagger_z-b.min.x,0,cz-ram.group_stride_x-b.min.z)
    if g.processor_flash:
        # Continue the stagger in reverse. Leave a full layer pitch
        # clear between the control faces of VRAM and the flash tail.
        count = flash.group_count
        rear = replace(operator,flash=base.offset(dx=count*flash.column_stagger_z,
                       dz=-count*flash.group_stride_x-g.memory_layer_pitch))
    else:
        rear = _turn_stacks(normal,operator,("flash",),(replace(flash,across=False),))
    top = base.offset(dy=shared_memory_tile(g)["ram"][0])
    near = ram.group_origin(base,1)
    if (cache.bounds(near).min!=g.origin.offset(cx,-4,cz) or ram.group_count!=2
            or ram.bank_count!=32 or ram.layers!=16):
        raise ValueError("processor storage location or capacity changed")
    sections = ((flash,rear.flash),(ram,top),(cache,near),(video,video_base))
    occupied = ()
    for spec,anchor in sections:
        bodies = spec.collision_bounds(anchor)
        for box in bodies:
            validate_position(box.min)
            validate_position(box.max)
            if (box.min.y<g.minimum_build_y or box.max.y>g.memory_control_ceiling
                    or any(_near(box,earlier) for earlier in occupied)):
                raise ValueError("a processor memory stack enters another store or exceeds its height")
        occupied += bodies
    return replace(rear,cache=near,vram=video_base,ram=top)


@lru_cache(maxsize=16)
def separate_origins(g):
    """Rotate the rear stacks as a unit, then set each low column's corner."""
    from .layout import MachineGeometry, _geometry_fields, memory_specs, shared_memory_tile, vram_spec
    from .worldio import validate_position

    normal = MachineGeometry(**dict(_geometry_fields(g), memory_across=False))
    cache, ram, flash = memory_specs(g)
    if g.processor_ram:
        return _processor_origins(g,normal,cache,ram,flash,vram_spec(g))
    turned, occupied = _rear(normal, ram, flash)
    shared = shared_memory_tile(g)
    moved = {}
    for (name, spec), (dx, dz) in zip((("cache", cache), ("vram", vram_spec(g))),
                                      g.memory_outlets, strict=True):
        rise = shared.get(name,(0,))[0]
        native = _extent(spec, g.storage_origin_y + rise)
        anchor = g.origin.offset(dx - native.min.x, rise, dz - native.min.z)
        box = Box(native.min.offset(anchor.x, 0, anchor.z), native.max.offset(anchor.x, 0, anchor.z))
        validate_position(box.min)
        validate_position(box.max)
        # Only the two interleaved decoder envelopes may share height.
        # Check the actual tile, helix and address feed separately there.
        check = spec.collision_bounds(anchor) if g.stacked_outlets else (box,)
        if any(_near(part, other) for part in check for other in occupied):
            raise ValueError(f"{name} needs its own clear storage column")
        occupied += check
        moved[name] = anchor
    if (g.stacked_outlets and moved["vram"]!=moved["cache"].offset(dy=shared["vram"][0])):
        raise ValueError("misaligned cache and VRAM storage cells")
    return replace(turned, **moved)
