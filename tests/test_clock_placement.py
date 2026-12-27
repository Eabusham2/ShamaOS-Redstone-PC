"""Check the available counter volume from retained coordinates only."""
from itertools import combinations
import json
import lzma
from types import SimpleNamespace as NS

import pytest

from shamaos.clock_placement import _bundle, counter_offsets
from shamaos.fold_placement import _distance
from shamaos.hardware import clock_control, raw_counter
from shamaos.model import Box, Vec3


def _header(component):
    with lzma.open(component.TEMPLATE) as stream:
        return json.loads(stream.readline())


def test_overhead_region_clears_every_pinned_block_and_all_counter_contacts():
    main, counter = _header(clock_control), _header(raw_counter)
    delta = Vec3(-8431, 3, 239)
    def point(xyz):
        return delta.offset(*xyz)

    raw = NS(layout=raw_counter.TEMPLATE.read_bytes(), translation=delta, metadata=counter,
             bounds=Box(point(counter["min"]), point((counter["max"][0],37,counter["max"][2]))),
             point=lambda xyz: point((xyz.x,xyz.y,xyz.z)) if isinstance(xyz,Vec3) else point(xyz),
             surface_y=-58)
    raw.input_ports = raw_counter.RawCounterPartition.input_ports.fget(raw)
    raw.output_ports = raw_counter.RawCounterPartition.output_ports.fget(raw)
    raw.routing_interfaces = lambda: raw_counter.RawCounterPartition.routing_interfaces(raw)
    extension = Box(point((5500,-60,4780)), point((6240,12,4900)))
    control = NS(translation=delta, layout=clock_control.TEMPLATE.read_bytes(), share_counter_space=True,
                 bounds=Box(point(main["min"]), point(main["max"])),
                 children=(("u_raw_counter", raw), ("u_step", NS(bounds=extension))))
    boxes = clock_control.ClockControlPartition.collision_boxes.fget(control)
    control.collision_boxes = boxes
    west, low, strip = boxes
    assert not any(a.intersects(b) for a,b in combinations(boxes,2))
    assert low.max.y == 1+delta.y and west.max.x == 6240+16+delta.x
    assert strip.min.z == raw.bounds.max.z-128 and strip.max.z == raw.bounds.max.z+128
    assert strip.max.y == control.bounds.max.y
    # No world, live clock or generated controller is required to check
    # every stored record, including air and the raised receipt overlay.
    for component, header in ((clock_control,main), (raw_counter,counter)):
        seen = 0
        with lzma.open(component.TEMPLATE) as stream:
            stream.readline()
            while block := stream.read(component.RECORD.size*8192):
                for x,y,z,_ in component.RECORD.iter_unpack(block):
                    if x+delta.x > west.max.x:
                        assert z+delta.z <= strip.max.z
                        assert y+delta.y <= low.max.y
                    seen += 1
        assert seen == header["assigned"]
    assert all(p.x+delta.x <= west.max.x for p in raw_counter._receipt_states())
    routes = clock_control.ClockControlPartition._counter_interfaces(control, raw)
    assert len(routes.endpoint_bounds) == 69
    assert all(box.min.x <= p.x <= box.max.x and box.min.y <= p.y <= box.max.y and p.z == box.max.z
               for p,box in routes.endpoint_bounds.items())
    upper = Box(low.min.offset(dy=low.size.y+4), low.max.offset(dy=220))
    assert not any(upper.intersects(box) for box in routes.obstacle_bounds)
    with pytest.raises(ValueError,match="unknown counter"):
        clock_control._counter_profile(raw.layout+b"bad")

    # The alternative keeps the flat time-bus leads under a full-depth
    # upper component and starts all of their stairs beyond its front.
    from shamaos.hardware.external_router import _plan_escapes
    control.counter_underpass = True
    control.metadata, control.point = main, point
    control.output_ports = clock_control.ClockControlPartition.output_ports.fget(control)
    control.collision_boxes = clock_control.ClockControlPartition.collision_boxes.fget(control)
    tower, base = control.collision_boxes
    assert tower == west and base.max.y == low.max.y and base.max.z == control.bounds.max.z
    upper = Box(base.min.offset(dy=base.size.y+4), base.max.offset(dx=1024,dy=270))
    buried = clock_control.ClockControlPartition._counter_interfaces(control,raw)
    assert set(routes.endpoint_bounds) == set(buried.endpoint_bounds)
    assert not any(upper.intersects(box) for box in buried.obstacle_bounds)
    outlets = {p for p,box in buried.endpoint_bounds.items() if box == base}
    assert outlets == {p for p in control.output_ports["time_counter"] if p.x > tower.max.x}
    assert len(outlets) >= 40
    def escapes(extra=()):
        return _plan_escapes(outlets, 301, buried.obstacles, access=buried.access,
            minimum_y=buried.minimum_y, maximum_y=319, endpoint_bounds=buried.endpoint_bounds,
            obstacle_bounds=(*buried.obstacle_bounds,upper,*extra))
    landed = escapes()
    assert set(landed) == outlets and all(e.escape_z >= upper.max.z+3 for e in landed.values())
    assert all(p.y+2 < upper.min.y for p in outlets)
    # A third circuit blocking the tunnel is never an exempt owner.
    obstruction = min(outlets).offset(dz=500)
    with pytest.raises(ValueError,match="cannot isolate"):
        escapes([Box(obstruction,obstruction)])

    control.counter_shelf = True
    control.collision_boxes = clock_control.ClockControlPartition.collision_boxes.fget(control)
    tower,base,rail,shelf = control.collision_boxes
    assert not any(a.intersects(b) for a,b in combinations(control.collision_boxes,2))
    assert shelf.max.y == low.max.y and shelf.size.x > 319*16 and shelf.size.z > 264*16
    assert shelf.max.z < raw.bounds.max.z-128 and shelf.max.x < base.min.x
    assert rail.max.x >= max(p.x+delta.x for p in raw_counter._receipt_states()
                             if p.z+delta.z <= shelf.max.z)
    above = Box(shelf.min.offset(dy=shelf.size.y+4),shelf.max.offset(dy=276))
    assert not any(above.intersects(region) for region in control.collision_boxes)
    reserved = clock_control.ClockControlPartition._counter_interfaces(control,raw)
    assert set(reserved.endpoint_bounds) == set(buried.endpoint_bounds)
    assert not any(above.intersects(b) for b in reserved.obstacle_bounds)
    for point,owner in reserved.endpoint_bounds.items():
        assert owner.min.x <= point.x <= owner.max.x
        assert owner.min.y <= point.y <= owner.max.y
        assert owner.min.z <= point.z <= owner.max.z
    # All retained blocks, including the raised reset-receipt overlay,
    # must lie in the reduced set of protective boxes.
    def covered(x,y,z):
        return any(b.min.x<=x<=b.max.x and b.min.y<=y<=b.max.y and b.min.z<=z<=b.max.z
                   for b in control.collision_boxes)
    for component in (clock_control,raw_counter):
        with lzma.open(component.TEMPLATE) as stream:
            stream.readline()
            while block := stream.read(component.RECORD.size*8192):
                assert all(covered(x+delta.x,y+delta.y,z+delta.z)
                           for x,y,z,_ in component.RECORD.iter_unpack(block))
    assert all(covered(p.x+delta.x,p.y+delta.y,p.z+delta.z) for p in raw_counter._receipt_states())
    main["access"]["time_counter"] = [["north"]]*64
    with pytest.raises(ValueError,match="cannot run"):
        clock_control.ClockControlPartition._counter_interfaces(control,raw)


def test_merge_preserves_signal_end_counts_and_relative_pin_extrema():
    columns = [(0,90,-80,12), (97,310,-200,12), (318,390,-80,12)]
    spans = [((0,19,55,-2,-2,2),(1,210,230,-1,-1,2),(-1,16,16,4,4,1)),
             ((1,302,302,-100,-100,1),(2,354,354,-12,-12,1))]
    compact, nets, index = _bundle(columns, spans, 1, {0:Vec3(175,66,-72)})
    assert compact == columns[1:] and index == {1:0,2:1,-1:-1}
    assert nets[0][0] == (0,194,230,-74,-147,4)
    for dx,dz in ((0,0),(-119,51),(211,-800)):
        assert _distance(spans,[(175+dx,-72+dz),(dx,dz),(25,0),(0,0)]) == (
            _distance(nets,[(dx,dz),(25,0),(0,0)]))


def test_repack_keeps_the_clock_grounded_and_rejects_oversize_tiers():
    columns = [(-1100,-721,-72,15),(-715,-611,-30,12),(-605,-100,-290,25),
               (100,390,-85,12),(400,610,-62,12),(620,620,-36,12)]
    clock = 2
    low = Box(Vec3(-486,-60,-290), Vec3(-100,1,-120))
    gate = (-18,17,-36)
    heights = [(-60,80,287)]*len(columns)
    spans = [((i,pin,pin,0,0,1),(-1,3,3,16,16,1))
             for i,(a,b,_,_) in enumerate(columns) for pin in (a,(a+b)//2,b)]
    spans.append(((0,-877,-851,-20,-25,2),(3,105,105,0,0,1),(4,407,409,-3,-5,2)))
    moves = counter_offsets(columns, heights, gate, 0, spans, clock, low)
    assert moves and moves[clock].y == 0 and any(v.y for v in moves)
    assert _distance(spans,[(v.x,v.z) for v in moves]+[(0,0)]) < _distance(spans,[(0,0)]*7)
    for (a,b,north,escape),d in zip(columns,moves,strict=True):
        if d.y:
            assert -60+d.y >= low.max.y+5
            assert a+d.x >= low.min.x+4+moves[clock].x
            assert b+d.x <= low.max.x-4+moves[clock].x
            assert north+d.z >= low.min.z+moves[clock].z
            assert d.z+escape <= low.max.z+moves[clock].z
    assert counter_offsets(columns,[(-60,222,287)]*6,gate,0,spans,clock,low) is None
    narrow = Box(low.min,low.min.offset(dx=7))
    assert counter_offsets(columns,heights,gate,0,spans,clock,narrow) is None
    shallow = Box(low.min,low.min.offset(dx=300,dy=61,dz=18))
    assert counter_offsets(columns,heights,gate,0,spans,clock,shallow) is None
