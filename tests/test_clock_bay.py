"""Verify the available air and every clock terminal before inserting private stacks."""
from dataclasses import replace
from itertools import combinations
import lzma

import pytest

from shamaos.hardware import clock_bay as bay, clock_control, raw_counter
from shamaos.hardware.contours import padded, volume
from shamaos.hardware.stack_bank import place_stack_bank
from shamaos.model import Box, Vec3
from shamaos.system_build import clock_control_artifacts
from test_narrow_counter import mapped


def _contains(box,p):
    return (box.min.x<=p.x<=box.max.x and box.min.y<=p.y<=box.max.y
            and box.min.z<=p.z<=box.max.z)


@pytest.mark.parametrize("east,x,y0,y1",[(False,328,173,190),(True,3075,177,193)])
def test_qualified_clock_keeps_each_contact_and_every_occupied_plane(mapped,east,x,y0,y1):
    source = clock_control.place_clock_control(mapped,clock_control_artifacts(mapped),tall_clock=True,
        raw_period_ticks=64,origin=Vec3(-8030,-60,-4109))
    assert source.collision_boxes==(source.bounds,)
    clock = replace(source,stack_bay=True,east_stack_bay=east)
    assert clock_control.check_clock_rate(clock,64)==clock_control.check_clock_rate(source,64)
    assert source.input_ports==clock.input_ports and source.output_ports==clock.output_ports
    assert source.bounds==clock.bounds and source.native_cell_counts()==clock.native_cell_counts()
    empty = bay.opening(clock.bounds,east=east)
    pieces = (*clock.collision_boxes,empty)
    assert not any(a.intersects(b) for a,b in combinations(pieces,2))
    assert volume(pieces)==volume((clock.bounds,))
    first = place_stack_bank(staggered=True,decoder_branches=1)
    a,b = (first.translated(Vec3(clock.bounds.min.x+dx,y-first.bounds.min.y,clock.bounds.min.z+574))
           for dx,y in ((x,y0),(x+16,y1)))
    assert a.bounds.intersects(b.bounds) and a.isolated_from(b)
    for stack in (a,b):
        assert stack.bounds.size==Vec3(209,89,1565)
        assert _contains(empty,stack.bounds.min) and _contains(empty,stack.bounds.max)
        assert not any(stack.bounds.intersects(r) for r in clock.collision_boxes)
        assert len(stack.routing_interfaces().access)==73
    raw = dict(clock.children)["u_raw_counter"]
    ports = clock._counter_interfaces(raw)
    assert len(ports.access)==len(ports.endpoint_bounds)==69
    assert len(ports.obstacle_bounds)==(39 if east else 11)
    for point,owner in ports.endpoint_bounds.items():
        assert _contains(owner,point) and owner.max.z==point.z and owner in ports.obstacle_bounds
    assert len(clock.routing_interfaces().access)==78
    # Every actual active or supporting block remains behind a protected
    # sheet, including the east stair at Z+534. Check the two-block margin
    # around the whole opening, independent of the chosen stack positions.
    margin = padded(empty)
    dx,dy,dz = clock.translation.x,clock.translation.y,clock.translation.z
    for blob in (raw.layout,clock.layout):
        _,records = lzma.decompress(blob).split(b"\n",1)
        for bx,by,bz,_ in raw_counter.RECORD.iter_unpack(records):
            if by+dy<margin.min.y or bz+dz<clock.bounds.min.z+447 and east:
                continue
            p = Vec3(bx+dx,by+dy,bz+dz)
            assert not _contains(margin,p)
            if blob is raw.layout:
                assert any(_contains(region,p) for region in ports.obstacle_bounds)


def test_clock_bay_rejects_other_templates_and_invalid_settings(mapped):
    maps = clock_control_artifacts(mapped)
    tall = clock_control.place_clock_control(mapped,maps,tall_clock=True)
    with pytest.raises(ValueError,match="stack bay"):
        replace(tall,stack_bay=1).audit()
    with pytest.raises(ValueError,match="stack bay"):
        replace(tall,east_stack_bay=True).audit()
    old = clock_control.place_clock_control(mapped,maps,narrow_clock=True)
    with pytest.raises(ValueError,match="tall controller"):
        replace(old,stack_bay=True).audit()
    with pytest.raises(ValueError,match="pinned"):
        replace(tall,stack_bay=True,layout=tall.layout+b"changed").audit()
