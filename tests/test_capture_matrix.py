"""Rebuild, trace and rotate the original two-domain capture component."""
import json
from pathlib import Path
import shutil
import sys

import pytest

from shamaos.hardware import capture_matrix as matrix,raw_counter
from shamaos.hardware.capture_wiring import tower
from shamaos.hardware.memory import DUST,SUPPORT,repeater
from shamaos.hardware.partition_placement import PlacementError
from shamaos.hardware.pulse import rotate_block,rotate_point
from shamaos.hardware.route_timing import iter_route_delays
from shamaos.machine_timing import component_timing_problem
from shamaos.model import Placement,Vec3
from shamaos.placement_footprint import ChunkFootprint
from shamaos.system_build import synthesize_partition
from test_mchprs_runtime import run_case


@pytest.fixture(scope="module")
def source(tmp_path_factory):
    yosys = shutil.which("yosys",path=str(Path(sys.executable).parent)) or shutil.which("yosys")
    if not yosys:
        pytest.skip("Yosys required for original capture map")
    path = tmp_path_factory.mktemp("capture-map")/"capture.json"
    synthesize_partition(Path(raw_counter.__file__).resolve().parents[3],"shama_input_capture",
                         path,private_stores=True,yosys=yosys)
    return path


@pytest.fixture(scope="module")
def chip(source):
    return matrix.place_capture_matrix(source)


def test_source_and_original_timing_audits(chip):
    assert chip.bounds.size==Vec3(1249,296,168)
    assert chip.circuit_blocks==2766774
    assert chip.native_cell_counts()["literal_unique_cell_blocks"]==178516
    assert len(chip.cell_types)==len(chip.cell_origins)==3524
    assert chip.input_clock_loads()=={("clk",0):(199,1027),("queue_clk",0):(191,129)}
    audit = chip.manifest()["signal_audit"]
    assert audit==dict(drivers=3553,receivers=9295,longest_dust_run=11,conductors=1317522,
                       native_blocks=178516,side_contacts=dict(DFF=2312,WRITE_GUARD=118))
    report = chip.register_timing()
    assert component_timing_problem("u_input_capture",report) is None
    assert report["registers"]==1156 and not report["generated_clock_domains"]
    detail = report["mailboxes"]
    assert detail["controls_ok"] and not detail["control_faults"] and detail["hold_ok"]
    assert detail["minimum_period_ticks"]=={"clk":485,"queue_clk":636}
    assert detail["minimum_hold_margin_ticks"]==4
    assert {d["clock_skew_ticks"] for d in detail["domains"].values()}=={0}
    assert len(detail["crossings"]["token"])==len(detail["crossings"]["ack"])==32
    for name in ("payload","write_enable","read_enable"):
        assert len(detail["crossings"][name])==32*26
    assert not detail["runtime_verified"] and not detail["asynchronous_apertures_verified"]
    paths = [v for v in report["input_to_register"] if v["port"]!="rst"]
    assert len(paths)==26 and all(v["min_ticks"]==v["max_ticks"]==19 for v in paths)
    for field,ticks in (("feedback",28),("rows_out",31),("cols_out",31),("controller_out",31)):
        rows = [row for row in report["register_to_output"] if row["port"]==field]
        assert len(rows)==len(chip.output_ports[field])
        assert all(v["min_ticks"]==v["max_ticks"]==ticks for v in rows)
    detail["controls_ok"] = False
    assert chip.register_timing()["mailboxes"]["controls_ok"]


def test_source_binding_and_route_dispatch(source,tmp_path):
    data = json.loads(source.read_bytes())
    module = data["modules"]["shama_input_capture"]
    bits = module["ports"]["controller"]["bits"]
    bits[0],bits[1] = bits[1],bits[0]
    bad = tmp_path/"crossed.json"
    bad.write_text(json.dumps(data))
    with pytest.raises(ValueError,match="complete original"):
        matrix.place_capture_matrix(bad)
    with pytest.raises(PlacementError,match="bound matrix"):
        list(iter_route_delays({"direct_capture":True},object()))


def test_entire_south_face_and_quarter_turns(chip):
    base = chip.routing_interfaces()
    assert len(base.access)==85 and set(base.access.values())=={("south",)}
    assert set(base.endpoint_bounds.values())=={chip.bounds} and base.obstacle_bounds==(chip.bounds,)
    assert all(p.z==chip.bounds.max.z for p in base.access)
    for turns,face in ((1,"edge-west"),(3,"edge-east")):
        turned = chip.turned(turns)
        contract = turned.routing_interfaces()
        assert set(contract.access.values())=={(face,)}
        assert set(contract.access)=={rotate_point(p,turns) for p in base.access}
        assert turned.bounds.size==Vec3(168,296,1249)
        assert set(contract.endpoint_bounds.values())=={turned.bounds}
        assert contract.obstacle_bounds==(turned.bounds,) and contract.minimum_y==-60
        assert turned.register_timing()==chip.register_timing()
        shifted = turned.translated(Vec3(121,19,-576))
        assert shifted.input_clock_loads()==chip.input_clock_loads()
        assert shifted.bounds.min==turned.origin.offset(121,19,-576)
        view = ChunkFootprint()
        shifted.add_footprint(view)
        assert view.report()["occupied_horizontal_chunks"]>0
    with pytest.raises(ValueError):
        chip.turned(2)
    with pytest.raises(ValueError):
        chip.translated(Vec3(0,55,0))


def test_real_rotation_and_projection(chip):
    # Include supports, vertical ascents, every locked diode and wire state.
    turned = chip.turned(1)
    actual = set()
    count = 0
    for original,rotated in zip(chip.iter_placements(),turned.iter_placements(),strict=True):
        if count%97==0:
            assert rotated.pos==rotate_point(original.pos,1)
            assert rotated.block==rotate_block(original.block,1)
        actual.add((rotated.pos.x//16,rotated.pos.z//16))
        count += 1
    assert count==chip.circuit_blocks
    footprint = ChunkFootprint()
    turned.add_footprint(footprint)
    assert len(actual)==footprint.report()["occupied_horizontal_chunks"]
    assert 0<turned.resource_counts()["exact_child_route_chunks"]<=len(actual)


@pytest.mark.parametrize("bottom,source",[(0,0),(0,16),(0,32),(13,16)])
def test_native_both_tower_directions(bottom,source):
    blocks = []
    outputs = {}
    inputs = {}

    def add(p,state):
        blocks.extend((Placement(p.offset(dy=-1),SUPPORT,"tower"),Placement(p,state,"tower")))

    for p,state in tower(23,4,30,source,bottom,32):
        add(p,state)
    for level in range(bottom,33):
        anchor = Vec3(23,4+level*9,30)
        add(anchor.offset(dz=-1),repeater("south" if level==source else "north"))
        add(anchor.offset(dz=-2),DUST)
        if level==source:
            inputs["drive"] = anchor.offset(dz=-4)
        else:
            outputs[f"level{level}"] = anchor.offset(dz=-2)
    wave = [(False,60),(True,28),(False,28),(True,56),(False,30),(True,91),(False,201)]
    obs = run_case(blocks,inputs,outputs,[dict(ticks=n,drive={"drive":v}) for v,n in wave],capture_trace=True)
    assert not obs["has_pending_ticks_after_scenario"]
    for name,signal in obs["traces"].items():
        ticks = 1+3*abs(int(name[5:])-source)
        expected = [False]*ticks+[v for v,n in wave for _ in range(n)]
        assert signal==expected[:len(signal)]
