"""Test the fixed bank placement without emitting a full memory array or a world."""
from collections import Counter
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from shamaos import cli, generator, native_editor_lifecycle as editor
from shamaos import native_program_flash as flash, system_build, system_compaction
from shamaos.bounded_system import merge_interfaces
from shamaos.hardware.external_router import _plan_escapes
from shamaos.hardware.interfaces import memory_interfaces
from shamaos.hardware.memory import MemoryBankSpec, repeater
from shamaos.hardware.memory_backbone import StackedMemoryFabricSpec, fabric_tile_ports, iter_memory_backbone
from shamaos.hardware.memory_frame import across, across_box, across_chunks, cell_position, longitudinal
from shamaos.hardware.partition_placement import _literal_states
from shamaos.hardware.pulse import rotate_block
from shamaos.layout import debug_origin, default_origins, memory_approach, memory_specs, plan_machine, vram_spec
from shamaos.model import Vec3
from shamaos.physical_resources import regular_fabric_resources
from shamaos.worldio import WorldWriteError


def _compact():
    config = generator.load_config(Path(__file__).resolve().parents[1]/"configs/default.toml")
    cli._use_compact_geometry(config)
    assert config["generator"]["memory_across"]
    return config, generator.geometry_from_config(config)


def test_turn_preserves_each_chunk_bank_and_console_at_full_capacity():
    config, new = _compact()
    old = replace(new, memory_across=False)
    before, after = default_origins(old), default_origins(new)
    assert (after.input, after.display) == (before.input, before.display)
    assert memory_approach(new) == 448
    groups = {}
    regular_fabric_resources(new, footprints=groups)
    normal = {}
    regular_fabric_resources(old, footprints=normal)
    names = ("cache", "ram", "flash", "vram")
    for k in normal.keys()-set(names):
        assert normal[k] == groups[k]
    banks = (*memory_specs(new), vram_spec(new))
    canonical = (*memory_specs(old), vram_spec(old))
    assert [f.total_bytes//1024 for f in banks] == [8,128,256,32]
    for name, spec, previous in zip(names, banks, canonical, strict=True):
        base = getattr(after,name)
        unturned, local = spec.local_frame(base)
        assert local == previous
        anchor = getattr(before,name)
        dx, dz = unturned.x-anchor.x, unturned.z-anchor.z
        assert dx%16 == dz%16 == 0
        assert across_chunks((x+dx//16, z+dz//16) for x,z in normal[name]) == groups[name]
        assert tuple(map(across_box, local.collision_bounds(unturned))) == spec.collision_bounds(base)
        assert spec.bounds(base) == across_box(local.bounds(unturned))
        for i in range(spec.bank_count):
            assert spec.bank_origin(base, i) == across(local.bank_origin(unturned, i))
    original = system_compaction.device_footprint(old)["devices"]
    current = system_compaction.device_footprint(new)["devices"]
    assert original["occupied_horizontal_chunks"] == current["occupied_horizontal_chunks"] == 28725
    assert current["chunk_depth"] == 121 < original["chunk_depth"] == 397
    assert current["chunk_width"] == 389
    components = {c.name:c for c in plan_machine(new).components}
    assert max(components[k].box.max.z for k in names) < components["debug-panel"].box.min.z
    assert all(new.minimum_build_y <= c.box.min.y <= c.box.max.y <= 319 for c in components.values())
    document = generator.manifest(config, generator.build_plan(config))
    assert generator.validate_manifest_capacity(document)["status"] == "passed"
    assert flash._flash_banks(document) == [banks[2].bank_origin(after.flash, i) for i in range(64)]
    corrupt = deepcopy(document)
    entries = [s for s in corrupt["physical_sections"] if s["name"].startswith("flash-tile-")]
    entries[1]["quarter_turns"] = 0
    with pytest.raises(WorldWriteError, match="orientation"):
        flash._flash_banks(corrupt)
    entries[1]["quarter_turns"] = 1
    origin = entries[0]["origin"]
    entries[1]["origin"] = dict(origin, z=origin["z"]+4)
    with pytest.raises(WorldWriteError, match="alias"):
        flash._flash_banks(corrupt)


def test_all_memory_contact_prefixes_exit_with_real_stairs_at_full_scale():
    _, g = _compact()
    origin = default_origins(g)
    contracts = []
    pins = set()
    for name, spec in zip(("cache","ram","flash","vram"), (*memory_specs(g), vram_spec(g)), strict=True):
        base = getattr(origin,name)
        interface = memory_interfaces(base, spec, g.minimum_build_y)
        contracts.append(interface)
        for group in fabric_tile_ports(base,spec):
            for p in (*group.bank_select, group.write_enable, *group.write_data, *group.row_address):
                assert interface.access[p] == ("edge-east",)
            for p in group.selected_word:
                assert interface.access[p] == ("edge-west",)
            assert interface.access[group.read_enable] == ("north",)
            pins.update((*group.write_data, *group.selected_word, *group.bank_select,
                         *group.row_address, group.write_enable, group.read_enable))
    c = merge_interfaces(*contracts)
    assert len(pins) == len(c.access) == 638
    escapes = _plan_escapes(pins,315,c.obstacles, access=c.access,minimum_y=c.minimum_y,
        endpoint_bounds=c.endpoint_bounds, obstacle_bounds=c.obstacle_bounds, north_lane_limit=len(pins))
    assert set(escapes) == pins
    xs = sorted(e.branch_x for e in escapes.values())
    assert all(b-a >= 3 for a,b in zip(xs,xs[1:]))
    assert min(e.escape_z for e in escapes.values())-6 > min(
        b.min.z for b in c.obstacle_bounds) - memory_approach(g)
    for p, escape in escapes.items():
        if c.access[p] == ("north",):
            assert escape.escape_z < p.z
        else:
            assert (escape.escape_x < p.x) == (c.access[p] == ("edge-west",))

    # Include a full-height, uninterrupted logic keepout five blocks
    # behind the banks. Only use the retained terminal geometry here.
    from shamaos.hardware.external_router import folded_memory_stairs
    from shamaos.model import Box
    front = min(b.min.z for b in c.obstacle_bounds)-5
    box = Box(Vec3(-40_000,-60,front-8192), Vec3(40_000,305,front))
    turns = folded_memory_stairs(c.access,315,front)
    near = _plan_escapes(pins,315,c.obstacles,access=c.access,minimum_y=c.minimum_y,
        endpoint_bounds=c.endpoint_bounds,obstacle_bounds=(*c.obstacle_bounds,box),
        north_lane_limit=len(pins),folded=turns)
    assert len(turns) == 101
    assert near.keys() == escapes.keys() and min(e.escape_z-6 for e in near.values()) > front
    xs = sorted(e.branch_x for e in near.values())
    assert all(b-a>=3 for a,b in zip(xs,xs[1:]))
    assert turns == {p for p,e in near.items() if e.escape_z > p.z}
    assert all(abs(near[p].escape_x-near[p].branch_x)>=3 for p in turns)


@pytest.mark.parametrize("origin", [Vec3(-517, 12, 13), Vec3(511, -47, -31)])
def test_tiny_storage_control_and_decoder_rotation_preserves_bits_and_facing(origin):
    bank = MemoryBankSpec(words=4)
    spec = StackedMemoryFabricSpec(32, bank=bank, layers=2, layer_pitch=12, binary_rows=True)
    turned = replace(spec, across=True)
    payload = bytes((i*37+123)%256 for i in range(32))

    def literal(base, fabric):
        section, = generator._memory_sections(name="ram",origin=base,fabric=fabric,initial=payload)
        data = list(section.factory())
        data.extend(iter_memory_backbone(base,fabric=fabric))
        return section, data
    _, regular = literal(origin,spec)
    section, actual = literal(across(origin),turned)
    assert section.metadata["quarter_turns"] == 1 and "descending-x" in section.metadata["emission_order"]
    assert [(longitudinal(p.pos),rotate_block(p.block,3),p.component) for p in actual] == [
        (p.pos,p.block,p.component) for p in regular]
    states = _literal_states(iter(actual))
    reader = SimpleNamespace(get_block=states.__getitem__)
    for i in range(2):
        base = turned.bank_origin(across(origin),i)
        assert flash._read_flash_bank(reader,base,bank,turned=True) == payload[i*16:(i+1)*16]
        for row in range(4):
            for bit in range(32):
                p = cell_position(base,bank,row,bit,turned=True)
                assert p == across(origin.offset(2+bit*4,3+i*12,3+row*6))
    assert Counter((p.pos.x//16,p.pos.z//16) for p in actual) == Counter(
        (-1-p.pos.z//16,p.pos.x//16) for p in regular)


def test_rotated_ram_probe_keeps_bit_order_and_checks_orientation():
    config, g = _compact()
    manifest = generator.manifest(config,generator.build_plan(config))
    origin = memory_specs(g)[1].bank_origin(default_origins(g).ram,7)
    reader = SimpleNamespace(get_block=lambda p: repeater("south",locked=True))
    outputs = {}
    editor.observe_word(reader,manifest,outputs,"word",7*4096+4*1023)
    for i in range(32):
        assert outputs[f"word[{i}]"] == [origin.x-3-6*1023,origin.y+3,origin.z+2+4*i]
    reader.get_block = lambda p: repeater("east",locked=True)
    with pytest.raises(WorldWriteError, match="clear RAM"):
        editor.observe_word(reader,manifest,{},"word",0)


@pytest.mark.parametrize("problem", ["stair","memory-setup","display-latches","register"])
def test_storage_retry_reuses_logic_and_never_bypasses_unrelated_failures(tmp_path, monkeypatch, problem):
    config, _ = _compact()
    calls, frames = [], []
    logic = object()

    def factory(**kw):
        calls.append(kw)
        return logic

    def prepare(cfg, *, logic_factory, **kwargs):
        assert logic_factory(test="reuse") is logic
        rotated = cfg["generator"]["memory_across"]
        frames.append(rotated)
        if problem == "stair" and rotated:
            raise system_build.DeviceRoutingError("blocked test contact")
        return system_build.PreparedSystem(logic, (), None, None, {}, None, fabric_routes=object())

    def qualify(p,g):
        return p, {}, {"static_violations": [problem] if g.memory_across else []}

    monkeypatch.setattr(system_build, "prepare_system", prepare)
    monkeypatch.setattr(system_compaction, "choose_timed_alignment", qualify)
    result, prepared, _, timing = generator._connect_devices(config,tmp_path,factory)
    assert len(calls) == 1
    assert frames == ([True] if problem=="register" else [True,False])
    assert result["generator"]["memory_across"] == (problem=="register")
    assert config["generator"]["memory_across"]
    assert ("storage_layout_rejection" in prepared.metadata) == (problem!="register")
    assert timing["static_violations"] == (["register"] if problem=="register" else [])


@pytest.mark.parametrize("fold", [False,True])
def test_turned_bus_drives_all_sampled_bits_in_their_declared_direction(fold):
    from shamaos.hardware.external_router import ExternalNet
    from shamaos.hardware.fabric_routes import plan_fabric_routes
    from test_fabric_routes import _check_emission
    from test_wall_routes import _check_isolation

    fabric = StackedMemoryFabricSpec(32, bank=MemoryBankSpec(words=4), layers=2,
                                    layer_pitch=12, binary_rows=True, across=True)
    base = Vec3(75,-45,73)
    ports, = fabric_tile_ports(base,fabric)
    local = memory_interfaces(base,fabric,-60)
    nets = []
    taps = [*ports.write_data[:4], *ports.selected_word[:4]]
    access = dict(local.access)
    for i, p in enumerate(taps):
        outer = Vec3(-48+12*i,12,-280)
        access[outer] = ("south",)
        nets.append(ExternalNet(str(i),outer,(p,),wired_or=i>=4))
    plan = plan_fabric_routes(nets, branch_y=35, trunk_y=39, access=access,
        obstacles=local.obstacles, endpoint_bounds=local.endpoint_bounds,
        obstacle_bounds=local.obstacle_bounds, minimum_y=-60, short_landings=True,
        folded=frozenset(taps) if fold else frozenset())
    _check_emission(plan)
    _check_isolation(plan,local.obstacles)
    assert all(plan.escapes[p].escape_x is not None for p in taps)
    assert all((plan.escapes[p].escape_z > p.z) == fold for p in taps)


@pytest.mark.parametrize("layers", [None, 25])
def test_nearest_memory_height_clears_the_complete_lowest_debug_stair(layers):
    from shamaos.hardware.routing import _build_stair_points
    from shamaos.layout import _stair_run

    _, original = _compact()
    geometry = replace(original, memory_layers=layers)
    origins = default_origins(geometry)
    banks = (*memory_specs(geometry), vram_spec(geometry))
    targets = [box for key, f in zip(("cache","ram","flash","vram"),banks,strict=True)
               for box in f.collision_bounds(getattr(origins, key))]
    # All actual wall stairs start at least six blocks south of the
    # backing pins. Higher starts can only reduce the required climb.
    base = debug_origin(geometry, origins.input).offset(dy=1,dz=6)
    height = 311-base.y
    length = height+2*((height-1)//10)
    stair = _build_stair_points(base, base.offset(dy=height,dz=-length), axis="z")
    def clear(dz):
        return all(p.y > box.max.y+2 or p.z > box.max.z+dz+1
                   for box in targets for p in stair)
    assert clear(0)
    assert not clear(16)
    assert origins.display == default_origins(original).display
    if layers is None:
        old = origins.input.z-224-_stair_run(geometry.minimum_build_y-1)-16
        assert max(box.max.z for box in targets) > old+176
        assert max(box.max.z for box in targets) == -231
