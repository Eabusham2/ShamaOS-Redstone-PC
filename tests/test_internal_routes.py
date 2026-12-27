"""Measure internal signal paths in the emitted block geometry."""
from dataclasses import replace
from itertools import chain

import pytest

from shamaos.bounded_checkpoint import checked_dataclass
from shamaos.hardware import partition_placement as placement
from shamaos.hardware.external_router import _nearby_wire_points
from shamaos.hardware.internal_routes import pack_bank
from shamaos.hardware.local_router import LocalTile,plan_bounded_domains
from shamaos.hardware.memory import SUPPORT
from shamaos.hardware.route_timing import delay_reader
from shamaos.hardware.track_compaction import compact_data_branches
from shamaos.model import Vec3
from shamaos.placement_footprint import ChunkFootprint
from test_fabric_routes import _literal_ticks
from test_local_router import _prefix_domains


def _domains():
    domains,_,_,access = _prefix_domains((0,0))
    return plan_bounded_domains(domains,branch_y=-36,trunk_y=-32,
        obstacles=(p for d in domains for p in d._iter_local_placements("test")),
        access=access,compact_prefixes=True)


@pytest.mark.parametrize("move",[Vec3(0,0,0),Vec3(-53,52,461)])
def test_clock_and_boundary_columns_survive_compaction_and_replay(move):
    before = _domains()
    held = {before[1].physical.nets[0].bit, before[-1].physical.nets[0].bit}
    after = pack_bank(before,held)
    assert after is not before
    assert pack_bank(after,held) is after
    assert not any(t.row_offsets for t in before)
    moved = [placement.translate_tile(t,move) for t in after]
    old = placement._literal_states(chain.from_iterable(t.iter_placements() for t in before))
    states = placement._literal_states(chain.from_iterable(t.iter_placements() for t in moved))
    assert len(states)<len(old)
    owners = {}
    projection = ChunkFootprint()
    for base,t in zip(before,moved,strict=True):
        assert t.escapes.keys()=={p.offset(move.x,move.y,move.z) for p in base.escapes}
        checked_dataclass(t,LocalTile)
        projection.add_tile(t)
        assert placement._leaf_literal_summary(t)[1]==len(placement._literal_states(t.iter_placements()))
        for block in t.iter_routes():
            if block.block != SUPPORT:
                assert owners.setdefault(block.pos,block.component)==block.component
        for original,net in zip(base.physical.nets,t.physical.nets,strict=True):
            if net.bit in held:
                assert t.track_z(net.bit)==base.track_z(net.bit)+move.z
            for first,last in zip(delay_reader(base)(original),delay_reader(t)(net),strict=True):
                assert _literal_ticks(states,last.source.pos,last.sink.pos)==last.ticks<=first.ticks
    assert len({(p.x//16,p.z//16) for p in states})==projection.report()["occupied_horizontal_chunks"]
    for p,driver in owners.items():
        if "up" in dict(states[p].properties).values():
            assert p.offset(dy=1) not in states
        assert all(owners.get(q,driver)==driver for q in _nearby_wire_points(p))
    with pytest.raises(ValueError,match="four-block"):
        compact_data_branches(moved,held,set())


def test_limits_and_validation_for_adjusted_rows():
    group = _domains()
    top = max(t.track_z(b) for t in group for b in t.tracks)
    trial = pack_bank(group,(),maximum_z=top)
    assert all(t.track_z(b)<=top for t in trial for b in t.tracks)
    assert pack_bank(group,{b for t in group for b in t.tracks}) is group
    first = group[0]
    del first.row_offsets
    checked_dataclass(first,LocalTile)
    assert first.row_offsets=={}
    with pytest.raises(ValueError, match="row adjustments"):
        checked_dataclass(replace(first,row_offsets={-99:8}),LocalTile)
