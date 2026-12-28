"""Gate behavior, pin conservation and cost on small directed paths."""
from itertools import product
import json

import pytest

from shamaos.hardware import logic
from shamaos.hardware.partition_planner import Graph
from shamaos.hardware.partition_placement import _literal_states, PlacementError
from shamaos.hardware.register_timing import _GATE, analyze_register_timing
from shamaos.hardware.route_timing import iter_route_delays
from shamaos.model import Vec3
from test_logic_cells import BoundedRedstone
from test_low_profile_wiring import _routed


def test_old_archives_cannot_switch_to_the_new_cell_pins():
    from shamaos.bounded_checkpoint import checked_dataclass
    from shamaos.synthesis import PhysicalNetlist
    origin = Vec3(0,0,0)
    physical = PhysicalNetlist("legacy",origin,{"gate":origin},{"gate":"AND"},{},{},(),())
    del physical.narrow_gates  # No field in historical archived instances.
    del physical.narrow_registers
    del physical.narrow_drivers
    del physical.packed_cells
    del physical.folded_gates
    del physical.folded_registers
    checked_dataclass(physical,PhysicalNetlist)
    assert physical.cell_template("gate").pins["Y"].x == 21
    assert list(physical._iter_local_placements("test")) == list(logic.emit_and(origin,"test:gate"))
    physical.narrow_gates = "YES"
    with pytest.raises(ValueError,match="layout selection"):
        checked_dataclass(physical, PhysicalNetlist)


@pytest.mark.parametrize("name", ("NAND", "AND", "NOR","CLOCK_OR"))
@pytest.mark.parametrize("packed",[False,True])
def test_narrow_cells_keep_delays_and_isolate_all_inputs(name,packed):
    original = logic.template_for(name)
    narrow = logic.template_for(name, narrow=True,packed=packed)
    origin = Vec3(0, 0, 0)
    assert original.width > narrow.width == (5 if packed else 9)
    assert set(original.pins) == set(narrow.pins)
    assert len(list(narrow.emitter(origin,"n"))) < len(list(original.emitter(origin,"o")))
    for first in product((0,1),repeat=2):
        for second in product((0,1),repeat=2):
            traces = []
            for template in (original, narrow):
                model = BoundedRedstone(template.emitter(origin, "logic"))
                a,b,y = [template.pins[p] for p in ("A","B","Y")]
                model.set_pin(a, first[0])
                model.set_pin(b, first[1])
                model.advance(8)
                model.set_pin(a, second[0])
                model.set_pin(b, second[1])
                trace = model.advance(8)
                assert all(bool(row[a.x,a.y,a.z]) == bool(second[0]) and
                           bool(row[b.x,b.y,b.z]) == bool(second[1]) for row in trace)
                traces.append([bool(row[y.x,y.y,y.z]) for row in trace])
            assert traces[0] == traces[1]
            truth = {"NAND": lambda a,b:not(a and b), "AND": lambda a,b:a and b, "NOR":lambda a,b:not(a or b),
                     "CLOCK_OR":lambda a,b: a or b}
            assert traces[1] == [truth[name](*first)]*(_GATE[name]-1) + [truth[name](*second)]*(9-_GATE[name])


def _chain(tmp_path, stages, kind):
    # A launch flop, two independent input lines and a result flop.
    cells = {"launch":dict(type="DFF", connections=dict(D=[3], C=[2], Q=[6]))}
    for i in range(stages):
        name = ("NOR","NAND","AND")[i%3] if kind=="mixed" else kind
        cells[f"g{i:02}"] = dict(type=name, connections=dict(A=[6+i], B=[4+i%2], Y=[7+i]))
    cells["result"] = dict(type="DFF", connections=dict(D=[stages+6], C=[2], Q=[stages+7]))
    module = {"ports": dict(clk=dict(direction="input",bits=[2]), d=dict(direction="input",bits=[3]),
                            mask=dict(direction="input",bits=[4,5]), q=dict(direction="output",bits=[stages+7])),
              "cells":cells}
    source = tmp_path/"chain.json"
    source.write_text(json.dumps({"modules":{"chain":module}}))
    return Graph.read(source, "chain")


@pytest.mark.parametrize("kind", ("mixed","AND","NAND","NOR"))
def test_complete_timed_chain_uses_smaller_real_cell_geometry(tmp_path, monkeypatch, kind):
    graph = _chain(tmp_path, 18, kind)
    with monkeypatch.context() as compare:
        compare.setattr(logic, "NARROW_TEMPLATES", {})
        original, before = _routed(graph,low=True,budget=64)
        old_timing = analyze_register_timing(original.plan, original.placed)
    part, after = _routed(graph,low=True,budget=64)
    timing = analyze_register_timing(part.plan, part.placed)
    assert part.plan == original.plan
    assert timing["registers"] == old_timing["registers"] == 2
    assert timing["complete"] and timing["hold_ok"]
    assert timing["minimum_period_ticks"] <= old_timing["minimum_period_ticks"]
    assert part.placed.unique_blocks < original.placed.unique_blocks
    assert after < before
    assert len(_literal_states(part.placed.iter_placements())) == part.placed.unique_blocks
    assert len(list(iter_route_delays(part.plan,part.placed))) == part.plan["summary"]["original_sink_uses"]
    print(kind, "blocks", original.placed.unique_blocks, part.placed.unique_blocks, "chunks",before, after,
          "required ticks",old_timing["minimum_period_ticks"],timing["minimum_period_ticks"])
    leaf = next(t for t in part.placed.all_modules().values() if t.physical.cell_types)
    assert leaf.physical.narrow_gates
    counts = part.native_cell_counts()
    assert counts["narrow_binary_gates"] == 18
    assert counts["narrow_registers"] == 2
    physical = leaf.physical
    cells = [p for k,v in physical.cell_origins.items() for p in physical.cell_template(k).emitter(v,k)]
    assert counts["literal_cell_placements"] == len(cells)
    assert counts["literal_unique_cell_blocks"] == len({p.pos for p in cells})
    leaf.physical.narrow_gates = False
    with pytest.raises((PlacementError,ValueError)):
        part.audit()


@pytest.mark.parametrize("packed,folded,width", [(False,False,9),(True,False,6),(True,True,5)])
def test_register_storage_and_delay_on_both_edges_with_live_neighbors(packed,folded,width):
    wide = logic.template_for("DFF")
    tight = logic.template_for("$_DFF_P_",narrow=True,packed=packed,folded=folded)
    assert tight.width==width and tight.depth==9 and tight.edge_triggered
    assert (tight.setup_ticks,tight.hold_ticks,tight.minimum_clock_half_period)==(8,2,12)
    stride = tight.width + (1 if folded else 2)
    offsets = (0,stride,2*stride)
    compact = BoundedRedstone(p for x in offsets for p in tight.emitter(Vec3(x,0,0),"tight"))
    standard = BoundedRedstone(wide.emitter(Vec3(0,0,0),"standard"))
    d,c,q = (tight.pins[pin] for pin in ("D","C","Q"))
    expected = 0
    def step(data,clock,ticks,neighbors):
        for dx,adjacent in zip(offsets,(neighbors,data,1-neighbors),strict=True):
            compact.set_pin(d.offset(dx=dx),adjacent)
            compact.set_pin(c.offset(dx=dx),clock if dx==stride else 1-clock)
        standard.set_pin(wide.pins["D"],data)
        standard.set_pin(wide.pins["C"],clock)
        def wave(model,p):
            return [int(bool(row[p.x,p.y,p.z])) for row in model.advance(ticks)]
        narrow_trace = wave(compact,q.offset(dx=stride))
        assert narrow_trace==wave(standard,wide.pins["Q"])
        return narrow_trace
    step(0,0,24,0)
    for i,data in enumerate((1,0,0,1,1,0,1,0)):
        assert step(data,0,8,i%2) == [expected]*8
        edge = step(data,1,2,i%2) + step(1-data,1,10,1-i%2)
        assert edge == [expected]*6+[data]*6
        expected = data
        assert step(data,0,12,1-i%2) == [data]*12


def test_write_guard_blocks_cold_and_uses_both_actual_drive_repeaters():
    from test_input_latch_bank import _trace
    initial = [(0,0,12)]
    changes = [(a,b,7) for a,b in ((1,1),(1,0),(0,0),(1,0),(1,1),(0,1),(0,0))]
    results = []
    for narrow,packed in ((False,False),(True,False),(True,True)):
        cell = logic.template_for("WRITE_GUARD",narrow=narrow,packed=packed)
        states = _literal_states(cell.emitter(Vec3(0,0,0),"guard"))
        pins = tuple(cell.pins[k] for k in ("A","B","Y"))
        trace = _trace(states,pins,initial+changes)
        assert not any(trace[0])
        before = False
        for segment,(a,b,n) in zip(trace[1:],changes,strict=True):
            after = bool(a and not b)
            assert segment==[before]*2+[after]*(n-2)
            before = after
        results.append((len(states),trace))
    assert results[2][0] < results[1][0] < results[0][0]
    assert results[0][1]==results[1][1]==results[2][1]


@pytest.mark.parametrize("kind",sorted(logic.PACKED_TEMPLATES))
def test_packed_template_is_inside_its_advertised_outline(kind):
    from shamaos.hardware.memory import DUST
    from shamaos.resource_accounting import native_cell_inventory
    t = logic.template_for(kind,narrow=True,packed=True)
    base = logic.template_for(kind,narrow=True)
    origin = Vec3(-129,-60,43)
    blocks = list(t.emitter(origin,"example"))
    states = _literal_states(iter(blocks))
    assert t.width < base.width and t.pins.keys() == base.pins.keys()
    assert all(origin.x<=p.x<origin.x+t.width and origin.z-t.depth<p.z<=origin.z for p in states)
    for pin in t.pins.values():
        point = origin.offset(pin.x,pin.y,pin.z)
        assert states[point] == DUST
    counts = native_cell_inventory({(kind,True,True):1})
    assert len(blocks)==counts["literal_cell_placements"]
    assert len(states)==counts["literal_unique_cell_blocks"]
