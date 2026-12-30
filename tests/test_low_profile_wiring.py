"""Measure both layouts with the same pins, gates and routed clock domains."""
from functools import partial

import pytest

from shamaos import placement_restart as restart
from shamaos.bounded_system import BoundedPartition
from shamaos.hardware import bounded_facade as facade
from shamaos.hardware.partition_planner import build_plan
from shamaos.hardware.partition_placement import _literal_states
from shamaos.hardware.route_timing import input_clock_loads, iter_route_delays
from shamaos.hardware.track_compaction import compact_data_branches
from shamaos.placement_footprint import ChunkFootprint
from test_io_compaction import _registers


def _routed(graph, *, low, budget=4, limit=4096, short_landings=None, dense=False,
            port_budget=8, domain_budget=64, inline=False, native=False):
    plan = build_plan(graph, cell_budget=budget, boundary_budget=128, domain_budget=min(limit, domain_budget),
                      arity=4, shared_prefix_budget=limit, prefix_banks=None,
                      ports_at_root=True, facade=True, port_budget=port_budget, dense_groups=dense,
                      inline_ports=inline)
    ctx = facade._Context(plan, -61, 287)
    ctx.compact_routes = ctx.group_port_nets = ctx.clock_only_padding = True
    ctx.compact_wiring = ctx.compact_io = True
    ctx.low_profile = low
    ctx.native_layout = native
    if dense:
        ctx.dense_logic = ctx.dense_leaves = True
    ctx.finalize_tracks = partial(compact_data_branches, clock_bits=set(ctx.clock_signals),
                                  short_landings=low if short_landings is None else short_landings,
                                  clock_port_entities=ctx.clock_port_entities)

    def visit(cid, ceiling):
        group = ctx.clusters[cid]["children"]
        if not group:
            return restart._leaf(ctx, cid, ceiling)
        children = tuple(visit(child, ceiling-ctx.route_height(cid)) for child in group)
        return restart._join(ctx, cid, children, ceiling, shorter_row=True, stacked_logic=dense)

    tree = visit(plan["root_cluster"], 287)
    part = BoundedPartition(graph, plan, tree, -61, 287)
    part.audit()
    projection = ChunkFootprint()
    part.add_footprint(projection)
    return part, projection.report()["occupied_horizontal_chunks"]


@pytest.mark.parametrize("count,limit", [(12, 4096), (20, 4096), (12, 24)])
def test_elevated_terminals_and_shorter_climbs_keep_complete_pins(tmp_path, count, limit):
    graph, *_ = _registers(tmp_path, count, 8)
    old, before = _routed(graph, low=False, limit=limit)
    part, after = _routed(graph, low=True, limit=limit)
    assert part.plan["summary"] == old.plan["summary"]
    assert part.bounds.min.y == -60 and part.bounds.max.y <= 287
    assert all(p.y == part.bounds.max.y - 10 for p in part.placed.exposed_ports.values())
    literal = _literal_states(part.placed.iter_placements())
    assert len(literal) == part.placed.unique_blocks
    assert len({(p.x // 16, p.z // 16) for p in literal}) == after
    assert input_clock_loads(part.plan, part.placed)["clk",0][1] == count
    assert len(list(iter_route_delays(part.plan, part.placed))) == part.plan["summary"]["original_sink_uses"]
    print("registers", count, "limit", limit, "chunks", before, after,
          "blocks", old.placed.unique_blocks, part.placed.unique_blocks)
    assert after < before
    assert part.placed.unique_blocks < old.placed.unique_blocks


@pytest.mark.parametrize("count", (8,12))
def test_short_turns_are_actual_repeater_savings_with_no_lost_registers(tmp_path,count):
    from shamaos.hardware.register_timing import analyze_register_timing
    graph, *_ = _registers(tmp_path,count,8)
    before, n = _routed(graph,low=True,short_landings=False)
    after, m = _routed(graph,low=True,short_landings=True)
    a = analyze_register_timing(before.plan,before.placed)
    b = analyze_register_timing(after.plan,after.placed)
    assert b["registers"] == a["registers"] == count
    assert b["hold_ok"] and b["minimum_period_ticks"] <= a["minimum_period_ticks"]
    assert after.bounds.size.z < before.bounds.size.z
    assert m <= n and after.placed.unique_blocks < before.placed.unique_blocks
    if count == 8:
        assert m < n
    assert after.placed.unique_blocks == len(_literal_states(after.placed.iter_placements()))
