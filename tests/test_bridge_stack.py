"""The low display placement is private to the complete two-stage bridge."""
from contextvars import Context
from types import SimpleNamespace

import pytest

from shamaos.hardware.bridge_stack import _check_ports, check_bridge_timing
from shamaos.hardware.parent_density import bridge_columns, export_columns
from shamaos.hardware.partition_placement import PlacementError
from shamaos.model import Vec3
from shamaos.port_shelf import recenter


@pytest.mark.parametrize("ports",[545,559])
def test_short_display_columns_only_apply_to_the_exact_local_handoff(ports):
    child = SimpleNamespace(exposed_ports={key:Vec3(0,0,0) for key in range(ports)})
    requests = [(0,key) for key in range(559)]
    wide = export_columns(requests)
    short = export_columns(requests,pitch=2)
    assert len(set(wide.values()))==len(set(short.values()))==559
    assert max(wide.values())-min(wide.values())==3*558
    assert max(short.values())-min(short.values())==2*558
    with bridge_columns((child,)):
        assert export_columns(requests)==short==export_columns(reversed(requests))
        assert Context().run(export_columns,requests)==wide
        for wrong in (requests[:-1], [(1,0),*requests[1:]], [requests[1],*requests[1:]]):
            with pytest.raises(ValueError,match="guarded display"):
                export_columns(wrong)
    assert export_columns(requests)==wide
    with pytest.raises(ValueError,match="guarded display"), bridge_columns((child,)):
        export_columns(requests[:-1])
    assert export_columns(requests)==wide


def test_only_the_folded_middle_display_can_request_this_pose(tmp_path):
    target = tmp_path/"guarded.pickle"
    pins = dict(top="shama_display_bridge")
    for fold,middle in ((False,False),(True,False),(False,True),(1,True),(True,1)):
        with pytest.raises(ValueError):
            recenter(pins,"u_display_bridge",target,fold=fold,middle=middle)
    with pytest.raises(ValueError,match="unrecognized"):
        recenter(dict(top="shama_gpu"),"u_display_bridge",target,fold=True,middle=True)
    assert not target.exists()
    target.write_bytes(b"pinned")
    with pytest.raises(ValueError,match="empty temporary"):
        recenter(pins,"u_display_bridge",target,fold=True,middle=True)
    assert target.read_bytes()==b"pinned"


def _ports():
    inputs = dict(clk=1,rst=1,pixel_row=8,pixel_column=4,pixel_data=32,pixel_valid=1,row_ready=1)
    outputs = dict(pixel_ready=1,pixel_drained=1,row_data=320,row_index=8,row_select=180,row_commit=1)
    return [dict(kind="port",port_name=k,port_index=i,direction=d)
            for d,ports in (("input",inputs),("output",outputs))
            for k,n in ports.items() for i in range(n)]


def test_display_requires_all_scanout_bits_and_directions():
    signals = _ports()
    ctx = SimpleNamespace(plan=dict(entities=signals))
    _check_ports(ctx)
    for change in (dict(port_index=1),dict(direction="input"),dict(port_name="pixel_valid")):
        ctx.plan["entities"] = [*signals[:-1],dict(signals[-1],**change)]
        with pytest.raises(PlacementError,match="complete guarded"):
            _check_ports(ctx)


def test_local_display_timing_checks_each_output_and_lamp_window():
    launches = [dict(port=e["port_name"],index=e["port_index"],clock=dict(port="clk",index=0),
                     mixed_clocks=False,generated_clock=False,min_ticks=60,max_ticks=80)
                for e in _ports() if e["direction"]=="output"]
    def check(rows):
        check_bridge_timing(dict(register_to_output=rows,minimum_clock_period_ticks=486))
    check(launches)
    with pytest.raises(PlacementError,match="missing"):
        check(launches[:-1])
    for bad in (dict(mixed_clocks=True),dict(generated_clock=True),dict(clock=None),dict(max_ticks=59)):
        with pytest.raises(PlacementError,match="ambiguous"):
            check([dict(launches[0],**bad),*launches[1:]])
    with pytest.raises(PlacementError,match="ambiguous"):
        check([launches[1],*launches[1:]])
    for key in ("row_data","row_select"):
        with pytest.raises(PlacementError,match="lock timing"):
            check([dict(e,max_ticks=800) if e["port"]==key and e["index"]==0 else e for e in launches])


def test_two_display_stacks_keep_directed_signals_and_all_clock_leaves(tmp_path):
    from shamaos.bounded_system import BoundedPartition
    from shamaos.hardware.bridge_stack import _row
    from shamaos.hardware.partition_placement import _literal_states
    from shamaos.hardware.route_timing import iter_route_delays
    from test_port_shelf import _example

    graph,ctx,base = _example(tmp_path)

    def uses(node):
        return [(r.bit,r.source,r.sink,r.is_clock) for r in iter_route_delays(ctx.plan,node)]

    expected = uses(base)
    core, lower, upper = base.children
    columns = ((core,lower),(upper,))
    with pytest.raises(PlacementError,match="reserved levels"):
        _row(ctx,base,columns,ctx.minimum_y+10,27)
    with pytest.raises(PlacementError,match="reserved levels"):
        _row(ctx,base,((core,lower),),285,27)
    trial = _row(ctx,base,columns,285,27)
    part = BoundedPartition(graph,ctx.plan,trial,-61,285)
    part.audit()
    assert uses(trial)==expected
    assert part.input_clock_loads()["clk",0][1]==20
    assert len(_literal_states(trial.iter_placements()))==trial.unique_blocks
    assert len({p.bounds.min.y for p in trial.children})==2
    assert all(p.z==trial.bounds.max.z for p in trial.exposed_ports.values())
