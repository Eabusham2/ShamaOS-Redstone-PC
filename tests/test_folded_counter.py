"""Validate the clock asset directly. No controller build or world output."""
from hashlib import sha256
import json
import lzma
from types import SimpleNamespace

import pytest

from shamaos.hardware import clock_control as clock, raw_counter as raw
from shamaos.hardware.memory import DUST, repeater
from shamaos.model import Vec3, Box
from shamaos.placement_footprint import ChunkFootprint
from tools import fold_counter


def _header(file):
    with lzma.open(file) as stream:
        return json.loads(stream.readline())


def test_all_folded_records_rebuild_from_the_two_original_receipts():
    data, header = fold_counter.pack()
    stored = raw.FOLDED_TEMPLATE.read_bytes()
    assert sha256(stored).hexdigest() == raw.FOLDED_SHA
    assert data == lzma.decompress(stored)
    assert header["assigned"] == raw.FOLDED_LITERAL_BLOCKS == 1_683_254
    stats = header["folded"]
    assert stats["original"] == raw.LITERAL_BLOCKS
    assert stats["blocks_saved"] == raw.LITERAL_BLOCKS - header["assigned"] == 405_714
    assert stats["depth_saved"] == raw.FOLDED_DEPTH_SAVED
    assert stats["width_saved"] == raw.FOLDED_WIDTH_SAVED
    assert stats["delay_lines"] == 117 and stats["digit_links"] == 33
    assert stats["internal_gaps"] == 180 and stats["internal_links"] == 1971
    assert stats["diodes"] == 254_264 and stats["ticks"] == 1_005_058
    assert header["binary"]["17"] == _header(raw.TEMPLATE)["binary"]["17"]


def test_no_collisions_and_footprint_includes_receipt_once():
    data = raw.FOLDED_TEMPLATE.read_bytes()
    meta = _header(raw.FOLDED_TEMPLATE)
    dx = Vec3(-483, 0, -6211)
    actual = ChunkFootprint()
    actual.add_packed(data, meta, dx, raw.RECORD)
    seen = set()
    # One bit per recorded X position, retaining the actual distinct
    # levels. A duplicate cannot be hidden in the horizontal projection.
    occupied = {}
    protected = set()
    expected = {tuple(p) for p in meta["binary"].values()}
    expected.update(tuple(p) for p in meta["source"].values())
    expected.update((p.x, p.y, p.z) for p in raw.RECEIPT_PORTS.values())
    taps = set()
    with lzma.open(raw.FOLDED_TEMPLATE) as stream:
        stream.readline()
        while rows := stream.read(65536):
            for x, y, z, k in raw.RECORD.iter_unpack(rows):
                mask = 1 << (x-meta["min"][0])
                page = occupied.get((y,z), 0)
                assert not page & mask
                occupied[y,z] = page | mask
                seen.add(((x+dx.x)//16,(z+dx.z)//16))
                if y > 1:
                    assert x <= 3500
                    if z < 4617-clock.SHELF_ACCESS:
                        protected.add(x)
                if z == 4617 and (x,y,z) in expected:
                    assert meta["palette"][k]["name"] == "minecraft:redstone_wire"
                    taps.add((x,y,z))
    assert len(expected) == 69 and taps == expected
    assert sum(r.bit_count() for r in occupied.values()) == meta["assigned"]
    assert len(seen) == actual.report()["occupied_horizontal_chunks"]
    assert clock._counter_profile(data) == (1, 3500)
    assert max(protected) <= clock._receipt_edge(clock.TEMPLATE.read_bytes(), data, 4616-clock.SHELF_ACCESS)
    with pytest.raises(ValueError, match="unknown counter"):
        clock._counter_profile(data + b"extra")


def test_controller_uses_moved_publications_without_changing_divider_or_source_clock():
    wrapper = _header(clock.TEMPLATE)
    counter = _header(raw.FOLDED_TEMPLATE)
    delta = Vec3(194, 0, -3653)
    raw_part = SimpleNamespace(layout=raw.FOLDED_TEMPLATE.read_bytes(), translation=delta, metadata=counter,
                               point=lambda v: delta.offset(*v) if not isinstance(v,Vec3) else delta.offset(v.x,v.y,v.z))
    raw_part.bounds = raw.RawCounterPartition.bounds.fget(raw_part)
    raw_part.output_ports = raw.RawCounterPartition.output_ports.fget(raw_part)
    raw_part.input_ports = raw.RawCounterPartition.input_ports.fget(raw_part)
    raw_part.surface_y = -61
    raw_part.routing_interfaces = lambda: raw.RawCounterPartition.routing_interfaces(raw_part)
    step = SimpleNamespace(bounds=Box(delta.offset(5500,-60,4780), delta.offset(6240,12,4900)))
    control = SimpleNamespace(metadata=wrapper, layout=clock.TEMPLATE.read_bytes(), translation=delta,
                              point=lambda xyz: delta.offset(*xyz), folded=True, share_counter_space=True,
                              counter_underpass=True, counter_shelf=True,
                              children=(("u_raw_counter",raw_part),("u_step",step)))
    control.bounds = clock.ClockControlPartition.bounds.fget(control)
    assert control.bounds.min == Vec3(0,-60,0)
    assert control.bounds.size == Vec3(20_709,213,3148)
    original = [control.point(v) for v in wrapper["outputs"]["time_counter"]]
    control.output_ports = clock.ClockControlPartition.output_ports.fget(control)
    actual = control.output_ports["time_counter"]
    assert len(set(actual)) == 64
    assert list(actual[:20]) == original[:20]
    for j, pin in enumerate(actual):
        # Each complete digit after the fixed taps saves 240 exterior and
        # 46 interior columns. The last word exits before the last strip.
        assert pin.offset(dx=286*max(0, j//4-4)) == original[j]
    boxes = control.collision_boxes = clock.ClockControlPartition.collision_boxes.fget(control)
    assert len(boxes) == 4
    assert boxes[3].max.z == raw_part.bounds.max.z-clock.SHELF_ACCESS-1
    assert boxes[3].max.z <= delta.z+4600-16
    assert all(not boxes[3].intersects(b) for b in boxes[:3])
    routes = clock.ClockControlPartition._counter_interfaces(control, raw_part)
    assert all(p in routes.endpoint_bounds for p in actual)
    raw_part.output_ports["value"] = (*actual[:17], actual[17].offset(dx=1), *actual[18:])
    with pytest.raises(ValueError,match="divider"):
        clock.ClockControlPartition.output_ports.fget(control)


def test_checker_rejects_wrong_delay_facing_and_self_contact():
    line = [repeater("south",delay=4)]*3490
    line.extend([repeater("south",delay=1)]*334)
    line[0:1100] = [DUST if i%2 else line[i] for i in range(1100)]
    trace, states, *_ = fold_counter._fold(line, horizontal=False, direction=-1)
    fold_counter._check_line(line, trace, states, False)
    with pytest.raises(ValueError,match="delay"):
        fold_counter._check_line(line, trace, [repeater("south",delay=3),*states[1:]], False)
    with pytest.raises(ValueError,match="facing"):
        fold_counter._check_line(line, trace, [repeater("north",delay=4),*states[1:]], False)
    with pytest.raises(ValueError, match="crosses|turn"):
        fold_counter._check_line(line, [*trace[:2], trace[0], *trace[3:]], states, False)


def test_flat_digit_links_keep_each_endpoint_and_every_diode():
    east = repeater("east", delay=3)
    west = repeater("west", delay=2)
    assert fold_counter._contract([east, DUST, DUST, DUST, DUST]) == [east, DUST, DUST]
    assert fold_counter._contract([DUST, DUST, west, DUST, west]) == [DUST, west, west]
    with pytest.raises(ValueError, match="lose a repeater"):
        fold_counter._contract([DUST, east, east, DUST, DUST])
    with pytest.raises(ValueError, match="non-horizontal"):
        fold_counter._contract([DUST, DUST, repeater("north", delay=2), DUST, DUST])
