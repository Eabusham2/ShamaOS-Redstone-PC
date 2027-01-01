"""Literal storage and compact native checks of the negative row tower."""
from dataclasses import asdict, replace
from itertools import chain
from types import SimpleNamespace

import pytest

from shamaos import generator, native_program_flash as flash
from shamaos.bounded_system import merge_interfaces
from shamaos.hardware.binary_row_decoder import iter_binary_row_decoder
from shamaos.hardware.bus_timing import _family, match_bus_routes
from shamaos.hardware.column_memory import ColumnFabric, ColumnTile, column_trunk, rail_ticks
from shamaos.hardware.fabric_routes import plan_fabric_routes
from shamaos.hardware.interfaces import memory_interfaces
from shamaos.hardware.memory import DUST, StaggeredMemoryBankSpec, bank_ports, repeater
from shamaos.hardware.memory_backbone import (
    _tower, fabric_tile_ports, iter_memory_backbone, iter_stacked_memory_tile, stacked_tile_ports,
)
from shamaos.hardware.memory_frame import across, cell_position
from shamaos.layout import default_origins, geometry_from_hardware, with_memory_outlets
from shamaos.machine_spec import BANK_BYTES, FLASH_WRITE_LIMIT_BYTES
from shamaos.memory_timing import _local_paths, bank_window
from shamaos.model import Box, Vec3
from shamaos.physical_resources import (
    _control_placement_count, binary_row_resources, regular_fabric_resources, tile_control_chunks,
)
from shamaos.system_build import memory_fabric_nets
from shamaos.worldio import WorldWriteError, canonical_block_state
from test_mchprs_runtime import run_case
from test_memory_branch_runtime import _bits, measure_word_transitions
from test_storage_outlets import _base, _fabrics


def _geometry(columns=True):
    return with_memory_outlets(_base(), cache=(-1656,-1980), vram=(-1640,-3341),
                               processor_ram=True, processor_flash=True, graphics_socket=True,
                               column_decoder=columns)


def test_all_106_bank_roles_guard_contacts_and_exact_charges():
    config = generator.load_config("configs/default.toml")
    config["generator"].update(compact_regular_layout=True, memory_across=True)
    config["memory"].update(staggered=True, processor_ram=True, processor_flash=True,
                            graphics_socket=True, column_decoder=True, outlets=[[-1656,-1980],[-1640,-3341]])
    g = generator.geometry_from_config(config)
    assert g == _geometry() == geometry_from_hardware(asdict(g))
    base = default_origins(g)
    doc = generator.manifest(config,generator.build_plan(config))
    assert doc["memory_packing"]["column_decoder"]
    assert generator.validate_manifest_capacity(doc)["status"]=="passed"
    previous = _fabrics(_geometry(False))
    cells = set()
    expected_count = 0
    for name,store in _fabrics(g).items():
        assert isinstance(store,ColumnFabric) and store.group_stride_x==160
        assert bank_window(store)["method"]=="serial-elements"
        assert bank_window(store)["reserve_ticks"]<bank_window(previous[name])["reserve_ticks"]
        assert _local_paths(store)["data_repeaters"]==384
        assert _local_paths(store)["enable_repeaters"]==385
        banks = flash._storage_banks(doc,name,store.total_bytes)
        origin = getattr(base,name)
        assert banks == [store.bank_origin(origin,i) for i in range(store.bank_count)]
        expected_count += len(banks)
        for point in banks:
            for row in (0,1,1022,1023):
                for i in range(32):
                    p = cell_position(point,store.bank,row,i,turned=True)
                    assert p==point.offset(-3-6*row-(i&1),3,2+3*i) and p not in cells
                    cells.add(p)
    assert expected_count==106 and len(cells)==106*32*4
    assert divmod(FLASH_WRITE_LIMIT_BYTES,BANK_BYTES)==(60,768*4)
    bad = next(s for s in doc["physical_sections"] if s["name"].startswith("flash-tile-"))
    bad["column_decoder"]=False
    with pytest.raises(WorldWriteError,match="Inconsistent"):
        flash._storage_banks(doc,"flash",g.flash_bytes)
    totals = regular_fabric_resources(g)
    assert totals["storage_and_local_control_union_chunks"]==23560
    assert totals["local_memory_control_and_return_placements"]==9267376
    assert totals["binary_row_decoder_placements"]==4414472


def test_incompatible_geometries_fail_before_emission():
    for changes in (dict(layer_pitch=16), dict(banks=True), dict(decoder_x_offset=-55),
                    dict(bank=StaggeredMemoryBankSpec(decoder_branches=16))):
        with pytest.raises(ValueError):
            ColumnTile(**changes)
    for changes in (dict(bank_gap_x=55), dict(binary_rows=False), dict(column_stagger_z=0)):
        with pytest.raises(ValueError):
            ColumnFabric(4096,**changes)
    for changes in (dict(column_decoder=1),dict(memory_decoder_branches=16),
                    dict(processor_flash=False),dict(memory_staggered=False)):
        with pytest.raises(ValueError):
            replace(_geometry(),**changes)


@pytest.mark.parametrize("offset,rows,banks,tail", [(-36,2,3,None), (-56,12,2,6), (-36,64,1,None)])
def test_count_chunk_contacts_and_electrical_halo_match_literal_blocks(offset,rows,banks,tail):
    bank = StaggeredMemoryBankSpec(words=rows,word_bits=8)
    fabric = ColumnFabric((banks-1)*bank.bytes+(tail or rows),bank,layers=banks,decoder_x_offset=offset)
    tile = fabric.tile_spec(0)
    base = Vec3(-11,-56,13)
    ports, = fabric_tile_ports(base,fabric)
    assert ports==tile.ports(base) and not ports.row_select
    interface = memory_interfaces(base,fabric,-60)
    decoder = iter_binary_row_decoder(base,tile,decoder_x=base.x+offset)
    count,mask = binary_row_resources(base,tile,decoder_x=base.x+offset)
    controls = iter_stacked_memory_tile(base,tile=tile,include_storage=False)
    states = {}
    def inside(p,b):
        return b.min.x<=p.x<=b.max.x and b.min.y<=p.y<=b.max.y and b.min.z<=p.z<=b.max.z
    for stream,n,chunks in ((decoder,count,mask),
                            (controls,_control_placement_count(tile),tile_control_chunks(base,tile))):
        seen=set()
        emitted=0
        for item in stream:
            p = item.pos
            assert any(inside(p,b) for b in interface.obstacle_bounds)
            assert any(inside(p,b) for b in fabric.collision_bounds(base))
            assert states.setdefault(p,item.block)==item.block
            seen.add((p.x//16,p.z//16))
            emitted+=1
        assert emitted==n and seen==chunks
    assert all(canonical_block_state(b)==b for b in set(states.values()))
    assert all(states[item.pos]==item.block for item in interface.obstacles)
    assert set(interface.access)==set(interface.endpoint_bounds)
    assert all(states[p]==DUST for p in interface.access)


@pytest.mark.parametrize("turned", [False,True])
def test_two_layer_little_endian_initial_image_and_readback(turned):
    bank = StaggeredMemoryBankSpec(words=14)
    store = ColumnFabric(2*bank.bytes,bank,layers=2,across=turned)
    base = Vec3(-17,-40,-19)
    origin = across(base) if turned else base
    data = bytes((i*71+197)&255 for i in range(store.total_bytes))
    section, = generator._memory_sections(name="flash",origin=origin,fabric=store,initial=data)
    assert section.metadata["column_decoder"] and section.metadata["quarter_turns"]==int(turned)
    states = {}
    for item in chain(section.factory(),iter_memory_backbone(origin,fabric=store)):
        assert states.setdefault(item.pos,item.block)==item.block
    assert all(canonical_block_state(b)==b for b in set(states.values()))
    reader = SimpleNamespace(get_block=states.__getitem__)
    for i in range(2):
        start = store.bank_origin(origin,i)
        assert flash._read_flash_bank(reader,start,bank,turned=turned)==data[i*bank.bytes:(i+1)*bank.bytes]


def _fixture(words, layers, *, tail=None, offset=-36):
    origin = Vec3(100,16,32)
    bank = StaggeredMemoryBankSpec(words=words)
    byte_count = (layers-1)*bank.bytes+4*(tail or words)
    store = ColumnFabric(byte_count,bank,layers=layers,decoder_x_offset=offset)
    tile = store.tile_spec(0)
    p, = fabric_tile_ports(origin,store)
    inputs = {f"{label}{i}":pt.offset(dz=-2)
              for label,pins in (("A",p.row_address),("B",p.bank_select),("D",p.write_data))
              for i,pt in enumerate(pins)}
    inputs.update(R=p.read_enable.offset(dz=-2),W=p.write_enable.offset(dz=-2))
    outputs = {f"Q{i}":pt for i,pt in enumerate(p.selected_word)}
    values = [[(k*0x1839A059+0x572EB655*(r+1))&0xFFFFFFFF for r in range(store.bank_spec(k).words)]
              for k in range(layers)]
    initial = b"".join(v.to_bytes(4,"little") for rows in values for v in rows)
    blocks = chain(iter_stacked_memory_tile(origin,tile=tile,initial=initial,include_backbone=False),
                   iter_memory_backbone(origin,fabric=store))
    return origin,store,blocks,inputs,outputs,values


@pytest.mark.parametrize("words,layers,tail,offset", [(16,2,14,-56),(2,22,None,-36)])
def test_native_guarded_writes_do_not_disturb_unselected_layers_or_rows(words,layers,tail,offset):
    origin,store,blocks,inputs,outputs,values = _fixture(words,layers,tail=tail,offset=offset)
    for k,rows in enumerate(values):
        base = store.bank_origin(origin,k)
        for r in range(len(rows)):
            for bit in range(32):
                outputs[f"S{k}:{r}:{bit}"]=cell_position(base,store.bank,r,bit,turned=False)
    def expect(value):
        return _bits("Q",32,value)|{f"S{k}:{r}:{bit}":bool(v>>bit&1)
            for k,rows in enumerate(values) for r,v in enumerate(rows) for bit in range(32)}
    steps = [dict(ticks=240,drive={"W":True},expect=expect(0),continuous=True),
             dict(ticks=240,drive={"W":False},expect=expect(0),continuous=True)]
    for k in sorted({0,layers//2,layers-1}):
        for r,value in [(0,0),(len(values[k])-1,0xFFFFFFFF),(words//2,0xA5C35498),(words-1,0xA52A1D3F)]:
            old = values[k][r] if r<len(values[k]) else 0
            setup = _bits("A",(words-1).bit_length(),r)|_bits("D",32,value)
            steps += [dict(ticks=240,drive=setup,expect=expect(0),continuous=True),
                      dict(ticks=240,drive={f"B{k}":True,"R":True},expect=expect(old))]
            if r<len(values[k]):
                values[k][r]=value
            committed = expect(value if r<len(values[k]) else 0)
            steps += [dict(ticks=240,drive={"W":True},expect=committed),
                      dict(ticks=240,drive={"W":False},expect=committed,continuous=True),
                      dict(ticks=240,drive={f"B{k}":False,"R":False},expect=expect(0))]
    result = run_case(blocks,inputs,outputs,steps,initial_ticks=240)
    assert not result["has_pending_ticks_after_scenario"]


@pytest.mark.parametrize("offset,worst", [(-36,46),(-56,47)])
def test_native_three_layer_reads_and_clear_beat_matched_staggered_bank(offset,worst):
    _,_,blocks,inputs,outputs,values = _fixture(8,3,offset=offset)
    phase = 120
    steps=[]
    for row in (0,4,7):
        for bank in (0,2,1):
            select = _bits("A",3,row)|{f"B{bank}":True,"R":True}
            steps.extend([dict(drive=select,ticks=phase,expect=_bits("Q",32,values[bank][row])),
                          dict(drive={f"B{bank}":False,"R":False},ticks=phase,expect=_bits("Q",32,0))])
    result = run_case(blocks,inputs,outputs,steps,initial_ticks=phase,capture_trace=True)
    assert not result["has_pending_ticks_after_scenario"]
    times={"read":[],"clear":[]}
    for i,step in enumerate(steps):
        wrong=[j for pin,expected in step["expect"].items()
               for j,actual in enumerate(result["traces"][pin][phase*i:phase*(i+1)]) if actual!=expected]
        times["clear" if i%2 else "read"].append(max(wrong,default=-1)+2)
    previous=measure_word_transitions(StaggeredMemoryBankSpec(words=8))
    assert max(times["read"])==worst and max(times["clear"])==41
    for field in times:
        assert all(a<b for a,b in zip(times[field],previous[field],strict=True))


def test_native_full_depth_rails_restore_strength_at_both_stagger_phases():
    spec = StaggeredMemoryBankSpec()
    base = Vec3(16,12,16)
    ports = bank_ports(base,spec)
    assert rail_ticks(spec)==(385,384,385)
    blocks,inputs,outputs = [],{},{}
    for bit,p in enumerate(ports.data_in[:2]):
        cells=list(column_trunk(base,spec,p,"write"))
        rail={b.pos.z-base.z:b.block for b in cells if b.pos.y==p.y}
        assert all(rail[3+row*6+(bit&1)]==DUST for row in range(1024))
        assert sum(b==repeater("south") for b in rail.values())==384
        name=f"D{bit}"
        inputs[name]=p.offset(dz=-3)
        outputs[name]=p.offset(dz=6*spec.words+5)
        blocks.extend(cells)
    levels = [1,2,3,0]
    steps = [dict(ticks=420,drive=_bits("D",2,v),expect=_bits("D",2,v)) for v in levels]
    result = run_case(blocks,inputs,outputs,steps,capture_trace=True)
    for i in (0,1):
        trace = result["traces"][f"D{i}"]
        assert trace.index(True)+1==384+i*420


def test_native_all_ten_address_rails_with_first_middle_and_final_row_towers():
    """Load complete address buses with three windows of adjacent decoder rows."""
    base = Vec3(96,12,32)
    tile = ColumnTile(decoder_x_offset=-56)
    columns = set(range(8))|set(range(504,520))|set(range(1016,1024))
    address = tile.ports(base).row_address
    assert len(address)==10
    inputs = {f"A{i}":p.offset(dz=-2) for i,p in enumerate(address)}
    outputs = {}
    native = iter_binary_row_decoder(base,tile,decoder_x=base.x-56,component="spine")
    blocks = [item for item in native if item.component.startswith("spine:a") or
              int(item.component.removeprefix("spine:row")) in columns]
    rows = stacked_tile_ports(base,tile).row_select
    for i in sorted(columns):
        column = rows[i].offset(dx=1)
        blocks.extend(_tower(column,7,(),"test-tap"))
        outputs[f"M{i}"]=column.offset(dy=7)
    steps = [dict(drive=_bits("A",10,addr),ticks=500,expect={f"M{i}":i!=addr for i in columns})
             for addr in (*sorted(columns),511,512,1023,341,682,0)]
    result = run_case(blocks,inputs,outputs,steps,initial_ticks=500)
    assert not result["has_pending_ticks_after_scenario"]


def test_standalone_controller_strip_matches_all_638_physical_receivers():
    g = _geometry()
    origins = default_origins(g)
    contracts, paths = [], []
    count = 0
    for name,fabric in _fabrics(g).items():
        base = getattr(origins,name)
        contracts.append(memory_interfaces(base,fabric,g.minimum_build_y))
        widths = dict(bank_select=fabric.bank_count,row_address=10,write_data=32,selected_word=32,
                      read_enable=1,write_commit=1)
        controller = {}
        for field,n in widths.items():
            controller[f"{name}_{field}"] = tuple(Vec3(-680+6*(count+i),285,-4120) for i in range(n))
            count += n
        links = tuple(memory_fabric_nets(name,base,fabric,inputs=controller,outputs=controller))
        paths.extend(links)
        for i,p in enumerate(controller[f"{name}_bank_select"]):
            net, = (n for n in links if n.source==p)
            assert net.sinks==(fabric.bank_origin(base,i).offset(16,0,-44),)
    interface = merge_interfaces(*contracts)
    assert len(paths)==410 and len(interface.access)==638
    endpoints = {n.source:0 for n in paths}
    box = Box(Vec3(-850,-60,-4380),Vec3(1880,285,-4120))
    bodies = (*interface.obstacle_bounds,box)
    plan = plan_fabric_routes(paths,branch_y=315,trunk_y=319,obstacles=interface.obstacles,
            access=interface.access|dict.fromkeys(endpoints,("south",)),minimum_y=g.minimum_build_y,
            endpoint_bounds=interface.endpoint_bounds|dict.fromkeys(endpoints,box),
            obstacle_bounds=bodies,short_landings=True)
    assert len({e.branch_x for e in plan.escapes.values()})==1048
    matched = match_bus_routes(plan,endpoints,obstacles=interface.obstacles,obstacle_bounds=bodies)
    expected = {(n.name,p,n.source) if n.wired_or else (n.name,n.source,p) for n in paths for p in n.sinks}
    assert len(expected)==638 and len(matched.bus_timing)==20
    for wire in matched.iter_delays():
        expected.remove((wire.name,wire.source,wire.sink))
        assert wire.ticks==matched.bus_timing[_family(wire.name)]["matched_ticks"]
    assert not expected
