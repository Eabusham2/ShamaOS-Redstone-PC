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
    assert fp.report()["occupied_horizontal_chunks"]==4
