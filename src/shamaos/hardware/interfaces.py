"""Physical terminal access contracts without enumerating literal memory bits."""
from dataclasses import dataclass
from typing import Iterator, Mapping

from ..layout import MachineGeometry, debug_origin, default_origins, memory_specs, vram_spec
from ..model import Box, Placement, Vec3
from .clock import clock_ports, iter_clock
from .controls import control_bounds, control_route_access, iter_controls
from .debug import debug_ports, iter_debug_panel
from .display import LampPanelSpec, iter_panel_terminal_keepouts, panel_bounds, panel_route_access
from .memory import DUST, SUPPORT
from .logic import REDSTONE_BLOCK
from .memory_backbone import fabric_tile_ports, iter_stacked_tile_terminal_keepouts, stacked_tile_bounds
from .binary_row_decoder import binary_row_obstacle_bounds, iter_binary_row_terminal_keepouts


@dataclass(frozen=True)
class RoutingInterfaces:
    access: dict[Vec3,tuple[str,...]]
    obstacles: tuple[Placement,...]
    endpoint_bounds: dict[Vec3,Box]
    obstacle_bounds: tuple[Box,...]
    minimum_y: int


def iter_constant_high(point: Vec3, component: str = "system-constant-high") -> Iterator[Placement]:
    """Feed the south-facing terminal without an active block under its exit."""
    supply = point.offset(dz=-1)
    yield Placement(supply.offset(dy=-1), REDSTONE_BLOCK, component)
    yield Placement(supply, DUST, component)
    yield Placement(point.offset(dy=-1), SUPPORT, component)
    yield Placement(point, DUST, component)


def memory_interfaces(origin, fabric, minimum_y):
    """Keep each rotated bank's taps and decoder obstacles in the same frame."""
    if fabric.across:
        from .memory_frame import across, across_blocks, across_box
        regular = memory_interfaces(*fabric.local_frame(origin), minimum_y)
        faces = {"north": "edge-east", "south": "edge-west", "west": "north"}
        return RoutingInterfaces(
            {across(p): tuple(faces[direction] for direction in modes)
             for p, modes in regular.access.items()},
            tuple(across_blocks(regular.obstacles)),
            {across(p): across_box(box) for p, box in regular.endpoint_bounds.items()},
            tuple(map(across_box, regular.obstacle_bounds)), minimum_y)
    access, endpoint_bounds = {}, {}
    obstacles, obstacle_bounds = [], []
    for group,pins in enumerate(fabric_tile_ports(origin,fabric)):
        tile_origin=fabric.group_origin(origin,group)
        tile=fabric.tile_spec(group)
        bounds=stacked_tile_bounds(tile_origin,tile)
        obstacle_bounds.append(bounds)
        obstacles.extend(iter_stacked_tile_terminal_keepouts(tile_origin,tile))
        if fabric.binary_rows:
            read_face = "north" if tile.read_lead else "west"
            groups=(((*pins.bank_select,pins.write_enable),"north"),((pins.read_enable,),read_face),
                    (pins.write_data,"north"),(pins.selected_word,"south"))
            decoder_x=tile_origin.x+fabric.decoder_x_offset
            decoder_boxes=binary_row_obstacle_bounds(tile_origin,tile,decoder_x=decoder_x)
            obstacle_bounds.extend(decoder_boxes)
            obstacles.extend(iter_binary_row_terminal_keepouts(tile_origin,tile,decoder_x=decoder_x))
            for pin,box in zip(pins.row_address,decoder_boxes[1:]):
                access[pin]=("north",)
                endpoint_bounds[pin]=box
        else:
            groups=(((*pins.bank_select,*pins.row_select,pins.read_enable,pins.write_enable),"west"),
                    (pins.write_data,"north"),(pins.selected_word,"south"))
        for terminals,direction in groups:
            for pin in terminals:
                access[pin]=(direction,)
                endpoint_bounds[pin]=bounds
    return RoutingInterfaces(access, tuple(obstacles), endpoint_bounds, tuple(obstacle_bounds), minimum_y)


def system_routing_interfaces(
    geometry: MachineGeometry,
    inputs: Mapping[str,tuple[Vec3,...]],
    outputs: Mapping[str,tuple[Vec3,...]],
    *,
    clock_origin: Vec3,
    constant_high: Vec3,
) -> RoutingInterfaces:
    """Declare native access faces and full-height component envelopes.

    Small panels are retained literally. Storage contributes only terminal
    neighborhoods and one bounding volume per tile, so a route cannot climb
    through unenumerated banks or their neighboring tile's occupied volume.
    """
    origins=default_origins(geometry)
    access={pin:("south",) for ports in (inputs,outputs) for pins in ports.values() for pin in pins}
    control_access=control_route_access(origins.input)
    access.update(control_access)
    clock=clock_ports(clock_origin)
    for pin in (clock.enable,clock.hold,clock.clock):
        access[pin]=("south",)
    buffered = "input_capture_busy" in outputs
    display_probes = geometry.compact_regular_layout or buffered
    diagnostics=debug_ports(debug_origin(geometry, origins.input), display_signals=display_probes,
                            capture_signal=buffered)
    for pins in diagnostics.values():
        for pin in pins:
            access[pin]=("wall-south",)
    access[constant_high]=("south",)
    obstacles=[*iter_controls(origins.input),*iter_clock(clock_origin),
               *iter_debug_panel(debug_origin(geometry, origins.input), display_signals=display_probes,
                                 capture_signal=buffered),
               *iter_constant_high(constant_high)]
    control_envelope=control_bounds(origins.input)
    endpoint_bounds=dict.fromkeys(control_access,control_envelope)
    obstacle_bounds=[control_envelope]
    fabrics=(*memory_specs(geometry),vram_spec(geometry))
    for origin,fabric in zip((origins.cache,origins.ram,origins.flash,origins.vram),fabrics):
        bank = memory_interfaces(origin, fabric, geometry.minimum_build_y)
        access.update(bank.access)
        endpoint_bounds.update(bank.endpoint_bounds)
        obstacle_bounds.extend(bank.obstacle_bounds)
        obstacles.extend(bank.obstacles)
    panel=LampPanelSpec(geometry.display_width,geometry.display_height,
                       geometry.pixel_pitch_x,geometry.pixel_pitch_y,
                       orientation=geometry.display_orientation)
    bounds=panel_bounds(origins.display,panel)
    obstacle_bounds.append(bounds)
    obstacles.extend(iter_panel_terminal_keepouts(origins.display,panel))
    display_access=panel_route_access(origins.display,panel)
    access.update(display_access)
    endpoint_bounds.update(dict.fromkeys(display_access,bounds))
    return RoutingInterfaces(access,tuple(obstacles),endpoint_bounds,tuple(obstacle_bounds),geometry.minimum_build_y)
