"""Project the checked packed templates without placing the clock or a world."""
import json
import lzma
from types import SimpleNamespace as NS

import pytest

from shamaos.hardware import raw_counter,clock_control
from shamaos.model import Vec3
from shamaos.placement_footprint import ChunkFootprint


@pytest.mark.parametrize("source", [raw_counter,clock_control])
def test_count_clock_columns_without_materializing_block_objects(source):
    offset = Vec3(-4441,0,294)
    # Independently project all records by chunks at a non-aligned offset.
    actual = set()
    with lzma.open(source.TEMPLATE) as stream:
        fields = json.loads(stream.readline())
        while group := stream.read(1791*source.RECORD.size):
            for x,y,z,i in source.RECORD.iter_unpack(group):
                if fields["palette"][i]["name"]!="minecraft:air":
                    actual.add(((offset.x+x)//16,(offset.z+z)//16))
    footprint = ChunkFootprint()
    footprint.add_packed(source.TEMPLATE.read_bytes(),fields,offset,source.RECORD)
    expected = ChunkFootprint()
    for x,z in actual:
        expected.point(x*16,z*16)
    assert expected.regions==footprint.regions


def test_packed_clock_rejects_corruption_and_applies_receipt_overlay(monkeypatch):
    record = raw_counter.RECORD
    header = dict(min=[0,0,0],max=[31,12,31],palette=[dict(name="minecraft:stone"),dict(name="minecraft:air")],
                  assigned=3)
    records = record.pack(0,0,0,0)+record.pack(19,3,10,0)+record.pack(31,12,31,1)
    def payload(data):
        return lzma.compress(json.dumps(header).encode()+b"\n"+data)
    offset = Vec3(0,0,0)
    for invalid in (records[:-1],records[:-record.size],records+record.pack(3,4,5,8),
                    records+record.pack(-1,0,0,0)):
        with pytest.raises(ValueError,match="clock"):
            ChunkFootprint().add_packed(payload(invalid),header,offset,record)
    mock = NS(layout=payload(records),metadata=header,translation=offset,audit=lambda:None)
    fp = ChunkFootprint()
    monkeypatch.setattr(raw_counter,"_receipt_states",lambda:{Vec3(19,3,10):None, Vec3(-17,3,59):None})
    raw_counter.RawCounterPartition.add_footprint(mock,fp)
    assert fp.report()["occupied_horizontal_chunks"]==3
    assert fp.report()["chunk_x_min"]==-2
    parent = NS(layout=mock.layout,metadata=header,translation=offset,audit=lambda:None,
                children=(("child",NS(add_footprint=lambda f:f.point(10,120))),))
    clock_control.ClockControlPartition.add_footprint(parent,fp)
    from shamaos.hardware.speed_selector import states
    added = {(p.x//16,p.z//16) for p,_ in states()}
    assert fp.report()["occupied_horizontal_chunks"]==4+len(added)


def test_clear_corner_accounts_for_every_retained_wire_and_child():
    from shamaos.model import Box
    layout = clock_control.TEMPLATE.read_bytes()
    with lzma.open(clock_control.TEMPLATE) as stream:
        header = json.loads(stream.readline())
    with lzma.open(raw_counter.TEMPLATE) as stream:
        raw = json.loads(stream.readline())
    assert clock_control._east_edge(layout)==6116
    child = Box(Vec3(*raw["min"]),Vec3(raw["max"][0],37,raw["max"][2]))
    extend = Box(Vec3(5500,-60,4780),Vec3(6240,12,4900))
    sample = NS(translation=Vec3(0,0,0),layout=layout,
                bounds=Box(Vec3(*header["min"]),Vec3(*header["max"])),
                children=(("u_raw_counter",NS(bounds=child)),("u_step",NS(bounds=extend))))
    edge,back = clock_control.ClockControlPartition.collision_boxes.fget(sample)
    assert edge.max.x==6256 and back.max.z==raw["max"][2]+128
    assert edge.max.x+1==back.min.x and edge.max.y==back.max.y==sample.bounds.max.y
    with pytest.raises(ValueError,match="unknown clock"):
        clock_control._east_edge(layout+b"extra")


@pytest.mark.parametrize("side",[1,-1])
def test_only_short_stacks_fit_in_retained_clock_front(side):
    from dataclasses import dataclass,replace
    from shamaos.model import Box
    from shamaos.shell_placement import use_clock_front
    from shamaos.hardware.stack_bank import place_stack_bank

    @dataclass(frozen=True)
    class Control:
        x: int
        surface_y = -61
        maximum_y = 287
        top = "shama_clock_control"

        @property
        def bounds(self):
            return Box(Vec3(self.x,-60,-450),Vec3(self.x+1023,152,0))

        @property
        def collision_boxes(self):
            return (Box(self.bounds.min,Vec3(self.x+300,152,0)),
                    Box(Vec3(self.x+301,-60,-450),Vec3(self.x+1023,152,-90)))

        @property
        def input_ports(self):
            return {"clk":(Vec3(self.x+8,-59,0),)}

        @property
        def output_ports(self):
            return {"counter":(Vec3(self.x+510,-43,-110),)}

        def translated(self,offset):
            assert not offset.y and not offset.z
            return replace(self,x=self.x+offset.x)

    c=Control(1000 if side>0 else -2200)
    def bank(words,dx):
        b = place_stack_bank(words=words)
        return b.translated(Vec3(c.bounds.max.x+dx,0,-b.bounds.max.z))
    near,far = bank(8,16),bank(32,320)
    parts = {"u_clock_control":c,"near":near,"far":far}
    kwargs = dict(shell_origin=Vec3(0,-60,0),native_width=220)
    moved = use_clock_front(parts,**kwargs)
    clock = moved["u_clock_control"]
    assert clock.bounds.intersects(moved["near"].bounds)
    assert all(not box.intersects(moved["near"].bounds) for box in clock.collision_boxes)
    assert not clock.bounds.intersects(moved["far"].bounds)
    assert moved["far"].base.x-moved["near"].base.x==far.base.x-near.base.x
    assert all((p.bounds.min.x-parts[name].bounds.min.x)%16==0 for name,p in moved.items())
    assert use_clock_front({"u_clock_control":c,"deep":bank(32,16)},**kwargs) is None


@pytest.mark.parametrize("width",[1,15,16,17,31,32,91,536])
def test_all_possible_chunk_origins_match_independent_integer_division(width):
    from shamaos.size_floor import _phases
    west = -23
    coordinates = {(west,0),(west+width-1,-529),(west+width-1,11)}
    coordinates.update((west+(i%width),((i*1117)%63)-27) for i in range(3*width))
    rows = {}
    for x,z in coordinates:
        row = rows.setdefault(z,bytearray((width+7)//8))
        i = x-west
        row[i>>3] |= 1 << (i&7)
    result = _phases(rows,west,width)
    for dx in range(16):
        for dz in range(16):
            assert result[dx][dz]==len({((x+dx)//16,(z+dz)//16) for x,z in coordinates})


def test_clock_shift_minimizes_occupied_chunks_without_moving_toward_console():
    from shamaos.size_floor import clock_shift,_stored_clock
    details = _stored_clock(clock_control.FOLDED_TEMPLATE.read_bytes(),raw_counter.FOLDED_TEMPLATE.read_bytes())
    for x in range(-12,4):
        for z in range(-3,13):
            dx,dz = clock_shift(Vec3(x,0,z))
            assert -8<=dx<8 and -16<dz<=0
            assert details["counts"][(x+dx)%16][(z+dz)%16]==details["least_stored_chunks"]
    assert details["least_stored_chunks"] == 16771
    assert details["greatest_stored_chunks"] == 18009
    reference = _stored_clock(clock_control.TEMPLATE.read_bytes(),raw_counter.TEMPLATE.read_bytes())
    assert reference["least_stored_chunks"] == 28811
    assert reference["greatest_stored_chunks"] == 38501
    assert details["greatest_stored_chunks"] < reference["least_stored_chunks"]


@pytest.mark.parametrize("trial_chunks,wires,ok", [(19,30,True),(21,10,False),(19,31,False),(20,30,False)])
def test_best_clock_phase_must_also_improve_the_whole_machine(monkeypatch,trial_chunks,wires,ok):
    from shamaos import system_compaction as opt, size_floor, system_build
    def stub(chunks,count):
        return NS(logic=NS(partitions=[("u_clock_control",NS(translation=Vec3(1,-3,7)))]),
                  metadata=dict(device_connections=17,external_wiring={"emitted_route_placements":count}),
                  chunks=chunks)
    baseline,trial = stub(20,30),stub(trial_chunks,wires)
    monkeypatch.setattr(size_floor,"clock_shift",lambda p:(3,-5))
    monkeypatch.setattr(opt,"align_devices",lambda *a,**kw:trial)
    monkeypatch.setattr(system_build,"check_device_connections",lambda p:17)
    monkeypatch.setattr(opt,"_paired_masks",lambda *a:({},{}))
    monkeypatch.setattr(opt,"machine_footprint",lambda p,g,**kw:dict(computer=dict(
        occupied_horizontal_chunks=p.chunks,chunk_width=5,chunk_depth=8)))
    selected,report = opt.choose_chunk_alignment(baseline,None)
    assert (selected is trial) == ok
    assert report["computer"]["occupied_horizontal_chunks"] == (trial_chunks if ok else 20)


@pytest.mark.parametrize("failures,baseline_errors,retry", [
    ([], [], False),
    (["memory-vram"], [], True),
    (["display-latches"], [], True),
    (["memory-cache", "display-latches"], ["memory-cache"], True),
    (["u_cpu", "memory-ram"], [], False),
])
def test_device_timing_can_veto_a_smaller_alignment(monkeypatch, failures, baseline_errors, retry):
    from shamaos import machine_timing, system_compaction
    original, smaller = object(), object()
    reports = ({"alignment_comparison": {"selected": True}}, {"alignment_comparison": {"selected": False}})
    monkeypatch.setattr(system_compaction, "_chunk_alignments",
                        lambda p, g: ((smaller, reports[0]), (original, reports[1])))
    calls = []
    def measure(p, *, geometry):
        calls.append(p)
        return dict(static_violations=failures if p is smaller else baseline_errors)
    monkeypatch.setattr(machine_timing, "machine_timing", measure)
    selected, report, timing = system_compaction.choose_timed_alignment(original, None)
    assert selected is (original if retry else smaller)
    assert calls == ([smaller, original] if retry else [smaller])
    assert timing["static_violations"] == (baseline_errors if retry else failures)
    assert report["alignment_comparison"]["selected"] == (not retry)
    if retry:
        assert report["alignment_comparison"]["trial_timing_violations"] == failures


def test_clearance_leaves_one_distinct_row_even_at_negative_chunk_origins():
    from shamaos.system_compaction import _minimum_gap
    for front in range(-50,51):
        gap = _minimum_gap(front)
        assert 5 <= gap <= 16
        assert (front-gap)//16 < front//16
        assert gap == 5 or (front-gap+1)//16 == front//16


def test_clock_phase_can_move_toward_the_devices_and_recover_on_blockage(monkeypatch):
    from shamaos import system_compaction as opt, size_floor, system_build

    def stub(count, chunks):
        return NS(logic=NS(partitions=[("u_clock_control",NS(translation=Vec3(0,0,0)))]),
                  metadata=dict(device_approach_slack=10, device_connections=17,
                                external_wiring={"emitted_route_placements":count}),chunks=chunks)
    original = stub(30,20)
    attempts = []
    def align(p, *, adjustment):
        attempts.append(adjustment)
        if adjustment.z == 10:
            raise ValueError("cannot isolate endpoint on a closer approach")
        return stub(20,19)
    monkeypatch.setattr(size_floor,"clock_shift",lambda p:(3,-9))
    monkeypatch.setattr(opt,"align_devices",align)
    monkeypatch.setattr(system_build,"check_device_connections",lambda p:17)
    monkeypatch.setattr(opt,"_paired_masks",lambda *a:({},{}))
    monkeypatch.setattr(opt,"machine_footprint",lambda p,g,**kw:dict(computer=dict(
        occupied_horizontal_chunks=p.chunks,chunk_width=5,chunk_depth=8)))
    selected,report = opt.choose_chunk_alignment(original,None)
    assert attempts == [Vec3(3,0,7), Vec3(0,0,10)]
    assert selected.chunks == 19 and report["alignment_comparison"]["shift"] == [3,7]
