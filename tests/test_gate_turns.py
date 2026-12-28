"""Signal strength, isolation and exact replay of tightly routed gate rows."""
from dataclasses import replace

import pytest

from shamaos.bounded_checkpoint import checked_dataclass
from shamaos.hardware import external_router as routes, partition_placement as placement
from shamaos.hardware.leaf_summary import leaf_summary
from shamaos.hardware.memory import DUST, SUPPORT
from shamaos.hardware.packed_parent_union import _AxisWire, _endpoint_inventory
from shamaos.model import Placement, Vec3
from test_logic_cells import BoundedRedstone


def _expanded(operations):
    for op in operations:
        if not isinstance(op, _AxisWire):
            yield op
            continue
        emit = {"x":routes._wire_x, "z":routes._wire_z}[op.axis]
        yield from emit(op.start, op.end, signal_forward=op.signal_forward, component=op.component,
                        include_start=op.include_start, include_end=op.include_end)


@pytest.mark.parametrize("source", [True, False])
@pytest.mark.parametrize("dx,rise,run", [(2,2,6), (3,5,9), (-5,3,12), (13,4,18), (-36,5,45)])
def test_rising_gate_turn_preserves_strength_direction_and_literal_replay(source, dx, rise, run):
    pin = Vec3(29,-59,-33)
    args = pin, pin.z+run, pin.x+dx, pin.y+rise+4, pin.z-14
    branch = Vec3(args[2], args[3], args[4])
    parts = dict(component="probe", source=source, early_rise=True)
    blocks = list(routes._endpoint_path(*args, **parts))
    assert blocks == list(_expanded(_endpoint_inventory(*args, **parts)))
    states = placement._literal_states(iter(blocks))
    first_leg = routes._escape_points(*args[:4], early_rise=True)
    assert all(p in states and states[p] != SUPPORT for p in first_leg)
    assert all(p not in states for p in routes._climb_headroom(first_leg))
    blocks += [Placement(branch.offset(dy=-1), SUPPORT, "probe"), Placement(branch,DUST,"probe")]
    model = BoundedRedstone(blocks)
    a,b = (pin,branch) if source else (branch,pin)
    ticks = len(model.repeaters)
    assert ticks >= 3
    for level in (True,False,True):
        model.set_pin(a,level)
        trace = model.advance(ticks+1)
        assert [bool(row[b.x,b.y,b.z]) for row in trace] == [not level]*(ticks-1)+[level]*2


def test_legacy_escape_restores_flat_approach_and_rejects_inconsistent_modes():
    pin = Vec3(3,-59,20)
    old = routes._Escape(pin,26,8)
    checked_dataclass(old,routes._Escape)
    assert "early_rise" not in vars(old) and old.early_rise is False
    rising = routes._GateEscape(pin,26,8)
    checked_dataclass(rising,routes._GateEscape)
    for invalid in (replace(rising,early_rise=1), replace(rising,escape_x=1),
                    replace(rising,branch_direction=0)):
        with pytest.raises(ValueError,match="invalid rising gate"):
            checked_dataclass(invalid,routes._GateEscape)
    with pytest.raises(ValueError,match="insufficient approach"):
        routes._corner_stair(pin,pin.offset(dx=1,dy=2,dz=6))
    with pytest.raises(ValueError,match="dedicated landings"):
        routes._plan_escapes([pin],-50,close_columns=True)


def test_adjacent_gate_stairs_and_their_parent_match_their_translated_geometry(tmp_path):
    from test_dense_routes import _literal
    from test_level_exports import _masked_word
    from test_low_profile_wiring import _routed
    part,_ = _routed(_masked_word(tmp_path,16), low=True, dense=True, inline=True, budget=64,
                     domain_budget=128, port_budget=120)
    found = set()
    for tile in part.placed.all_modules().values():
        columns = sorted(e.branch_x for e in tile.escapes.values() if e.branch_direction)
        if not columns:
            continue
        assert min(b-a for a,b in zip(columns,columns[1:])) >= 2
        if any(b-a == 2 for a,b in zip(columns,columns[1:])):
            found.add("close")
        if any(e.early_rise for e in tile.escapes.values()):
            found.add("climb")
        translated = placement.translate_tile(tile,Vec3(-541,24,937))
        block_map = _literal(translated)
        assert leaf_summary(translated) == (placement._box(block_map), len(block_map))
    assert found == {"close","climb"}
