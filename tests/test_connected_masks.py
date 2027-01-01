"""Layer totals can overlap. Report the real occupied union and fail closed."""
from base64 import b64decode, b64encode
import json
from itertools import chain

import pytest

from shamaos.placement_footprint import ChunkFootprint
from tools import connected_masks as masks


def _mask(*points):
    row = ChunkFootprint()
    for x,z in points:
        row.point(x*16,z*16)
    return row


def test_regions_span_negative_coordinates_and_the_last_chunk_bit():
    source = _mask((-33,-1),(-32,-32),(-1,0),(0,-1),(31,31),(32,32))
    row = masks.encode(source)
    assert masks.decode(json.loads(json.dumps(row))).regions==source.regions
    with pytest.raises(ValueError,match="corrupt"):
        masks.decode(dict(row,regions=row["regions"]+1))
    with pytest.raises(ValueError,match="corrupt"):
        masks.decode(dict(row,data=b64encode(b64decode(row["data"])+b"x").decode()))
    with pytest.raises(ValueError,match="corrupt"):
        masks.decode(dict(row,sha256="0"*64))


def test_shared_wire_columns_are_charged_once_and_replayed():
    points = dict(u_cpu=((-1,0),(0,0)),u_gpu=((0,0),(1,1)),shell=((1,1),(0,1)),
                  system_interconnect=((1,0),(0,1)))
    layers = {k:_mask(*v) for k,v in points.items()}
    total = _mask(*chain.from_iterable(points.values()))
    fp = dict(components={k:v.report() for k,v in layers.items()},computer=total.report())
    split = masks.check(layers,fp)
    assert split==dict(component_union=3,wire_union=3,shared=1,only_wires=2,
                       only_components=2,occupied=5,empty=1)
    report = dict(footprint=fp,overlay=dict(summary=split,masks={k:masks.encode(v) for k,v in layers.items()}))
    assert masks.read_layers(report)["shell"].regions == layers["shell"].regions
    with pytest.raises(ValueError,match="inventory"):
        masks.check(dict(layers,ghost=total),fp)
    with pytest.raises(ValueError,match="disagrees"):
        masks.check(dict(layers,u_cpu=total),fp)
    split["occupied"] = 6
    with pytest.raises(ValueError,match="breakdown"):
        masks.read_layers(report)


def test_device_separation_counts_only_intervening_planes():
    from tools.connected_report import processor_edges
    def part(x,y,z):
        return dict(origin=dict(x=x,y=y,z=z),size_blocks=dict(x=200,y=50,z=100))
    rows = processor_edges(dict(u_cpu=part(0,-60,-100),cache=part(5,-50,-205),
                                ram=part(4,-10,-200),flash=part(-211,0,-302)))
    assert [v["clear_blocks"] for v in rows]==[5,0,123]
    assert rows[-1]["axes"]==dict(x=11,y=10,z=102)
