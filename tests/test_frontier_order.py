"""Compare the complete emitted wire paths on a registered rotate network."""
from types import SimpleNamespace

import pytest

from shamaos.hardware import bounded_facade as facade, partition_placement as placement
from shamaos.hardware.local_router import frontier_order
from shamaos.hardware.register_timing import analyze_register_timing
from shamaos.hardware.route_timing import input_clock_loads
from shamaos.model import Box, Vec3
from test_inner_gate_placement import OPTIONS
from test_leaf_density import _literal_paths
from test_low_profile_wiring import _routed
from test_partition_density import _read


def _rotate_word(path):
    # Both control bits drive 16 local gates from the boundary. Every
    # register and intermediate value keeps its original net identity.
    ports = {
        "clk": {"direction": "input", "bits": [2]},
        "choose": {"direction": "input", "bits": [3, 4]},
        "input": {"direction": "input", "bits": list(range(10, 26))},
        "out": {"direction": "output", "bits": list(range(500, 516))},
    }
    cells = {}
    current = list(range(100, 116))
    for i, value in enumerate(current):
        cells[f"in{i}"] = {"type": "$_DFF_P_", "connections": {
            "D": [10+i], "Q": [value], "C": [2]}}
    for stage in range(2):
        following = [q+16 for q in current]
        for i, value in enumerate(following):
            cells[f"mux{stage}-{i}"] = {"type": "$_MUX_", "connections": {
                "A": [current[i]], "B": [current[(i-(1 << stage)) % 16]],
                "S": [3+stage], "Y": [value]}}
        current = following
    for i, value in enumerate(current):
        cells[f"out{i}"] = {"type": "$_DFF_P_", "connections": {
            "D": [value], "Q": [500+i], "C": [2]}}
    return _read(path, cells, ports)


def test_rotate_word_routes_every_lane_and_shortens_the_critical_register_path(tmp_path, monkeypatch):
    graph = _rotate_word(tmp_path)
    previous = placement._place_leaf

    def block_extra_lane(*args, **kwargs):
        if kwargs.get("wider_apron"):
            raise placement.PlacementError("blocked extra lane")
        return previous(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(placement, "_place_leaf", block_extra_lane)
        before, old_area = _routed(graph, **OPTIONS)
    after, new_area = _routed(graph, **OPTIONS)
    assert before.plan == after.plan
    assert after.placed.packing["frontier_order"]
    assert after.placed.packing["wider_apron"]
    assert after.placed.unique_blocks < before.placed.unique_blocks
    assert after.bounds.size.x <= before.bounds.size.x
    assert after.bounds.size.z < before.bounds.size.z
    assert after.bounds.size.y == before.bounds.size.y
    assert input_clock_loads(after.plan, after.placed)["clk",0][1] == 32
    old_chunks, old_paths = _literal_paths(before.placed)
    new_chunks, new_paths = _literal_paths(after.placed)
    assert new_chunks == new_area < old_area == old_chunks
    assert new_paths.keys() == old_paths.keys()
    assert max(new_paths.values()) <= max(old_paths.values())
    assert sum(new_paths.values()) < sum(old_paths.values())
    earlier = analyze_register_timing(before.plan, before.placed, period_ticks=512)
    current = analyze_register_timing(after.plan, after.placed, period_ticks=512)
    assert current["registers"] == earlier["registers"] == 32
    assert current["minimum_period_ticks"] < earlier["minimum_period_ticks"]
    assert all(current[k] for k in ("complete", "setup_ok", "hold_ok", "clock_period_ok"))

    tile, = before.placed.modules.values()
    initial = sorted(tile.physical.cell_origins, key=lambda name: tile.physical.cell_origins[name].x)
    ordered = frontier_order(tile.physical, initial)
    assert ordered != initial and sorted(ordered) == sorted(initial)
    assert ordered == frontier_order(tile.physical, initial)
    # A larger nonstandard row cannot enter the bounded search.
    assert frontier_order(None, list(range(65))) == list(range(65))


@pytest.mark.parametrize("failure", ["blocked", "buried", None])
def test_short_parent_corridor_preserves_wider_retry_and_exposed_face(monkeypatch, failure):
    # The first trial misses the measured face by four blocks. The short
    # retry needs only one extra landing. Force each failure independently.
    children = (SimpleNamespace(cluster_id=1, exposed_ports={0: None},
                                bounds=Box(Vec3(0,0,0), Vec3(40,12,80))),)
    context = SimpleNamespace(minimum_y=-60, compact_routes=True, low_profile=True,
                              links_by_cluster={2:[]}, prefix_options=lambda cid: {})
    proposals = []

    def attempt(context, cid, children, ceiling, packing, apron, *args, **kwargs):
        proposals.append(apron)
        if apron == 21 and failure == "blocked":
            raise placement.PlacementError("no stair")
        overrun = 4 if apron == 14 or (apron == 21 and failure == "buried") else 0
        contact = Vec3(4,12,80+apron)
        tile = SimpleNamespace(physical=SimpleNamespace(
            input_ports={"x":(contact,)}, output_ports={}))
        return SimpleNamespace(modules={0:tile}, facade_modules={}, packing=packing,
                               bounds=Box(Vec3(0,-60,0), contact.offset(dz=overrun)))

    monkeypatch.setattr(facade, "_connect_attempt", attempt)
    node = facade._route_apron(context, 2, children, 287, {}, 0, dense="levels")
    assert proposals == ([14,21,30] if failure else [14,21])
    assert node.packing["export_apron"] == proposals[-1]
    assert node.bounds.max.z == node.modules[0].physical.input_ports["x"][0].z
