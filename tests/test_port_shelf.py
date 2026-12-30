"""Contact compaction is a new routed circuit and must retain every mapped bit."""
from copy import deepcopy
from dataclasses import replace

import pytest

from shamaos.bounded_system import BoundedPartition
from shamaos.hardware import bounded_facade
from shamaos.hardware.deferred_translation import finish_parent
from shamaos.hardware.partition_placement import PlacementError, _literal_states
from shamaos.hardware.register_timing import analyze_register_timing
from shamaos.hardware.route_timing import iter_route_delays
from shamaos.port_shelf import centered_root, recenter
from test_io_compaction import _registers


def _example(tmp_path):
    graph,ctx,cid,kids = _registers(tmp_path,20,4)
    ctx.low_profile = ctx.dense_logic = ctx.compact_wiring = ctx.native_layout = ctx.stacked_rows = True
    return graph,ctx,bounded_facade._parent(ctx,cid,kids,285)


def test_shelf_reconnects_all_port_groups_and_retains_clock_loads(tmp_path):
    graph,ctx,base = _example(tmp_path)
    working = deepcopy(base)
    trial = centered_root(ctx,working,285)
    assert trial.packing["io_terminal_x_span"]<trial.packing["row_terminal_x_span"]
    assert base==working
    result = finish_parent(trial)
    part = BoundedPartition(graph,ctx.plan,result,-61,285)
    part.audit()
    assert result.bounds.min.y == -60 and result.bounds.max.y <= 285
    assert part.input_clock_loads()["clk",0][1]==20
    assert set(base.exposed_ports)==set(result.exposed_ports)
    assert all(p.z==result.bounds.max.z for p in result.exposed_ports.values())
    assert len(list(iter_route_delays(ctx.plan,result)))==ctx.plan["summary"]["original_sink_uses"]
    timing = analyze_register_timing(ctx.plan,result,period_ticks=65536)
    assert timing["hold_ok"] and timing["setup_ok"]
    assert len(_literal_states(result.iter_placements()))==result.unique_blocks


def test_shelf_cannot_consume_an_incomplete_root_or_replace_the_producer(tmp_path):
    _,ctx,base = _example(tmp_path)
    with pytest.raises(PlacementError,match="all the original"):
        centered_root(ctx,replace(base,children=base.children[:-1]),285)
    with pytest.raises(ValueError,match="clear contact"):
        centered_root(ctx,base,285,clearance=1)
    file = tmp_path/"old.pickle"
    file.write_bytes(b"pinned")
    with pytest.raises(ValueError,match="empty temporary"):
        recenter(dict(top="shama_cpu"),"u_cpu",file,reserve_bytes=0)
    assert file.read_bytes()==b"pinned"
