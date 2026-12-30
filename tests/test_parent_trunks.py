"""A registered variable shifter with two data levels above the actual gates."""
from collections import Counter
import shutil
import subprocess

import pytest

from experiments.partition_placement.port_egress_manifest import (
    read_egress_manifest, write_egress_manifest,
)
from experiments.partition_placement.port_egress import EgressCluster as ManifestCluster
from shamaos.bounded_checkpoint import sha
from shamaos.hardware.bounded_facade import audit_egress
from shamaos.hardware.partition_planner import Graph
from shamaos.hardware.register_timing import analyze_register_timing
from shamaos.hardware.route_timing import input_clock_loads
from shamaos.model import Vec3
from shamaos.synthesis import synthesize_json
from test_dense_routes import _literal
from test_inner_gate_placement import OPTIONS
from test_low_profile_wiring import _routed
from test_mchprs_runtime import run_case
from tools.measure_logic_area import DATAPATHS


@pytest.fixture(scope="module")
def shifter(tmp_path_factory):
    tool = shutil.which("yosys")
    if not tool or not subprocess.check_output([tool,"-V"],text=True).startswith("Yosys 0.33 "):
        pytest.skip("paired placement uses the pinned Yosys 0.33 ABC map")
    folder = tmp_path_factory.mktemp("shifter")
    source = folder/"shift16.sv"
    source.write_text(f"module shift16 {DATAPATHS['shift16']}\nendmodule\n")
    path = synthesize_json([source],top="shift16",output_json=folder/"shift16.json",
                           mapping_mode="abc-data",yosys=tool)
    graph = Graph.read(path,"shift16")
    return _routed(graph,native=True,**OPTIONS)


def test_downward_data_respects_parent_contacts_and_pulse_floor(shifter):
    part,occupied = shifter
    assert occupied <= 186
    assert part.placed.unique_blocks < 65_565
    report = analyze_register_timing(part.plan,part.placed)
    assert report["registers"]==36 and report["hold_ok"]
    assert report["minimum_clock_period_ticks"]<=217
    lowered = [t for key,t in part.placed.all_modules().items() if key[0]=="domain" and t.lower_bits]
    assert lowered
    for t in lowered:
        assert all(t.track_y(bit)==t.branch_y-3 for bit in t.lower_bits)
        assert not t.lower_bits.intersection(t.clock_delays)
        _literal(t)
    for t in part.placed.all_modules().values():
        if not t.lower_bits or not t.physical.cell_origins:
            continue
        highest = max(p.pos.y for p in t.physical._iter_local_placements("native"))
        assert all(t.track_y(bit)>=highest+3 for bit in t.lower_bits)


def test_two_planes_survive_the_complete_facade_archive(shifter,tmp_path):
    part,_ = shifter
    dst = tmp_path/"two-planes.json.gz"
    def record(node):
        return ManifestCluster(**{**vars(node),"children":tuple(map(record,node.children))})
    write_egress_manifest(dst,part.graph,part.plan,record(part.placed),provenance={"scope":"test-only"})
    tree = read_egress_manifest(dst,sha(dst),part.graph,part.plan)
    audit_egress(part.graph,part.placed)
    assert Counter(tree.iter_placements())==Counter(part.placed.iter_placements())
    assert input_clock_loads(part.plan,tree)==input_clock_loads(part.plan,part.placed)


def test_all_sixteen_outputs_are_stable_between_clock_edges(shifter):
    part,_ = shifter
    start = part.bounds.min
    unit = part.translated(Vec3(24-start.x,16-start.y,24-start.z))
    def probes(table):
        return {f"{name}{i}":p for name,pins in table.items() for i,p in enumerate(pins)}
    inputs,outputs = probes(unit.input_ports),probes(unit.output_ports)
    assert len(inputs)==21 and len(outputs)==16
    def bus(name,v,n):
        return {f"{name}{i}":bool(v & (1<<i)) for i in range(n)}
    delay = input_clock_loads(part.plan,part.placed)["clk",0][0]+350
    value = 0
    steps = []
    for amount in (*range(16),0,15,0):
        data = (0x9f31 ^ (amount*1171)) & 65535
        drive = bus("a",data,16)|bus("n",amount,4)
        steps.append(dict(ticks=delay,drive=drive,expect=bus("q",value,16),continuous=True))
        for _ in range(2):
            expected = bus("q",value,16)
            steps.append(dict(ticks=delay,drive={"clk0":True},expect=expected))
            steps.append(dict(ticks=delay,drive={"clk0":False},expect=expected,continuous=True))
            value = data >> amount
    result = run_case(unit.iter_placements(),inputs,outputs,steps,initial_ticks=delay*2)
    assert not result["has_pending_ticks_after_scenario"]
