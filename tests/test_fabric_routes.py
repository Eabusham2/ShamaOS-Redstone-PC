"""Physical and analytical checks on small external wiring fixtures."""
from dataclasses import replace
from random import Random

import pytest

from shamaos.hardware.external_router import ExternalNet, _plan_escapes, iter_external_router
from shamaos.hardware.fabric_routes import _assign, _bounds, iter_fabric_routes, plan_fabric_routes
from shamaos.hardware.memory import DUST, SUPPORT, MemoryBankSpec
from shamaos.hardware.partition_placement import _literal_states
from shamaos.model import Box, Placement, Vec3
from shamaos.worldio import WorldWriteError


def _literal_ticks(states, source, sink):
    """Walk the final active positions and enforce diode direction on both faces."""
    directions = {(1, 0): "west", (-1, 0): "east", (0, 1): "north", (0, -1): "south"}
    pending = [(source, 0)]
    seen = set()
    while pending:
        point, ticks = pending.pop()
        if point == sink:
            return ticks
        if point in seen:
            continue
        seen.add(point)
        for (dx, dz), facing in directions.items():
            for dy in (-1, 0, 1):
                nxt = point.offset(dx, dy, dz)
                if nxt not in states or states[nxt] == SUPPORT or nxt in seen:
                    continue
                if any(dict(states[p].properties).get("facing", facing) != facing for p in (point, nxt)):
                    continue
                pending.append((nxt, ticks + int(dict(states[nxt].properties).get("delay", 0))))
    pytest.fail(f"no directed wire from {source} to {sink}")


def _check_emission(plan):
    blocks = list(plan.iter_placements())
    states = _literal_states(iter(blocks))
    report = plan.report()
    assert report["emitted_route_placements"] == len(blocks)
    chunks = {(p.x // 16, p.z // 16) for p in states}
    regions = {(x // 32, z // 32) for x, z in chunks}
    assert report["exact_chunk_count"] == report["minimum_route_chunks"] == len(chunks)
    assert report["minimum_route_region_bytes"] == len(chunks) * 4096 + len(regions) * 8192
    for axis in "xyz":
        coordinates = [getattr(p, axis) for p in states]
        assert report[f"route_{axis}_bounds"] == [min(coordinates), max(coordinates)]
    paths = list(plan.iter_delays())
    assert [(row.name, row.source, row.sink) for row in paths] == [
        (net.name, sink, net.source) if net.wired_or else (net.name, net.source, sink)
        for net in plan.nets for sink in net.sinks]
    for row in paths:
        assert row.ticks == _literal_ticks(states, row.source, row.sink)
    assert report["maximum_single_net_repeater_ticks"] == max(r.ticks for r in paths)
    assert report["route_validity_verified"] is report["runtime_verified"] is False


def test_sweep_reuses_only_disjoint_escaped_intervals_and_shortens_both_branches():
    # The first two unescaped X intervals are disjoint. Their very different
    # stair rises make the actual horizontal trunks overlap.
    nets = [ExternalNet("a", Vec3(0, 0, 0), (Vec3(40, 0, 80),)),
            ExternalNet("b", Vec3(48, 15, 0), (Vec3(88, 15, 80),)),
            ExternalNet("c", Vec3(160, 0, 0), (Vec3(192, 0, 80),))]
    plan = plan_fabric_routes(nets, branch_y=20, trunk_y=24)
    assert plan.track_zs == (-10, -14, -10)
    assert plan.report()["reused_tracks"] == 1
    assert plan.escapes == _plan_escapes([p for n in nets for p in (n.source, *n.sinks)], 20)
    for net, z in zip(nets, plan.track_zs, strict=True):
        assert all(plan.escapes[p].escape_z - z >= 16 for p in (net.source, *net.sinks))
    assert len(set(z % 4 for z in plan.track_zs)) == 1
    assert plan.report()["emitted_route_placements"] < sum(
        1 for _ in iter_external_router(nets, branch_y=20, trunk_y=24)) // 10
    _check_emission(plan)
    # A separately compensated clock can extend north and retain an exact box.
    tracks = (-50, *plan.track_zs[1:])
    extended = replace(plan, track_zs=tracks, bounds=_bounds(plan.escapes, tracks, 20, 24))
    assert extended.bounds.min.z == -50
    _check_emission(extended)


def test_sparse_sweep_matches_direct_search_with_overlapping_and_released_rows():
    rng = Random(404)
    for _ in range(12):
        spans = []
        for i in range(50):
            x = rng.randint(-150, 150)
            spans.append((x, x + rng.randint(0, 90), rng.randint(-30, 30), i))
        tracks = _assign(spans, 4)
        phase = min(limit for _, _, limit, _ in spans) % 4
        ends = {}
        for x, end, limit, i in sorted(spans):
            z = limit - (limit - phase) % 4
            while z in ends and x < ends[z] + 4:
                z -= 4
            assert tracks[i] == z
            ends[z] = end


def test_dense_north_search_keeps_first_feasible_landing_beyond_lane_128():
    source = Vec3(0, 0, 0)
    net = ExternalNet("bus", source, tuple(Vec3(40 * i, 0, 0) for i in range(1, 129)))
    # Only the rising X leg is blocked. The flat north lead remains clear.
    box = Box(Vec3(14, 2, -768), Vec3(16, 16, 0))
    plan = plan_fabric_routes([net], branch_y=20, trunk_y=24,
                              access={source: ("north",)}, obstacle_bounds=[box])
    assert len(plan.escapes) == 129
    assert plan.escapes[source].escape_z == -774
    assert plan.track_zs == (-790,)


@pytest.mark.parametrize("base", [None, -4])
def test_all_access_modes_mixed_directions_and_wired_or(base):
    a, b, c = Vec3(-120, 0, -176), Vec3(-40, 0, 150), Vec3(-280, -10, 100)
    d, e, f = Vec3(80, 0, -170), Vec3(200, 0, 180), Vec3(320, 0, 210)
    nets = [ExternalNet("fanout", a, (b, c)), ExternalNet("return", d, (e, f), wired_or=True)]
    access = {a: ("west",), b: ("north",), c: ("east",), d: ("south",),
              e: ("wall-south",), f: ("wall-north",)}
    options = dict(branch_y=36, trunk_y=40, track_base_z=base, track_spacing=8, access=access)
    plan = plan_fabric_routes(nets, **options)
    assert list(iter_fabric_routes(nets, **options)) == list(plan.iter_placements())
    if base is not None:
        assert plan.track_zs == (-4, 4)
        assert {e.branch_direction for e in plan.escapes.values()} == {-1, 1}
        assert list(iter_external_router(nets, **options)) == list(plan.iter_placements())
    _check_emission(plan)


def test_real_memory_fanout_read_return_panel_and_control_faces_on_global_planes():
    from shamaos.hardware.controls import control_bounds, control_ports, control_route_access, iter_controls
    from shamaos.hardware.display import (
        LampPanelSpec, iter_panel_terminal_keepouts, panel_bounds, panel_ports, panel_route_access,
    )
    from shamaos.hardware.memory_backbone import (
        StackedMemoryTileSpec, iter_stacked_tile_terminal_keepouts, stacked_tile_bounds, stacked_tile_ports,
    )
    tile = StackedMemoryTileSpec(MemoryBankSpec(words=2, word_bits=8), banks=2)
    memory = (Vec3(600, -56, 512), Vec3(900, -56, 512))
    pins = [stacked_tile_ports(m, tile) for m in memory]
    panel, screen = LampPanelSpec(4, 2, 3, 2, "upright"), Vec3(120, -54, 512)
    console = Vec3(-850, -56, 0)
    logic = [Vec3(-400 + 8 * i, -55, -60) for i in range(4)]
    nets = [ExternalNet("write", logic[0], tuple(p.write_data[0] for p in pins)),
            ExternalNet("read", logic[1], tuple(p.selected_word[0] for p in pins), wired_or=True),
            ExternalNet("display", logic[2], (panel_ports(screen, panel).data_in[0],)),
            ExternalNet("power", control_ports(console).power, (logic[3],))]
    access = control_route_access(console) | panel_route_access(screen, panel) | dict.fromkeys(logic, ("south",))
    owners = {nets[2].sinks[0]: panel_bounds(screen, panel), nets[3].source: control_bounds(console)}
    obstacles = [*iter_controls(console), *iter_panel_terminal_keepouts(screen, panel)]
    for m, ports in zip(memory, pins, strict=True):
        write, read = ports.write_data[0], ports.selected_word[0]
        access.update({write: ("north",), read: ("south",)})
        owners[write] = owners[read] = stacked_tile_bounds(m, tile)
        obstacles.extend(iter_stacked_tile_terminal_keepouts(m, tile))
    plan = plan_fabric_routes(nets, obstacles=iter(obstacles), access=access, minimum_y=-60,
                              endpoint_bounds=owners, obstacle_bounds=iter(set(owners.values())))
    assert plan.bounds.min.y >= -60 and plan.bounds.max.y == 319
    assert (plan.branch_y, plan.trunk_y) == (315, 319)
    _check_emission(plan)


def test_guards_for_duplicate_terminals_planes_landing_and_border():
    p = Vec3(0, 0, 0)
    net = ExternalNet("signal", p, (p.offset(dx=64, dz=80),))
    with pytest.raises(ValueError, match="repeated endpoint"):
        plan_fabric_routes([net, replace(net, name="reuse")])
    with pytest.raises(ValueError, match="spacing"):
        plan_fabric_routes([net], track_spacing=3)
    with pytest.raises(ValueError, match="integer"):
        plan_fabric_routes([net], track_base_z=True)
    with pytest.raises(ValueError, match="build height"):
        plan_fabric_routes([net], maximum_y=318)
    with pytest.raises(ValueError, match="support would violate"):
        plan_fabric_routes([net], minimum_y=0)
    with pytest.raises(WorldWriteError, match="world border"):
        plan_fabric_routes([net], track_base_z=-30_000_000)
    assert plan_fabric_routes([]).report()["exact_chunk_count"] == 0


def test_terminal_halo_and_upper_route_keepouts_are_not_skipped():
    p = Vec3(0, 0, 0)
    net = ExternalNet("signal", p, (p.offset(dx=64, dz=80),))
    options = dict(branch_y=20, trunk_y=24, access={p: ("north",)})
    with pytest.raises(ValueError, match="cannot isolate"):
        plan_fabric_routes([net], obstacles=[Placement(p.offset(dx=1, dz=-2), DUST, "live")], **options)
    plan = plan_fabric_routes([net], **options)
    trunk = Vec3(plan.escapes[p].branch_x + 20, 24, plan.track_zs[0])
    with pytest.raises(ValueError, match="obstacle"):
        plan_fabric_routes([net], obstacles=[Placement(trunk.offset(dz=-1), DUST, "live")], **options)
    with pytest.raises(ValueError, match="keepout"):
        plan_fabric_routes([net], obstacle_bounds=[Box(trunk, trunk)], **options)


@pytest.mark.parametrize("wired_or",[False,True])
def test_short_branches_keep_real_diode_between_the_two_stairs(wired_or):
    source = Vec3(-20,-59,10)
    sinks = (Vec3(20,-59,10),Vec3(60,-59,10))
    net = ExternalNet("data",source,sinks,wired_or=wired_or)
    common = dict(branch_y=-51,trunk_y=-47,minimum_y=-60)
    before = plan_fabric_routes([net], **common)
    plan = plan_fabric_routes([net],short_landings=True,**common)
    _check_emission(plan)
    assert plan.track_zs[0] == before.track_zs[0]+4
    assert plan.report()["emitted_route_placements"] == before.report()["emitted_route_placements"]-24
    states = _literal_states(plan.iter_placements())
    for p in (source,*sinks):
        path = plan.escapes[p]
        assert path.escape_z - plan.track_zs[0] == 12
        repeater = states[Vec3(path.branch_x,plan.branch_y,plan.track_zs[0]+5)]
        assert repeater.name == "minecraft:repeater"
        assert dict(repeater.properties)["facing"] == ("south" if (p==source) != wired_or else "north")
