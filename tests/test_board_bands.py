"""Processor, queue and storage contacts stay accessible at the full component sizes."""
from itertools import combinations
from types import SimpleNamespace

import pytest

from shamaos.board_bands import _positions, _REQUIRED, _FOLDED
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


def test_low_logic_travels_under_cpu_and_memory_is_behind_its_contacts():
    from shamaos.board_bands import _TIERED, initial_clearance, wiring_options
    parts = _sizes(True)
    measured = dict(cpu=(13569,346,2316),gpu=(10725,346,1743),input_capture=(2909,302,658),
                    input=(3872,346,1081),shell_logic=(3206,260,358),clock_control=(7667,213,2170),
                    display_bridge=(1500,287,288))
    for key,size in measured.items():
        parts["u_"+key].bounds.size = Vec3(*size)
    for label in _TIERED:
        coords = _positions(parts,-60,elevated=label)
        assert coords.keys()==parts.keys()
        boxes = {}
        for key,p in coords.items():
            size = parts[key].bounds.size
            boxes[key] = Box(p,p.offset(size.x-1,size.y-1,size.z-1))
            assert -60<=p.y<=boxes[key].max.y<=287
        for a,b in combinations(boxes,2):
            assert not boxes[a].intersects(boxes[b]),(a,b)
        assert boxes["u_shell_logic"].max.y<=209
        assert boxes["u_cpu"].min.x<boxes["u_cache"].min.x<boxes["u_cpu"].max.x
        assert boxes["u_registers"].min.x>boxes["u_cpu"].min.x
        assert boxes["u_vram"].min.y>boxes["u_gpu_queue_1"].max.y
        assert 0 < boxes["u_gpu_queue_0"].min.x-boxes["u_gpu"].max.x<=30
        assert initial_clearance(label)>=16 and wiring_options(label,0)["height_buses"]=="tiers"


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


@pytest.mark.parametrize("name",tuple(_FOLDED))
def test_new_processor_placement_aligns_short_buses_and_stack_faces(name):
    from shamaos.board_bands import wiring_options, initial_clearance
    parts = _sizes(True)
    parts["u_cpu"].bounds.size = Vec3(13883,346,2417)
    parts["u_gpu"].bounds.size = Vec3(11032,346,2017)
    parts["u_input"].bounds.size = Vec3(6262,346,1423)
    parts["u_input_capture"].bounds.size = Vec3(3981,302,908)
    coords = _positions(parts,-60,elevated=name)
    assert coords.keys()==parts.keys()
    boxes = {}
    for key,p in coords.items():
        size = parts[key].bounds.size
        boxes[key] = Box(p,p.offset(size.x-1,size.y-1,size.z-1))
        assert -60<=p.y<=boxes[key].max.y<=287
    for a,b in combinations(boxes,2):
        assert not boxes[a].intersects(boxes[b]),(a,b)
    options = wiring_options(name,1000)
    assert options["west_front"] and options["column_pitch"] in (2,3)
    assert initial_clearance(name)>=16
    queue = boxes["u_gpu_queue_0"]
    assert queue.min.x-boxes["u_gpu"].max.x<=25
    assert queue.max.z==boxes["u_gpu"].max.z
    if name=="tight-bus-folded":
        return
    assert boxes["u_vram"].min.y==boxes["u_gpu_queue_1"].max.y+3
    assert boxes["u_vram"].min.x==queue.min.x
    if name.startswith("tight-bus-cache"):
        assert 0<boxes["u_cache"].min.z-boxes["u_cpu"].max.z<300
        assert options["height_buses"]
    else:
        assert boxes["u_registers"].max.x<boxes["u_cpu"].min.x
        for a,b in (("u_flash","u_ram"),("u_ram","u_cache")):
            assert boxes[a].min.x==boxes[b].min.x
            assert boxes[a].max.z==boxes[b].max.z
            assert boxes[a].max.y+3==boxes[b].min.y
