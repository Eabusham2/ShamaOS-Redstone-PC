"""Placement and route models only. No complete memory or world emission."""
from dataclasses import replace

import pytest

from shamaos.generator import geometry_from_config, load_config
from shamaos.hardware.clock import system_clock_origin
from shamaos.hardware.controls import control_interaction_descriptor
from shamaos.hardware.debug import debug_ports
from shamaos.hardware.display import LampPanelSpec, panel_route_access
from shamaos.hardware.external_router import _plan_escapes
from shamaos.hardware.interfaces import iter_constant_high, system_routing_interfaces
from shamaos.hardware.logic import REDSTONE_BLOCK
from shamaos.hardware.memory import DUST, SUPPORT
from shamaos.hardware.memory_backbone import fabric_tile_ports
from shamaos.hardware.viewing import screen_projection
from shamaos.layout import MachineGeometry, default_origins, memory_specs, plan_machine, shared_memory_tile, vram_spec
from shamaos.model import Placement, Vec3
from shamaos.system_build import _geometry_from_config


def test_opt_in_reduces_regular_bounds_without_losing_hardware_or_the_operator_view():
    config = load_config("configs/default.toml")
    old = geometry_from_config(config)
    original = default_origins(old)
    assert not old.compact_regular_layout
    assert original.input == Vec3(900, -56, -8)
    assert original.display == Vec3(489, -54, 512)
    assert original.cache.x == 3446 and original.flash.x == 2542
    config["generator"]["compact_regular_layout"] = True
    geometry = geometry_from_config(config)
    assert geometry == _geometry_from_config(config) == replace(old, compact_regular_layout=True)
    origins = default_origins(geometry)
    assert origins.display.z < original.display.z
    projection = screen_projection(geometry)
    assert projection["logical_resolution"] == [320, 180] and projection["screen_inside_viewport"]
    assert projection["lamp_horizontal_width_px_range"][0] > 1
    assert shared_memory_tile(geometry) == shared_memory_tile(old)
    assert [origins.cache.y, origins.ram.y, origins.vram.y] == [-56, -4, 72]
    old_fabrics = (*memory_specs(old), vram_spec(old))
    fabrics = (*memory_specs(geometry), vram_spec(geometry))
    assert [f.bank_count for f in fabrics] == [2, 32, 64, 8]
    end = fabrics[1].group_origin(origins.ram,1)
    assert origins.cache.x == end.x == origins.vram.x
    assert origins.cache.z == end.z == origins.vram.z
    assert origins.ram == fabrics[2].group_origin(origins.flash,2).offset(dx=32,dy=52)
    for name, before, after in zip(("cache", "ram", "flash", "vram"), old_fabrics, fabrics):
        assert after.decoder_x_offset == before.decoder_x_offset
        for index in range(before.bank_count):
            a = before.bank_origin(getattr(original, name), index)
            b = after.bank_origin(getattr(origins, name), index)
            assert a.y == b.y
            group, layer = divmod(index, after.layers)
            tile_origin = after.group_origin(getattr(origins,name), group)
            assert b == tile_origin.offset(dy=layer*after.layer_pitch)
            assert tile_origin.x % 8 == 6 and tile_origin.z % 16 == 4
    assert fabrics[2].group_stride_x == 280
    assert fabrics[2].group_origin(origins.flash,1).z == origins.flash.z + 16

    def regular(g, positions):
        return {c.name: c.box for c in plan_machine(g, origins=positions).components
                if c.kind != "synthesized-logic"}

    before = regular(old, original)
    after = regular(geometry, origins)
    assert after.keys() == before.keys()
    assert all(box.min.x >= geometry.origin.x for box in after.values())  # spawn is 16 blocks west
    assert all(geometry.minimum_build_y <= b.min.y <= b.max.y <= 319 for b in after.values())
    assert after["cache"].min.y == after["input"].min.y == after["display"].min.y == geometry.minimum_build_y
    assert after["debug-panel"].max.z == origins.input.z - 128
    assert after["debug-panel"].min.y == origins.input.y + 148
    assert after["input"].max.z < after["display"].min.z
    assert control_interaction_descriptor(origins.input)["activation_count"] == 80
    assert 16 <= after["cache"].min.x - after["flash"].max.x - 1 < 512
    panel = LampPanelSpec(320, 180, 3, 2, "upright")
    for p in panel_route_access(origins.display, panel):
        climb = 310 - p.y
        assert p.x + climb + 2 * ((climb - 1) // 10) < after["flash"].min.x - 1

    def area(boxes):
        return ((max(b.max.x for b in boxes.values()) - min(b.min.x for b in boxes.values()) + 1)
                * (max(b.max.z for b in boxes.values()) - min(b.min.z for b in boxes.values()) + 1))

    assert area(after) < area(before)


@pytest.mark.parametrize("level,orientation", [(-61, "upright"), (63, "horizontal")])
def test_real_escapes_for_all_five_small_tiles_console_screen_clock_and_constant(level, orientation):
    pitch_x, pitch_y = (3, 2) if orientation == "upright" else (5, 4)
    geometry = MachineGeometry(Vec3(57, level + 5, -76), 8, 8, 16, 8, 4, vram_bytes=8,
        bank_words=4, bank_word_bits=8, memory_layers=2, surface_y=level,
        display_orientation=orientation, pixel_pitch_x=pitch_x, pixel_pitch_y=pitch_y,
        compact_regular_layout=True)
    origins = default_origins(geometry)
    plan_machine(geometry)
    assert not shared_memory_tile(geometry)
    constant = origins.input.offset(300, 1)
    routing = system_routing_interfaces(geometry, {}, {}, clock_origin=system_clock_origin(origins.input),
                                        constant_high=constant)
    assert all(block.pos.y > level for block in routing.obstacles)
    assert set(iter_constant_high(constant)).issubset(routing.obstacles)
    # Include the nine display outputs in otherwise empty debug flag slots.
    debug = {p for pins in debug_ports(origins.input.offset(dz=-224), display_signals=True).values() for p in pins}
    assert len(debug) == 1002 and all(routing.access[p] == ("wall-south",) for p in debug)
    access = {p: modes for p, modes in routing.access.items() if p not in debug}
    escapes = _plan_escapes(access, 314, routing.obstacles, access=access, minimum_y=routing.minimum_y,
                            endpoint_bounds=routing.endpoint_bounds, obstacle_bounds=routing.obstacle_bounds)
    assert len(escapes) == len(access) == 157
    assert escapes[constant].escape_z > constant.z
    for name, fabric in zip(("cache", "ram", "flash", "vram"), (*memory_specs(geometry), vram_spec(geometry))):
        for pins in fabric_tile_ports(getattr(origins, name), fabric):
            assert escapes[pins.read_enable].escape_x < pins.read_enable.x
            for p in (*pins.row_address, *pins.bank_select, *pins.write_data, pins.write_enable):
                assert escapes[p].escape_z < p.z
            for p in pins.selected_word:
                assert escapes[p].escape_z > p.z


def test_constant_terminal_preserves_the_routers_active_block_exclusion():
    p = Vec3(0, 65, 0)
    access = {p: ("south",)}
    blocked = [Placement(p.offset(dy=-1), REDSTONE_BLOCK, "constant"), Placement(p, DUST, "constant")]
    with pytest.raises(ValueError, match="cannot isolate"):
        _plan_escapes([p], 80, blocked, access=access)
    blocks = tuple(iter_constant_high(p))
    assert {b.pos: b.block for b in blocks} == {p: DUST, p.offset(dy=-1): SUPPORT,
        p.offset(dz=-1): DUST, p.offset(dy=-1, dz=-1): REDSTONE_BLOCK}
    assert _plan_escapes([p], 80, blocks, access=access)[p].escape_z > p.z


def test_compact_layout_rejects_invalid_flags_and_keeps_the_grass_and_height_guards():
    config = load_config("configs/default.toml")
    config["generator"]["compact_regular_layout"] = "false"
    with pytest.raises(ValueError, match="boolean"):
        geometry_from_config(config)
    config["generator"]["compact_regular_layout"] = True
    g = geometry_from_config(config)
    with pytest.raises(ValueError, match="below the grass"):
        replace(g, origin=g.origin.offset(dy=-1))
    with pytest.raises(ValueError, match="above Java build height"):
        replace(g, surface_y=63, origin=Vec3(0, 68, 0))
    with pytest.raises(ValueError, match="positive display"):
        default_origins(replace(g, display_width=0))
