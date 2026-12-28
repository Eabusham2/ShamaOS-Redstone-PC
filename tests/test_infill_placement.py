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
