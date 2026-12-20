"""Physical checks for the optional parent data-track pass."""
from copy import deepcopy
from pathlib import Path
import random

import pytest

from shamaos.bounded_system import BoundedPartition
from shamaos.hardware import bounded_facade as facade, partition_placement as base
from shamaos.hardware.local_router import plan_bounded_domains, shorten_data_branches
from shamaos.hardware.partition_planner import Graph, build_plan
from shamaos.hardware.track_compaction import compact_data_branches
from test_local_router import _prefix_domains


def _z(tile, bit):
    return tile.track_base_z + 4 * tile.tracks[bit]


def _footprint(placements):
    states = base._literal_states(placements)
    return len(states), len({(p.x // 16, p.z // 16) for p in states})


@pytest.mark.parametrize("cells,domain,budget,improves", [
    (2, 5, None, True), (3, 8, 12, True), (3, 5, 12, False),
])
def test_mapped_pipeline_preserves_clocks_and_shortens_only_data(monkeypatch, cells, domain, budget, improves):
    path = Path(__file__).resolve().parents[1] / "experiments/partition_placement/raised_exports/evidence/pipeline-mapped.json"
    graph = Graph.read(path, "pipeline")
    options = {} if budget is None else dict(shared_prefix_budget=budget, prefix_banks=None)
    plan = build_plan(graph, cell_budget=cells, boundary_budget=8, domain_budget=domain,
                      arity=4, facade=True, **options)

    def place():
        return facade.place_with_egress(graph, plan, maximum_y=285, local_data_tracks=True, compact_routes=True)

    original = place()
    monkeypatch.setattr(facade, "shorten_data_branches", compact_data_branches)
    compact = place()
    BoundedPartition(graph, plan, compact, -61, 285).audit()
    assert base.balance_partition_clocks(plan, compact) == base.balance_partition_clocks(plan, original)
    if not improves:
        assert compact == original
        assert list(compact.iter_placements()) == list(original.iter_placements())
        return

    # Data bit 3 and clock port entity 3 deliberately share an identifier.
    saved = 0
    for before, after, clock in ((original.all_modules(), compact.all_modules(), 2),
                                  (original.all_facade_modules(), compact.all_facade_modules(), 3)):
        assert before.keys() == after.keys()
        for key, old in before.items():
            tile = after[key]
            assert (tile.physical, tile.escapes, tile.overrides) == (old.physical, old.escapes, old.overrides)
            assert tile.clock_delays == old.clock_delays
            for net in tile.physical.nets:
                change = _z(tile, net.bit) - _z(old, net.bit)
                assert change >= 0
                if net.bit == clock:
                    assert change == 0
                if not change:
                    name = f"local-tile:net-{net.bit}"
                    assert [p for p in tile.iter_placements() if p.component == name] == [
                        p for p in old.iter_placements() if p.component == name]
                saved += 2 * change * (1 + len(net.sinks))
    before_count, before_chunks = _footprint(original.iter_placements())
    count, chunks = _footprint(compact.iter_placements())
    assert count == compact.unique_blocks == before_count - saved
    assert saved > 0 and chunks < before_chunks


def _crossing_groups():
    domains, _, _, access = _prefix_domains((0, 0))
    return plan_bounded_domains(domains, branch_y=-36, trunk_y=-32,
        obstacles=(p for domain in domains for p in domain._iter_local_placements("ports")),
        access=access, max_domain_terminals=2)


def test_two_disjoint_crossbars_share_the_vacated_row_and_reduce_depth():
    tiles = _crossing_groups()
    original = deepcopy(tiles)
    shorten_data_branches(original, {0}, set())
    compact_data_branches(tiles, {0}, set())
    old_rows = {_z(t, i) for i, t in enumerate(original)}
    rows = {_z(t, i) for i, t in enumerate(tiles)}
    assert len(rows) == 5 < len(old_rows)
    assert min(rows) == min(t.track_base_z for t in tiles) > min(old_rows)
    assert list(tiles[0].iter_placements()) == list(original[0].iter_placements())
    previous = {}
    for i, tile in enumerate(tiles):
        states = base._literal_states(tile.iter_placements())
        base._check_domain_isolation(previous, states)
        previous.update(states)
        assert _z(tile, i) >= _z(original[i], i)
    assert len(previous) < sum(len(base._literal_states(t.iter_placements())) for t in original)


def test_indexed_baseline_matches_old_search_across_mixed_pitches_and_negative_rows():
    rng = random.Random(45651)
    tiles = _crossing_groups()
    for i, tile in enumerate(tiles):
        # Leaves retain the old pass exactly, exposing the index to a
        # differential check without the additional parent moves.
        tile.physical.top = f"leaf-{i}"
    for _ in range(64):
        for i, tile in enumerate(tiles):
            tile.track_base_z = -500 - i * 8 + rng.randrange(4)
            tile.tracks[i] = 0
        expected, actual = deepcopy(tiles), deepcopy(tiles)
        clocks = set(rng.sample(range(10), rng.randrange(4)))
        maximum_z = rng.randrange(-100, -10)
        shorten_data_branches(expected, clocks, set(), maximum_z=maximum_z)
        compact_data_branches(actual, clocks, set(), maximum_z=maximum_z)
        assert actual == expected
        assert max(_z(t, i) for i, t in enumerate(actual)) <= maximum_z


@pytest.mark.parametrize("fault", ["clock matching", "bank", "separation"])
def test_invalid_inputs_are_rejected_before_mutating_any_route(fault):
    tiles = _crossing_groups()
    limit = None
    if fault == "bank":
        limit = min(_z(t, i) for i, t in enumerate(tiles)) - 1
    elif fault == "clock matching":
        tiles[-1].clock_delays[9] = {}
    else:
        tiles[1].track_base_z = _z(tiles[0], 0) - 3
    original = deepcopy(tiles)
    with pytest.raises(ValueError, match=fault):
        compact_data_branches(tiles, {0}, set(), maximum_z=limit)
    assert tiles == original
