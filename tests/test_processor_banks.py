"""Both memories beneath the processor RAM remain separate physical stores."""
from dataclasses import asdict, replace
import json

import pytest

from shamaos.generator import _storage_layout_cost
from shamaos.hardware.bank_rows import processor_rows
from shamaos.hardware.bus_timing import match_bus_routes
from shamaos.hardware.external_router import ExternalNet
from shamaos.hardware.fabric_routes import plan_fabric_routes
from shamaos.hardware.memory import DUST
from shamaos.hardware.partition_placement import _literal_states
from shamaos.layout import default_origins, geometry_from_hardware, plan_machine, with_memory_outlets
from shamaos.model import Placement, Vec3
from shamaos.storage_stacks import _near
from tools.connected_report import storage_columns
from test_fabric_routes import _check_emission, _literal_ticks
from test_storage_outlets import _base, _fabrics
from test_wall_routes import _check_isolation


@pytest.mark.parametrize("anchor", [Vec3(0,-56,0),Vec3(-2345,-56,901)])
def test_flash_on_its_own_three_columns_behind_ram(anchor):
    from shamaos.hardware.local_banks import ALL_STORES, local_stores
    from shamaos.hardware.interfaces import memory_interfaces
    from shamaos.hardware.memory_backbone import fabric_tile_ports
    from shamaos.system_build import memory_fabric_nets

    g = with_memory_outlets(replace(_base(),origin=anchor),cache=(-795,-3698),vram=(-779,-3938),
                            processor_ram=True,processor_flash=True)
    assert local_stores(g)==ALL_STORES
    assert geometry_from_hardware(json.loads(json.dumps(asdict(g))))==g
    plan_machine(g)
    stores = _fabrics(g)
    origins = default_origins(g)
    flash,ram = stores["flash"],stores["ram"]
    assert flash.bounds(origins.flash).max.z<ram.bounds(origins.ram).min.z
    assert stores["vram"].bounds(origins.vram).min.z-flash.bounds(origins.flash).max.z==12
    assert [flash.tile_spec(i).banks for i in range(3)]==[22,22,20]
    assert len({flash.bank_origin(origins.flash,k) for k in range(64)})==64
    columns = storage_columns(asdict(g))
    assert len(columns)==5 and sum(t["kib"] for col in columns for t in col)==424
    assert _storage_layout_cost(g)["horizontal_memory_tiles"]==5
    contacts = memory_interfaces(origins.flash,flash,g.minimum_build_y)
    assert len(contacts.access)==292
    inputs = {"flash_selected_word":tuple(Vec3(i,6,0) for i in range(32))}
    outputs = {"flash_"+k:tuple(Vec3(i,6,z) for i in range(n)) for z,(k,n) in enumerate(
        (("write_data",32),("bank_select",64),("row_address",10),("read_enable",1),("write_commit",1)),1)}
    nets = list(memory_fabric_nets("flash",origins.flash,flash,inputs=inputs,outputs=outputs))
    assert len(nets)==140 and {p for net in nets for p in net.sinks}==contacts.access.keys()
    tiles = fabric_tile_ports(origins.flash,flash)
    for i,net in enumerate(nets[:64]):
        assert net.sinks==(tiles[i//22].bank_select[i%22],)
    assert all(len(net.sinks)==3 for net in nets[64:])
    assert all(net.wired_or==net.name.startswith("flash_selected_word") for net in nets)
    with pytest.raises(ValueError,match="both processor"):
        replace(g,processor_ram=False)


@pytest.mark.parametrize("branches",[1,16,32])
def test_all_32_ram_banks_above_the_local_cache_and_vram(branches):
    source = replace(_base(),memory_decoder_branches=branches,origin=Vec3(-17,-56,81))
    vram = (-779,-4169)
    cache = (vram[0]-16,vram[1]+208+2*source.decoder_lane)
    g = with_memory_outlets(source,cache=cache,vram=vram,processor_ram=True)
    assert geometry_from_hardware(json.loads(json.dumps(asdict(g))))==g
    origins = default_origins(g)
    specs = _fabrics(g)
    assert [s.bank_count for s in specs.values()]==[2,32,64,8]
    levels = storage_columns(asdict(g))
    assert len(levels)==_storage_layout_cost(g)["horizontal_memory_tiles"]==5
    assert sum(row["kib"] for col in levels for row in col)==424
    assert [[(r["key"],r["banks"]) for r in col] for col in levels]==[
        [("vram",8),("ram",16)],[("cache",2),("ram",16)],
        [("flash",27)],[("flash",27)],[("flash",10)]]
    for k,name in enumerate(("vram","cache")):
        assert specs["ram"].group_origin(origins.ram,k)==getattr(origins,name).offset(dy=100)
        assert not any(_near(a,b) for a in specs[name].collision_bounds(getattr(origins,name))
                       for b in specs["ram"].collision_bounds(origins.ram))
    plan_machine(g)


def test_reject_misaligned_or_colliding_processor_stores():
    for cache in ((-794,-3929),(-795,-3928)):
        with pytest.raises(ValueError,match="processor RAM"):
            with_memory_outlets(_base(),cache=cache,vram=(-779,-4169),processor_ram=True)
    with pytest.raises(ValueError,match="processor memory"):
        default_origins(with_memory_outlets(_base(),cache=(-795,-640),vram=(-779,-880),processor_ram=True))


@pytest.mark.parametrize("scheduled",[False,True])
def test_two_broadcast_branches_share_command_latency_and_keep_independent_read_drivers(scheduled):
    nets = []
    for i,field in enumerate(("bank_select[0]","row_address[0]","read_enable","write_commit",
                             "write_data[0]","selected_word[0]")):
        p = Vec3(76*i,1,0)
        taps = (p.offset(dx=24),p.offset(dx=52))
        nets.append(ExternalNet("ram_"+field,p,taps[:1] if not i else taps,wired_or=i==5))
    raw = plan_fabric_routes(nets,branch_y=19,trunk_y=23)
    offsets = {n.source:7*i for i,n in enumerate(nets)}
    offsets[nets[3].source] = 95
    with pytest.raises(ValueError,match="incomplete"):
        match_bus_routes(raw,offsets,align_commands=("vram",))
    with pytest.raises(ValueError,match="repeated"):
        match_bus_routes(raw,offsets,align_commands=("ram","ram"))
    kwargs = {"north":-256} if scheduled else {}
    before = processor_rows(raw,(),(),offsets,("ram",),**kwargs)
    assert before.track_spacing==3
    crossing = [Placement(Vec3(before.escapes[nets[3].source].branch_x+10,23,before.track_zs[3]),
                          DUST,"upper-lead")]
    after = processor_rows(raw,crossing,(),offsets,("ram",),**kwargs)
    if scheduled:
        from shamaos.hardware.bank_rows import _scheduled
        candidate = _scheduled(raw,crossing,(),offsets,("ram",),-256)
        assert candidate and candidate[1].bounds.min.z>=-256
        _check_emission(candidate[1])
        _check_isolation(candidate[1],crossing)
        assert processor_rows(raw,crossing,(),offsets,("ram",),north=1) is None
    assert after.track_zs[3]!=before.track_zs[3]
    assert after.nets==raw.nets and after.escapes==raw.escapes
    _check_emission(after)
    _check_isolation(after,crossing)
    states = _literal_states(after.iter_placements())
    command,feedback = set(),set()
    for row in after.iter_delays():
        ticks = _literal_ticks(states,row.source,row.sink)
        assert row.ticks==ticks
        if "selected_word" in row.name:
            feedback.add(ticks+offsets[row.sink])
        else:
            command.add(ticks+offsets[row.source])
    assert len(command)==len(feedback)==1 and max(feedback)<max(command)
