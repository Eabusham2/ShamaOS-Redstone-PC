"""Full bank addresses, binary fronts, literal control contacts and stair exits."""
from dataclasses import asdict, replace
import json

import pytest

from shamaos.bounded_system import merge_interfaces
from shamaos.generator import _memory_sections, _storage_layout_cost
from shamaos.hardware.bus_timing import _family, match_bus_routes
from shamaos.hardware.fabric_routes import plan_fabric_routes
from shamaos.hardware.interfaces import memory_interfaces
from shamaos.hardware.memory_backbone import fabric_tile_ports
from shamaos.hardware.memory_frame import cell_position
from shamaos.layout import (
    MachineGeometry, OutletGeometry, default_origins, geometry_from_hardware,
    memory_specs, plan_machine, shared_memory_tile, vram_spec, with_memory_outlets,
)
from shamaos.machine_spec import CACHE_BYTES, FLASH_BYTES, FLASH_WRITE_LIMIT_BYTES, RAM_BYTES, VRAM_BYTES
from shamaos.memory_timing import bank_window
from shamaos.model import Box, Vec3
from shamaos.native_program_flash import _storage_banks
from shamaos.system_build import memory_fabric_nets


def _base():
    return MachineGeometry(Vec3(0,-56,0), RAM_BYTES, CACHE_BYTES, FLASH_BYTES, 320, 180,
                           vram_bytes=VRAM_BYTES, memory_across=True, memory_staggered=True,
                           compact_regular_layout=True, display_orientation="upright",
                           pixel_pitch_x=3, pixel_pitch_y=2)


def _fabrics(g):
    return dict(zip(("cache","ram","flash","vram"), (*memory_specs(g),vram_spec(g)), strict=True))


@pytest.mark.parametrize("cache,vram,columns", [
    ((-2637,-556),(-2640,-1570),5),
    ((-2656,-1580),(-2637,-556),5),
    ((-2656,-1580),(-2656,-1836),6),
])
def test_measurement_and_the_generator_place_the_same_stacks(cache, vram, columns):
    from shamaos import generator, system_build
    from shamaos.cli import _planning_geometry
    from tools.connected_report import storage_columns

    config = generator.load_config(system_build._repo_root()/"configs/default.toml")
    config["memory"].update(staggered=True,decoder_branches=1,outlets=[list(cache),list(vram)])
    _planning_geometry(config,"balanced")
    g = generator.geometry_from_config(config)
    assert isinstance(g,OutletGeometry) and system_build._geometry_from_config(config)==g
    assert g.memory_outlets==(cache,vram)
    stacks = storage_columns(json.loads(json.dumps(asdict(g))))
    assert len(stacks)==columns
    assert sum(item["kib"] for column in stacks for item in column)==424


def test_outlets_replay_without_changing_the_default_hardware_record():
    old = _base()
    assert "memory_outlets" not in asdict(old)
    assert shared_memory_tile(old)=={"cache":(0,-138),"ram":(52,-122),"vram":(128,-106)}
    assert [spec.layers for spec in _fabrics(old).values()]==[2,26,30,8]
    first = with_memory_outlets(old,cache=(-2653,-1868),vram=(-2637,-1612))
    second = with_memory_outlets(first,cache=(-2637,-556),vram=(-2640,-1570))
    assert len({old,first,second})==3
    for g in (old,first,second):
        row = json.loads(json.dumps(asdict(g)))
        assert geometry_from_hardware(row)==geometry_from_hardware(asdict(g))==g
        assert type(geometry_from_hardware(row)) is type(g)
        assert asdict(g)==asdict(geometry_from_hardware(row))
    a,b = default_origins(first),default_origins(second)
    assert (a.input,a.display)==(b.input,b.display)==(default_origins(old).input,default_origins(old).display)
    assert (a.flash,a.ram)==(b.flash,b.ram)
    assert (a.cache,a.vram)!=(b.cache,b.vram)


def test_require_full_profile_and_clear_independent_columns():
    g = _base()
    for settings in (dict(memory_across=False),dict(memory_staggered=False),dict(cache_bytes=4096),
                     dict(memory_layers=24),dict(memory_share_small_tile=False),dict(vram_bytes=16384)):
        with pytest.raises(ValueError,match="106-bank"):
            with_memory_outlets(replace(g,**settings),cache=(0,0),vram=(0,-2400))
    for bad in (None,[10,20],[[0,1],[1,False]],[[0],[2,3]],[["3",1],[2,3]]):
        with pytest.raises(ValueError,match="memory outlet"):
            geometry_from_hardware(dict(asdict(g),memory_outlets=bad))
    for cache in ((-2637,-1612),(-2637,-1403),(-2621,-1228)):
        with pytest.raises(ValueError,match="clear storage column"):
            default_origins(with_memory_outlets(g,cache=cache,vram=(-2637,-1612)))


@pytest.mark.parametrize("branches",[1,16,32])
def test_overlaid_video_and_executable_banks_use_independent_helix_and_all_bits(branches):
    from tools.connected_report import storage_columns
    from shamaos.storage_stacks import _near
    original = replace(_base(),memory_decoder_branches=branches, origin=Vec3(-82,-56,13))
    g = with_memory_outlets(original,cache=(-1892,-5478),
                            vram=(-1892,-5478+original.decoder_lane),stacked=True)
    assert geometry_from_hardware(json.loads(json.dumps(asdict(g))))==g
    origins = default_origins(g)
    assert origins.cache.offset(dy=28)==origins.vram
    cache,ram,flash = memory_specs(g)
    video = vram_spec(g)
    assert cache.decoder_x_offset==video.decoder_x_offset-g.decoder_lane
    assert not any(_near(a,b) for a in cache.collision_bounds(origins.cache)
                   for b in video.collision_bounds(origins.vram))
    assert cache.bank_origin(origins.cache,1).y+16==video.bank_origin(origins.vram,0).y
    plan_machine(g)
    levels = storage_columns(asdict(g))
    assert len(levels)==5 and sum(r["kib"] for column in levels for r in column)==424
    together, = [v for v in levels if {r["key"] for r in v}=={"cache","vram"}]
    assert [(r["banks"],r["first_cell"],r["last_cell"]) for r in together]==[(2,-53,-41),(8,-25,59)]
    assert _storage_layout_cost(g)["horizontal_memory_tiles"]==5
    assert (cache.bank_count,ram.bank_count,flash.bank_count,video.bank_count)==(2,32,64,8)
    expected = {"cache":78,"vram":84}
    pins = set()
    for key,bank in (("cache",cache),("vram",video)):
        contact = memory_interfaces(getattr(origins,key),bank,g.minimum_build_y)
        assert len(contact.access)==expected[key] and not pins.intersection(contact.access)
        pins.update(contact.access)
    assert len(pins)==162


def test_overlaid_stacks_refuse_a_moved_lane_or_occupied_rear_column():
    g = _base()
    for q in ((-999,-2384),(-1000,-2400),(-1000,-2383)):
        with pytest.raises(ValueError,match="decoder lanes"):
            with_memory_outlets(g,cache=(-1000,-2400),vram=q,stacked=True)
    for flag in (1,None,"yes"):
        with pytest.raises(ValueError,match="decoder lanes"):
            with_memory_outlets(g,cache=(-1000,-2400),vram=(-1000,-2384),stacked=flag)
    with pytest.raises(ValueError,match="storage column"):
        default_origins(with_memory_outlets(g,cache=(-2621,-1228),vram=(-2621,-1212),stacked=True))


@pytest.mark.parametrize("branches", [1,16,32])
def test_six_columns_use_relative_corners_and_retain_binary_timing(branches):
    old = replace(_base(),origin=Vec3(-103,-56,235),memory_decoder_branches=branches)
    g = with_memory_outlets(old,cache=(-2653,-1868),vram=(-2637,-1612))
    assert isinstance(g,OutletGeometry)
    base = default_origins(g)
    specs = _fabrics(g)
    cost = _storage_layout_cost(g)
    assert cost["horizontal_memory_tiles"]==6 and cost["logical_memory_tiles"]==7
    assert cost["storage_full_banks"]==106 and cost["storage_partial_banks"]==0
    assert cost["storage_bits"]==3_473_408
    plan_machine(g)
    for name,(x,z) in zip(("cache","vram"),g.memory_outlets,strict=True):
        box = specs[name].bounds(getattr(base,name))
        assert box.min==g.origin.offset(x,-4,z)
        assert box.size==Vec3(6173,113,209 if branches==1 else 225)
    for name,f in specs.items():
        assert f.across and f.binary_rows and f.layer_pitch==12
        assert f.bounds(getattr(base,name)).max.y<=263
        assert bank_window(f)["method"]=="serial-elements"
        assert bank_window(f)["reserve_ticks"]<=bank_window(_fabrics(old)[name])["reserve_ticks"]


@pytest.mark.parametrize("cache,vram", [((-2637,-556),(-2640,-1570)),((-2656,-1580),(-2637,-556))])
def test_free_space_below_second_ram_stack_fits_either_complete_fabric(cache,vram):
    g = with_memory_outlets(_base(),cache=cache,vram=vram)
    boxes = {c.name:c for c in plan_machine(g).components}
    lower = boxes["cache" if cache[1]==-556 else "vram"].box
    assert boxes["ram"].box.min.y-lower.max.y-1==11
    assert _storage_layout_cost(g)["horizontal_memory_tiles"]==5
    origins = default_origins(g)
    _,ram,flash = memory_specs(g)
    tail = flash.group_origin(origins.flash,2)
    assert origins.ram==tail.offset(dy=124)
    assert flash.tile_spec(2).banks==10 and ram.tile_spec(0).banks==ram.tile_spec(1).banks==16
    assert ram.bounds(origins.ram).min.y-(tail.y+9*12+7)-1==4


def test_recover_all_banks_selectors_and_repeater_lanes_at_the_flash_guard():
    g = with_memory_outlets(_base(),cache=(-2656,-1580),vram=(-2637,-556))
    origins = default_origins(g)
    specs = _fabrics(g)
    record = dict(physical_sections=[dict(name=item.name,**item.metadata)
                  for name,f in specs.items()
                  for item in _memory_sections(name=name,origin=getattr(origins,name),fabric=f,initial=None)])
    logical = set()
    for name,f in specs.items():
        anchor = getattr(origins,name)
        banks = _storage_banks(record,name,f.total_bytes)
        groups = fabric_tile_ports(anchor,f)
        assert [p for group in groups for p in group.bank_select]==[b.offset(16,0,-93) for b in banks]
        for i,b in enumerate(banks):
            assert b==f.bank_origin(anchor,i)
            for bit in range(32):
                for row in (0,1,1022,1023):
                    cell = cell_position(b,f.bank,row,bit,turned=True)
                    assert cell==b.offset(-3-6*row-(bit&1),3,2+3*bit)
                    assert cell not in logical
                    logical.add(cell)
    assert len(logical)==106*32*4
    flash = specs["flash"]
    assert FLASH_WRITE_LIMIT_BYTES==248832
    for address,bank,row in ((0,0,0),(FLASH_WRITE_LIMIT_BYTES-1,60,767),
                             (FLASH_WRITE_LIMIT_BYTES,60,768),(FLASH_BYTES-1,63,1023)):
        index,byte = divmod(address,4096)
        assert (index,byte//4)==(bank,row)
        assert flash.bank_origin(origins.flash,index)==flash.group_origin(
            origins.flash,bank//27).offset(dy=12*(bank%27))


def test_full_controller_order_and_638_distinct_native_stairs():
    g = with_memory_outlets(_base(),cache=(-2637,-556),vram=(-2640,-1570))
    origins = default_origins(g)
    contracts, paths = [], []
    count = 0
    for name,f in _fabrics(g).items():
        base = getattr(origins,name)
        c = memory_interfaces(base,f,g.minimum_build_y)
        contracts.append(c)
        groups = fabric_tile_ports(base,f)
        widths = dict(bank_select=f.bank_count,row_address=10,write_data=32,selected_word=32,
                      read_enable=1,write_commit=1)
        ports = {}
        for field,n in widths.items():
            ports[f"{name}_{field}"] = tuple(Vec3(-680+6*(count+i),285,-2512) for i in range(n))
            count += n
        nets = {n.name:n for n in memory_fabric_nets(name,base,f,inputs=ports,outputs=ports)}
        paths.extend(nets.values())
        assert len(nets)==f.bank_count+76
        for field,width in widths.items():
            for bit in range(width):
                label = f"{name}_{field}"
                net = nets[label if width==1 else f"{label}[{bit}]"]
                assert net.source==ports[label][bit]
                assert net.wired_or==(field=="selected_word")
                if field=="bank_select":
                    expected = (f.bank_origin(base,bit).offset(16,0,-93),)
                elif width==1:
                    expected = tuple(getattr(tile,"write_enable" if field=="write_commit" else field)
                                     for tile in groups)
                else:
                    expected = tuple(getattr(tile,field)[bit] for tile in groups)
                assert net.sinks==expected
                face = "edge-west" if net.wired_or else "edge-east"
                assert all(c.access[p]==(face,) for p in expected)
    # Reserve a standalone controller strip behind the stacks. The real
    # shell has its own offsets and must rerun matching on the full board.
    merged = merge_interfaces(*contracts)
    assert len(paths)==410 and len(merged.access)==638
    driver = {n.source:0 for n in paths}
    assert len(driver)==410
    box = Box(Vec3(-850,-60,-2770),Vec3(1880,285,-2512))
    obstacles = (*merged.obstacle_bounds,box)
    plan = plan_fabric_routes(paths,branch_y=315,trunk_y=319,obstacles=merged.obstacles,
        access=merged.access|{p:("south",) for p in driver},minimum_y=g.minimum_build_y,
        endpoint_bounds=merged.endpoint_bounds|{p:box for p in driver},
        obstacle_bounds=obstacles,short_landings=True)
    columns = sorted(e.branch_x for e in plan.escapes.values())
    assert len(columns)==1048 and all(b-a>=3 for a,b in zip(columns,columns[1:]))
    matched = match_bus_routes(plan,driver,obstacles=merged.obstacles,obstacle_bounds=obstacles)
    expected = {(n.name,p,n.source) if n.wired_or else (n.name,n.source,p)
                for n in paths for p in n.sinks}
    assert len(expected)==638 and len(matched.bus_timing)==20
    for wire in matched.iter_delays():
        expected.remove((wire.name,wire.source,wire.sink))
        assert wire.ticks==matched.bus_timing[_family(wire.name)]["matched_ticks"]
    assert not expected
