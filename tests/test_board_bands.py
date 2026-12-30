"""Processor, queue and storage contacts stay accessible at the full component sizes."""
from itertools import combinations
from types import SimpleNamespace

import pytest

from shamaos.board_bands import _positions, _REQUIRED
from shamaos.model import Box, Vec3


def _sizes(registers):
    dims = dict(
        cpu=(31169,345,3982) if registers else (40593,340,7068),
        gpu=(12117,339,2906) if registers else (23755,328,2124),
        shell_logic=(3744,288,541) if registers else (3918,286,511),
        panel_sample=(155,12,25), input_capture=(4579,310,828), input=(6798,339,1451),
        panel_pulse=(8,80,8), display_bridge=(2123,329,378), vram=(747,92,152),
        ram=(828,88,127), flash=(718,108,169), cache=(576,64,109),
        clock_control=(20390,213,2170) if registers else (20709,213,2314))
    for key in ("call_stack","data_stack",*(f"gpu_queue_{i}" for i in range(4))):
        dims[key] = (209 if registers else 274,89,1565)
    assert {f"u_{k}" for k in dims} == _REQUIRED
    if registers:
        dims["registers"] = (148,258,45)
    return {f"u_{k}":SimpleNamespace(bounds=SimpleNamespace(size=Vec3(*v))) for k,v in dims.items()}


@pytest.mark.parametrize("options", [{}, {"inset":True}, {"video_west":True}, {"reference":True}])
def test_full_board_lanes_are_grounded_and_disjoint(options):
    parts = _sizes("reference" not in options)
    choices = {k:v for k,v in options.items() if k != "reference"}
    points = _positions(parts, -60, **choices)
    assert points.keys()==parts.keys()
    boxes = {}
    for name,origin in points.items():
        size = parts[name].bounds.size
        box = boxes[name] = Box(origin,origin.offset(size.x-1,size.y-1,size.z-1))
        assert -60 <= box.min.y <= box.max.y <= 287
    assert min(p.y for p in points.values()) == -60
    for left, right in combinations(boxes,2):
        assert not boxes[left].intersects(boxes[right]), (left,right)
    for first, second in (("u_gpu_queue_0","u_gpu_queue_1"),
                          ("u_gpu_queue_2","u_gpu_queue_3"),("u_call_stack","u_data_stack")):
        assert boxes[second].min.y - boxes[first].max.y == 3
        assert boxes[first].min.x == boxes[second].min.x
    assert boxes["u_panel_sample"].min.y - boxes["u_input_capture"].max.y == 3
    if "u_registers" in parts:
        assert max(b.max.x for b in boxes.values()) - min(b.min.x for b in boxes.values())+1 == (
            boxes["u_cpu"].size.x)
        assert boxes["u_registers"].min.z > boxes["u_input_capture"].max.z


@pytest.mark.parametrize("name", ("tight-bus-west","tight-bus-near","tight-bus-wide","tight-bus-center"))
def test_elevated_cpu_faces_the_memory_controllers_without_box_conflicts(name):
    from shamaos.board_bands import initial_clearance
    parts = _sizes(True)
    parts["u_cpu"].bounds.size = Vec3(26952,346,3345)
    parts["u_gpu"].bounds.size = Vec3(11727,346,2881)
    positions = _positions(parts,-60,elevated=name)
    boxes = {}
    for key,p in positions.items():
        s = parts[key].bounds.size
        boxes[key]=Box(p,p.offset(s.x-1,s.y-1,s.z-1))
    for first,second in combinations(boxes.values(),2):
        assert not first.intersects(second)
    assert boxes["u_gpu"].max.x < boxes["u_cache"].min.x < boxes["u_flash"].min.x
    assert boxes["u_panel_pulse"].max.x < boxes["u_input_capture"].min.x
    assert initial_clearance(name)>=16
    assert boxes["u_cpu"].max.y == boxes["u_gpu"].max.y <= 287
