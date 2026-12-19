"""Bounded routing proofs; these do not certify or replace full-chip routing."""
from dataclasses import replace
from functools import lru_cache
import json
from pathlib import Path
import random
import shutil

import pytest

from shamaos.hardware.local_router import compact_tile, stack_tiles
from shamaos.hardware.logic import template_for
from shamaos.model import Vec3
from shamaos.synthesis import build_physical_netlist, synthesize_json
from test_mchprs_runtime import high_runs, run_case, west_driver


@pytest.fixture(scope="module")
def pipeline(tmp_path_factory):
    yosys=shutil.which("yosys") or shutil.which("yowasp-yosys")
    if not yosys:
        pytest.skip("real Yosys is required for the mapped local routing proof")
    directory=tmp_path_factory.mktemp("local-pipeline")
    source=directory/"pipeline.sv"
    source.write_text("""module local_pipeline(input wire clk, rst, en, d, output reg [1:0] q);
always @(posedge clk) begin
    if (rst) q <= 2'b00;
    else if (en) q <= {q[0], d};
end
endmodule
""")
    mapped=synthesize_json([source],top="local_pipeline",output_json=directory/"pipeline.json",yosys=yosys)
    return build_physical_netlist(mapped,top="local_pipeline",origin=Vec3(128,32,1000))


def _prefix_domains(south_rows, *, second_height=-52):
    from shamaos.synthesis import Endpoint, PhysicalNetlist, RoutedNet

    domains, inputs, outputs, access = [], {}, {}, {}
    for index in range(10):
        name = f"b{index}"
        # Reverse the physical order in each group of five. Signals cross
        # within each group while the groups have disjoint X spans.
        group, position = divmod(index, 5)
        source = Vec3(index * 16, -52 if group == 0 else second_height, south_rows[group])
        sink = Vec3((5 * group + 4 - position) * 16, -52, 160)
        inputs[name], outputs[name] = source, sink
        access[source], access[sink] = ("south",), ("north",)
        net = RoutedNet(index, Endpoint(name, "I", source, True),
                        (Endpoint(name, "O", sink, False),), 0)
        domains.append(PhysicalNetlist(name, Vec3(0, -53, 0), {}, {},
            {"I": (source,)}, {"O": (sink,)}, (net,), (), minimum_build_y=-60))
    return domains, inputs, outputs, access


def test_related_interface_contacts_share_one_track_without_reordering_buses():
    from shamaos.hardware.partition_placement import _leaf_literal_summary, _literal_states
    from shamaos.synthesis import Endpoint, PhysicalNetlist, RoutedNet

    base = Vec3(-200, -61, 72)
    inputs = tuple(base.offset(4*i, 1) for i in range(65))
    outputs = tuple(base.offset(4*i, 1) for i in range(65, 131))
    nets = tuple(RoutedNet(i, Endpoint(f"port:in[{i}]", "in", inputs[i], True),
        tuple(Endpoint(f"port:out[{j}]", "out", outputs[j], False)
              for j in ([63-i, 64] if i == 0 else [63-i])), 0) for i in range(64))
    tie = (outputs[-1],)
    netlist = PhysicalNetlist("ports", base, {}, {}, {"in": inputs}, {"out": outputs},
                              nets, tie, minimum_build_y=-61, north_constant_high=tie)
    old = compact_tile(netlist)
    new = compact_tile(netlist, group_port_nets=True)
    assert set(new.tracks.values()) == {0} and max(old.tracks.values()) > 1
    assert _leaf_literal_summary(new)[1] < _leaf_literal_summary(old)[1]
    assert len(_literal_states(new.iter_placements())) == _leaf_literal_summary(new)[1]
    ports = new.physical
    assert len(set(ports.input_ports["in"] + ports.output_ports["out"])) == 131
    assert ports.constant_high == ports.north_constant_high == (ports.output_ports["out"][-1],)
    for i, net in enumerate(ports.nets):
        assert net.source.pos == ports.input_ports["in"][i]
        assert net.sinks[0].pos == ports.output_ports["out"][63-i]
        assert net.sinks[0].pos.x == net.source.pos.x + 4
    assert ports.nets[0].sinks[1].pos == ports.output_ports["out"][64]


def _clock_fanout():
    """A two-sided trunk with a non-clock tap (b9) between the source and b8."""
    from shamaos.hardware.external_router import _Escape
    from shamaos.hardware.local_router import LocalTile

    domains, _, _, _ = _prefix_domains((0, 0))
    source = domains[4].nets[0].source
    sinks = tuple(domains[i].nets[0].sinks[0] for i in (8, 3, 9, 1, 6))
    net = replace(domains[4].nets[0], sinks=sinks)
    physical = replace(domains[4], nets=(net,), output_ports={"O": tuple(s.pos for s in sinks)})
    escapes = {e.pos: _Escape(e.pos, e.pos.z + (6 if e.is_source else -6), e.pos.x + 16)
               for e in (source, *sinks)}
    return LocalTile(physical, escapes, {net.bit: 2}, -28, -36, -32)


def test_balance_net_preserves_literal_clock_plan_and_order():
    from shamaos.hardware.memory import repeater

    tile = _clock_fanout()
    net, = tile.physical.nets
    right, left, _, near, far = net.sinks
    original = list(tile.iter_placements())
    # The tail mapping deliberately disagrees with net order. Values below
    # are from the original materialized routes, including the repeater at z=-6.
    tails = {far.pos: 48, near.pos: 5, left.pos: 10, right.pos: 0}
    expected = {Vec3(x, -36, z): repeater("south", delay=d)
                for x, delays in ((112, [4]*13 + [2]), (32, [4]*10 + [2]), (64, [4]*12 + [3]))
                for z, d in enumerate(delays, -15)}
    for _ in range(2):
        tile.balance_net(net.bit, tails)
        report = tile.clock_delays[net.bit]
        assert list(report["unbalanced_repeater_delay"].items()) == [
            ("b8", 34), ("b3", 46), ("b1", 37), ("b6", 86)]
        assert report["balanced_repeater_delay"] == 86
        assert list(tile.overrides.items()) == list(expected.items())
        assert tile._balanced_positions == {net.bit: set(expected)}
        assert list(tile.iter_placements()) == [
            replace(p, block=expected.get(p.pos, p.block)) for p in original]
    tile.balance_net(net.bit, {right.pos: 0})
    assert tile.overrides == {} and tile._balanced_positions == {net.bit: set()}
    assert list(tile.iter_placements()) == original


def test_balance_net_failure_preserves_previous_match():
    from copy import deepcopy
    from shamaos.hardware.local_router import ClockCapacityError

    tile = _clock_fanout()
    net, = tile.physical.nets
    right, left, other, near, far = net.sinks
    tile.balance_net(net.bit, {right.pos: 0, far.pos: 8})
    before = deepcopy((list(tile.overrides.items()), tile._balanced_positions, tile.clock_delays))
    # The first leaf can be padded, but the second exhausts its last candidate.
    with pytest.raises(ClockCapacityError) as failure:
        tile.balance_net(net.bit, {right.pos: 950, left.pos: 0, near.pos: 5, far.pos: 1000})
    error = failure.value
    assert (error.tile, error.bit, error.sink, error.remaining_delay) == (tile.physical.top, net.bit, left, 368)
    assert (list(tile.overrides.items()), tile._balanced_positions, tile.clock_delays) == before
    # Even a sink without a clock tail must still have a valid route.
    tile.escapes[other.pos] = replace(tile.escapes[other.pos], branch_x=other.pos.x)
    with pytest.raises(ValueError, match="X stair needs"):
        tile.balance_net(net.bit, {right.pos: 0})
    assert (list(tile.overrides.items()), tile._balanced_positions, tile.clock_delays) == before


def test_balance_net_long_flat_branches_have_bounded_peak_memory():
    import tracemalloc
    from shamaos.hardware.local_router import ClockCapacityError

    tile = _clock_fanout()
    net, = tile.physical.nets
    right, left, _, near, far = net.sinks
    tile.track_base_z -= 4096
    already_tracing = tracemalloc.is_tracing()
    if not already_tracing:
        tracemalloc.start()
    try:
        tracemalloc.reset_peak()
        initial, _ = tracemalloc.get_traced_memory()
        tile.balance_net(net.bit, {right.pos: 0, left.pos: 10, near.pos: 5, far.pos: 48})
        # Impossibly long tails must not stage every usable position on the branch.
        with pytest.raises(ClockCapacityError):
            tile.balance_net(net.bit, {right.pos: 0, far.pos: 100000})
        _, peak = tracemalloc.get_traced_memory()
    finally:
        if not already_tracing:
            tracemalloc.stop()
    assert tile.clock_delays[net.bit]["balanced_repeater_delay"] == 905
    assert len(tile.overrides) == 38
    assert peak - initial < 1024 * 1024


def test_clock_trunk_matches_literal_repeater_gaps():
    from shamaos.hardware.external_router import _trunk
    from shamaos.hardware.local_router import _clock_trunk_delays, _trunk_gaps

    source = Vec3(-35, 14, -64)
    rng = random.Random(312)
    # Distant taps at regular refresh positions shift the following phase.
    # Adjacent taps also forbid the usual extra repeater before a sink.
    layouts = [[], [0, 0], [523, -502, 501, 502, -501, 501, 513, -503, -514, 0]]
    layouts.extend([rng.randint(-85, 85) for _ in range(rng.randrange(30))] for _ in range(60))
    for offsets in layouts:
        sinks = tuple(source.offset(x) for x in offsets)
        literal = {p.pos.x for p in _trunk(source, sinks, component="clock")
                   if p.block.name == "minecraft:repeater"}
        planned = []
        for _, tap, step, first, count, extra in _trunk_gaps(source, sinks):
            planned.extend(first + 10 * i * step for i in range(count))
            if extra:
                planned.append(tap - step)
        assert sorted(planned) == sorted(literal)
        expected = {p.x: sum(min(source.x, p.x) < x < max(source.x, p.x) for x in literal)
                    for p in (source, *sinks)}
        assert list(_clock_trunk_delays(source, sinks).items()) == list(expected.items())
    with pytest.raises(ValueError, match="trunk points must share Y/Z"):
        _clock_trunk_delays(source, (source.offset(dz=1),))
    with pytest.raises(TypeError, match="integer"):
        _clock_trunk_delays(source, (source.offset(dx=20.0),))


def test_balance_net_validates_integer_flat_coordinates_before_capacity():
    tile = _clock_fanout()
    net, = tile.physical.nets
    right, left, other, *_ = net.sinks
    tile.escapes[other.pos] = replace(tile.escapes[other.pos], escape_z=154.0)
    with pytest.raises(TypeError, match="integer"):
        tile.balance_net(net.bit, {right.pos: 10_000, left.pos: 0})
    assert not tile.overrides and not tile.clock_delays


def _literal_clock_plan(tile, net, tails):
    """Reference the emitted placements, independent of both interval calculations."""
    from shamaos.hardware.external_router import _trunk
    from shamaos.hardware.local_router import ClockCapacityError
    from shamaos.hardware.memory import DUST, repeater

    trunks, delays, slots = {}, {}, {}
    for endpoint in (net.source, *net.sinks):
        trunk, blocks = tile.endpoint_route(net, endpoint)
        trunks[endpoint] = trunk
        lo, hi = sorted((trunk.z + 4, tile.escapes[endpoint.pos].escape_z - 6))
        slots[endpoint] = []
        delays[endpoint] = 0
        for p in blocks:
            if p.block.name == "minecraft:repeater":
                ticks = int(dict(p.block.properties)["delay"])
                delays[endpoint] += ticks
            elif p.block == DUST:
                ticks = 0
            else:
                continue
            if p.pos.y == tile.branch_y and lo < p.pos.z < hi:
                slots[endpoint].append((p.pos, ticks))
        capacity = sum(4 - ticks for _, ticks in slots[endpoint])
        assert tile._clock_endpoint(net, endpoint) == (trunk, delays[endpoint], capacity)

    source = trunks[net.source]
    taps = tuple(trunks[s] for s in net.sinks)
    repeaters = [p.pos.x for p in _trunk(source, taps, component="clock")
                 if p.block.name == "minecraft:repeater"]
    arrivals = {}
    for sink in net.sinks:
        if sink.pos in tails:
            left, right = sorted((source.x, trunks[sink].x))
            arrivals[sink] = (delays[net.source] + sum(left < x < right for x in repeaters)
                              + delays[sink] + tails[sink.pos])
    target = max(arrivals.values())
    updates = {}
    for sink, arrival in arrivals.items():
        remaining = target - arrival
        for pos, ticks in slots[sink]:
            if not remaining:
                break
            spend = min(remaining, 4 - ticks)
            updates[pos] = repeater("south", delay=ticks + spend)
            remaining -= spend
        if remaining:
            raise ClockCapacityError(tile.physical.top, net.bit, sink, remaining)
    return [(sink.name, delay) for sink, delay in arrivals.items()], target, list(updates.items())


def test_balance_net_randomized_against_literal_routes():
    from shamaos.hardware.local_router import ClockCapacityError

    rng = random.Random(5003)

    def span():
        return rng.choice((-1, 1)) * rng.choice((0, 1, 2, 9, 10, 11, 20, 21, 32, rng.randrange(120)))

    for case in range(36):
        tile = _clock_fanout()
        net, = tile.physical.nets
        # Include lower legs on the branch plane to exercise partial private
        # intervals, reversed runs and the literal dust states at stair turns.
        if case % 4 == 0:
            tile.branch_y, tile.trunk_y = -52, -48
        for index, (pos, escape) in enumerate(tile.escapes.items()):
            rise = abs(tile.branch_y - 4 - pos.y)
            run = rng.choice((-1, 1)) * (rise + 2 * ((rise - 1) // 10) + rng.randrange(22))
            mode = (case + index) % 3
            if mode == 0:
                escape = replace(escape, branch_x=pos.x + run, escape_z=pos.z + span())
            elif mode == 1:
                x = pos.x + span()
                escape = replace(escape, escape_x=x, escape_z=pos.z + run, branch_x=x + span())
            else:
                z = pos.z + span()
                escape = replace(escape, wall_lead_z=z, escape_z=z + run, branch_x=pos.x + span())
            tile.escapes[pos] = escape
        if case % 2:
            tile.track_base_z = tile.escapes[net.sinks[0].pos].escape_z - 18 + span()
        tails = {s.pos: rng.randrange(55) for s in reversed(net.sinks) if s != net.sinks[2]}
        if case % 5 == 0:
            tails[net.sinks[-1].pos] += 10000
        try:
            arrivals, target, updates = _literal_clock_plan(tile, net, tails)
        except ClockCapacityError as expected:
            with pytest.raises(ClockCapacityError) as actual:
                tile.balance_net(net.bit, tails)
            assert vars(actual.value) == vars(expected)
            assert not tile.overrides and not tile.clock_delays and not tile._balanced_positions
        else:
            tile.balance_net(net.bit, tails)
            report = tile.clock_delays[net.bit]
            assert list(report["unbalanced_repeater_delay"].items()) == arrivals
            assert report["balanced_repeater_delay"] == target
            assert list(tile.overrides.items()) == updates
            assert tile._balanced_positions == {net.bit: set(tile.overrides)}


def test_balance_net_only_emits_flat_positions_needed_for_padding(monkeypatch):
    from shamaos.hardware import external_router
    from shamaos.model import Placement

    emitted = 0

    def bounded_placement(*args):
        nonlocal emitted
        emitted += 1
        assert emitted <= 100, "clock matching expanded an entire flat run"
        return Placement(*args)

    monkeypatch.setattr(external_router, "Placement", bounded_placement)
    tile = _clock_fanout()
    tile.track_base_z -= 500_000
    net, = tile.physical.nets
    right, left, _, near, far = net.sinks
    tile.balance_net(net.bit, {right.pos: 0, left.pos: 10, near.pos: 5, far.pos: 48})
    assert tile.clock_delays[net.bit]["balanced_repeater_delay"] == 100086
    assert len(tile.overrides) == 38
    assert emitted <= 2 * len(tile.overrides)


@pytest.mark.parametrize("banks", [1, 2, 5], ids=["one-bank", "two-banks", "five-banks"])
@pytest.mark.parametrize("compact", [False, True], ids=["conservative", "compact"])
@pytest.mark.parametrize("severed", [False, True], ids=["connected", "final-repeater-removed"])
def test_prefix_banks_deliver_independent_saved_signals(tmp_path, banks, compact, severed):
    _check_saved_prefix_banks(tmp_path, banks, compact, severed, south_rows=(0, 0))


@pytest.mark.parametrize("banks", [1, 2, 5], ids=["one-bank", "two-banks", "five-banks"])
@pytest.mark.parametrize("severed", [False, True], ids=["connected", "final-repeater-removed"])
def test_compact_banks_deliver_from_two_south_rows(tmp_path, banks, severed):
    _check_saved_prefix_banks(tmp_path, banks=banks, compact=True, severed=severed, south_rows=(0, 32))


@pytest.mark.parametrize("fault", ["conservative", "unequal-height", "side-access", "ambiguous-access", "missing-access"])
@pytest.mark.parametrize("banks", [2, 5], ids=["two-banks", "five-banks"])
def test_staggered_bank_contacts_require_compact_explicit_parallel_faces(fault, banks):
    from shamaos.hardware.local_router import plan_bounded_domains

    domains, inputs, _, access = _prefix_domains((0, 32), second_height=-51 if fault == "unequal-height" else -52)
    if fault == "side-access":
        access[inputs["b5"]] = ("west",)
    elif fault == "ambiguous-access":
        access[inputs["b5"]] = ("south", "north")
    elif fault == "missing-access":
        del access[inputs["b5"]]
    with pytest.raises(ValueError, match="prefix banks|contact row"):
        plan_bounded_domains(domains, branch_y=-36, trunk_y=-32, obstacles=(), access=access,
            max_domain_terminals=2, max_shared_terminals=20 // banks, prefix_banks=banks,
            compact_prefixes=fault != "conservative")


def _check_saved_prefix_banks(tmp_path, banks, compact, severed, south_rows):
    from shamaos.hardware.local_router import plan_bounded_domains, shorten_data_branches
    from shamaos.hardware.partition_placement import _check_domain_isolation, _literal_states
    from shamaos.mchprs_import import export_world
    from shamaos.model import Box, Placement
    from shamaos.worldio import NativeWorldReader, NativeWorldWriter
    from test_mchprs_sparse_runtime import _coords, _run_sparse, _runner

    runner = _runner("SHAMA_MCHPRS_TERRAIN_RUNNER")
    domains, inputs, outputs, access = _prefix_domains(south_rows)
    # Give each staggered child its own physical keepout. Its five contacts
    # leave the south face toward a single north-facing row of ten exports.
    child_bounds, endpoint_bounds = [], {}
    if south_rows[0] != south_rows[1]:
        for group, south in enumerate(south_rows):
            contacts = [inputs[f"b{i}"] for i in range(group * 5, group * 5 + 5)]
            bounds = Box(Vec3(contacts[0].x, -53, south - 16), Vec3(contacts[-1].x, -44, south))
            child_bounds.append(bounds)
            endpoint_bounds.update(dict.fromkeys(contacts, bounds))

    terminals_per_bank = 2 * len(domains) // banks
    owners = [index % banks for index in range(len(domains))]
    tiles = plan_bounded_domains(domains, branch_y=-36, trunk_y=-32,
        obstacles=(p for domain in domains for p in domain._iter_local_placements("ports")),
        endpoint_bounds=endpoint_bounds, obstacle_bounds=child_bounds,
        access=access, max_domain_terminals=2, max_shared_terminals=terminals_per_bank,
        prefix_banks=banks, compact_prefixes=compact,
        planned_bank_allocation=(owners, [terminals_per_bank] * banks))

    def trunk_z(tile):
        net, = tile.physical.nets
        return tile.track_base_z + 4 * tile.tracks[net.bit]

    groups = [[tile for owner, tile in zip(owners, tiles, strict=True) if owner == bank]
              for bank in range(banks)]
    columns = sorted(e.branch_x for tile in tiles for e in tile.escapes.values())
    assert all(b - a >= 3 for a, b in zip(columns, columns[1:]))
    assert all(sum(len(tile.escapes) for tile in group) == terminals_per_bank for group in groups)
    before = [trunk_z(tile) for tile in tiles]
    if compact:
        # The 12-block rise needs 14 horizontal blocks with its refresh
        # plateau. Both rows fit within 20 X blocks and two 6-block Z lanes.
        escapes = [escape for tile in tiles for escape in tile.escapes.values()]
        assert max(abs(e.branch_x - e.endpoint.x) for e in escapes) <= 20
        assert max(abs(e.escape_z - e.endpoint.z) for e in escapes) <= 12
        # Real tracks can be shared by separate domains within one bank. Bank
        # bands themselves remain distinct even after shortening data branches.
        assert any(len({trunk_z(tile) for tile in group}) < len(group) for group in groups)
        maximum_z = None
        for group in groups:
            if maximum_z is not None:
                assert max(map(trunk_z, group)) <= maximum_z
            shorten_data_branches(group, {0}, set(), maximum_z=maximum_z)
            if maximum_z is not None:
                assert max(map(trunk_z, group)) <= maximum_z
            maximum_z = min(map(trunk_z, group)) - 8
    else:
        bands = [[e.branch_x for tile in group for e in tile.escapes.values()] for group in groups]
        assert all(max(left) < min(right) for left, right in zip(bands, bands[1:]))
        shorten_data_branches(tiles, {0}, set())
    assert trunk_z(tiles[0]) == before[0]
    assert any(trunk_z(tile) > initial for tile, initial in zip(tiles, before, strict=True))
    states = {}
    for domain, tile in zip(domains, tiles, strict=True):
        net, = domain.nets
        assert set(tile.escapes) == {net.source.pos, net.sinks[0].pos}
        blocks = _literal_states(tile.iter_placements())
        _check_domain_isolation(states, blocks)
        for pos, state in blocks.items():
            assert states.setdefault(pos, state) == state
    cut = outputs["b9"].offset(dz=-1)
    assert states[cut].name == "minecraft:repeater"
    if severed:
        del states[cut]
    world = tmp_path / "world"
    with NativeWorldWriter(world, surface_y=-61, spawn_platform=False) as writer:
        for pos, state in states.items():
            writer.set_block(Placement(pos, state, "bank-routes"))
        assert writer.validate()["status"] == "passed"
    reopened = NativeWorldReader(world)
    assert all(reopened.get_block(pos) == state for pos, state in states.items())
    assert reopened.get_block(cut).name == ("minecraft:air" if severed else "minecraft:repeater")
    stream = tmp_path / "world.jsonl"
    export_world(world, stream)

    steps = []
    for mask in range(1 << len(inputs)):
        drive = {name: bool(mask & (1 << index)) for index, name in enumerate(inputs)}
        expected = dict(drive)
        if severed:
            expected["b9"] = False
        steps.append({"drive": drive, "ticks": 180, "expect": expected})
    scenario = {"inputs": {name: _coords(west_driver(pos)) for name, pos in inputs.items()},
                "outputs": {name: _coords(pos) for name, pos in outputs.items()},
                "initial_ticks": 90, "steps": steps}
    _run_sparse(runner, stream, scenario, tmp_path)
    if not severed:
        early = {"drive": {"b9": True}, "ticks": 1, "expect": {"b9": True}}
        error = _run_sparse(runner, stream, dict(scenario, steps=[early]), tmp_path, succeeds=False)
        assert "output=b9" in error


def register_groups(physical):
    """Split this fixture's two register cones, stopping at other registers."""
    fanin={name:[] for name in physical.cell_types}
    for net in physical.nets:
        if net.source.name in fanin:
            for sink in net.sinks:
                if sink.name in fanin:
                    fanin[sink.name].append(net.source.name)
    registers={name for name,kind in physical.cell_types.items() if template_for(kind).cell_type=="DFF"}
    roots=[next(net.source.name for net in physical.nets if any(sink.pos==pin for sink in net.sinks))
           for pin in physical.output_ports["q"]]
    owned=set();groups=[]
    for root in roots:
        members=set();pending=[root]
        while pending:
            name=pending.pop()
            if name in owned or name in members or (name in registers and name!=root):
                continue
            members.add(name);pending.extend(fanin[name])
        owned.update(members);groups.append(members)
    assert owned==set(physical.cell_types)
    return groups


@pytest.fixture(scope="module")
def local_pipeline(pipeline):
    tile=compact_tile(pipeline)
    tile.balance_clock_routes()
    return tile


@pytest.fixture(scope="module")
def stacked_pipeline(pipeline):
    return stack_tiles(pipeline,register_groups(pipeline))


def test_local_tracks_are_emitted_reuse_and_clock_matching_keeps_the_footprint(pipeline):
    tile=compact_tile(pipeline)
    original=list(tile.iter_placements())
    tile.balance_clock_routes()
    balanced=list(tile.iter_placements())
    report=tile.report(balanced)
    assert report["reused_tracks"]>0
    assert report["tracks"]<report["nets"]
    assert report["clock_repeater_overrides"]>0
    assert len(original)==len(balanced)
    assert {p.pos for p in original}=={p.pos for p in balanced}
    # Replanning the same clock must not cumulatively add delay. An impossible
    # tail match must not corrupt a previously usable plan either.
    old_overrides=dict(tile.overrides)
    tile.balance_clock_routes()
    assert tile.overrides==old_overrides
    clock=next(net for net in tile.physical.nets if net.bit in tile.clock_delays)
    clocks=[sink for sink in clock.sinks if sink.pin=="C"]
    with pytest.raises(ValueError,match="private branch capacity") as failure:
        tile.balance_net(clock.bit,{sink.pos:(100000 if index==0 else 0) for index,sink in enumerate(clocks)})
    assert failure.value.remaining_delay > 0
    assert failure.value.tile == tile.physical.top
    assert failure.value.bit == clock.bit
    assert tile.overrides==old_overrides


def test_bounded_router_rejects_oversized_incomplete_and_overheight_partitions(pipeline):
    with pytest.raises(ValueError,match="cell budget"):
        compact_tile(pipeline,max_cells=1)
    groups=register_groups(pipeline)
    with pytest.raises(ValueError,match="exactly once"):
        stack_tiles(pipeline,[*groups,groups[0]])
    with pytest.raises(ValueError,match="exactly once"):
        stack_tiles(pipeline,groups[:1])
    with pytest.raises(ValueError,match="build height"):
        stack_tiles(replace(pipeline,origin=Vec3(128,300,1000)),groups)


def pipeline_trace(original,route,half_period):
    hierarchical=hasattr(route,"children")
    local_tiles=route.children if hierarchical else (route,)
    physical=route.parent.physical if hierarchical else route.physical
    blocks=list(route.iter_placements())
    inputs={name:west_driver(pins[0]) for name,pins in physical.input_ports.items()}
    outputs={f"q{index}":pin for index,pin in enumerate(physical.output_ports["q"])}
    registers=[]
    for child in local_tiles:
        for name,origin in child.physical.cell_origins.items():
            template=template_for(child.physical.cell_types[name])
            if template.cell_type=="DFF":
                registers.append(name)
                for pin,offset in template.pins.items():
                    outputs[f"{name}:{pin}"]=origin.offset(offset.x,offset.y,offset.z)
    q_drivers={index:next(net.source.name for net in original.nets if any(sink.pos==pin for sink in net.sinks))
               for index,pin in enumerate(original.output_ports["q"])}
    assert len(registers)==2
    cases=[(True,False,False,2),(False,True,True,4),(False,True,False,4),
           (False,False,True,3),(False,True,True,4),(True,False,True,3)]
    steps=[];expected=[];state=[False,False]
    for rst,en,data,cycles in cases:
        steps.append({"drive":{"clk":False,"rst":rst,"en":en,"d":data},"ticks":1000})
        for _ in range(cycles):
            if rst:
                state=[False,False]
            elif en:
                state=[data,state[0]]
            expected.append(state[:])
            steps.extend([{"drive":{"clk":True},"ticks":half_period},
                          {"drive":{"clk":False},"ticks":half_period}])
        steps.append({"ticks":1000,"expect":{f"q{index}":value for index,value in enumerate(state)}})
    result=run_case(blocks,inputs,outputs,steps,initial_ticks=256,capture_trace=True)
    clocks=[result["traces"][f"{name}:C"] for name in registers]
    assert all(trace==clocks[0] for trace in clocks),"register clock pins have real scheduled-engine skew"
    edges=[index for index,value in enumerate(clocks[0]) if value and (not index or not clocks[0][index-1])]
    assert len(edges)==len(expected)
    assert set(high_runs(clocks[0]))=={half_period}
    failures=[];setup=[];hold=[]
    for edge,wanted in zip(edges,expected):
        for index,name in q_drivers.items():
            trace=result["traces"][f"{name}:Q"]
            data=result["traces"][f"{name}:D"]
            # Observe the local register after its tested 12-RT transfer window;
            # a slow final-output check alone can miss a lost pipeline cycle.
            if trace[edge+12]!=wanted[index]:
                failures.append((edge,index,wanted[index],trace[edge+12]))
            setup.append(next((delta for delta in range(1,edge+1) if data[edge-delta]!=data[edge]),edge))
            hold.append(next((delta for delta in range(1,len(data)-edge) if data[edge+delta]!=data[edge]),len(data)-edge))
    return route.report() | {
        "half_period_redstone_ticks":half_period,"cycles":len(edges),"actual_ticks":result["ticks"],
        "clock_skew_ticks":0,"minimum_observed_setup_ticks":min(setup),
        "minimum_observed_hold_ticks":min(hold),"pipeline_failures":failures,
    }


@pytest.mark.parametrize("stacked,half_period,should_pass",[
    (False,70,True),(False,35,False),(True,90,True),(True,85,False),
])
def test_actual_local_and_stacked_pipeline_timing(
    pipeline,local_pipeline,stacked_pipeline,tmp_path,stacked,half_period,should_pass,
):
    report=pipeline_trace(pipeline,stacked_pipeline if stacked else local_pipeline,half_period)
    (tmp_path/"routing-proof.json").write_text(json.dumps(report,indent=2))
    if should_pass:
        assert not report["pipeline_failures"],report
        assert report["minimum_observed_setup_ticks"]>=template_for("DFF").setup_ticks,report
        assert report["minimum_observed_hold_ticks"]>=template_for("DFF").hold_ticks,report
    else:
        # A deliberate speed-up must expose a lost register transfer. This is
        # the negative control that keeps the timing proof from becoming a
        # mere static truth-table or a final settled-output check.
        assert report["pipeline_failures"],report


@pytest.mark.parametrize("compact_cell_pitch", [False, True], ids=["uniform", "template-width"])
def test_actual_local_routing_of_a_64_cell_cut_from_the_mapped_assembler(tmp_path, compact_cell_pitch):
    source=Path(__file__).parent/"fixtures/asm_dma_data_cut.json"
    mapped=json.loads(source.read_text())
    module=mapped["modules"]["dma_data_bit0"]
    cells=module["cells"]
    assert len(cells)==64
    physical=build_physical_netlist(source,top="dma_data_bit0",origin=Vec3(128,32,1000))
    tile=compact_tile(physical, compact_cell_pitch=compact_cell_pitch)
    by_bit={bit:cell for cell in cells.values() for pin,bits in cell["connections"].items()
            if cell["port_directions"][pin]=="output" for bit in bits}
    input_bits=sorted(port["bits"][0] for port in module["ports"].values() if port["direction"]=="input")
    rng=random.Random(7919)
    vectors=[{bit:value for bit in input_bits} for value in (False,True)]
    vectors.extend({bit:bool(rng.getrandbits(1)) for bit in input_bits} for _ in range(22))
    steps=[]
    for vector in vectors:
        @lru_cache(None)
        def evaluate(bit):
            if not isinstance(bit,int):
                assert bit in ("0","1")
                return bit=="1"
            if bit in vector:
                return vector[bit]
            cell=by_bit[bit]
            a=evaluate(cell["connections"]["A"][0])
            if cell["type"]=="$_NOT_":
                return not a
            assert cell["type"]=="$_AND_"
            return a and evaluate(cell["connections"]["B"][0])
        steps.append({
            "drive":{name:vector[port["bits"][0]] for name,port in module["ports"].items() if port["direction"]=="input"},
            "ticks":1024,
            "expect":{name:evaluate(port["bits"][0]) for name,port in module["ports"].items() if port["direction"]=="output"},
        })
    result=run_case(tile.iter_placements(),
        {name:west_driver(pins[0]) for name,pins in tile.physical.input_ports.items()},
        {name:pins[0] for name,pins in tile.physical.output_ports.items()},steps,initial_ticks=256)
    report=tile.report() | {"provenance":mapped["proof_source"],"actual_runtime":result}
    if compact_cell_pitch:
        uniform = compact_tile(physical).report()
        assert report["unique_blocks"] < uniform["unique_blocks"]
        assert report["occupied_chunks"] < uniform["occupied_chunks"]
    (tmp_path/"assembler-cut-proof.json").write_text(json.dumps(report,indent=2))
