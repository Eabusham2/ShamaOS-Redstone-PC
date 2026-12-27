from dataclasses import replace
from itertools import permutations
import json
from pathlib import Path

import pytest

from shamaos.bounded_system import BoundedPartition, prepare_bounded_logic
from shamaos.hardware.bounded_facade import place_with_egress
from shamaos.hardware.partition_planner import Graph, build_plan
from shamaos.hardware.partition_placement import _literal_states
from shamaos.model import Vec3
from shamaos.shell_placement import plan_shell_placement, layer_components, compare_layouts
from shamaos.synthesis import MacroInstance, build_physical_netlist


ROOT = Path(__file__).resolve().parents[1] / "experiments"
CHILD = ROOT / "partition_placement/raised_exports/evidence/pipeline-mapped.json"
SHELL = ROOT / "system_bounded_integration/fixtures/pipeline-shell-mapped.json"
TOP = "pipeline_system"
GAP = 32


@pytest.fixture(scope="module")
def shell_case(tmp_path_factory):
    directory = tmp_path_factory.mktemp("shell-placement")
    # Extend the mapped pipeline fixture with three whole copies, including
    # an escaped macro name, a shared data bit and non-monotonic bus pins.
    raw = json.loads(SHELL.read_text())
    module = raw["modules"][TOP]
    original = module["cells"]["u_pipeline"]
    for name, data, bit in (("u_mid_a", 7, 12), ("\\u_mid_b", 7, 22), ("u_tail", 22, 32)):
        connections = dict(original["connections"], d=[data], q=[bit, bit + 1], one=[bit + 2], zero=[bit + 3])
        module["cells"][name] = dict(original, connections=connections)
    module["ports"]["probe"] = {"direction": "output", "bits": [12, 23, 33, 32, 34, 35]}
    mapped = directory / "shell.json"
    mapped.write_text(json.dumps(raw))

    graph = Graph.read(CHILD, "pipeline")
    parts = {}
    right, front = -1024, -1024
    for name, cells in (("u_pipeline", 1), ("u_tail", 3), ("u_mid_a", 3), ("u_mid_b", 1)):
        plan = build_plan(graph, cell_budget=cells, boundary_budget=8, domain_budget=5, arity=4,
                          shared_prefix_budget=12, prefix_banks=None, facade=True)
        placed = place_with_egress(graph, plan, maximum_y=285, local_data_tracks=True, compact_routes=True)
        moved = placed.translated(Vec3(right - placed.bounds.max.x, 0, front - placed.bounds.max.z))
        parts[name] = BoundedPartition(graph, plan, moved, -61, 285)
        right = moved.bounds.min.x - GAP
    provisional = build_physical_netlist(mapped, top=TOP, origin=Vec3(0, -60, front), minimum_build_y=-60,
        macro_instances={name: MacroInstance(name, part.top, part) for name, part in parts.items()})
    origin = Vec3(right - provisional.manifest()["max_x"], -60, front)
    return mapped, parts, provisional, origin

def test_compact_shell_option_rebinds_whole_mapped_partitions(shell_case):
    from shamaos.bounded_system import prepare_from_artifacts

    mapped, parts, _, _ = shell_case
    artifacts = [(name, "pipeline", CHILD) for name in parts]
    settings = dict(component_gap=GAP, cell_budget=3, boundary_budget=8, domain_budget=5)
    fixed = prepare_from_artifacts(artifacts, mapped, shell_top=TOP, options=settings)
    tight = prepare_from_artifacts(artifacts, mapped, shell_top=TOP, options=dict(settings, compact_shell=1))
    assert list(dict(tight.partitions)) == list(parts)
    at_rest = dict.fromkeys([*parts, None], 0)
    assert _score(tight.shell.physical, at_rest) < _score(fixed.shell.physical, at_rest)
    assert tight.shell.physical.cell_types == fixed.shell.physical.cell_types
    with pytest.raises(ValueError, match="compact_shell"):
        prepare_from_artifacts(artifacts, mapped, shell_top=TOP, options=dict(settings, compact_shell=2))


def _bind(mapped, parts, origin):
    return prepare_bounded_logic(mapped, shell_top=TOP, partitions=parts, shell_origin=origin,
                                 branch_y=32, trunk_y=36, track_base_z=-1456)


@pytest.mark.parametrize("east", [False, True])
def test_full_component_stacking_reuses_chunks_and_rechecks_all_wires(shell_case, east):
    from itertools import combinations
    from shamaos.hardware.partition_placement import _literal_states

    mapped, parts, provisional, origin = shell_case
    width = provisional.manifest()["max_x"]
    if not east:
        origin = Vec3(max(p.bounds.max.x for p in parts.values()) + GAP, origin.y, origin.z)
    raised = layer_components(parts, shell_origin=origin, native_width=width,
                              minimum_y=-60, roof=285)
    assert raised and any(part.bounds.min.y > -60 for part in raised.values())
    assert min(part.bounds.min.y for part in raised.values()) == -60
    for a, b in combinations(raised.values(), 2):
        assert not a.bounds.intersects(b.bounds)
    assert all(p.bounds.max.y <= 285 and p.routing_interfaces().minimum_y == -60
               for p in raised.values())
    def connect(group):
        return prepare_bounded_logic(mapped, shell_top=TOP, partitions=group, shell_origin=origin,
                                      branch_y=301, trunk_y=305, compact_routes=True, front_clearance=16)
    old = connect(parts)
    new = connect(raised)
    selected = compare_layouts(old, new)
    counts = []
    for built in (old, new):
        states = _literal_states(built.iter_placements())
        counts.append(len({(v.x//16, v.z//16) for v in states}))
        assert all(len(set(d["arrivals"].values())) == 1 for d in built.shell.wiring.timing["domains"])
    assert counts[0 if selected is old else 1] <= counts[0]
    if east:
        assert selected is new
        assert counts[1] < counts[0] // 2
    assert selected.shell.wiring.resources["emitted_route_placements"] <= old.shell.wiring.resources["emitted_route_placements"]


@pytest.mark.parametrize("shift", [-65, -32, -29, -1, 0, 2, 31, 32, 33])
def test_region_masks_translate_in_both_directions_without_row_wrap(shift):
    from shamaos.placement_footprint import ChunkFootprint
    a, b, c = ChunkFootprint(), ChunkFootprint(), ChunkFootprint()
    for z in (-512, 0, 31, 512):
        for x in (-517, -416, -1, 0, 479, 517):
            a.point(x, z)
            b.point(x + shift*16, z)
    c.merge_x(a, shift*16)
    assert c.regions == b.regions
    with pytest.raises(ValueError, match="chunk"):
        c.merge_x(a, 1)


def test_joined_clock_matches_every_load_including_each_facade(shell_case):
    from shamaos.hardware.partition_placement import _literal_states
    from shamaos.hardware.route_timing import iter_net_delays
    from shamaos.hardware.shell_clock import check_clock_arrivals

    mapped, parts, _, origin = shell_case
    system = prepare_bounded_logic(mapped, shell_top=TOP, partitions=parts, shell_origin=origin,
                                   branch_y=32, trunk_y=36, front_clearance=16, compact_routes=True)
    wiring = system.shell.wiring
    report = system.shell.manifest()["shell_clock_matching"]
    assert report["registers"] >= 8
    assert not report["runtime_verified"]
    assert any(len(d["arrivals"]) >= 4 for d in report["domains"])
    for domain in report["domains"]:
        assert set(domain["arrivals"].values()) == {domain["ticks"]}
    states = _literal_states(system.iter_placements())
    assert {p: states[p] for p in wiring.tile.overrides} == wiring.tile.overrides
    assert wiring.tile.overrides
    for net in wiring.tile.physical.nets:
        arrivals = {row.ticks + wiring.loads[row.sink.pos].ticks for row in iter_net_delays(wiring.tile, net)
                    if row.sink.pos in wiring.loads}
        assert len(arrivals) <= 1
    assert max(p.y for p in states) == 36
    assert min(p.y for p in states) == -60
    wiring.tile.overrides.clear()
    with pytest.raises(ValueError, match="unmatched"):
        check_clock_arrivals(wiring.tile, wiring.loads)


def _score(physical, offsets):
    # Recompute directly from every contact, without grouping owner sets.
    def owner(end):
        return end.name[6:].lstrip("\\").rsplit("[", 1)[0] if end.name.startswith("macro:") else None

    total = 0
    for net in physical.nets:
        contacts = (net.source, *net.sinks)
        if len({owner(end) for end in contacts}) > 1:
            xs = [end.pos.x + offsets[owner(end)] for end in contacts]
            total += max(xs) - min(xs)
    return total


def test_optimum_matches_all_orders_and_only_moves_the_winner(shell_case, monkeypatch):
    mapped, parts, provisional, origin = shell_case
    baseline = _bind(mapped, parts, origin).shell.physical
    edges = {name: (part.bounds.min.x, part.bounds.max.x) for name, part in parts.items()}
    edges[None] = origin.x, baseline.manifest()["max_x"]
    scores = {}
    for order in permutations(edges):
        offsets = {}
        right = max(x for _, x in edges.values())
        for name in order:
            lo, hi = edges[name]
            offsets[name] = right - hi
            right = lo + offsets[name] - GAP
        scores[order] = _score(baseline, offsets)

    moves = []
    original = BoundedPartition.translated

    def translated(part, delta):
        moves.append((id(part), delta))
        return original(part, delta)

    monkeypatch.setattr(BoundedPartition, "translated", translated)
    result = plan_shell_placement(parts, provisional=provisional, shell_origin=origin, component_gap=GAP)
    assert result.improved and tuple(result.partitions) == tuple(parts)
    assert result.baseline_span == scores[tuple(edges)] == 14175
    assert result.span == scores[result.order] == min(scores.values()) == 6931
    assert result.order.index(None) not in (0, len(parts))
    assert moves == [(id(part), Vec3(result.partitions[name].bounds.max.x - part.bounds.max.x, 0, 0))
                     for name, part in parts.items() if part.bounds != result.partitions[name].bounds]
    reverse = dict(reversed(tuple(parts.items())))
    again = plan_shell_placement(reverse, provisional=provisional, shell_origin=origin, component_gap=GAP)
    assert again == result


def test_rebound_shell_preserves_mapped_wires_and_compacts_literal_union(shell_case):
    mapped, parts, provisional, origin = shell_case
    result = plan_shell_placement(parts, provisional=provisional, shell_origin=origin, component_gap=GAP)
    before = _bind(mapped, parts, origin)
    after = _bind(mapped, result.partitions, result.shell_origin)
    a, b = before.shell.physical, after.shell.physical
    dx = result.shell_origin.x - origin.x
    for field in ("input_ports", "output_ports"):
        assert getattr(b, field) == {pin: tuple(p.offset(dx) for p in points)
                                     for pin, points in getattr(a, field).items()}
    for field in ("constant_high", "north_constant_high"):
        assert getattr(b, field) == tuple(p.offset(dx) for p in getattr(a, field))

    def endpoints(physical):
        return {net.bit: sorted((e.name, e.pin, e.is_source) for e in (net.source, *net.sinks))
                for net in physical.nets}

    assert endpoints(a) == endpoints(b)
    assert _score(b, dict.fromkeys(result.order, 0)) == result.span
    edges = {name: (part.bounds.min.x, part.bounds.max.x) for name, part in after.partitions}
    edges[None] = b.origin.x, b.manifest()["max_x"]
    for east, west in zip(result.order, result.order[1:]):
        assert edges[east][0] - edges[west][1] == GAP
    for name, part in after.partitions:
        assert (part.bounds.min.y, part.bounds.max.z) == (origin.y, origin.z)
        assert part.bounds.size == parts[name].bounds.size

    def footprint(logic):
        states = _literal_states(logic.iter_placements())
        return len(states), len({(p.x // 16, p.z // 16) for p in states})

    assert footprint(before) == (107998, 1491)
    assert footprint(after) == (93510, 1453)
    # Reconsidering an optimal row must return the same components by identity.
    stable = plan_shell_placement(result.partitions, provisional=b, shell_origin=b.origin, component_gap=GAP)
    assert not stable.improved and stable.span == result.span
    assert stable.shell_origin == result.shell_origin and stable.order == result.order
    assert all(stable.partitions[name] is part for name, part in result.partitions.items())


@pytest.mark.parametrize("fault", ["small-gap", "overlap", "grass", "front", "pin", "position", "direction"])
def test_invalid_fixed_row_or_stale_shell_fails_closed(shell_case, fault):
    _, parts, provisional, origin = shell_case
    gap = GAP
    if fault == "small-gap":
        gap = 15
    elif fault == "overlap":
        origin = origin.offset(dx=GAP)
    elif fault == "grass":
        origin = origin.offset(dy=-1)
    elif fault == "front":
        origin = origin.offset(dz=1)
    else:
        net = next(n for n in provisional.nets if n.source.name.startswith("macro:"))
        source = net.source
        bad = {"pin": dict(pin="invented"), "position": dict(pos=source.pos.offset(1)),
               "direction": dict(is_source=False)}[fault]
        changed = replace(net, source=replace(source, **bad))
        provisional = replace(provisional, nets=tuple(changed if n is net else n for n in provisional.nets))
    with pytest.raises(ValueError):
        plan_shell_placement(parts, provisional=provisional, shell_origin=origin, component_gap=gap)


def test_rejects_a_translation_that_swaps_output_bits(shell_case, monkeypatch):
    _, parts, provisional, origin = shell_case
    original = BoundedPartition.translated
    original_ports = BoundedPartition.output_ports.fget
    translated = []

    def record_move(part, offset):
        moved = original(part, offset)
        translated.append(moved)
        return moved

    def wrong_order(part):
        ports = original_ports(part)
        if any(part is moved for moved in translated):
            ports["q"] = tuple(reversed(ports["q"]))
        return ports

    monkeypatch.setattr(BoundedPartition, "translated", record_move)
    monkeypatch.setattr(BoundedPartition, "output_ports", property(wrong_order))
    with pytest.raises(ValueError, match="translation changed the partition port vectors"):
        plan_shell_placement(parts, provisional=provisional, shell_origin=origin, component_gap=GAP)


@pytest.mark.parametrize("dz",[-65,-32,-31,-1,0,1,31,32,67])
def test_region_translation_in_both_axes_is_exact(dz):
    from shamaos.placement_footprint import ChunkFootprint
    blocks = [(x,z) for z in (-513,-512,-1,0,499,511,1029) for x in (-516,-1,0,15,511,512,797)]
    original = ChunkFootprint()
    for x,z in blocks:
        original.point(x,z)
    for dx in (-46,-1,0,7,31,32,51):
        combined, literal = ChunkFootprint(),ChunkFootprint()
        combined.point(4,19)
        literal.point(4,19)
        combined.merge(original, dx=16*dx, dz=16*dz)
        for x,z in blocks:
            literal.point(x+16*dx,z+16*dz)
        assert combined.regions == literal.regions
    with pytest.raises(ValueError, match="chunk"):
        combined.merge(original,dz=1)


def test_second_row_keeps_real_pin_vectors_and_reduces_wires(shell_case):
    from shamaos.fold_placement import fold_components
    from shamaos.placement_footprint import ChunkFootprint
    from itertools import combinations
    mapped,parts,provisional,origin = shell_case
    folded = fold_components(parts,provisional=provisional,shell_origin=origin,
                             native_width=provisional.manifest()["max_x"])
    assert folded and folded.keys()==parts.keys()
    assert min(t.bounds.max.z for t in folded.values()) < origin.z
    assert all(not a.bounds.intersects(b.bounds) for a,b in combinations(folded.values(),2))
    measurements = []
    cases = []
    for layout in (parts,folded):
        circuit = prepare_bounded_logic(mapped,shell_top=TOP,partitions=layout,shell_origin=origin,
                                         branch_y=301,trunk_y=305,front_clearance=16,compact_routes=True)
        cases.append(circuit)
        wiring = circuit.shell.wiring
        assert wiring.timing["registers"]==8
        assert all(len(set(d["arrivals"].values()))==1 for d in wiring.timing["domains"])
        actual = _literal_states(circuit.iter_placements())
        chunks = {(p.x//16,p.z//16) for p in actual}
        plan = ChunkFootprint()
        for name,part in parts.items():
            local = ChunkFootprint()
            local.add_component(part)
            change = layout[name].bounds.min
            plan.merge(local,dx=change.x-part.bounds.min.x,dz=change.z-part.bounds.min.z)
        plan.add_tile(wiring.tile)
        assert plan.report()["occupied_horizontal_chunks"]==len(chunks)
        measurements.append((len(chunks),wiring.resources["emitted_route_placements"]))
    assert measurements[1][0] < measurements[0][0]
    assert measurements[1][1] < measurements[0][1]
    assert compare_layouts(*cases) is cases[1]


@pytest.mark.parametrize("spacing", [0, 110])
def test_cluster_trial_keeps_tight_layout_and_reduces_a_spread_bus(shell_case, spacing):
    from shamaos.cluster_placement import cluster_components
    from shamaos.compact_placement import native_extent
    from shamaos.hardware.shell_clock import check_clock_arrivals
    from shamaos.machine_timing import external_clock_requirements

    mapped, original, provisional, origin = shell_case
    left, right, north = native_extent(provisional, origin)
    parts = {name: part.translated(Vec3(spacing*(len(original)-i), 0, 0))
             for i,(name,part) in enumerate(original.items())}
    cluster = cluster_components(parts, provisional=provisional, shell_origin=origin,
                                 left=left, right=right, north=north)
    assert cluster and cluster.keys() == parts.keys()
    circuits = []
    for label, group in (("row", parts), ("cluster", cluster)):
        circuit = prepare_bounded_logic(
            mapped, shell_top=TOP, partitions=group, shell_origin=origin,
            branch_y=301, trunk_y=305, front_clearance=16, compact_routes=True, compact_links=True)
        circuit.shell.source["layout"] = label
        circuits.append(circuit)
        wiring = circuit.shell.wiring
        timings = check_clock_arrivals(wiring.tile, wiring.loads)
        assert timings["registers"] == 8
        assert all(len(set(t["arrivals"].values())) == 1 for t in timings["domains"])
        states = _literal_states(circuit.iter_placements())
        assert min(p.y for p in states) == -60 and max(p.y for p in states) <= 305
    winner = compare_layouts(*circuits, previous_count=1, qualify=external_clock_requirements)
    before, after = winner.shell.source["layout_comparison"]["trials"]
    assert after["wire_placements"] < before["wire_placements"]
    if spacing:
        assert winner is circuits[1] and after["chunks"] < before["chunks"]
        assert after["width"]*after["depth"] <= before["width"]*before["depth"]
        assert max(d["minimum_period_ticks"] for d in after["checked_handoffs"]) <= max(
            d["minimum_period_ticks"] for d in before["checked_handoffs"])
    else:
        assert winner is circuits[0] and after["chunks"] > before["chunks"]


def test_tight_row_compares_real_wires_and_positions_under_the_io_strip(shell_case, monkeypatch):
    from shamaos import compact_placement
    from shamaos.machine_build import connect_components
    from shamaos.machine_timing import interconnect_timing, qualify_interconnect
    from shamaos.hardware.shell_clock import check_clock_arrivals
    mapped, parts, _, _ = shell_case
    def route():
        return connect_components(parts, mapped, shell_top=TOP, origin=Vec3(0,-56,0), minimum_y=-60)
    with monkeypatch.context() as patch:
        patch.setattr(compact_placement, "compact_rows", lambda *a, **kw: ())
        previous = route()
    selected = route()
    comparison = selected.shell.source["layout_comparison"]
    assert comparison["prior"] == previous.shell.source["layout"]
    assert comparison["selected"].startswith("tight-")
    metrics = {row["layout"]: row for row in comparison["trials"]}
    before, after = (metrics[comparison[key]] for key in ("prior","selected"))
    for layout, expected in ((previous,before),(selected,after)):
        wiring = layout.shell.wiring
        states = _literal_states(layout.iter_placements())
        chunks = {(v.x//16, v.z//16) for v in states}
        assert len(chunks) == expected["chunks"]
        for i, field in enumerate(("width","depth")):
            assert max(p[i] for p in chunks) - min(p[i] for p in chunks) + 1 == expected[field]
        assert sum(1 for _ in wiring.iter_placements("check")) == expected["wire_placements"]
        arrivals = check_clock_arrivals(wiring.tile, wiring.loads)
        assert arrivals["registers"] == 8
        assert all(len(set(row["arrivals"].values())) == 1 for row in arrivals["domains"])
        assert min(p.y for p in states) == -60
        assert max(p.y for p in states) == expected["trunk_y"] <= 305
        assert expected["branch_y"] >= max(p.bounds.max.y for _, p in layout.partitions) + 14
    assert before["chunks"] == 720 and before["wire_placements"] == 38252
    assert after["chunks"] < 0.5*before["chunks"]
    assert after["wire_placements"] < 0.4*before["wire_placements"]
    assert before["gate_y"] == -60 < after["gate_y"]
    assert selected.shell.physical.origin.y == after["gate_y"]
    assert after["gate_y"] + 14 < after["branch_y"]
    assert after["width"]*after["depth"] < before["width"]*before["depth"]
    assert after["maximum_wire_ticks"] <= before["maximum_wire_ticks"]
    before_timing, _ = interconnect_timing(previous)
    after_timing, _ = interconnect_timing(selected)
    # This small test circuit is deliberately run through the too-fast
    # direct clock check. No board divider is present on its fixture shell.
    assert after_timing["static_violations"] == before_timing["static_violations"] == ["shell-bit-2"]
    timing = after_timing["direct_register_handoffs"]["domains"][0]
    assert timing["minimum_period_ticks"] < before_timing["direct_register_handoffs"]["domains"][0]["minimum_period_ticks"]
    assert timing["minimum_hold_margin_ticks"] >= 0
    with pytest.raises(ValueError, match="unsafe component handoffs"):
        qualify_interconnect(selected)
    pins = sorted(p for ports in (selected.input_ports, selected.output_ports)
                  for vector in ports.values() for p in vector)
    assert all(p.y == after["branch_y"]-6 for p in pins)
    assert selected.shell.physical.track_pitch == after["track_pitch"] == 3
    assert all(b.x-a.x == 3 for a,b in zip(pins,pins[1:]))
    prior = metrics[comparison["wiring_reference"]]
    assert prior["track_pitch"] == 4
    assert "-tiers" in comparison["selected"]
    assert after["wire_chunks"] <= 70 < prior["wire_chunks"] == 95
    assert after["width"] <= 39 and after["depth"] <= 18
    assert after["wire_placements"] <= 10766
    assert sorted((part.bounds.min.y,part.bounds.max.y) for _,part in selected.partitions) == [
        (-60,-5),(-2,53),(56,93),(96,133)]
    assert after["wire_placements"] <= prior["wire_placements"]
    assert after["width"]*after["depth"] <= prior["width"]*prior["depth"]
    assert after["chunks"] <= prior["chunks"]
    from test_wall_routes import _check_isolation
    from test_fabric_routes import _check_emission
    routes = selected.shell.wiring.routes
    _check_emission(routes)
    _check_isolation(routes, selected.shell.routing.obstacles)
    assert len({p.z for p in pins}) == 1
    assert set(selected.shell.physical.north_constant_high) <= set(pins)
    def bindings(logic):
        return {n.bit: sorted((p.name,p.pin,p.is_source) for p in (n.source,*n.sinks))
                for n in logic.shell.physical.nets}
    assert bindings(previous) == bindings(selected)
    # Feed an independently placed, fully checked alternative through
    # the phase-sharing path used by the raised counter layout.
    from shamaos.machine_timing import external_clock_requirements
    result = compare_layouts(previous, previous_count=1, qualify=external_clock_requirements,
                             refine_wiring=lambda _: (), moved_layouts=(selected,))
    assert result is selected
    def longer_path(candidate):
        values = external_clock_requirements(candidate)
        if candidate is selected:
            return [dict(v,minimum_period_ticks=v["minimum_period_ticks"]+10000) for v in values]
        return values
    result = compare_layouts(previous, previous_count=1, qualify=longer_path,
                             refine_wiring=lambda _: (), moved_layouts=(selected,))
    assert result is previous
    assert "longer critical" in result.shell.source["layout_comparison"]["trials"][-1]["timing_rejection"]
    for name, part in selected.partitions:
        source = parts[name]
        a, b = source.bounds.min, part.bounds.min
        for old, new in ((source.input_ports,part.input_ports),(source.output_ports,part.output_ports)):
            assert {k:tuple(p.offset(b.x-a.x, b.y-a.y, b.z-a.z) for p in v) for k,v in old.items()} == new


def test_only_top_level_ties_follow_front_ports_when_old_coordinates_collide(shell_case):
    from shamaos.bounded_system import _front_ports
    _, _, original, _ = shell_case
    p = original.input_ports["clk"][0]
    for count in (0, 1):
        active = replace(original, constant_high=(p,)*(count+1), north_constant_high=(p,)*count)
        result = _front_ports(active, p.z+24)
        assert result.constant_high.count(p) == 1
        assert result.north_constant_high == (p.offset(dz=24),)*count


@pytest.mark.parametrize("branch_y", [202,34])
def test_larger_routed_stack_balances_height_and_trials_a_closer_fold(shell_case, tmp_path, branch_y):
    from copy import deepcopy
    from shamaos.machine_build import connect_components
    from shamaos.hardware.shell_clock import check_clock_arrivals
    path, parts, _, _ = shell_case
    mapped = json.loads(path.read_text())
    module = mapped["modules"][TOP]
    previous = module["cells"]["u_tail"]["connections"]["q"][0]
    modules = dict(parts)
    for i in range(4):
        name = f"u_extra_{i}"
        cell = deepcopy(module["cells"]["u_tail"])
        bit = 100+4*i
        cell["connections"].update(d=[previous], q=[bit,bit+1], one=[bit+2], zero=[bit+3])
        module["cells"][name] = cell
        module["ports"]["probe"]["bits"].extend((bit,bit+1))
        modules[name] = parts["u_mid_b" if i%2 == 0 else "u_mid_a"]
        previous = bit
    source = tmp_path / "chain.json"
    source.write_text(json.dumps(mapped))
    logic = connect_components(modules, source, shell_top=TOP, origin=Vec3(0,-56,0),
                               minimum_y=-60, branch_y=branch_y, trunk_y=branch_y+4)
    metrics = logic.shell.source["layout_comparison"]
    trials = {item["layout"]:item for item in metrics["trials"]}
    before, after = trials[metrics["prior"]], trials[metrics["selected"]]
    if branch_y == 202:
        assert max(p.bounds.max.y for _,p in logic.partitions) == 133
        assert "tight-pin-aligned" in trials
        assert (before["chunks"],before["wire_placements"]) == (882,50890)
        assert after["chunks"] < 765 and after["wire_placements"] < 27000
        assert "longer critical" in trials["tight-1-right"]["timing_rejection"]
    else:
        assert trials["tight-folded"]["width"] < trials["folded"]["width"]
        assert trials["tight-folded"]["wire_placements"] < trials["folded"]["wire_placements"]
    assert after["chunks"] < before["chunks"]
    assert after["wire_placements"] < before["wire_placements"]
    assert max(d["minimum_period_ticks"] for d in after["checked_handoffs"]) <= max(
        d["minimum_period_ticks"] for d in before["checked_handoffs"])
    wired = logic.shell.wiring
    assert check_clock_arrivals(wired.tile,wired.loads)["registers"] == 16
    states = _literal_states(logic.iter_placements())
    assert len({(p.x//16,p.z//16) for p in states}) == after["chunks"]
    assert min(p.y for p in states) == -60 and max(p.y for p in states) <= branch_y+4


def test_timed_selection_retries_only_after_a_real_rejection(shell_case):
    from shamaos.hardware.partition_placement import PlacementError
    mapped, parts, provisional, origin = shell_case
    raised = layer_components(parts, shell_origin=origin, native_width=provisional.manifest()["max_x"],
                              minimum_y=-60, roof=285)
    def wire(group):
        return prepare_bounded_logic(mapped, shell_top=TOP, partitions=group, shell_origin=origin,
                                     branch_y=301, trunk_y=305, compact_routes=True,front_clearance=16)
    larger, smaller = wire(parts), wire(raised)
    assert compare_layouts(larger, smaller) is smaller
    attempts = []
    def check(choice):
        attempts.append(choice)
        if choice is smaller:
            raise ValueError("insufficient hold margin")
        return []
    assert compare_layouts(larger, smaller, previous_count=1, qualify=check) is larger
    assert attempts == [smaller,larger]
    assert larger.shell.source["layout_comparison"]["trials"][1]["timing_rejection"] == "insufficient hold margin"
    with pytest.raises(PlacementError, match="no connected layout meets"):
        compare_layouts(smaller, qualify=check)
