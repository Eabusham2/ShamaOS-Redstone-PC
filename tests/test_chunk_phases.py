"""Projection masks count all 256 sub-chunk placements including negative coordinates."""
from random import Random

from shamaos.chunk_phases import Phases, best_offset
from shamaos.model import Box, Vec3
from shamaos.placement_footprint import ChunkFootprint


def test_all_chunk_phases_match_literal_geometry_with_crossing_wires_and_overlaps():
    rng = Random(40219)
    p = Phases()
    points = set()
    for _ in range(30):
        x,z = rng.randrange(-168,120),rng.randrange(-109,94)
        a,b = x+rng.randrange(-90,40),z+rng.randrange(-20,75)
        p.horizontal(z,a,x)
        p.vertical(x,z,b)
        p.point(x,z)
        points.update((t,z) for t in range(min(x,a),max(x,a)+1))
        points.update((x,t) for t in range(min(z,b),max(z,b)+1))
    xs,zs = zip(*points)
    bounds = Box(Vec3(min(xs),0,min(zs)), Vec3(max(xs),0,max(zs)))
    result = p.summary(bounds)
    assert len(result)==256
    for k,(used,w,d) in enumerate(result):
        dx,dz = k%16,k//16
        shift = Vec3(dx,0,dz)
        trial = ChunkFootprint()
        for x,z in points:
            trial.point(x+dx,z+dz)
        assert trial.regions == p.footprint(shift).regions
        report = trial.report()
        assert (used,w,d)==(report["occupied_horizontal_chunks"],report["chunk_width"],report["chunk_depth"])
        moved = best_offset(result,relative_to=shift)
        new = result[((dz+moved.z)%16)*16 + ((dx+moved.x)%16)]
        assert all(b<=a for a,b in zip((used,w,d),new,strict=True))
        assert new[0] == min(n for n,x,z in result if x<=w and z<=d)
