"""Exercise real two-tier contacts and two separately matched clock domains."""
from copy import deepcopy

import pytest

from shamaos import placement_restart as restart
from shamaos.bounded_system import BoundedPartition
from shamaos.hardware import bounded_facade as facade,control_stacks as control,group_wires
from shamaos.hardware.array_fold import MIDDLE_PATTERNS
from shamaos.hardware.deferred_translation import finish_parent,trial_children
from shamaos.hardware.middle_stacks import _connect
from shamaos.hardware.partition_placement import PlacementError,_literal_states
from shamaos.hardware.partition_planner import build_plan
from shamaos.hardware.register_timing import analyze_register_timing
from shamaos.hardware.route_timing import iter_route_delays
from shamaos.model import Vec3
from shamaos.port_shelf import recenter
from test_partition_density import _read
from test_mchprs_runtime import run_case


def _fixture(path):
    # Two four-bit shift registers. Each stage reports its own Q so an
    # accidental extra edge, lost data bit or swapped clock is observable.
    cells = {}
    pins = {"clk":{"direction":"input","bits":[2]},
            "queue_clk":{"direction":"input","bits":[3]},
            "d":{"direction":"input","bits":[4,5]},
            "q":{"direction":"output","bits":list(range(10,18))}}
    for i in range(8):
        source = 4+i%2 if i<2 else 8+i
        cells[f"ff{i}"] = {"type":"$_DFF_P_","connections":{"D":[source],"Q":[10+i],"C":[2+i%2]}}
    graph = _read(path,cells,pins)
    plan = build_plan(graph,cell_budget=2,boundary_budget=128,domain_budget=128,arity=4,
                      ports_at_root=True,shared_prefix_budget=4096,prefix_banks=None,
                      facade=True,port_budget=64)
    ctx = restart._routing_context(plan,-61,287,low_profile=True,dense_logic=True,
                compact_io=True,compact_wiring=True,clock_only_padding=True,group_port_nets=True)
    ctx.native_layout = ctx.stacked_rows = True
    root = plan["root_cluster"]
    core,ports = sorted(ctx.clusters[root]["children"],key=lambda k:len(ctx.clusters[k]["children"]),reverse=True)
    child_ids = ctx.clusters[core]["children"]
    assert len(child_ids)==4
    leaves = tuple(restart._leaf(ctx,k,200) for k in child_ids)
    parts = trial_children(ctx,core,leaves)
    plan_a = control._tiers(ctx,core,parts,231)
    assert plan_a == control._tiers(ctx,core,parts[::-1],231)
    with pytest.raises(PlacementError,match="height"):
        control._tiers(ctx,core,parts,-53)
    with pytest.raises(PlacementError,match="four"):
        control._tiers(ctx,core,parts[:-1],231)
    placed = _connect(ctx,core,parts,231,plan_a,84)
    assert placed is not None
    return graph,ctx,root,finish_parent(placed),restart._leaf(ctx,ports,231)


def _pad(ctx, node):
    # Reserve test-only space in front of the previous first trunk. No
    # other signal is moved before the actual rematcher is invoked.
    copy = node.translated(Vec3(0,0,0))
    first = min(t.track_z(b)for t in copy.modules.values()for b in t.tracks)-152
    for tile in copy.modules.values():
        for b in sorted(tile.clock_delays):
            old = tile.track_z(b)
            tile.tracks[b] -= (old-first+3)//4
            first -= 8
    facade._match_subtree(ctx,copy)
    return group_wires._recount(ctx,copy)


def _part(graph,ctx,root,group,ports):
    main=facade._parent(ctx,root,(group,ports),243)
    part=BoundedPartition(graph,ctx.plan,main,-61,243)
    part.audit()
    return part


def test_rematch_releases_both_clock_corridors_and_preserves_lanes(tmp_path):
    graph,ctx,root,group,ports = _fixture(tmp_path)
    old = _pad(ctx,group)
    saved = deepcopy(old)
    tight = control._rematch(ctx,old)
    assert old == saved and tight.packing["rematched_input_tracks"]>=2
    assert tight.bounds.size.z < old.bounds.size.z and tight.unique_blocks < old.unique_blocks
    assert tight.terminals==old.terminals
    assert len(_literal_states(tight.iter_placements()))==tight.unique_blocks
    part = _part(graph,ctx,root,tight,ports)
    assert all(p.z==part.bounds.max.z for p in part.placed.exposed_ports.values())
    loads = part.input_clock_loads()
    assert {key:n for key,(_,n) in loads.items()} == {("clk",0):4,("queue_clk",0):4}
    assert len(list(iter_route_delays(ctx.plan,part.placed))) == ctx.plan["summary"]["original_sink_uses"]
    report=analyze_register_timing(ctx.plan,part.placed,period_ticks=2048)
    assert report["registers"]==8 and report["clock_period_ok"] and report["hold_ok"]
    assert all(d["clock_skew_ticks"]==0 for d in report["domains"])


def test_unavailable_clock_capacity_leaves_original_placement_intact(tmp_path,monkeypatch):
    _,ctx,_,group,_ = _fixture(tmp_path)
    old = _pad(ctx,group)
    saved = deepcopy(old)
    def fail(_context,trial):
        trial.modules.clear()
        raise PlacementError("test obstruction")
    monkeypatch.setattr(facade,"_match_subtree",fail)
    assert control._rematch(ctx,old) is old and old==saved


def test_independent_and_simultaneous_pulses_do_not_cross_tiers(tmp_path):
    graph,ctx,root,group,ports = _fixture(tmp_path)
    part = _part(graph,ctx,root,control._rematch(ctx,_pad(ctx,group)),ports)
    base = part.bounds.min
    unit = part.translated(Vec3(24-base.x,24-base.y,24-base.z))
    inputs = {f"{k}{i}":p for k,pins in unit.input_ports.items() for i,p in enumerate(pins)}
    outputs = {f"q{i}":p for i,p in enumerate(unit.output_ports["q"])}
    ticks = max(t for t,_ in part.input_clock_loads().values())+180
    steps,values=[],[0,0]
    def expected():
        return {f"q{i}":bool(values[i%2] & (1<<(i//2))) for i in range(8)}
    for data,mask in ((1,1),(3,2),(3,3),(2,2),(0,1),(0,3),(0,3),(0,3),(0,3)):
        steps.append(dict(ticks=ticks,drive={"d0":bool(data&1),"d1":bool(data&2)},
                          continuous=True,expect=expected()))
        for lane in range(2):
            if mask & (1<<lane):
                values[lane]=(values[lane]<<1)|((data>>lane)&1)
        steps.extend([dict(ticks=ticks,drive={"clk0":bool(mask&1),"queue_clk0":bool(mask&2)},expect=expected()),
                      dict(ticks=ticks,drive={"clk0":False,"queue_clk0":False},continuous=True,expect=expected())])
    report=run_case(unit.iter_placements(),inputs,outputs,steps,initial_ticks=ticks*2)
    assert not report["has_pending_ticks_after_scenario"]


@pytest.mark.parametrize("name",("u_input","u_input_capture"))
def test_input_fold_is_separate_and_only_enabled_with_a_full_fold(tmp_path,name):
    assert MIDDLE_PATTERNS[name].columns==2
    with pytest.raises(ValueError,match="folded"):
        recenter({},name,tmp_path/"unused",middle=True)
    assert not (tmp_path/"unused").exists()
