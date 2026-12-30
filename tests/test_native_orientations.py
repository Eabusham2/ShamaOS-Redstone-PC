"""Physical pin choice, exact routed lengths and handed redstone gates."""
from dataclasses import replace
from itertools import product
import pytest

from shamaos import bounded_checkpoint as checkpoint
from shamaos.hardware.logic import oriented_template, template_for
from shamaos.hardware.face_layout import orient_row
from shamaos.hardware.partition_placement import _literal_states
from shamaos.hardware.route_timing import iter_route_delays
from shamaos.model import Vec3
from shamaos.synthesis import PhysicalNetlist, RoutedNet, Endpoint
from test_inner_gate_placement import OPTIONS
from test_leaf_density import _literal_paths
from test_logic_cells import BoundedRedstone
from test_low_profile_wiring import _routed
from test_mchprs_runtime import run_case
from test_partition_density import _read


CASES = (("NAND","MBA",lambda a,b: not(a and b)),
         ("AO22","MBADC",lambda a,b,c,d: (a and b) or (c and d)),
         ("MUX","MABS",lambda a,b,s: b if s else a),
         ("XOR","MBA",lambda a,b: a != b),
         ("OR3_INV1","MACB",lambda a,b,c: not a or b or c))


@pytest.mark.parametrize("name,pose,op", CASES)
def test_turns_preserve_function_and_direction(name, pose, op):
    for rotation in range(4):
        cell = oriented_template(name, True, True, True, pose, rotation)
        blocks = list(cell.emitter(Vec3(0,0,0), name))
        model = BoundedRedstone(blocks)
        keys = sorted(cell.pins.keys()-{"Y"})
        for vector in product((False,True), repeat=len(keys)):
            for key, bit in zip(keys, vector, strict=True):
                model.set_pin(cell.pins[key], bit)
            model.advance(14)
            assert bool(model.level(cell.pins["Y"])) == op(*vector)
            for key, bit in zip(keys, vector, strict=True):
                assert bool(model.level(cell.pins[key])) == bit


@pytest.mark.parametrize("name,pose,op", CASES)
def test_native_mirror(name, pose, op):
    cell = oriented_template(name, True, True, True, pose)
    pins = {k: v.offset(48, 48, 48) for k,v in cell.pins.items()}
    out = pins.pop("Y")
    steps = [{"drive":dict(zip(sorted(pins), vector, strict=True)), "ticks":20,
              "expect":{"result":op(*vector)}} for vector in product((False,True), repeat=len(pins))]
    run_case(cell.emitter(Vec3(48,48,48), name), pins, {"result":out}, steps)


@pytest.mark.parametrize("name,pose", [("MUX","MSBA"),("ANDNOT","MBA"),("OR3_INV1","MCBA"),
                                      ("AO22","MACBD"),("DFF","MCDQ"),("NAND","FAA"),("OR","RAB")])
def test_untrusted_permutations_are_rejected(name, pose):
    with pytest.raises(ValueError):
        oriented_template(name, True, True, True, pose)


def test_orientation_changes_physical_pins_and_literal_ties_together():
    # Data flows right to left. Both gates must face the same direction,
    # and the constant attached to A must move to its exact new location.
    left, right = Vec3(0, 0, 0), Vec3(32, 0, 0)
    gate = template_for("ANDNOT", narrow=True, packed=True)
    src = Endpoint("right","Y",gate.pins["Y"].offset(32), True)
    dest = Endpoint("left","A",gate.pins["A"], False)
    net = RoutedNet(5, src, (dest,), 0)
    data = PhysicalNetlist("pair",left,{"left":left,"right":right},
        {"left":"ANDNOT","right":"ANDNOT"}, {}, {}, (net,),
        (gate.pins["A"].offset(32),), narrow_gates=True, packed_cells=True)
    trial = orient_row(data, ["left","right"], gap=1)
    assert trial.cell_poses == {"left":"MAB", "right":"MAB"}
    assert trial.nets[0].source.pos == right.offset(dy=1)
    assert trial.constant_high == (right.offset(gate.width-1,1),)
    assert trial.nets[0].sinks[0].pos == left.offset(gate.width-1,1)
    assert orient_row(data, ["left","right"], gap=1, clock_bits={5}) is data
    checkpoint.checked_dataclass(trial, PhysicalNetlist)
    with pytest.raises(ValueError):
        checkpoint.checked_dataclass(replace(trial,cell_poses={"right":"MBA"}),PhysicalNetlist)


def chain(tmp_path, kind="NAND", n=8):
    cells = {f"op{i}":{"type":kind, "connections":{
        "A":[i+2], "B":[99+i if i else n+2], "Y":[100+i]}} for i in range(n)}
    return _read(tmp_path, cells, {"in":{"direction":"input","bits":list(range(2,n+3))},
                                   "out":{"direction":"output","bits":[99+n]}})


def test_chain_eliminates_crossover_wiring_and_all_pins_are_reachable(tmp_path):
    graph = chain(tmp_path)
    old, chunks = _routed(graph, **OPTIONS)
    new, compact = _routed(graph, native=True, **OPTIONS)
    assert old.plan == new.plan
    assert compact < chunks and new.placed.unique_blocks < old.placed.unique_blocks
    assert _literal_paths(new.placed)[0] == compact
    timings = [list(iter_route_delays(c.plan, c.placed)) for c in (old, new)]
    assert len(timings[0]) == len(timings[1])
    assert max(d.ticks for d in timings[1]) < max(d.ticks for d in timings[0])
    assert new.placed.packing["oriented_cells"] == 7
    assert len(_literal_states(new.placed.iter_placements())) == new.placed.unique_blocks


def test_complete_chain_with_south_drivers_in_real_engine(tmp_path):
    new, _ = _routed(chain(tmp_path), native=True, **OPTIONS)
    new = new.translated(Vec3(32, 90, 70))
    inputs = {f"b{i}": point for i,point in enumerate(new.input_ports["in"])}
    steps = []
    for bits in [0, 511, *(511 ^ (1 << i) for i in range(9)), 0x152, 0x101, 0x13c]:
        v = [bool((bits>>i)&1) for i in range(9)]
        value = v[-1]
        for a in v[:-1]:
            value = not (a and value)
        steps.append(dict(drive=dict(zip(inputs,v,strict=True)), ticks=80, expect={"result": value}))
    run_case(new.iter_placements(), inputs, {"result":new.output_ports["out"][0]}, steps)
