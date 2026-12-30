"""Only the straight connections in an isolated bank may omit their own trunk."""


from shamaos import placement_restart as restart
from shamaos.bounded_system import BoundedPartition
from shamaos.hardware.io_compaction import _port_group
from shamaos.hardware.partition_placement import _literal_states
from shamaos.hardware.register_timing import analyze_register_timing
from shamaos.hardware.route_timing import iter_route_delays
from shamaos.hardware.tiered_layout import straight_ports
from test_io_compaction import _registers


def test_native_port_banks_keep_all_clock_branches_and_signal_lanes(tmp_path):
    graph,ctx,root,_ = _registers(tmp_path,20,4)
    ctx.low_profile = ctx.dense_logic = ctx.dense_leaves = True
    ctx.native_layout = ctx.stacked_rows = ctx.compact_wiring = True
    groups = []
    def visit(i,maximum):
        ids = ctx.clusters[i]["children"]
        if not ids:
            return restart._leaf(ctx,i,maximum)
        children = tuple(visit(j,maximum-ctx.route_height(i)) for j in ids)
        if _port_group(ctx,i):
            group = straight_ports(ctx,i,children,maximum)
            assert group is not None and group.packing["straight_ports"]
            assert group.packing["vertical_tiers"] == 1
            assert set(group.exposed_ports)==_port_group(ctx,i)
            assert all(p.z==group.bounds.max.z for p in group.exposed_ports.values())
            assert sum(1 for _ in _literal_states(group.iter_placements())) == group.unique_blocks
            groups.append(group)
            return group
        return restart._join(ctx,i,children,maximum,shorter_row=True,stacked_logic=True)
    placed = visit(root,285)
    partition = BoundedPartition(graph,ctx.plan,placed,-61,285)
    partition.audit()
    report = analyze_register_timing(ctx.plan,placed,period_ticks=65536)
    assert report["registers"]==20 and report["setup_ok"] and report["hold_ok"]
    assert groups and sum(item.packing["direct_data_runs"] for item in groups)>0
    assert len(list(iter_route_delays(ctx.plan,placed))) == ctx.plan["summary"]["original_sink_uses"]


def test_stairs_in_different_banks_are_assigned_from_top_to_bottom(monkeypatch):
    from shamaos.hardware import parent_density
    from shamaos.hardware.external_router import _PrefixReservations
    from shamaos.model import Vec3
    from test_dense_routes import _contacts

    seen = []
    plan = parent_density._plan_escapes
    def trace(points,*args,**options):
        seen.extend(p.y for p in points)
        return plan(points,*args,**options)
    monkeypatch.setattr(parent_density,"_plan_escapes",trace)
    nets = [_contacts(Vec3(i*64,h,0),Vec3(i*64,h,42),bit=4+i)
            for i,h in enumerate((-51,-32,-18,-27))]
    pins = [p.pos for item in nets for n in item.nets for p in (n.source,*n.sinks)]
    access = {p:("north",) if p.z else ("south",) for p in pins}
    wires,direct = parent_density.parent_escapes(nets,access,(),0,
        _PrefixReservations(pins,()),set(),set(),-60,{},None,[0,1,0,1],False)
    assert not direct and set(wires)==set(pins)
    assert seen==sorted((p.y for p in pins),reverse=True)
