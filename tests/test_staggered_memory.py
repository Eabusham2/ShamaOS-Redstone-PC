"""Literal storage isolation, readback and accounting. No saved world required."""
from collections import Counter
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import pytest

from shamaos import generator, native_editor_lifecycle as editor, native_program_flash as flash
from shamaos.hardware.binary_row_decoder import (
    binary_row_collision_bounds, binary_row_obstacle_bounds, iter_binary_row_decoder,
)
from shamaos.hardware.interfaces import memory_interfaces
from shamaos.hardware.memory import (
    DUST, SUPPORT, TORCH, TORCH_OFF, MemoryBankSpec, StaggeredMemoryBankSpec,
    iter_memory_bank, repeater,
)
from shamaos.hardware.memory_backbone import (
    StackedMemoryFabricSpec, StackedMemoryTileSpec, decoder_offset, fabric_tile_ports,
    iter_stacked_memory_tile, stacked_tile_bounds,
)
from shamaos.hardware.memory_frame import across
from shamaos.hardware.memory_streaming import iter_memory_bank_ordered
from shamaos.hardware.stack_bank import STACK_PHASE_TICKS, place_stack_bank
from shamaos.layout import default_origins, memory_specs, vram_spec
from shamaos.memory_timing import _local_paths, memory_candidate_report
from shamaos.model import BlockState, Placement, Vec3
from shamaos.physical_resources import _control_placement_count, binary_row_resources, tile_control_chunks
from shamaos.placement_footprint import ChunkFootprint
from shamaos.worldio import WorldWriteError
from test_mchprs_runtime import run_case


def config(branches=1, turned=True):
    data = generator.load_config("configs/default.toml")
    data["generator"].update(compact_regular_layout=True, memory_across=turned)
    data["memory"].update(staggered=True, decoder_branches=branches)
    return data


@pytest.mark.parametrize("change", [
    {"bit_pitch": 2}, {"bit_pitch": 4}, {"bank_bit_pitch": 5}, {"bank_word_pitch": 7},
    {"decoder_branches": True}, {"decoder_branches": 8}, {"staggered": 1},
    {"staggered": False, "decoder_branches": 16}, {"stack_layer_pitch": 16},
    {"bank_word_bits": 8}, {"bank_words": 512},
])
def test_only_supported_opt_in_geometries(change):
    data = config()
    data["memory"].update(change)
    with pytest.raises(ValueError):
        generator.geometry_from_config(data)


@pytest.mark.parametrize("branches,turned", [(1, False), (1, True), (16, False), (32, True)])
def test_full_capacity_and_manifest_use_actual_rotated_cells(branches, turned):
    data = config(branches, turned)
    g = generator.geometry_from_config(data)
    before = replace(g, memory_staggered=False, memory_decoder_branches=1)
    origins = default_origins(g)
    doc = generator.manifest(data, generator.build_plan(data))
    assert generator.validate_manifest_capacity(doc)["status"] == "passed"
    fabrics = (*memory_specs(g), vram_spec(g))
    assert [f.bank_count for f in fabrics] == [2, 32, 64, 8]
    assert doc["memory_packing"]["decoder_branches"] == branches
    assert doc["memory_packing"]["bit_pitch"] == 3
    assert default_origins(before).display == origins.display
    assert default_origins(before).input == origins.input
    assert flash._flash_banks(doc) == [fabrics[2].bank_origin(origins.flash, i) for i in range(64)]
    contacts = set()
    for name, fabric in zip(("cache", "ram", "flash", "vram"), fabrics, strict=True):
        base = getattr(origins, name)
        assert flash.storage_bank_spec(doc, name) == g.storage_bank == fabric.bank
        interface = memory_interfaces(base, fabric, g.minimum_build_y)
        assert contacts.isdisjoint(interface.access)
        contacts.update(interface.access)
        for group in fabric_tile_ports(base, fabric):
            assert len(group.row_address) == 10
            assert len(group.selected_word) == len(group.write_data) == 32
            assert interface.access[group.read_enable] == (("edge-east",) if turned else ("north",))
            assert interface.access[group.selected_word[-1]] == (("edge-west",) if turned else ("south",))
    assert len(contacts) == 638
    reader = SimpleNamespace(get_block=lambda p: repeater("south" if turned else "east", locked=True))
    outputs = {}
    editor.observe_word(reader, doc, outputs, "probe", g.ram_bytes - 4)
    base = fabrics[1].bank_origin(origins.ram, 31)
    for i in range(32):
        x, z = 2 + 3 * i, 3 + 6 * 1023 + i % 2
        expected = base.offset(-z, 3, x) if turned else base.offset(x, 3, z)
        assert outputs[f"probe[{i}]"] == [expected.x, expected.y, expected.z]
    corrupt = deepcopy(doc)
    tiles = [s for s in corrupt["physical_sections"] if s["name"].startswith("flash-tile-")]
    original = Vec3(**tiles[0]["origin"])
    # One bit over requires a signed one-block stagger, including when turned.
    tiles[1]["origin"] = vars(original.offset(-1, 0, 3) if turned else original.offset(3, 0, 1))
    with pytest.raises(WorldWriteError, match="alias"):
        flash._flash_banks(corrupt)
    tiles[1]["bit_pitch"] = 4
    with pytest.raises(WorldWriteError, match="geometry"):
        flash._flash_banks(corrupt)


@pytest.mark.parametrize("width,rows,x,z", [(8, 1, 0, 10), (32, 5, 3, 11), (32, 16, 15, 0)])
def test_column_and_slab_emitters_keep_every_bit_and_exact_chunk_phase(width, rows, x, z):
    bank = StaggeredMemoryBankSpec(words=rows, word_bits=width)
    base = Vec3(x, 10, z)
    payload = bytes((i * 131 + 83) & 255 for i in range(bank.bytes))
    blocks = list(iter_memory_bank(base, spec=bank, initial=payload))
    assert len({p.pos for p in blocks}) == len(blocks)
    assert Counter(blocks) == Counter(iter_memory_bank_ordered(base, spec=bank, initial=payload))
    assert {(p.pos.x // 16, p.pos.z // 16) for p in blocks} == generator._bank_chunk_footprint(bank, x, z)
    for turned in (False, True):
        fabric = StackedMemoryFabricSpec(bank.bytes, bank, layers=1, binary_rows=True, across=turned)
        origin = across(base) if turned else base
        section, = generator._memory_sections(name="flash", origin=origin, fabric=fabric, initial=payload)
        states = {p.pos: p.block for p in section.factory()}
        reader = SimpleNamespace(get_block=states.__getitem__)
        assert flash._read_flash_bank(reader, origin, bank, turned=turned) == payload


@pytest.mark.parametrize("branches,words,banks,tail", [(1, 8, 3, 3), (16, 32, 1, 29), (32, 64, 1, 59)])
def test_controls_decoder_and_return_match_projected_bounds_and_cost(branches, words, banks, tail):
    bank = StaggeredMemoryBankSpec(words=words, word_bits=8, decoder_branches=branches)
    tile = StackedMemoryTileSpec(bank, banks, 12, tail)
    base = Vec3(-127, -41, -11)
    x = base.x + decoder_offset(bank)
    cost, chunks = binary_row_resources(base, tile, decoder_x=x)
    collision = binary_row_collision_bounds(base, tile, decoder_x=x)
    obstacles = binary_row_obstacle_bounds(base, tile, decoder_x=x)
    controls = iter_stacked_memory_tile(base, tile=tile, include_storage=False)
    control_box = stacked_tile_bounds(base, tile)
    occupied = {}

    def covers(p, boxes):
        return any(all(getattr(box.min, k) <= getattr(p, k) <= getattr(box.max, k) for k in "xyz")
                   for box in boxes)

    for stream, count, footprint, boxes, volumes in (
        (controls, _control_placement_count(tile), tile_control_chunks(base, tile), (control_box,), (control_box,)),
        (iter_binary_row_decoder(base, tile, decoder_x=x), cost, chunks, collision, obstacles),
    ):
        seen = set()
        emitted = 0
        for block in stream:
            p = block.pos
            assert covers(p, boxes) and covers(p, volumes)
            assert occupied.setdefault(p, block.block) == block.block
            seen.add((p.x // 16, p.z // 16))
            emitted += 1
        assert seen == footprint and emitted == count


def test_candidates_include_the_cost_of_both_rails_and_private_controls():
    variants = memory_candidate_report(words=256)["candidates"]
    ref = variants["reference"]
    assert ref["total_placements"] == 731778
    for n in (1, 16, 32):
        part = place_stack_bank(staggered=True, decoder_branches=n)
        profile = variants[f"staggered-{n}"]
        assert profile["total_placements"] + 2 == part.emitted_placements  # two fixed feeds
        assert profile["storage_placements"] > ref["storage_placements"]
        assert profile["total_placements"] < ref["total_placements"]
        assert profile["occupied_horizontal_chunks"] < ref["occupied_horizontal_chunks"]
        assert profile["paths"] == _local_paths(part.fabric)
        assert (profile["paths"]["combined_reserve_ticks"] <
                ref["paths"]["combined_reserve_ticks"] < STACK_PHASE_TICKS)


def test_two_block_input_target_also_receives_its_neighbor():
    """A direct pitch reduction fails even on just the two lower data rails."""
    origin = Vec3(10, 10, 10)
    for pitch in (2, 3):
        blocks = []
        for x in (0, pitch):
            for z in range(5):
                blocks.append(Placement(origin.offset(x, -1, z), SUPPORT, "bus"))
                blocks.append(Placement(origin.offset(x, 0, z), DUST, "bus"))
        for dy, state in enumerate((BlockState.of("minecraft:target", power="0"), TORCH, SUPPORT, TORCH_OFF)):
            blocks.append(Placement(origin.offset(1, dy, 2), state, "tap"))
        run_case(blocks, {"neighbor": origin.offset(pitch, 0, -2)}, {"input": origin.offset(1, 3, 2)},
                 [{"drive": {"neighbor": True}, "ticks": 16, "expect": {"input": pitch == 2}}])


def test_private_stack_keeps_native_constants_controls_and_routing():
    part = place_stack_bank(words=8, staggered=True, surface_y=4)
    source = list(part.iter_placements())
    blocks = {b.pos: b.block for b in source}
    assert len(source) == part.emitted_placements and len(blocks) == part.literal_blocks
    assert len(part.routing_interfaces().access) == 68
    assert all(blocks[b.pos] == b.block for b in part.routing_interfaces().obstacles)
    estimate, literal = ChunkFootprint(), ChunkFootprint()
    part.add_footprint(estimate)
    for p in blocks:
        literal.point(p.x, p.z)
    assert estimate.regions == literal.regions
    # Translate the whole part to leave room for the simulator's north drivers.
    part = part.translated(Vec3(24, 0, 24))
    inputs = {f"{name}{i}": p.offset(dz=-2) for name, pins in part.input_ports.items()
              for i, p in enumerate(pins)}
    outputs = {f"Q{i}": p for i, p in enumerate(part.output_ports["selected_word"])}
    def expect(value):
        return {f"Q{i}": bool(value >> i & 1) for i in range(32)}
    drive = {f"write_data{i}": bool(0xA501FC07 >> i & 1) for i in range(32)}
    run_case(part.iter_placements(), inputs, outputs, [
        dict(ticks=100, drive=drive, expect=expect(0), continuous=True),
        dict(ticks=100, drive={"write_commit0": True}, expect=expect(0xA501FC07)),
        dict(ticks=100, drive={"write_commit0": False}, expect=expect(0xA501FC07), continuous=True),
        dict(ticks=100, drive={"row_address2": True}, expect=expect(0)),
        dict(ticks=100, drive={"row_address2": False}, expect=expect(0xA501FC07)),
    ], initial_ticks=200)
