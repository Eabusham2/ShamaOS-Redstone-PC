"""Truth tables, per-pin timing and tiny isolated data-path mappings."""
from itertools import product
import json
from pathlib import Path
import shutil
import sys

import pytest

from shamaos import synthesis, system_build
from shamaos.hardware import register_timing as timing
from shamaos.hardware.logic import template_for
from shamaos.hardware.partition_planner import Graph
from shamaos.hardware.partition_placement import PlacementError
from shamaos.model import Vec3
from test_logic_cells import BoundedRedstone
from test_low_profile_wiring import _routed
from test_register_timing import _model


@pytest.mark.parametrize("name,operation", [
    ("OR",lambda a,b: a|b), ("XOR",lambda a,b: a^b),
    ("XNOR",lambda a,b: 1-(a^b)), ("MUX",lambda a,b,s: b if s else a),
])
def test_every_transition_matches_the_declared_tick_and_has_no_backfeed(name,operation):
    template = template_for("$_"+name+"_", narrow=True)
    origin = Vec3(0,0,0)
    pins = [template.pins[key] for key in "ABS" if key in template.pins]
    out = template.pins["Y"]
    y = (out.x,out.y,out.z)
    delay = timing._GATE[name]
    # Simultaneous changes on all pins include no-change transitions
    # where one internal product must take over from the other.
    inputs = tuple(product((0,1), repeat=len(pins)))
    model = BoundedRedstone(template.emitter(origin,name))
    for before, after in product(inputs, repeat=2):
        for point, state in zip(pins,before,strict=True):
            model.set_pin(point,state)
        model.advance(16)
        for point, state in zip(pins,after,strict=True):
            model.set_pin(point,state)
        trace = model.advance(delay+3)
        assert [int(bool(row[y])) for row in trace] == (
            [operation(*before)]*(delay-1) + [operation(*after)]*4)
        for point, state in zip(pins,after,strict=True):
            assert all(bool(row[point.x,point.y,point.z]) == state for row in trace)


def test_mux_select_is_a_real_timing_path_in_both_directions(monkeypatch):
    model = _model(monkeypatch, {"mux":"$_MUX_", "ff":"DFF"}, [
        ("in0","mux.A",5), ("in1","mux.B",7), ("clk1","mux.S",33),
        ("mux.Y","out0",4), ("mux.Y","ff.D",11), ("clk0","ff.C",5),
    ], outputs=("out0",))
    result = timing.analyze_register_timing(model, None, include_transfers=True)
    output, = result["input_to_output"]
    assert (output["min_ticks"],output["max_ticks"]) == (15,43)
    assert output["max_input"] == {"port":"clk","index":1}
    assert {(r["port"],r["index"],r["max_ticks"]) for r in result["input_to_register"]} == {
        ("in",0,22), ("in",1,24), ("clk",1,50)}
    network = result["transfer_graph"]
    paths = [{tuple(p):0} for p in network["inputs"]]
    for a,ta,b,tb in network["joins"]:
        paths.append({k:v+t for i,t in ((a,ta),(b,tb)) for k,v in paths[i].items()})
    name,idx,node,delay = network["outputs"][0]
    assert (name,idx)==("out",0)
    assert {key:value+delay for key,value in paths[node].items()} == {
        ("in",0):15, ("in",1):17, ("clk",1):43}

    missing = _model(monkeypatch, {"mux":"MUX"}, [("in0","mux.A",1),("in1","mux.B",2)])
    with pytest.raises(PlacementError,match="missing driven"):
        timing.analyze_register_timing(missing,None)


def test_multiplexer_select_can_limit_clock_or_create_a_combinational_cycle(monkeypatch):
    plan = _model(monkeypatch, {"a":"DFF", "b":"DFF", "g":"MUX"}, [
        ("clk0","a.C",4),("clk0","b.C",4),("in0","a.D",1),
        ("in1","g.A",3),("a.Q","g.S",20),("g.Y","b.D",12),
    ],ties=("g.B",))
    r = timing.analyze_register_timing(plan,None,period_ticks=52)
    assert r["min_data_ticks"] == r["max_data_ticks"] == 38
    assert r["minimum_period_ticks"] == 53 and not r["setup_ok"]
    loop = _model(monkeypatch,{"m":"MUX"},[
        ("in0","m.A",1),("in1","m.B",1),("m.Y","m.S",2)])
    assert not timing.analyze_register_timing(loop,None)["complete"]


@pytest.mark.parametrize("top",["shama_cpu","shama_gpu","shama_input","shama_input_capture",
                                 "shama_display_bridge","shama_flash_adapter"])
def test_generator_uses_compact_data_cells_only_for_private_data_paths(tmp_path,monkeypatch,top):
    root = Path(__file__).resolve().parents[1]
    calls = []
    monkeypatch.setattr(system_build,"synthesize_json",lambda *a,**kw: calls.append(kw))
    system_build.synthesize_partition(root,top,tmp_path/"mapped.json",private_stores=True)
    assert calls[0]["mapping_mode"] == "abc-data"
    assert system_build.partition_mapping_mode("shama_clock_control") == "abc"
    assert all(system_build.partition_mapping_mode(name) == "abc"
               for _,name in system_build.CLOCK_CONTROL_CHILDREN)


@pytest.mark.parametrize("body",[
    "(input clk,input [3:0] a,b,output reg [4:0] q);reg [3:0] x,y;always @(posedge clk) begin x<=a;y<=b;q<=x+y;end",
    "(input clk,input s,input [7:0] a,b,output reg [7:0] q);reg [7:0] x,y;reg choose;always @(posedge clk) begin x<=a;y<=b;choose<=s;q<=choose?x:y;end",
])
def test_small_routed_datapaths_keep_registers_and_reduce_wiring(tmp_path,body):
    exe = shutil.which("yosys",path=str(Path(sys.executable).parent)) or shutil.which("yosys")
    if not exe:
        pytest.skip("local Yosys required")
    source = tmp_path/"probe.sv"
    source.write_text("module probe "+body+"\nendmodule\n")
    sizes = []
    for mode in ("abc","abc-data"):
        path = synthesis.synthesize_json([source],top="probe",output_json=tmp_path/(mode+".json"),
                                         yosys=exe,mapping_mode=mode)
        cells = json.loads(path.read_text())["modules"]["probe"]["cells"]
        if mode=="abc-data":
            assert any(c["type"] in ("$_XOR_","$_XNOR_","$_MUX_") for c in cells.values())
        graph = Graph.read(path,"probe")
        part, chunks = _routed(graph,low=True,budget=64,domain_budget=128,port_budget=120,dense=True)
        report = timing.analyze_register_timing(part.plan, part.placed, period_ticks=2048)
        assert report["setup_ok"] and report["hold_ok"] and report["complete"]
        sizes.append((len(cells),part.placed.unique_blocks,chunks,report["registers"]))
    old,new = sizes
    assert new[-1] == old[-1]
    assert new[0] < old[0] and new[1] < old[1] and new[2] < old[2]
