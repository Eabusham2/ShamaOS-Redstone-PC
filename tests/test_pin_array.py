"""Exercise actual original-port strips without generating a Minecraft save."""
from copy import deepcopy
from dataclasses import replace
from itertools import combinations, product

import pytest

from shamaos import placement_restart, port_shelf
from shamaos.bounded_system import BoundedPartition
from shamaos.hardware import bounded_facade as facade, pin_array
from shamaos.hardware.partition_placement import PlacementError, _literal_states
from shamaos.hardware.partition_planner import build_plan
from shamaos.hardware.register_timing import analyze_register_timing
from shamaos.hardware.route_timing import iter_net_delays, iter_route_delays
from shamaos.model import Vec3
from test_fabric_routes import _literal_ticks
from test_mchprs_runtime import run_case
from test_middle_stacks import _register_array
from test_partition_density import _read


def _context(plan):
    ctx = placement_restart._routing_context(plan, -61, 287, low_profile=True, dense_logic=True,
        compact_io=True, compact_wiring=True, clock_only_padding=True, group_port_nets=True)
    ctx.native_layout = ctx.stacked_rows = True
    return ctx


def _chain(tmp_path, *, shared=False):
    count = 32 if shared else 43
    cells = {f"ff{i:02d}": {"type": "$_DFF_P_", "connections": {
        "C": [2], "D": [3+i], "Q": [4+i]}} for i in range(count)}
    outputs = list(range(4, 4+count))
    if shared:
        outputs = outputs[:20]+["0", "1", outputs[-1]]
        outputs[7:10] = [outputs[6]] * 3
    graph = _read(tmp_path, cells, {"clk": {"direction": "input", "bits": [2]},
                                   "d": {"direction": "input", "bits": [3]},
                                   "q": {"direction": "output", "bits": outputs}})
    plan = build_plan(graph, cell_budget=64, boundary_budget=128, domain_budget=128, arity=4,
                      shared_prefix_budget=4096, prefix_banks=None, ports_at_root=True,
                      facade=True, port_budget=6 if shared else 16)
    ctx = _context(plan)

    def place(cid, ceiling):
        ids = ctx.clusters[cid]["children"]
        if not ids:
            return placement_restart._leaf(ctx, cid, ceiling)
        children = tuple(place(child, ceiling-ctx.route_height(cid)) for child in ids)
        return facade._parent(ctx, cid, children, ceiling)

    original = place(plan["root_cluster"], 287)
    part = BoundedPartition(graph, plan, original, -61, 287)
    part.audit()
    return part, ctx


def _checked(part, trial):
    graph, plan = part.graph, part.plan
    result = BoundedPartition(graph, plan, trial, -61, 287)
    result.audit()
    assert set(trial.exposed_ports) == set(part.placed.exposed_ports)
    assert len(set(trial.exposed_ports.values())) == len(trial.ports)
    assert all(p.z == trial.bounds.max.z for p in trial.exposed_ports.values())
    assert set(trial.shared_contacts) == set(part.placed.shared_contacts)
    assert set(trial.facade_contacts) == set(part.placed.facade_contacts)
    assert len(list(iter_route_delays(plan, trial))) == plan["summary"]["original_sink_uses"]
    assert result.input_clock_loads()["clk", 0][1] == plan["summary"]["clock_leaf_uses"]
    for a, b in combinations(trial.children, 2):
        assert not a.bounds.intersects(b.bounds)
    states = _literal_states(trial.iter_placements())
    assert len(states) == trial.unique_blocks
    mask = port_shelf.io._measure(trial)
    assert mask[0] == len({(p.x//16, p.z//16) for p in states})
    # Trace individual clock, fanout, direct and enclosing port diodes.
    for tile in (*trial.modules.values(), *trial.all_facade_modules().values()):
        for net in tile.physical.nets:
            for path in iter_net_delays(tile, net):
                assert _literal_ticks(states, path.source.pos, path.sink.pos) == path.ticks
    old, new = [analyze_register_timing(plan, t, period_ticks=65536) for t in (part.placed, trial)]
    assert new["complete"] and new["setup_ok"] and new["hold_ok"]
    assert port_shelf._preserves_timing(old, new)
    return result


@pytest.mark.parametrize("goals", [(2, 6, 11), (3, 3, 3), (-2, 7, 14), (6, 6, 6)])
def test_projected_intervals_use_the_nearest_feasible_columns(goals):
    spans = (1, 3, 0)
    requests = {i: (goals[i], spans[i]) for i in (2, 0, 1)}
    selected = pin_array._lanes(requests, 0, 12, 3)
    valid = [starts for starts in product(range(13), repeat=3)
             if all(starts[i]+spans[i]+3 <= starts[i+1] for i in range(2))]
    cost = lambda starts: sum((starts[i]-goals[i])**2 for i in range(3))
    assert tuple(selected.values()) in valid and cost(selected) == min(map(cost, valid))
    with pytest.raises(PlacementError, match="width"):
        pin_array._lanes(requests, 0, 8, 3)
    with pytest.raises(PlacementError, match="separate"):
        pin_array._lanes(requests, 0, 13, 2)


@pytest.mark.parametrize("name", ["u_cpu", "u_gpu"])
def test_existing_clock_tree_and_all_original_pin_routes(tmp_path, name):
    part = _register_array(tmp_path)
    ctx = _context(part.plan)
    saved = deepcopy(part.placed)
    trial = pin_array.connect(ctx, part.placed, part.bounds.max.y+2, name)
    _checked(part, trial)
    assert part.placed == saved
    assert trial.packing["horizontal_layout"] == "pin-array"
    assert any(trial.ports[i] != p for i, p in saved.ports.items())


def test_nested_pins_share_the_actual_fanout_and_keep_both_ties(tmp_path):
    part, ctx = _chain(tmp_path, shared=True)
    trial = pin_array.connect(ctx, part.placed, 55, "u_cpu")
    result = _checked(part, trial)
    assert all(len(c.children) <= 4 for c in trial.children)
    assert any(c.children for c in trial.children if c.exposed_ports)
    assert len(set(result.output_ports["q"][6:10])) == 4
    assert len(part.graph.constants) == 2
    assert sum(len(t.physical.north_constant_high) for t in trial.all_modules().values()) == 1


def test_failed_matching_never_reprograms_an_existing_processor(tmp_path, monkeypatch):
    part = _register_array(tmp_path)
    ctx = _context(part.plan)
    saved = deepcopy(part.placed)
    with pytest.raises(PlacementError, match="incomplete"):
        pin_array.connect(ctx, replace(part.placed, children=part.placed.children[:-1]), 287, "u_cpu")
    with pytest.raises(ValueError, match="processor root"):
        pin_array.connect(ctx, part.placed, 287, "u_input")
    with pytest.raises(PlacementError, match="space"):
        pin_array.connect(ctx, part.placed, ctx.minimum_y, "u_gpu")

    def invalid(context, trial):
        for tile in trial.all_modules().values():
            tile.clock_delays.clear()
            tile.overrides.clear()
        return {}

    monkeypatch.setattr(facade, "_match_subtree", invalid)
    with pytest.raises(PlacementError, match="clock sink"):
        pin_array.connect(ctx, part.placed, part.bounds.max.y+2, "u_cpu")
    assert part.placed == saved


@pytest.mark.parametrize("name,fold,middle,array", [
    ("u_cpu", True, False, True), ("u_gpu", True, True, 1), ("u_input", True, True, True),
])
def test_option_requires_a_matched_processor_middle_stage(tmp_path, name, fold, middle, array):
    output = tmp_path/"untouched"
    with pytest.raises(ValueError, match="pin arrays"):
        port_shelf.recenter({}, name, output, fold=fold, middle=middle, pin_array=array)
    assert not output.exists()


def test_actual_array_turns_capture_and_retire_the_same_words(tmp_path):
    part = _register_array(tmp_path)
    ctx = _context(part.plan)
    tree = pin_array.connect(ctx, part.placed, part.bounds.max.y+2, "u_cpu")
    origin = tree.bounds.min
    unit = BoundedPartition(part.graph, part.plan, tree, -61, 287).translated(
        Vec3(16-origin.x, 16-origin.y, 16-origin.z))
    inputs = {f"{k}{i}": p for k, pins in unit.input_ports.items() for i, p in enumerate(pins)}
    outputs = {f"q{i}": p for i, p in enumerate(unit.output_ports["q"])}
    ticks = unit.input_clock_loads()["clk", 0][0]+256
    steps = []
    for word in (15, 0, 7, 11, 6):
        steps.append(dict(ticks=ticks, drive={f"d{i}": bool(word & (1<<i)) for i in range(4)}))
        for _ in range(2):
            word &= (word << 1) | (word >> 3)
            steps.extend((dict(ticks=ticks, drive={"clk0": True}), dict(ticks=ticks, drive={"clk0": False})))
        steps[-1]["expect"] = {f"q{i}": bool(word & (1<<i)) for i in range(4)}
    result = run_case(unit.iter_placements(), inputs, outputs, steps, initial_ticks=2*ticks)
    assert not result["has_pending_ticks_after_scenario"]


def test_acceptance_compares_to_real_earlier_geometry_and_replays_the_archive(tmp_path, monkeypatch):
    from shamaos import bounded_checkpoint as cp
    from shamaos.geometry_archive import ChunkedWriter

    part = _register_array(tmp_path)
    ctx = _context(part.plan)
    base = part.placed
    high = base.bounds.max.y+2
    # This short existing interface already fits its staircase. Keep it.
    with pytest.raises(PlacementError, match="footprint"):
        port_shelf.pin_array_root(ctx, part.graph, base, high, "u_cpu")

    # A real extended interface can be shortened without changing the core.
    wide = facade._connect_attempt(ctx, base.cluster_id, base.children, high,
                                   dict(horizontal_layout="extended"), 260, dense="levels")
    facade._match_subtree(ctx, wide)
    source = deepcopy(wide)
    selected, cost, timing = port_shelf.pin_array_root(ctx, part.graph, wide, high, "u_cpu")
    assert source == wide
    assert cost[0] < selected.packing["middle_occupied_chunks"]
    assert cost[1] < selected.packing["middle_blocks"]
    assert timing["registers"] == 8
    path = tmp_path/"tested.pickle"
    with path.open("wb") as stream:
        ChunkedWriter(stream, protocol=5).dump(selected)
    loaded = placement_restart._read(path, cp.sha(path), cp.geometry_reader(path.stat().st_size, path))
    placement_restart._verify_subtree(ctx, loaded, loaded.cluster_id, high)
    _checked(part, loaded)
    assert loaded == selected

    measure = port_shelf._timing

    def damaged(plan, node, name):
        row = measure(plan, node, name)
        if node.packing["horizontal_layout"] == "pin-array":
            row["minimum_hold_margin_ticks"] = 0
        return row

    monkeypatch.setattr(port_shelf, "_timing", damaged)
    with pytest.raises(PlacementError, match="timing"):
        port_shelf.pin_array_root(ctx, part.graph, wide, high, "u_cpu")
    assert source == wide
