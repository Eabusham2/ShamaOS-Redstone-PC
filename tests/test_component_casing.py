"""Exercise the additive skin on small in-memory placements only."""
from collections import Counter
from itertools import product
import sqlite3

import pytest

from shamaos.hardware.appearance import AppearancePlan, AppearanceRegion, CONCRETE, PARTITION_PALETTE
from shamaos.hardware.casing import STAGE, TINT, STAINED, _Footprint, cased_stages
from shamaos.hardware.controls import control_collision_bounds, control_interaction_descriptor, iter_controls
from shamaos.hardware.memory import DUST, SUPPORT
from shamaos.model import Box, Placement, Vec3
from shamaos.worldio import AIR, canonical_block_state


def _run(plan, original, *, spawn=None, surface=-61):
    report = {}
    stages = cased_stages([("original", iter(original))], plan, surface_y=surface, report=report, spawn=spawn)
    streams = {name: list(blocks) for name, blocks in stages}
    assert streams["original"] == original
    shell = {p.pos: p.block for p in streams[STAGE]}
    assert len(shell) == len(streams[STAGE]) == report["added_blocks"]
    assert report["materials"] == Counter(state.name for state in shell.values())
    assert all(canonical_block_state(s) == s for s in set(shell.values()))
    assert not {p.pos for p in original}.intersection(shell)
    assert {(p.x//16,p.z//16) for p in shell} <= {(p.pos.x//16,p.pos.z//16) for p in original}
    assert all(surface < pos.y <= 319 for pos in shell)
    return shell, report


def test_all_components_have_materials_rails_corners_and_tinted_panels():
    regions, blocks = [], []
    for i, (name, palette) in enumerate(PARTITION_PALETTE.items()):
        p = Vec3(i*32+3, 20, 3)
        regions.append(AppearanceRegion(name, Box(p,p.offset(9,9,9)), palette))
        blocks.append(Placement(p, SUPPORT, name))
    from shamaos.system_build import INPUT_HELPERS, PARTITION_SPECS, PRIVATE_BANKS
    from shamaos.shell_partition import SHELL_LOGIC_INSTANCE
    complete = ({k for k,_ in (*PARTITION_SPECS,*INPUT_HELPERS)}
                | {k for row in PRIVATE_BANKS.values() for k in row}
                | {"u_registers","u_panel_pulse",SHELL_LOGIC_INSTANCE})
    assert {r.name for r in regions}==complete
    result, report = _run(AppearancePlan(tuple(regions)), blocks)
    assert all(report["region_blocks"].values())
    for region in regions:
        lo = region.box.min.offset(-2,-2,-2)
        assert result[lo.offset(0,6,6)] == TINT
        assert result[lo.offset(6,13,6)] == TINT
        assert result[lo.offset(6,0,6)] == TINT
        assert result[lo.offset(1,13,6)] in STAINED.values()
        assert result[lo] in CONCRETE.values()
        assert result[lo.offset(0,6,0)] in CONCRETE.values()
        assert lo.offset(4,4,4) not in result
    assert 'minecraft:tinted_glass' in report["materials"]
    assert report["replaced_blocks"] == report["moved_blocks"] == report["added_chunks"] == 0


def test_clearance_crosses_negative_chunk_corners_and_reserved_air_even_after_cache_eviction():
    points = [Vec3(x,y,z) for x,z in product((-17,-16,-1,0,15,16), repeat=2)
              for y in (-64,-1,0,15,16,319)]
    blocks = [Placement(p, AIR if n%2 else DUST, "cable") for n,p in enumerate(points)]
    db = sqlite3.connect(":memory:")
    try:
        index = _Footprint(db, capacity=1)
        assert list(index.record(blocks + blocks[::-1])) == blocks + blocks[::-1]
        pages = dict(((x,z),page) for x,z,page in index.chunks())
    finally:
        db.close()
    want = set()
    for p in points:
        for delta in product((-1,0,1), repeat=3):
            v = p.offset(*delta)
            if (v.x//16, v.z//16) in pages and -64 <= v.y <= 319:
                want.add(v)
    actual = set()
    for (cx,cz), raw in pages.items():
        for i,byte in enumerate(raw):
            while byte:
                bit = (byte & -byte).bit_length()-1
                byte &= byte-1
                k = i*8 + bit
                actual.add(Vec3(cx*16 + (k&15), (k>>8)-64, cz*16+((k>>4)&15)))
    assert actual == want


def test_existing_route_passes_through_cases_and_neighboring_glass_keeps_clear():
    box = Box(Vec3(-12,-60,3),Vec3(12,-48,12))
    regions = (AppearanceRegion("u_cpu",box,"cpu"), AppearanceRegion("u_gpu",box,"gpu"))
    wire = [Placement(Vec3(x,-54,8),DUST,"cable") for x in range(-15,16)]
    wire += [Placement(Vec3(-1,-46,6), AIR, "reserved")]
    one, _ = _run(AppearancePlan(regions),wire)
    two, _ = _run(AppearancePlan(regions),wire[::-1])
    assert one == two
    for e in wire:
        for d in product((-1,0,1), repeat=3):
            assert e.pos.offset(*d) not in one
    assert Vec3(-14,-54,5) in one
    assert Vec3(0,-46,6) not in one
    assert Vec3(1,-46,6) in one


def test_layered_cases_respect_surface_ceiling_spawn_and_unpopulated_chunks():
    regions = (AppearanceRegion("flash:0",Box(Vec3(1,12,1),Vec3(46,318,14)),"flash"),)
    blocks = [Placement(Vec3(x,15,6),SUPPORT,"panel") for x in (3,40)]
    spawn = Vec3(3,13,5)
    result, _ = _run(AppearancePlan(regions),blocks,spawn=spawn,surface=11)
    assert result and max(p.y for p in result) == 319 and min(p.y for p in result) == 12
    assert all(abs(p.x-spawn.x)>5 or abs(p.z-spawn.z)>5 for p in result)
    assert all(p.x//16 != 1 for p in result)


@pytest.mark.parametrize("name", ("display", "debug-panel"))
def test_lamp_face_is_open_and_back_is_cased(name):
    box = Box(Vec3(2,15,4),Vec3(12,26,12))
    result, _ = _run(AppearancePlan((AppearanceRegion(name+":0",box,name),)),
                     [Placement(Vec3(5,21,4),SUPPORT,"lamp")])
    assert all(p.z>=4 for p in result)
    assert Vec3(7,21,4) not in result
    assert result[Vec3(7,21,14)] == TINT


def test_console_leaves_keys_entry_and_display_sightline_open():
    origin = Vec3(420,-56,-8)
    plan = AppearancePlan(tuple(AppearanceRegion(f"input:{i}",b,"input")
                                for i,b in enumerate(control_collision_bounds(origin))),origin)
    blocks = list(iter_controls(origin))
    metadata = control_interaction_descriptor(origin)
    result, _ = _run(plan,blocks)
    assert result
    assert all(p.z+1 < metadata["screen_viewing_eye"][2] for p in result)
    assert all(not (origin.x+55 <= p.x <= origin.x+81) for p in result)


def test_native_chunk_round_trip_keeps_tint_trim_wiring_and_owned_air():
    from shamaos.worldio import _new_chunk, _Section, _chunk_nbt, _decode_chunk
    chunk = _new_chunk(0, 0, -61)
    section = chunk.sections.setdefault(1, _Section())
    states = [TINT, *STAINED.values(), *CONCRETE.values(), DUST, AIR]
    for i, state in enumerate(states):
        assert section.put(i, canonical_block_state(state), Vec3(i%16,16,i//16), "test")
    decoded = _decode_chunk(_chunk_nbt(chunk),0,0,require_native_ownership=True)
    assert decoded.fingerprint() == chunk.fingerprint()


def test_operator_can_see_every_pixel_past_the_framed_console():
    from pathlib import Path
    from shamaos.cli import _use_compact_geometry
    from shamaos.generator import geometry_from_config, load_config
    from shamaos.hardware.appearance import appearance_for_system
    from shamaos.hardware.viewing import screen_visibility
    from shamaos.layout import default_origins

    config = load_config(Path(__file__).resolve().parents[1] / "configs/default.toml")
    _use_compact_geometry(config)
    geometry = geometry_from_config(config)
    style = appearance_for_system(geometry)
    original = list(iter_controls(default_origins(geometry).input))
    stages = cased_stages([("console", original)], style, surface_y=geometry.surface_y, report={})
    result = {name: list(style.placements(stream)) for name, stream in stages}
    assert result["console"] == list(style.placements(original))
    assert result[STAGE]
    sight = screen_visibility(geometry, result["console"] + result[STAGE])
    assert sight["visible_pixels"] == 320 * 180
    assert sight["blocked_pixels"] == 0
