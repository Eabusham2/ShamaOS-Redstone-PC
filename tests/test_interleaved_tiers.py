from itertools import combinations
from random import Random

from shamaos.hardware.tier_packing import interleave
from shamaos.hardware.logic_compaction import _positions, _score
from shamaos.model import Vec3


def layouts(points, sizes, nets=()):
    return interleave(points, sizes, nets, side_gap=4, tier_gap=2, rise_offset=4)


def test_alternating_wide_logic_does_not_reserve_empty_columns():
    sizes = {i: Vec3(x, 16, 20) for i,x in enumerate((40,10,10,40))}
    base = _positions((((0,1),(2,3)),), sizes, 0, 48)
    assert max(p.x+sizes[i].x for i,p in base.items()) == 84
    placed = dict(layouts(base,sizes))["nested"]
    assert max(p.x+sizes[i].x for i,p in placed.items()) == 54
    assert placed[2] == Vec3(44,0,0) and placed[3] == Vec3(14,18,0)


def test_contacts_use_the_closest_available_pins_after_rising():
    sizes = {i: Vec3(x, 20, 8) for i,x in enumerate((50,10,16,15))}
    points = _positions((((0,1),(2,3)),), sizes, 0, 46)
    nets = [[(0,22,14),(1,1,14)], [(3,6,15),(2,9,10)]]
    layouts_by_name = dict(layouts(points,sizes,nets))
    nested = layouts_by_name["nested"]
    aligned = layouts_by_name["nested-pins"]
    assert _score(aligned,sizes,nets,rise_offset=4) < _score(nested,sizes,nets,rise_offset=4)
    assert aligned[1].x > nested[1].x


def test_mixed_stack_contacts_keep_all_three_clearances():
    rng = Random(77345)
    checked = 0
    for _ in range(100):
        sizes = {i:Vec3(rng.randrange(8,75),rng.randrange(5,20),rng.randrange(5,90)) for i in range(8)}
        base = _positions((((0,1),(2,3),(4,5)), ((6,), (7,))), sizes, 16, 64)
        nets = [[(j,0,2) for j in range(8)], [(0,0,0),(5,4,3)], [(6,2,1),(4,2,3)]]
        for _, positions in layouts(base, sizes, nets):
            checked += 1
            assert set(positions) == set(base)
            assert all(base[k].y == p.y and base[k].z == p.z for k,p in positions.items())
            assert max(p.x+sizes[k].x for k,p in positions.items()) <= max(
                p.x+sizes[k].x for k,p in base.items())
            for a,b in combinations(positions,2):
                p,q = positions[a], positions[b]
                u,v = sizes[a], sizes[b]
                assert (p.x+u.x+4 <= q.x or q.x+v.x+4 <= p.x or
                        p.y+u.y+2 <= q.y or q.y+v.y+2 <= p.y or
                        p.z+u.z+4 <= q.z or q.z+v.z+4 <= p.z)
    assert checked > 100
