"""In-memory processor regrouping, literal wire lengths and full clock loads."""
from copy import deepcopy
from dataclasses import replace
from itertools import chain, combinations
from types import SimpleNamespace

import pytest

from shamaos import placement_restart
from shamaos.bounded_system import BoundedPartition
from shamaos.hardware import bounded_facade as facade, middle_stacks as stacks, middle_wires as wires
from shamaos.hardware.deferred_translation import trial_children,finish_parent
from shamaos.hardware.leaf_trunks import verify_lower_rows
from shamaos.hardware.partition_placement import _literal_states
from shamaos.hardware.partition_planner import build_plan
from shamaos.hardware.route_timing import iter_net_delays,iter_route_delays
from shamaos.hardware.register_timing import analyze_register_timing
from shamaos.model import Box,Vec3
from shamaos.port_shelf import recenter, _preserves_timing
from test_fabric_routes import _literal_ticks
from test_group_wires import _domains
from test_low_profile_wiring import _routed
from test_mchprs_runtime import run_case
from test_partition_density import _lanes,_read


def _frame():
    ctx, base, _ = _domains()
    domains = base.modules.copy()
    selected = domains.pop(("domain",0))
    exports = {("egress",8,0):replace(selected,physical=replace(selected.physical,top="original-io-8-0"))}
    return ctx,replace(base,modules=domains,facade_modules=exports)


def test_two_planes_keep_original_facade_contacts_and_programmed_clocks():
    ctx, old = _frame()
    original = deepcopy(old)
    trial = wires.fold_frame(ctx,old)
    assert old == original and trial.unique_blocks < old.unique_blocks
    assert trial.bounds.max == old.bounds.max
    assert trial.bounds.min.z >= old.bounds.min.z
    assert trial.packing["frame_lower_rows"] > 0
    assert wires.fold_frame(ctx,trial) is trial
    rows = trial.modules | trial.facade_modules
    literal = _literal_states(chain.from_iterable(t.iter_placements() for t in rows.values()))
    assert len(literal)==trial.unique_blocks
    for k,tile in rows.items():
        before = (old.modules | old.facade_modules)[k]
        verify_lower_rows(tile)
        if k[0]=="egress":
            assert not tile.lower_bits
        for n in tile.physical.nets:
            original, = iter_net_delays(before,n)
            arc, = iter_net_delays(tile,n)
            assert (arc.source,arc.sink)==(original.source,original.sink)
            assert _literal_ticks(literal,arc.source.pos,arc.sink.pos)==arc.ticks<=original.ticks
            if n.bit in ctx.clock_signals:
                assert n.bit not in tile.lower_bits and arc==original


def test_programmed_clock_and_folded_data_planes_can_run_together():
    ctx, old = _frame()
    trial = wires.fold_frame(ctx,old)
    rows = trial.modules | trial.facade_modules
    lines = [(t,n) for t in rows.values() for n in t.physical.nets]
    inputs = {str(n.bit):n.source.pos.offset(dz=-2) for _,n in lines}
    outputs = {str(n.bit):n.sinks[0].pos for _,n in lines}
    steps = [dict(ticks=90, drive={k:bool(word & (1<<(int(k)-1))) for k in inputs})
             for word in (0xaa55aa,0x55aa55,0xffffff,0)]
    blocks = chain.from_iterable(t.iter_placements() for t in rows.values())
    report = run_case(blocks, inputs, outputs, steps, capture_trace=True)
    for t,n in lines:
        key = str(n.bit)
        delay, = iter_net_delays(t,n)
        levels = [s["drive"][key] for s in steps for _ in range(s["ticks"])]
        assert report["traces"][key] == ([False]*(delay.ticks-1)+levels)[:len(levels)]


def test_pairs_list_only_nonintersecting_full_stacks_with_headroom():
    bodies = {}
    links = []
    for k,width in enumerate((50,30,41,26)):
        pin = Vec3(5+3*k,4,17)
        box = Box(Vec3(0,0,0),Vec3(width-1,11,17))
        bodies[k]=SimpleNamespace(cluster_id=k,bounds=box,terminals={k:pin})
        links.append(dict(bit=1+k//2,source={"cluster":k,"terminal_id":k},sink={"cluster":4}))
    ctx = SimpleNamespace(links_by_cluster={4:links},minimum_y=-60)
    candidates = stacks._choices(ctx,4,tuple(bodies.values()),100,pairs=True)
    assert candidates and candidates==sorted(candidates,key=lambda p:p.cost)
    assert not stacks._choices(ctx,4,tuple(bodies.values()),-26,pairs=True)
    for proposal in candidates:
        assert set(proposal.order)==set(bodies)==proposal.positions.keys()
        for i,j in combinations(proposal.order,2):
            a,b = proposal.positions[i],proposal.positions[j]
            wa,wb = bodies[i].bounds.size.x,bodies[j].bounds.size.x
            assert a.x+wa+4<=b.x or b.x+wb+4<=a.x or abs(a.y-b.y)>=14
        assert max(p.y+12 for p in proposal.positions.values()) + 10 <= 161


@pytest.mark.parametrize("lanes,levels,accepted", [(6,5,True),(8,4,False)])
def test_rewire_protects_registers_and_final_hold_gate(tmp_path,lanes,levels,accepted):
    graph = _read(tmp_path,*_lanes(lanes,levels))
    part,_ = _routed(graph,low=True,budget=64,port_budget=120,domain_budget=128,dense=True,inline=True)
    ctx = facade._Context(part.plan,-61,287)
    old = part.placed
    new = wires.shorten_groups(ctx,old)
    assert new.unique_blocks < old.unique_blocks
    assert new.exposed_ports == old.exposed_ports and new.terminals==old.terminals
    trial = BoundedPartition(graph,part.plan,new,-61,287)
    trial.audit()
    assert trial.input_clock_loads()==part.input_clock_loads()
    before,after = [analyze_register_timing(part.plan,n,period_ticks=1024) for n in (old,new)]
    assert after["complete"] and after["hold_ok"] and after["setup_ok"]
    assert after["minimum_clock_period_ticks"]<=before["minimum_clock_period_ticks"]
    # A faster combinational path may still reduce the shortest-path
    # margin. The complete processor must reject that local improvement.
    assert (after["minimum_hold_margin_ticks"]>=before["minimum_hold_margin_ticks"]) is accepted
    assert _preserves_timing(before,after) is accepted
    for key,tile in new.all_modules().items():
        first = old.all_modules()[key]
        assert first.clock_delays==tile.clock_delays and first.overrides==tile.overrides
        for n in tile.physical.nets:
            if any(p.name in tile.physical.cell_types and tile.physical.cell_template(p.name).edge_triggered
                   for p in (n.source,*n.sinks)):
                assert list(iter_net_delays(first,n))==list(iter_net_delays(tile,n))


@pytest.mark.parametrize("part,fold,middle",[("u_cpu",False,True),("u_gpu",True,1),("u_input",True,True)])
def test_middle_recipe_requires_explicit_eligible_processor(tmp_path,part,fold,middle):
    with pytest.raises(ValueError,match="folded processor"):
        recenter({},part,tmp_path/"untouched",fold=fold,middle=middle)
    assert not (tmp_path/"untouched").exists()


def _register_array(tmp_path):
    graph = _read(tmp_path,*_lanes(4,4))
    plan = build_plan(graph,cell_budget=4,boundary_budget=128,domain_budget=128,arity=4,
                      ports_at_root=True,shared_prefix_budget=4096,prefix_banks=None,
                      facade=True,port_budget=64)
    ctx = placement_restart._routing_context(plan,-61,287,low_profile=True,dense_logic=True,
                compact_io=True,compact_wiring=True,clock_only_padding=True,group_port_nets=True)
    ctx.native_layout = ctx.stacked_rows = True
    root = plan["root_cluster"]
    children = []
    for cid in ctx.clusters[root]["children"]:
        groups = ctx.clusters[cid]["children"]
        if not groups:
            children.append(placement_restart._leaf(ctx,cid,265))
            continue
        leaves = tuple(placement_restart._leaf(ctx,k,244) for k in groups)
        parts = trial_children(ctx,cid,leaves)
        options = stacks._choices(ctx,cid,parts,265,pairs=True)
        trial = stacks._connect(ctx,cid,parts,265,options[0],100)
        assert trial is not None
        children.append(finish_parent(trial))
    placed = facade._parent(ctx,root,tuple(children),287)
    return BoundedPartition(graph,plan,placed,-61,287)


def test_four_rows_reconnect_the_exact_data_paths_and_clock(tmp_path):
    part = _register_array(tmp_path)
    part.audit()
    assert part.input_clock_loads()["clk",0][1]==8
    assert len(_literal_states(part.iter_placements()))==part.placed.unique_blocks
    assert len(list(iter_route_delays(part.plan,part.placed)))==part.plan["summary"]["original_sink_uses"]
    report = analyze_register_timing(part.plan,part.placed,period_ticks=512)
    assert report["registers"]==8 and report["hold_ok"] and report["clock_period_ok"]
    group, = [c for c in part.placed.children if c.children]
    assert group.packing["horizontal_layout"]=="middle-stack"
    assert len({c.bounds.min.y for c in group.children})==2


def test_both_tiers_capture_and_retire_registered_words(tmp_path):
    part = _register_array(tmp_path)
    start = part.bounds.min
    unit = part.translated(Vec3(16-start.x,16-start.y,16-start.z))
    inputs = {f"{k}{j}":p for k,pins in unit.input_ports.items() for j,p in enumerate(pins)}
    outputs = {f"q{j}":p for j,p in enumerate(unit.output_ports["q"])}
    ticks = part.input_clock_loads()["clk",0][0]+256
    def bits(key,value):
        return {f"{key}{j}":bool(value & (1<<j)) for j in range(4)}
    steps = []
    for data in (15,0,7,11,6):
        steps.append(dict(ticks=ticks,drive=bits("d",data)))
        for _ in range(2):
            data &= (data<<1)|(data>>3)
            steps.extend((dict(ticks=ticks,drive={"clk0":True}),dict(ticks=ticks,drive={"clk0":False})))
        steps[-1]["expect"] = bits("q",data)
    result = run_case(unit.iter_placements(),inputs,outputs,steps,initial_ticks=ticks*2)
    assert not result["has_pending_ticks_after_scenario"]
