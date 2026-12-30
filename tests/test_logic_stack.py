"""The connector uses the exact shell interface, private rows and clock."""
from copy import deepcopy
from itertools import combinations
from types import SimpleNamespace

import pytest

from shamaos import placement_restart
from shamaos.hardware import logic_stack as stack
from shamaos.hardware.array_fold import valid_folds
from shamaos.hardware.deferred_translation import trial_children, finish_parent
from shamaos.hardware.partition_placement import _literal_states, PlacementError
from shamaos.hardware.register_timing import analyze_register_timing
from shamaos.hardware.route_timing import iter_route_delays
from shamaos.model import Vec3
from shamaos.port_shelf import recenter
from test_control_stacks import _fixture, _pad, _part
from test_mchprs_runtime import run_case


def test_connecting_logic_is_an_opt_in_fold(tmp_path):
    name = "u_shell_logic"
    assert valid_folds([name],[name])
    assert not valid_folds([name],[]) and not valid_folds([],[name])
    pins = dict(top="shama_shell_logic")
    path = tmp_path / "unused"
    for options in (dict(fold=True),dict(middle=True),dict(fold=True,middle=True,pin_array=True)):
        with pytest.raises(ValueError):
            recenter(pins,name,path,**options)
    assert not path.exists()
    with pytest.raises(ValueError,match="unrecognized"):
        recenter(dict(top="shama_gpu"),name,path,fold=True,middle=True)


def test_broken_connector_pins_are_not_register_banks():
    pins = [dict(kind="port", port_name=name, port_index=i, direction=d)
            for d,name,width in (("input","shell_in",225),("output","shell_out",188))
            for i in range(width)]
    root = SimpleNamespace(cluster_id=0,children=[])
    ctx = SimpleNamespace(low_profile=True,compact_routes=True,plan=dict(root_cluster=0,entities=pins))
    with pytest.raises(PlacementError,match="layout"):
        stack._banks(ctx,root)
    for invalid in (pins[1:],pins+[pins[0]],pins[:-1]+[dict(pins[-1],direction="input")]):
        ctx.plan["entities"] = invalid
        with pytest.raises(PlacementError,match="interface"):
            stack._banks(ctx,root)


def _fixture_stack(tmp_path):
    graph,ctx,root,group,ports = _fixture(tmp_path)
    cid = group.cluster_id
    leaves = tuple(placement_restart._leaf(ctx,k,140) for k in ctx.clusters[cid]["children"])
    parts = {c.cluster_id:c for c in trial_children(ctx,cid,leaves)}
    positions = stack._interleave(ctx,cid,parts)
    assert len({p.y for p in positions.values()})==3
    for a,b in combinations(parts,2):
        p,q = positions[a],positions[b]
        u,v = parts[a].bounds.size,parts[b].bounds.size
        assert (p.x+u.x+4<=q.x or q.x+v.x+4<=p.x or p.y+u.y+2<=q.y or q.y+v.y+2<=p.y)
        assert p.z+u.z == q.z+v.z
    joined = stack._join(ctx,cid,parts,positions,160,84)
    original = _pad(ctx,finish_parent(joined))
    snapshot = deepcopy(original)
    result = stack.rematch(ctx,original)
    assert original==snapshot
    assert result.unique_blocks<original.unique_blocks and result.bounds.size.z<original.bounds.size.z
    return _part(graph,ctx,root,result,ports)


def test_interleaved_connector_preserves_register_loads_and_south_contacts(tmp_path):
    part = _fixture_stack(tmp_path)
    assert part.bounds.max.y<=200
    assert len(_literal_states(part.iter_placements()))==part.placed.unique_blocks
    assert all(p.z==part.bounds.max.z for p in part.placed.exposed_ports.values())
    assert len(list(iter_route_delays(part.plan,part.placed)))==part.plan["summary"]["original_sink_uses"]
    assert {k:q[1] for k,q in part.input_clock_loads().items()}=={("clk",0):4,("queue_clk",0):4}
    timing = analyze_register_timing(part.plan,part.placed,period_ticks=1024)
    assert timing["hold_ok"] and timing["setup_ok"] and timing["clock_period_ok"]
    assert all(group["clock_skew_ticks"]==0 for group in timing["domains"])


def test_interleaved_shift_registers_on_the_interpreted_engine(tmp_path):
    part = _fixture_stack(tmp_path)
    p = part.bounds.min
    unit = part.translated(Vec3(24-p.x,24-p.y,24-p.z))
    inputs = {f"{k}{i}":v for k,pins in unit.input_ports.items() for i,v in enumerate(pins)}
    outputs = {f"q{i}":v for i,v in enumerate(unit.output_ports["q"])}
    ticks = max(t for t,_ in part.input_clock_loads().values())+224
    before = 0
    def levels(value):
        return {f"q{i}":bool(value&(1<<i)) for i in range(8)}
    steps = []
    for value in (3,2,1,0,1,3,0,0,0,0):
        steps.append(dict(drive={"d0":bool(value&1),"d1":bool(value&2)},ticks=ticks,
                          expect=levels(before),continuous=True))
        before = ((before<<2)|value)&255
        steps.append(dict(drive={"clk0":True,"queue_clk0":True},ticks=ticks,expect=levels(before)))
        steps.append(dict(drive={"clk0":False,"queue_clk0":False},ticks=ticks,
                          expect=levels(before),continuous=True))
    report = run_case(unit.iter_placements(),inputs,outputs,steps,initial_ticks=ticks*2)
    assert not report["has_pending_ticks_after_scenario"]


def test_interface_limits_cannot_be_hidden_by_shorter_register_paths():
    domain = dict(clock={"port":"shell_in","index":67},clock_skew_ticks=0,max_clock_ticks=719)
    cases = ("input_to_output","input_to_register","register_to_output")
    before = dict(registers=352,domains=[domain],
                  **{k:[dict(port="pins",index=i,max_ticks=80+i) for i in range(2)] for k in cases})
    stack.check_logic_timing(before,deepcopy(before))
    for key in cases:
        for fault in ("delay","identity"):
            trial=deepcopy(before)
            if fault=="delay":
                trial[key][0]["max_ticks"]=82
            else:
                trial[key][0]["index"]=1
            with pytest.raises(PlacementError,match="transfer"):
                stack.check_logic_timing(before,trial)
    for fault in (dict(clock_skew_ticks=1),dict(max_clock_ticks=720),dict(clock={"port":"shell_in","index":66})):
        with pytest.raises(PlacementError,match="clock"):
            stack.check_logic_timing(before,dict(before,domains=[dict(domain,**fault)]))
