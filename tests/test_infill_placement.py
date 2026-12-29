"""Check actual block clearances, including off-center and raised tiers."""
from itertools import combinations

import pytest

from shamaos.compact_placement import SIDE_GAP
from shamaos.infill_placement import overpass_offsets, _wire_cost
from shamaos.model import Box, Vec3


def example(x, z):
    # Two long modules, three tall modules including the clock and
    # a set of shorter peripherals with different stair reservations.
    sizes = [(1112,320), (32,43), (118,68), (94,56), (134,64),
             (200,72), (255,78), (1148,332), (32,47), (448,132),
             (446,135), (15,9), (430,118), (5,9)]
    columns = []
    a = x+100
    for i,(w,d) in enumerate(sizes):
        columns.append((a,a+w-1,z-d+1,12+i%4))
        a += w+8
    heights = [(-60,205,287)]*len(columns)
    gate, clock = (x-19,x+18,z-12),9
    east = columns[clock][1]
    base = Box(Vec3(east-301,-60,z-131),Vec3(east,1,z))
    spans = []
    for i,j,count in [(-1,7,39), (-1,6,25), (2,0,10), (-1,3,4), (6,0,10),
                      (13,12,4), (7,10,4), (4,7,2), (1,0,8), (8,7,9), (7,9,6),
                      (0,5,4), (12,10,6), (11,-1,4), (3,5,10), (-1,5,12)]:
        for bit in range(count):
            ends = []
            for k in (i,j):
                left,right = (gate if k == -1 else columns[k])[:2]
                pin = min(right,(left+right)//2+bit)
                ends.append((k,pin,pin,z,z,1))
            spans.append(tuple(ends))
    return columns, heights, gate, z, spans, clock, base


@pytest.mark.parametrize("x,z", [(0,0),(-8209,77),(80,-5211)])
def test_counter_tier_preserves_stairs_and_fills_the_side_of_the_board(x,z):
    columns, heights, gate, face, spans, clock, base = example(x,z)
    moves = overpass_offsets(columns,heights,gate,face,spans,clock,base)
    assert moves and len(moves) == len(columns)
    assert moves == overpass_offsets(columns,heights,gate,face,list(reversed(spans)),clock,base)
    above, = [i for i,v in enumerate(moves) if v.y]
    assert above in (10,12) and moves[clock].y == 0
    solids = [(*gate,z,0,-1)]
    for i,((w,e,n,g),v) in enumerate(zip(columns,moves,strict=True)):
        assert v.z <= 0 and -60 <= heights[i][0]+v.y and heights[i][1]+v.y <= heights[i][2]
        solids.append((w+v.x,e+v.x,n+v.z,z+v.z,g,i))
    for (a,b,c,d,g,i),(e,f,h,j,k,l) in combinations(solids,2):
        if {i,l} == {clock,above}:
            continue
        assert b+SIDE_GAP < e or f+SIDE_GAP < a or d+g <= h or j+k <= c
    raised = solids[above+1]
    assert raised[0] >= base.min.x+SIDE_GAP+moves[clock].x
    assert raised[3]+raised[4] <= base.max.z+moves[clock].z
    assert -60+moves[above].y >= base.max.y+SIDE_GAP+1
    assert raised[1] > base.max.x+moves[clock].x  # the overhang is counted
    assert max(b for _,b,*_ in solids) - min(a for a,*_ in solids) + 1 == 1148
    assert _wire_cost(spans, [(v.x,v.z) for v in moves]+[(0,0)]) < _wire_cost(spans, [(0,0)]*len(solids))


def test_short_ceiling_and_wide_counter_keep_the_original_layout():
    columns, heights, gate, face, spans, clock, base = example(0,0)
    assert overpass_offsets(columns,[(-60,235,280)]*len(columns),gate,face,spans,clock,base) is None
    assert overpass_offsets(columns,heights,gate,face,spans,clock,Box(base.max,base.max)) is None


def test_controller_and_queue_tiers_fit_above_the_counter_without_sharing_contacts():
    from shamaos.infill_placement import gpu_shelf
    columns = [(0,318,-164,12),(321,338,-97,15),(343,360,-97,15)]
    heights = [(-60,217,287),(-60,119,287),(-60,119,287)]
    shelf = Box(Vec3(-791,-60,-395),Vec3(-415,1,-100))
    owner = {"u_vram":0,**{f"u_gpu_queue_{i}":i//2+1 for i in range(4)}}
    moves = gpu_shelf(columns,heights,0,shelf,owner)
    assert moves and set(moves) == {0,1,2}
    for i,(a,b,n,g) in enumerate(columns):
        v = moves[i]
        assert a+v.x >= shelf.min.x+4 and b+v.x <= shelf.max.x-4
        assert n+v.z >= shelf.min.z+4 and v.z+g <= shelf.max.z
        assert heights[i][0]+v.y == 6 and heights[i][1]+v.y <= 287
    assert columns[1][1]+moves[1].x+4 < columns[2][0]+moves[2].x
    assert moves[1].z+15 <= columns[0][2]+moves[0].z
    assert gpu_shelf(columns,heights,0,shelf,dict(owner,unrelated=1)) is None
    assert gpu_shelf(columns,heights,0,Box(shelf.min,shelf.max.offset(dz=-12)),owner) is None
    assert gpu_shelf(columns,[(-60,251,287),*heights[1:]],0,shelf,owner) is None
    # A short counter still has the same clear western taps. Let the
    # upper queue banks project behind its north edge without shortening
    # either bank or crossing the controller's escape lanes.
    short = Box(shelf.min.offset(dz=200),shelf.max)
    assert gpu_shelf(columns,heights,0,short,owner) is None
    moved = gpu_shelf(columns,heights,0,short,owner,extend=True)
    assert moved[0] == moves[0]
    assert moved[1].z+15 <= columns[0][2]+moved[0].z
    assert moved[2].z+15 <= columns[0][2]+moved[0].z
    assert columns[1][2]+moved[1].z < short.min.z
    assert gpu_shelf(columns,[(-60,251,287),*heights[1:]],0,short,owner,extend=True) is None


def test_low_front_stack_can_recover_its_recess_but_a_tall_stack_cannot():
    from shamaos.infill_placement import _under_gates
    columns = [(-58,57,-80,12),(-140,125,-120,14)]
    shifts = ((0,-36),(0,-130),(0,0))
    gate = (-12,12,-24)
    assert _under_gates(columns,[101,119],gate,0,shifts) == ((0,0),(0,-94),(0,0))
    assert _under_gates(columns,[102,119],gate,0,shifts) == shifts
    # A third stack beside the gate, already flush with the front, can
    # still block part of the rear stack's march toward the interface.
    with_side = [*columns,(65,105,-93,12)]
    steps = (shifts[0],shifts[1],(0,0),(0,0))
    assert _under_gates(with_side,[101,119,74],gate,0,steps)[1] == (0,-107)


def test_video_alignment_honors_the_return_bus_median_and_whole_front_group():
    from shamaos.compact_placement import video_bus_offsets
    # A short eastward adjustment of the front row puts the display
    # receiver one strip west of the aligned GPU and CPU contacts.
    boxes = {"u_cpu":(-400,399,-499,-200),"u_gpu":(-340,259,-900,-600),
             "u_display_bridge":(-90,129,-180,-1), "u_ram":(-300,-100,-188,-1),
             "u_call_stack":(-100,-91,-190,-110)}
    links = [(('u_cpu',x),(None,120)) for x in (132, 124, 128)]
    links += [(('u_gpu',a), ('u_display_bridge',b)) for a,b in
              ((27,33), (29,37), (31,35))]
    result = video_bus_offsets(boxes, links)
    assert result == {"u_gpu":99, "u_ram":77, "u_display_bridge":77, "u_call_stack":77}
    assert result == video_bus_offsets(dict(reversed(list(boxes.items()))),list(reversed(links)))
    assert all(-400 <= a+result.get(n,0) <= b+result.get(n,0) <= 399
               for n,(a,b,_,_) in boxes.items())
    # A module on the same row caps the shift at its case margin.
    limited = video_bus_offsets(dict(boxes,edge=(280,370,-812,-610)),links)
    assert limited["u_gpu"] == 280-1-SIDE_GAP-259
    assert video_bus_offsets(dict(boxes,upper=(80,95,-830,-620)),links) == {}
    assert video_bus_offsets(boxes, links[3:]) == {}
    assert video_bus_offsets(boxes, links[:3]) == {}


def test_video_candidate_uses_real_macro_bit_indices_and_keeps_originals():
    from types import SimpleNamespace as NS
    from dataclasses import dataclass
    from shamaos.compact_placement import _align_video
    from shamaos.synthesis import Endpoint, RoutedNet

    @dataclass
    class Part:
        bounds: Box
        input_ports: dict
        output_ports: dict

        def translated(self, delta):
            def move(p):
                return p.offset(dx=delta.x,dy=delta.y,dz=delta.z)
            def ports(items):
                return {k:tuple(map(move, v)) for k, v in items.items()}
            return Part(Box(move(self.bounds.min),move(self.bounds.max)),
                        ports(self.input_ports),ports(self.output_ports))

    zero = Vec3(0,0,0)
    gpu = Part(Box(Vec3(-200,0,-301),Vec3(200,50,-260)),{},
               {"word":(Vec3(187,49,-260),Vec3(22,39,-260))})
    bridge = Part(Box(Vec3(-20,0,-90),Vec3(120,55,-8)),
                  {"accept":(Vec3(34,23,-8),Vec3(49,33,-8))},{})
    cpu = Part(Box(Vec3(-300,0,-254),Vec3(300,80,-96)),{},
               {"out":(Vec3(76,53,-96),)})
    original = {"u_gpu":gpu, "u_display_bridge":bridge, "u_cpu":cpu}
    netlist = NS(origin=zero,nets=(
        RoutedNet(10, Endpoint("macro:u_cpu[0]","out",zero,True),
                  (Endpoint("port:out","out",zero,False),),0),
        RoutedNet(11, Endpoint("macro:u_gpu[1]","word",zero,True),
                  (Endpoint("macro:u_display_bridge[0]","accept",zero,False),),1)))
    trial = _align_video(original,netlist,zero)
    assert trial["u_cpu"] is cpu
    assert trial["u_gpu"].output_ports["word"][1] == Vec3(76,39,-260)
    assert trial["u_display_bridge"].input_ports["accept"][0] == Vec3(76,23,-8)
    assert (gpu.output_ports["word"][1].x,bridge.input_ports["accept"][0].x) == (22,34)
    assert all(trial[n].bounds.size == old.bounds.size for n,old in original.items())


def test_shared_processor_bus_offers_one_more_whole_row_alignment():
    from shamaos.compact_placement import video_trials
    boxes = {"u_cpu":(-600,599,-500,-200), "u_gpu":(-300,299,-900,-600),
             "u_display_bridge":(-10,100,-150,-1), "u_flash":(120,360,-160,-1),
             "u_call_stack":(-125,-30,-125,-12), "u_data_stack":(-125,-30,-125,-12)}
    ordinary = [(("u_cpu",200),(None,60))] + [
        (("u_gpu",x),("u_display_bridge",x-10)) for x in (27,29,31)]
    shared = [(("u_cpu",x),("u_gpu",x),("u_flash",x+135)) for x in range(42)]
    moves = dict(video_trials(boxes,iter(ordinary+shared)))
    assert moves.keys() == {"video","bus"}
    assert dict(video_trials(boxes,reversed(ordinary+shared))) == moves
    for name in ("u_display_bridge","u_flash","u_call_stack","u_data_stack"):
        assert moves["video"][name]-moves["bus"][name] == 128
        assert moves["bus"][name] == moves["bus"]["u_display_bridge"]
        assert moves["bus"][name]+boxes[name][0] >= boxes["u_cpu"][0]
    assert moves["video"]["u_gpu"] == moves["bus"]["u_gpu"]
    assert [label for label,_ in video_trials(boxes,ordinary)] == ["video"]
    # With no sideways room both candidates hit the same board edge.
    limited = dict(boxes,u_flash=(105,599,-160,-1))
    assert len(list(video_trials(limited,ordinary+shared))) == 1


def test_queue_slide_keeps_all_banks_over_the_same_clear_strip():
    from shamaos.compact_placement import _queue_slide, video_trials
    from shamaos.system_build import PRIVATE_BANKS

    banks = PRIVATE_BANKS["u_gpu"]
    boxes = {"u_cpu":(-1000,1000,-500,-200), "u_gpu":(-500,500,-2000,-1400),
             "u_display_bridge":(-10,100,-150,-1), "u_flash":(120,360,-160,-1),
             "u_vram":(-400,400,-880,-600), "u_clock_control":(-620,800,-1000,-520)}
    for i,bank in enumerate(banks):
        first = -100 + (i//2)*84
        boxes[bank] = (first,first+79,-1280,-900)
    links = [(("u_cpu",200),(None,60)), (("u_gpu",20),("u_display_bridge",5))]
    links += [(("u_cpu",x),("u_gpu",x),("u_flash",x+135)) for x in range(42)]
    links += [(("u_gpu",300),(bank,-20)) for bank in banks for _ in range(32)]
    links += [((bank,0),("u_gpu",450)) for bank in banks for _ in range(32)]
    shared = (("u_gpu",200), *((n,1) for n in banks))
    links.extend([shared]*9)
    moves = dict(video_trials(boxes,links))
    assert moves.keys() == {"video","bus","local"}
    assert len({moves["local"][b] for b in banks}) == 1
    assert moves["local"][banks[0]] == 3*64
    assert moves["local"]["u_gpu"] < moves["bus"]["u_gpu"]
    assert moves["local"]["u_flash"] == moves["bus"]["u_flash"]
    assert moves == dict(video_trials(boxes,reversed(links)))
    assert not _queue_slide(boxes,[shared],{})
    assert not _queue_slide(dict(boxes,foreign=(132,152,-1130,-912)),links,{})
    assert not _queue_slide(dict(boxes,u_vram=(-400,400,-904,-620)),links,{})
    assert not _queue_slide({n:b for n,b in boxes.items() if n != banks[0]},links,{})

def test_compact_vram_controller_can_leave_the_last_queue_tier_for_the_clock_shelf():
    from types import SimpleNamespace
    from shamaos.compact_placement import _stacks, _shelf_stacks, _stack_offsets
    from shamaos.infill_placement import gpu_shelf
    from shamaos.system_build import PRIVATE_BANKS

    banks = PRIVATE_BANKS["u_gpu"]
    shapes = {**{n:(288,89,1568) for n in banks},
              "u_vram": (816,94,176), "u_clock_control": (20709,213,2314)}
    parts = {n:SimpleNamespace(bounds=Box(Vec3(0,-60,1-z),Vec3(x-1,y-61,0)),
                               top="shama_clock_control" if n=="u_clock_control" else "logic",
                               maximum_y=287) for n,(x,y,z) in shapes.items()}
    original = _stacks(tuple(parts),parts,-60,287)
    assert any("u_vram" in col.members and set(banks).intersection(col.members) for col in original)
    stacks = _shelf_stacks(original,parts)
    assert [n for col in stacks for n in col.members] == list(parts)
    assert _shelf_stacks(stacks,parts) == stacks
    assert all(len(col.members)==1 for col in stacks if "u_vram" in col.members)
    offsets = _stack_offsets(stacks,parts,2,-96,95,-60,1)
    boxes = {n:Box(part.bounds.min.offset(v.x,v.y,v.z),part.bounds.max.offset(v.x,v.y,v.z))
             for n,part in parts.items() for v in [offsets[n]]}
    assert all(not a.intersects(b) for a,b in combinations(boxes.values(),2))
    owner = {n:i for i,col in enumerate(stacks) for n in col.members}
    columns, heights = [], []
    for col in stacks:
        body = [boxes[n] for n in col.members]
        columns.append((min(b.min.x for b in body),max(b.max.x for b in body),
                        min(b.min.z for b in body),max(12,6*len(body)+3)))
        heights.append((-60,max(b.max.y for b in body),287))
    shelf = Box(Vec3(240,-60,-2313),Vec3(6127,1,-1362))
    moves = gpu_shelf(columns,heights,0,shelf,owner,extend=True)
    assert moves and set(moves) == {owner[n] for n in (*banks,"u_vram")}
    for n in banks:
        i = owner[n]
        assert moves[i].z+columns[i][3] <= columns[owner["u_vram"]][2]+moves[owner["u_vram"]].z
        assert heights[i][1]+moves[i].y <= 287
    assert gpu_shelf(columns,heights,0,shelf,dict(owner,unrelated=owner[banks[0]]),extend=True) is None
