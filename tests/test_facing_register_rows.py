"""Prove the upper register gates, their real contacts and their dispatch."""
from dataclasses import replace
from itertools import product
import os
from pathlib import Path
import pickle

import pytest

from shamaos import bounded_checkpoint as checkpoint
from shamaos.hardware import register_rows
from shamaos.hardware.logic import oriented_template
from shamaos.hardware.parent_density import _clear_stairs
from shamaos.hardware.partition_planner import audit_plan, build_plan
from shamaos.hardware.register_timing import analyze_register_timing
from shamaos.model import Vec3
from shamaos.resource_accounting import native_cell_inventory
from test_dense_routes import _literal
from test_inner_gate_placement import OPTIONS
from test_level_exports import _masked_word
from test_logic_cells import BoundedRedstone
from test_low_profile_wiring import _routed
from test_mchprs_runtime import run_case


FUNCTIONS = {
    "XOR": lambda a,b:a != b, "XNOR": lambda a,b:a == b,
    "OR": lambda a,b:a or b, "NOR": lambda a,b:not (a or b),
    "AND": lambda a,b:a and b, "NAND": lambda a,b:not (a and b),
    "ANDNOT": lambda a,b:a and not b, "ORNOT": lambda a,b:a or not b,
    "MUX": lambda a,b,s:b if s else a, "NMUX": lambda a,b,s:not (b if s else a),
    "AO22": lambda a,b,c,d:(a and b) or (c and d),
    "AOI4": lambda a,b,c,d:not ((a and b) or (c and d)),
    "OAI4": lambda a,b,c,d:not ((a or b) and (c or d)),
}
MASKS = ((0,255,0),(0,255,255),(195,60,85),(129,17,128),(170,85,34),(0,0,255))


@pytest.mark.parametrize("kind",FUNCTIONS)
def test_facing_operands_keep_their_physical_function(kind):
    op = FUNCTIONS[kind]
    gate = oriented_template(kind, True, True, True, "north-register")
    blocks = list(gate.emitter(Vec3(32,32,32), "aligned"))
    inventory = native_cell_inventory({(kind,True,True,True,"north-register"):1})
    assert inventory["literal_unique_cell_blocks"] == len({p.pos for p in blocks}) == len(blocks)
    assert {p.z for p in gate.pins.values()} == {1-gate.depth}
    last = "D" if "D" in gate.pins else "B"
    assert gate.pins["Y"].x == gate.pins[last].x+2
    if last=="D":
        assert [gate.pins[k].x for k in "ABCD"]==[0,6,12,18]
    assert gate.pins["B"].x == (12 if "S" in gate.pins else 6)
    pins = {k:p.offset(32,32,32) for k,p in gate.pins.items()}
    y = pins.pop("Y")
    model = BoundedRedstone(blocks)
    steps = []
    for vector in product((False,True),repeat=len(pins)):
        drive = dict(zip(sorted(pins),vector,strict=True))
        for pin,value in drive.items():
            model.set_pin(pins[pin],value)
        model.advance(18)
        assert bool(model.level(y)) == op(*vector)
        steps.append(dict(ticks=18, drive=drive, expect={"y":op(*vector)}))
    # The interpreted harness puts its temporary driver one block south
    # of a supplied point. Feed these reversed pins from the north, so
    # toggling an input can never overwrite the gate's own repeater.
    drivers = {name:pin.offset(dz=-2) for name,pin in pins.items()}
    assert {p.offset(dz=1) for p in drivers.values()}.isdisjoint(p.pos for p in blocks)
    result = run_case(blocks, drivers, {"y":y}, steps+steps[::-1])
    assert not result["has_pending_ticks_after_scenario"]


@pytest.mark.parametrize("kind", ("AO22", "AOI4", "OAI4"))
def test_four_registered_operands_reach_the_result_in_two_edges(tmp_path, kind):
    from shamaos.hardware.partition_planner import Graph
    from shamaos.compact_data import compact_data
    from tools.measure_processor_folds import registered_example
    import json

    module, _ = compact_data(registered_example("AO22"),wide=True,compounds=True)
    module["cells"]["$node22"]["type"] = kind
    path = tmp_path / "four-input.json"
    path.write_text(json.dumps({"modules":{"probe":module}}))
    part,chunks = _routed(Graph.read(path,"probe"),native=True,**OPTIONS)
    tile, = part.placed.modules.values()
    assert tile.physical.cell_poses == {"$node22":"north-register"}
    assert chunks <= 6 and part.placed.unique_blocks <= 1024
    clock, loads = part.input_clock_loads()["clk",0]
    assert clock <= 15 and loads==5
    report = analyze_register_timing(part.plan,part.placed,period_ticks=26)
    assert all(report[k] for k in ("complete","setup_ok","hold_ok","clock_period_ok"))
    lo = part.bounds.min
    unit = part.translated(Vec3(32-lo.x,16-lo.y,32-lo.z))
    inputs = {f"{k}{i}":p for k,pins in unit.input_ports.items() for i,p in enumerate(pins)}
    steps = []
    for vector in product((False,True),repeat=4):
        steps.append(dict(ticks=60,drive={f"data{i}":v for i,v in enumerate(vector)}))
        for _ in range(2):
            steps.extend([dict(ticks=13,drive={"clk0":True}),dict(ticks=13,drive={"clk0":False})])
        steps.append(dict(ticks=60,drive={},expect={"q":FUNCTIONS[kind](*vector)}))
    result = run_case(list(unit.iter_placements()),inputs,{"q":unit.output_ports["q"][0]},
                      steps,initial_ticks=256)
    assert not result["has_pending_ticks_after_scenario"]


def test_chip_cut_keeps_full_lanes_and_all_port_and_clock_uses(tmp_path):
    graph = _masked_word(tmp_path,32)
    options = dict(cell_budget=64,boundary_budget=128,domain_budget=128,arity=4,
                   shared_prefix_budget=4096,prefix_banks=None,ports_at_root=True,
                   facade=True,port_budget=80,dense_groups=True,inline_ports=True)
    original = build_plan(graph, **options)
    current = build_plan(graph, localize=True, **options)
    assert audit_plan(graph,current)["status"] == "passed"
    before, after = original["summary"], current["summary"]
    for k in ("native_cells","clock_leaf_uses","original_port_bits","original_sink_uses",
              "original_signal_endpoints_sha256"):
        assert before[k] == after[k]
    assert sorted(len(row["cell_ids"]) for row in current["clusters"] if row["cell_ids"]) == [50,55,55]
    assert after["signal_tree_links"] == 4 < before["signal_tree_links"]
    assert all(signal["bit"] == 2 or not signal["boundary_links"] for signal in current["signals"])


@pytest.fixture(scope="module")
def paired(tmp_path_factory):
    graph = _masked_word(tmp_path_factory.mktemp("registered_mask"),8)
    return _routed(graph, native=True, **OPTIONS)


def test_tier_alignment_keeps_each_gate_and_clock_and_rejects_bad_poses(paired):
    part, _ = paired
    tile, = part.placed.modules.values()
    gates = tile.physical.cell_poses
    assert set(gates.values()) == {"north-register"} and len(gates)==8
    assert len(_literal(tile)) == part.placed.unique_blocks
    assert part.native_cell_counts()["cells"] == part.graph.cell_count
    assert part.input_clock_loads()["clk",0][1] == 32
    assert tile.tracks.keys() == tile.clock_delays.keys() == {2}
    assert part.bounds.min.y == -60 and part.bounds.max.y <= 287
    report = analyze_register_timing(part.plan, part.placed, period_ticks=26)
    assert all(report[k] for k in ("complete","setup_ok","hold_ok","clock_period_ok"))
    assert report["minimum_clock_period_ticks"] <= 26
    assert register_rows.facing_row(replace(tile.physical,constant_high=(Vec3(0,1,2),)),{2}) is None
    for kind in ("DFF","CLOCK_OR","CARRY_JOIN","WRITE_GUARD"):
        with pytest.raises(ValueError):
            oriented_template(kind,True,True,True,"north-register")


def test_reopened_geometry_keeps_literal_register_counts_and_wire_positions(paired,tmp_path):
    part, chunks = paired
    saved = tmp_path / "facing.pickle"
    saved.write_bytes(pickle.dumps(part,protocol=5))
    sealed = checkpoint.seal_partition(saved, expected_sha256=checkpoint.sha(saved),
        mapped=part.graph.source["path"], mapped_sha256=part.graph.source["container_sha256"],
        emitter_source_sha256=checkpoint.emitter_source_pins(), cache=tmp_path/"cache")
    try:
        assert sealed.native_cell_counts() == part.native_cell_counts()
        blocks = {p.pos:p.block for p in sealed.iter_placements()}
        assert blocks == {p.pos:p.block for p in part.iter_placements()}
        assert len(blocks) == sealed.circuit_blocks == part.placed.unique_blocks
        assert len({(p.x//16,p.z//16) for p in blocks}) == chunks
    finally:
        sealed.close()


@pytest.mark.parametrize("glass", (False, True))
def test_two_clock_edges_through_three_simultaneous_operands(paired, glass):
    part, _ = paired
    start = part.bounds.min
    unit = part.translated(Vec3(32-start.x,16-start.y,32-start.z))
    inputs = {f"{k}{i}":p for k,pins in unit.input_ports.items() for i,p in enumerate(pins)}
    outputs = {f"out{i}":p for i,p in enumerate(unit.output_ports["out"])}
    blocks, runner = list(unit.iter_placements()), None
    if glass:
        from shamaos.hardware.appearance import PARTITION_PALETTE, AppearancePlan, AppearanceRegion
        from shamaos.hardware.casing import TINT
        from shamaos.model import Placement
        from test_component_casing import _run
        runner = os.environ.get("SHAMA_MCHPRS_CASED_RUNNER")
        if not runner or not Path(runner).is_file():
            pytest.skip("requires the interpreted runner with tinted glass")
        skin = AppearancePlan((AppearanceRegion("u_gpu",unit.bounds,PARTITION_PALETTE["u_gpu"]),))
        blocks = list(skin.placements(blocks))
        panels,report = _run(skin,blocks)
        assert report["added_chunks"] == 0 and TINT in panels.values()
        blocks.extend(Placement(p,b,"u_gpu") for p,b in panels.items())
    assert {p.offset(dz=1) for p in inputs.values()}.isdisjoint(p.pos for p in blocks)
    def bus(name,value):
        return {f"{name}{i}":bool(value&(1<<i)) for i in range(8)}
    steps = []
    last = 0
    for a,b,s in MASKS:
        drive = bus("old_word",a) | bus("incoming",b) | bus("mask",s)
        steps.append(dict(ticks=96,drive=drive,expect=bus("out",last),continuous=True))
        last = (a & ~s) | (b & s)
        for _ in range(2):
            steps.extend([dict(ticks=13,drive={"clk0":True}),dict(ticks=12,drive={"clk0":False})])
        steps.append(dict(ticks=96,drive={},expect=bus("out",last)))
    result = run_case(blocks, inputs, outputs, steps, initial_ticks=256, runner=runner)
    assert not result["has_pending_ticks_after_scenario"]


def test_registered_mask_activity_at_equal_clock_and_operand_transitions(paired):
    from tools.measure_routing_activity import _readback

    def bus(name,value):
        return {f"{name}{i}":bool(value&(1<<i)) for i in range(8)}

    steps = []
    last = 0
    for a,b,s in MASKS:
        drive = bus("old_word",a) | bus("incoming",b) | bus("mask",s)
        steps.append(dict(ticks=120,drive=drive,expect=bus("out",last),continuous=True))
        steps.extend(dict(ticks=120,drive={"clk0":high}) for high in (True,False,True,False))
        last = (a & ~s) | (b & s)
        steps[-1]["expect"] = bus("out",last)
    counts = []
    for part,chunks in (_routed(paired[0].graph,**OPTIONS), paired):
        lo = part.bounds.min
        unit = part.translated(Vec3(32-(lo.x//16)*16,16-lo.y,32-(lo.z//16)*16))
        inputs = {f"{k}{i}":p for k,pins in unit.input_ports.items() for i,p in enumerate(pins)}
        outputs = {f"out{i}":p for i,p in enumerate(unit.output_ports["out"])}
        stats,_ = _readback(unit.iter_placements(),inputs,outputs,steps)
        assert stats["chunks"] == chunks
        counts.append(stats)
    print("registered mask activity", counts)
    for key in ("scheduled_events","end_of_tick_state_changes","positions","chunks"):
        assert counts[1][key] < counts[0][key]


@pytest.mark.parametrize("sign",(-1,1))
def test_face_trades_only_one_direct_lane_to_keep_the_stack_width(sign):
    foot = Vec3(sign*60,-59,8)
    near = foot.offset(dx=-sign*36,dy=30)
    direct = {"one":near}
    assert _clear_stairs(direct, {foot},1)[foot]==sign and direct
    assert _clear_stairs(direct, {foot},1,inward=(-64,64))[foot]==-sign and not direct
    occupied = {"one":near,"two":foot.offset(dx=-sign*48,dy=40)}
    assert _clear_stairs(occupied,{foot},1,inward=(-64,64))[foot]==sign and len(occupied)==2
