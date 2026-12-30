"""Reproduce the rejected first controller turn without generating any memory."""
from dataclasses import replace
from pathlib import Path

import pytest

from shamaos.cli import _planning_geometry
from shamaos.generator import load_config, geometry_from_config, build_plan
from shamaos.hardware.controls import control_route_access, control_ports
from shamaos.hardware.device_columns import _reach
from shamaos.hardware.external_router import _VolumeIndex
from shamaos.hardware.routing import _build_stair_points
from shamaos.layout import default_origins, memory_specs, vram_spec

ROOT = Path(__file__).resolve().parents[1]


def _profile(branches):
    cfg = load_config(ROOT/"configs/default.toml")
    if branches is not None:
        cfg["memory"].update(staggered=bool(branches),decoder_branches=branches or 1)
    assert _planning_geometry(cfg) == "balanced"
    build_plan(cfg)
    return geometry_from_config(cfg)


@pytest.mark.parametrize("branches", [None,0,1,16,32])
def test_control_risers_clear_all_physical_banks_at_full_capacity(branches):
    g = _profile(branches)
    origins = default_origins(g)
    assert (g.memory_staggered,g.memory_decoder_branches) == (branches!=0,branches or 1)
    boxes = [b for n,bank in zip(("cache","ram","flash","vram"),
                                  (*memory_specs(g),vram_spec(g)),strict=True)
             for b in bank.collision_bounds(getattr(origins,n))]
    volume = _VolumeIndex(boxes)
    for p,facing in control_route_access(origins.input).items():
        if facing not in (("east",),("west",)):
            continue
        start = replace(p,x=1395 if facing==("east",) else -200)
        stop = replace(start,y=311,z=p.z-_reach(p.y))
        path = _build_stair_points(start,stop,axis="z")
        assert not any(volume.blocking(q,own=None,endpoint=p) for q in path)
    if branches==0:
        return
    # The old approach fit the elevated wall but left a controller step
    # one block above the outer VRAM tier, inside its electrical halo.
    first = control_ports(origins.input).controller[0]
    bad = _VolumeIndex([replace(b,min=b.min.offset(dz=12),max=b.max.offset(dz=12)) for b in boxes])
    start = replace(first,x=1395)
    path = _build_stair_points(start,replace(start,y=311,z=first.z-_reach(first.y)),axis="z")
    assert any(bad.blocking(q,own=None,endpoint=first) for q in path)


def test_reference_and_balanced_plan_keep_the_operator_in_the_same_place():
    cfg = load_config(ROOT/"configs/default.toml")
    _planning_geometry(cfg,"reference")
    before = geometry_from_config(cfg)
    after = _profile(None)
    a,b = map(default_origins,(before,after))
    assert not before.memory_staggered and after.memory_staggered
    assert (a.display,a.input)==(b.display,b.input)
    assert all(getattr(before,k)==getattr(after,k) for k in
               ("cache_bytes","vram_bytes","ram_bytes","flash_bytes","minimum_build_y"))
