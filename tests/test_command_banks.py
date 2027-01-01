"""A sideways queue must still be a real, addressable locked-repeater array."""
from dataclasses import asdict,replace
from itertools import chain,combinations
import json

import pytest

from shamaos.bounded_system import merge_interfaces
from shamaos.hardware.command_banks import QueueBank, QUEUES, command_stack
from shamaos.hardware.graphics_socket import placed_exits, move_exit
from shamaos.hardware.pulse import rotate_block
from shamaos.hardware.stack_bank import place_stack_bank
from shamaos.layout import default_origins, geometry_from_hardware, memory_specs, plan_machine, with_memory_outlets, vram_spec
from shamaos.model import Box, Vec3
from shamaos.placement_footprint import ChunkFootprint
from test_mchprs_runtime import run_case
from test_storage_outlets import _base


def _queue(origin, words=256, pitch=16):
    prototype = QueueBank(place_stack_bank(words=words,staggered=True))
    start = prototype.bounds.min
    return tuple(prototype.translated(Vec3(origin.x-start.x,origin.y-start.y+i*pitch,
                                            origin.z-start.z+16*i)) for i in range(4))


@pytest.mark.parametrize("offset",(Vec3(-178,-41,-119),Vec3(64,4,96),Vec3(573,30,-513)))
def test_quarter_turn_includes_feeds_and_rounds_after_placement(offset):
    bank = _queue(offset,8)[1]
    states = {op.pos:op.block for op in bank.iter_placements()}
    assert states=={bank.point(op.pos):rotate_block(op.block,1) for op in bank.circuit.iter_placements()}
    assert bank.circuit_blocks==len(states)
    assert all(states[op.pos]==op.block for op in bank.routing_interfaces().obstacles)
    literal,projected = ChunkFootprint(),ChunkFootprint()
    for p in states:
        literal.point(p.x,p.z)
    bank.add_footprint(projected)
    assert projected.regions==literal.regions
    assert bank.resource_counts()["routing"]["minimum_route_chunks"]==literal.report()["occupied_horizontal_chunks"]
    meta = bank.manifest()
    assert meta["quarter_turns"]==1 and meta["bounds"]==asdict(bank.bounds)
    assert all(states[Vec3(**p)].name=="minecraft:redstone_block" for p in meta["constant_high"].values())


@pytest.mark.parametrize("base,step",[(Vec3(2430,75,-3730),16),(Vec3(2600,76,-3300),16)])
def test_four_independent_inclines_per_register_word_and_disjoint_decoder_slices(base,step):
    qs = _queue(base,pitch=step)
    assert command_stack(dict(zip(QUEUES,qs,strict=True)))==qs
    assert all(a.bounds.intersects(b.bounds) and a.isolated_from(b) for a,b in combinations(qs,2))
    assert sum(q.fabric.total_bytes for q in qs)==4096
    face = merge_interfaces(*(q.routing_interfaces() for q in qs))
    gate = Box(Vec3(-3873,-60,-5302), Vec3(6768,285,-3800))
    arms,folded = placed_exits(qs,gate,299,(-3508,1887))
    assert len(arms)==292 and arms.keys()==face.access.keys()
    assert len({v.branch_x for v in arms.values()})==292
    assert len(folded)==(292 if base.z < -3700 else 0)
    delta = Vec3(861,0,-1588)
    moved = tuple(q.translated(delta) for q in qs)
    shifted,folded2 = placed_exits(moved,Box(gate.min.offset(861,0,-1588),gate.max.offset(861,0,-1588)),
                                 299,(-3508+861,1887+861))
    assert {move_exit(e,delta) for e in arms.values()}==set(shifted.values())
    assert {q.offset(861,0,-1588) for q in folded}==folded2
    with pytest.raises(ValueError,match="isolated"):
        command_stack(dict(zip(QUEUES,(qs[0],qs[0],qs[2],qs[3]),strict=True)))


def test_vram_moves_to_the_gpu_without_reordering_cpu_memory():
    shared = with_memory_outlets(_base(),cache=(-1656,-2080),vram=(-1640,-2320),
                                 processor_ram=True,processor_flash=True)
    closer = replace(shared,memory_outlets=((-1656,-2080),(-1640,-3794)),graphics_socket=True)
    plan_machine(closer)
    assert geometry_from_hardware(json.loads(json.dumps(asdict(closer))))==closer
    old,new = default_origins(shared),default_origins(closer)
    assert replace(old,vram=old.vram.offset(dz=-1474))==new
    assert memory_specs(shared)==memory_specs(closer) and vram_spec(closer)==vram_spec(shared)
    g = vram_spec(closer).bounds(new.vram)
    assert g.min.z-(-3800)==6
    for q in _queue(Vec3(2430,75,-3730)):
        assert q.bounds.min.y>g.max.y and q.bounds.min.z<g.max.z
        assert g.min.x<q.bounds.min.x<q.bounds.max.x<g.max.x
    with pytest.raises(ValueError,match="graphics socket"):
        replace(closer,processor_flash=False)


def test_high_queue_wires_can_cross_flash_only_after_the_actual_rise():
    from shamaos.hardware.graphics_socket import _check_socket, _socket_bands, _points, _inside
    from shamaos.hardware.external_router import _climb_headroom
    base = Vec3(2430,58,-3341)
    banks = _queue(base)
    gpu = Box(Vec3(-3873,-60,-4725), Vec3(6768,285,-3347))
    arms,folded = placed_exits(banks,gpu,299,(-3508,1887))
    assert len(folded)==len(arms)==292
    zones = _socket_bands(banks,arms.values(),299)
    geometry = with_memory_outlets(_base(),cache=(-1656,-1980),vram=(-1640,-3341),
                                  processor_ram=True,processor_flash=True,graphics_socket=True)
    flash = memory_specs(geometry)[2].collision_bounds(default_origins(geometry).flash)
    _check_socket(zones,flash,(),(),236,299)
    by_y = {}
    for zone in zones:
        for y in range(zone.min.y,zone.max.y+1):
            by_y.setdefault(y,[]).append(zone)
    def protected(p):
        return any(_inside(p,box) for box in by_y[p.y])
    overlap = False
    for arm in arms.values():
        points = _points(arm,299)
        assert all(protected(p) and protected(p.offset(dy=-1)) for p in points)
        # A new wire needs a support. It may not put it over a stair.
        assert all(protected(p.offset(dy=-1)) for p in _climb_headroom(points))
        overlap |= any(b.min.x<=p.x<=b.max.x and b.min.z<=p.z<=b.max.z
                       for b in flash for p in points if p.y>b.max.y)
    assert overlap
    pin = max((p for a in arms.values() for p in _points(a,299)),key=lambda p:p.z)
    with pytest.raises(ValueError,match="memory circuit"):
        _check_socket(zones,(*flash,Box(pin,pin)),(),(),236,299)
    with pytest.raises(ValueError,match="memory incline"):
        _check_socket(zones,flash,(),(next(iter(arms.values())),),236,299)


def test_four_physical_command_banks_store_different_words_and_hold_other_addresses():
    qs = _queue(Vec3(32,9,32),8)
    pins,outputs = {},{}
    for lane,bank in enumerate(qs):
        for key,points in bank.input_ports.items():
            pins.update({f"{lane}-{key}{i}":p.offset(dx=1,dz=-1) for i,p in enumerate(points)})
        outputs.update({f"{lane}-{i}":p for i,p in enumerate(bank.output_ports["selected_word"])})
    words = (0x81001F00,0x2870A0C6,0xF00DD00D,0x174101E9)
    def expect(values):
        return {f"{lane}-{i}":bool(n>>i&1) for lane,n in enumerate(values) for i in range(32)}
    drive = {f"{lane}-write_data{i}":bool(n>>i&1) for lane,n in enumerate(words) for i in range(32)}
    commit = {f"{i}-write_commit0":True for i in range(4)}
    select = {f"{i}-row_address2":True for i in range(4)}
    clear = expect([0]*4)
    result = run_case(chain.from_iterable(b.iter_placements() for b in qs),pins,outputs,[
        dict(ticks=100,drive=drive,expect=clear),
        dict(ticks=100,drive=commit,expect=expect(words)),
        dict(ticks=100,drive=dict.fromkeys(commit,False),expect=expect(words),continuous=True),
        dict(ticks=100,drive=select,expect=clear),
        dict(ticks=100,drive=dict.fromkeys(select,False),expect=expect(words))],initial_ticks=200)
    assert not result["has_pending_ticks_after_scenario"]
