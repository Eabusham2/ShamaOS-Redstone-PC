"""Verify compact row placement in block coordinates before invoking the shell router."""
from itertools import combinations

import pytest

from shamaos.band_placement import band_offsets
from shamaos.cluster_placement import pack_columns, tighten_columns
from shamaos.compact_placement import SIDE_GAP
from shamaos.fold_placement import _distance


@pytest.mark.parametrize("x,z", [(0,0), (-1703,91), (9,-87)])
def test_repacking_preserves_all_stack_clearances_and_improves_all_three_costs(x, z):
    columns = [(34,348,-130,24), (353,553,-77,16), (558,833,-147,14), (838,877,-49,16),
               (882,1218,-61,25), (1223,1543,-37,24), (1548,1758,-173,26), (1763,2048,-85,29)]
    columns = [(a+x,b+x,t+z,g) for a,b,t,g in columns]
    gate = (x-12, x+11, z-23)
    spans = []
    for i,j,count in ((0,-1,3),(1,-1,6),(2,1,3),(3,1,9),(4,1,9),(5,-1,1),(6,1,10),
                      (7,5,6),(1,6,8),(-1,3,1),(7,1,2),(7,0,6),(3,2,5)):
        ends = []
        for key in (i,j):
            a,b = (gate if key == -1 else columns[key])[:2]
            p = (a+b)//2
            ends.append((key,p,p,z,z,1))
        spans.extend([tuple(ends)]*count)
    stacked = pack_columns(columns, gate, z, spans)
    before = tighten_columns(columns, gate, z, spans, stacked)
    after = band_offsets(columns, gate, z, spans, before)
    assert after and after[-1] == (0,0)
    assert after == band_offsets(columns, gate, z, spans[::-1], before)

    def check(moves):
        rectangles = [(*gate,z,0)]
        for (a,b,t,g), (dx,dz) in zip(columns,moves[:-1],strict=True):
            assert dz <= 0
            rectangles.append((a+dx, b+dx, t+dz, z+dz, g))
        for (a,b,t,u,g),(c,d,v,w,h) in combinations(rectangles,2):
            assert b+SIDE_GAP < c or d+SIDE_GAP < a or u+g <= v or w+h <= t
        return (max(r[1] for r in rectangles) - min(r[0] for r in rectangles) + 1,
                z - min(r[2] for r in rectangles) + 1, _distance(spans,moves))

    assert all(a < b for a,b in zip(check(after), check(before), strict=True))


def test_no_candidate_can_expand_the_area_of_a_tight_row():
    cols = [(-15,-15,0,12), (-10,-10,0,12), (-5,-5,0,12)]
    gate = (0,0,0)
    spans = [((0,-15,-15,0,0,1), (1,-10,-10,0,0,1), (-1,0,0,0,0,1))]
    assert band_offsets(cols, gate, 0, spans, [(0,0)]*4) is None
    assert band_offsets(cols, gate, 0, [], [(0,0)]*4) is None
