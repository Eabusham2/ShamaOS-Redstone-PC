"""Pin-weighted stack packing before the full, timing-qualified router."""
from itertools import combinations

import pytest

from shamaos.cluster_placement import pack_columns
from shamaos.fold_placement import _distance


@pytest.mark.parametrize("x,z", [(0, 0), (-1403, 61), (256, -1234)])
def test_packing_keeps_broadcast_pins_and_clearance_at_nonzero_origins(x, z):
    columns = [
        (-1100, -721, -72, 15), (-715, -611, -30, 12), (-605, -100, -290, 25),
        (100, 390, -85, 12), (400, 610, -62, 12), (620, 620, -36, 12),
    ]
    columns = [(a+x, b+x, top+z, escape) for a,b,top,escape in columns]
    gate = x-18, x+17, z-36
    spans = []
    for i,(lo,hi,_,_) in enumerate(columns):
        for pin in (lo,(lo+hi)//2,hi):
            spans.append(((i,pin,pin,z,z,1),(-1,x+3,x+3,z+16,z+16,1)))
    spans.append(((0,x-877,x-851,z-20,2*z-25,2), (3,x+105,x+105,z,z,1),
                  (4,x+407,x+409,z-3,2*z-5,2)))
    shifts = pack_columns(columns, gate, z, spans)
    assert shifts and len(shifts) == len(columns)+1 and shifts[-1] == (0, 0)
    assert shifts == pack_columns(columns, gate, z, spans[::-1])
    rects = [(*gate,z,0)]
    for (a,b,top,escape),(dx,dz) in zip(columns,shifts[:-1],strict=True):
        assert dz <= 0
        rects.append((a+dx,b+dx,top+dz,z+dz,escape))
    for (a,b,c,d,e),(p,q,r,s,t) in combinations(rects,2):
        assert b+4 < p or q+4 < a or d+e <= r or s+t <= c
    assert _distance(spans,shifts) < _distance(spans,[(0,0)]*len(shifts)) // 2
    assert len({row[3] for row in rects}) >= 3
    assert max(row[1] for row in rects)-min(row[0] for row in rects) < 1000


def test_packing_cannot_expand_a_previously_tight_row():
    assert pack_columns([], (0,0,0), 0, ()) is None
    columns = [(-6,-5,0,12),(5,6,0,12)]
    assert pack_columns(columns, (0,0,0), 0, ()) is None
