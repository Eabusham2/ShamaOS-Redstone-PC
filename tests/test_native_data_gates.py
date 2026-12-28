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
    ("NMUX",lambda a,b,s: 1-(b if s else a)),
    ("ANDNOT",lambda a,b:a & (1-b)), ("ORNOT",lambda a,b:a | (1-b)),
    ("AOI3",lambda a,b,c:1-((a&b)|c)), ("OAI3",lambda a,b,c:1-((a|b)&c)),
    ("AO21",lambda a,b,c:(a&b)|c),
    ("AO22",lambda a,b,c,d:(a&b)|(c&d)),
    ("AOI4",lambda a,b,c,d:1-((a&b)|(c&d))), ("OAI4",lambda a,b,c,d:1-((a|b)&(c|d))),
])
@pytest.mark.parametrize("packed",[False,True])
def test_every_transition_matches_the_declared_tick_and_has_no_backfeed(name,operation,packed):
    template = template_for("$_"+name+"_", narrow=True,packed=packed)
    origin = Vec3(0,0,0)
    pins = [template.pins[key] for key in "ABCDS" if key in template.pins]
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
    assert calls[0]["mapping_mode"] == ("abc-capture" if top=="shama_input_capture" else "abc-data")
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


@pytest.mark.parametrize("cell,ticks", [("AOI4",6), ("OAI4",4)])
def test_four_input_paths_keep_c_and_d_as_data(cell,ticks,tmp_path):
    from test_partition_density import _read
    from shamaos.hardware import bounded_facade as facade
    from shamaos.hardware.route_timing import iter_route_delays
    from shamaos.through_timing import _network
    from shamaos.hardware.partition_planner import build_plan

    graph = _read(tmp_path, {"four": {"type": f"$_{cell}_", "connections": {
        "A":[2], "B":[3], "C":[4], "D":[5], "Y":[6]}}},
        {"data":{"direction":"input","bits":[2,3,4,5]}, "y":{"direction":"output","bits":[6]}})
    plan = build_plan(graph, ports_at_root=True, facade=True)
    assert plan["summary"]["clock_leaf_uses"] == 0
    ctx = facade._Context(plan,-61,287)
    assert not ctx.clock_signals and not ctx.clock_port_entities
    part,_ = _routed(graph, low=True, budget=64, dense=True)
    delays = list(iter_route_delays(part.plan,part.placed))
    assert len(delays) == 5 and not any(d.is_clock for d in delays)
    report = timing.analyze_register_timing(part.plan, part.placed, include_transfers=True)
    network = report["transfer_graph"]
    assert len(network["inputs"]) == 4 and len(network["joins"]) == 3
    paths = [{tuple(p):0} for p in network["inputs"]]
    for a,ta,b,tb in network["joins"]:
        paths.append({k:v+t for i,t in ((a,ta),(b,tb)) for k,v in paths[i].items()})
    _, _, node, tail = network["outputs"][0]
    outgoing, = (d.ticks for d in delays if d.source.pin=="Y")
    expected = {("data",d.source.index): d.ticks+ticks+outgoing for d in delays if d.source.pin!="Y"}
    assert {pin: value+tail for pin,value in paths[node].items()} == expected
    edges = []
    assert _network(lambda *args: edges.append(args), "sample", report) == 1
    assert len(edges) == 7


def _settle(model, limit):
    # Skip idle ticks only after a complete step with no state change
    # and no future transitions. Keep memory independent of the delay.
    for _ in range(limit):
        before = model.on.copy()
        model.advance(1)
        if not model.pending and before == model.on:
            return
    pytest.fail("the isolated circuit did not settle within its timing allowance")


def test_full_adder_through_real_gate_rows_and_outer_contacts(tmp_path):
    from test_partition_density import _read
    ports = {"in":{"direction":"input","bits":[2,3,4]},
             "out":{"direction":"output","bits":[6,9]}}
    cells = {str(out): {"type": kind, "connections":{"A":[a],"B":[b],"Y":[out]}}
             for out,kind,a,b in [(5,"XOR",2,3),(6,"XOR",5,4),(7,"AND",2,3),
                                  (8,"AND",5,4),(9,"OR",7,8)]}
    part,_ = _routed(_read(tmp_path,cells,ports), low=True, dense=True, budget=3,
                     port_budget=120, domain_budget=128)
    paths = timing.analyze_register_timing(part.plan,part.placed)["input_to_output"]
    longest = max(p["max_ticks"] for p in paths)
    electrical = BoundedRedstone(part.placed.iter_placements())
    for vector in product((0,1),repeat=3):
        for pin,value in zip(part.input_ports["in"],vector,strict=True):
            electrical.set_pin(pin,value)
        _settle(electrical,longest+4)
        assert tuple(bool(electrical.level(p)) for p in part.input_ports["in"]) == vector
        assert tuple(bool(electrical.level(p)) for p in part.output_ports["out"]) == (
            sum(vector)%2, sum(vector)>=2)


def test_matched_clock_drives_two_registers_across_separate_rows(tmp_path):
    from shamaos.hardware.route_timing import input_clock_loads
    from test_partition_density import _read
    cells = {"a":{"type":"DFF","connections":{"C":[2],"D":[3],"Q":[5]}},
             "x":{"type":"XOR","connections":{"A":[5],"B":[4],"Y":[6]}},
             "b":{"type":"DFF","connections":{"C":[2],"D":[6],"Q":[7]}}}
    pins = {"clk":{"direction":"input","bits":[2]},"d":{"direction":"input","bits":[3,4]},
            "q":{"direction":"output","bits":[5,7]}}
    part,_ = _routed(_read(tmp_path,cells,pins), low=True, dense=True, budget=1,
                     port_budget=120, domain_budget=128)
    report = timing.analyze_register_timing(part.plan,part.placed,period_ticks=512)
    assert report["clock_period_ok"] and report["hold_ok"]
    _, count = input_clock_loads(part.plan,part.placed)["clk",0]
    assert count == 2
    clock, = part.input_ports["clk"]
    d, flip = part.input_ports["d"]
    model = BoundedRedstone(part.placed.iter_placements())
    model.set_pin(clock,0)
    previous = 0
    for a,b in [(0,0),(1,0),(0,0),(0,1),(1,1)]:
        model.set_pin(d,a)
        model.set_pin(flip,b)
        _settle(model,256)
        for pulse in (1,0):
            model.set_pin(clock,pulse)
            _settle(model,256)
            assert tuple(bool(model.level(p)) for p in part.output_ports["q"]) == (a,previous^b)
        previous = a
