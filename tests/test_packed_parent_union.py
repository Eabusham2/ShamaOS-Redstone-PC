"""The compact host inventory must preserve the existing literal route guards."""
from dataclasses import replace
from itertools import product
from pathlib import Path
from random import Random

import pytest

from shamaos.hardware.packed_parent_union import (
    PackedParentUnion, coordinate_from_key, coordinate_key,
)
from shamaos.hardware import partition_placement as reference
from shamaos.hardware import packed_parent_union as packed
from shamaos.hardware.external_router import _trunk, _wire_x, _wire_z
from shamaos.hardware.memory import DUST, SUPPORT, repeater
from shamaos.hardware.partition_planner import Graph, build_plan
from shamaos.model import BlockState, Box, Placement, Vec3
from test_port_egress_placement import facade_pipeline


def _blocks(*items):
    return [Placement(point, state, "test-domain") for point, state in items]


@pytest.mark.parametrize("dx,dz", [(0, 0), (-33, 15), (511, -513), (-9001, -7654)])
def test_footprint_matches_full_emission_at_chunk_and_region_boundaries(facade_pipeline, dx, dz):
    from shamaos.placement_footprint import ChunkFootprint

    placed = facade_pipeline[2]
    offset = Vec3(dx, 0, dz)
    actual = ChunkFootprint()
    actual.add_cluster(placed, offset)
    expected = {((p.pos.x + dx) // 16, (p.pos.z + dz) // 16)
                for p in placed.iter_placements() if p.block.name != "minecraft:air"}
    covered = {(rx * 32 + i % 32, rz * 32 + i // 32)
               for (rx, rz), mask in actual.regions.items() for i in range(1024) if mask & (1 << i)}
    assert covered == expected
    report = actual.report()
    xs, zs = zip(*expected)
    assert report["chunk_width"] == max(xs) - min(xs) + 1
    assert report["chunk_depth"] == max(zs) - min(zs) + 1
    assert report["occupied_horizontal_chunks"] == len(expected)
    assert report["occupied_regions"] == len({(x // 32, z // 32) for x, z in expected})


def test_footprint_merges_overlapping_long_runs_with_no_diagonal_padding():
    from shamaos.placement_footprint import ChunkFootprint

    footprint = ChunkFootprint()
    footprint.vertical(-513, -1025, 1024)
    footprint.horizontal(0, 1024, -1025)
    footprint.horizontal(0, -100, 500)
    result = footprint.report()
    assert result["occupied_horizontal_chunks"] == 130 + 130 - 1
    assert result["occupied_regions"] == 6 + 6 - 1
    assert result["minimum_anvil_bytes"] == 259 * 4096 + 11 * 8192


def _old_union(domains, boxes=(), shared=None):
    states = {}
    for domain in domains:
        current = reference._literal_states(iter(domain))
        reference._check_domain_isolation(states, current)
        states.update(current)
    duplicate_count = 0
    for point, state in states.items():
        if any(box.min.x <= point.x <= box.max.x and box.min.y <= point.y <= box.max.y
               and box.min.z <= point.z <= box.max.z for box in boxes):
            if (shared or {}).get(point) != state:
                raise reference.PlacementError("reference child-envelope entry")
            duplicate_count += 1
    bounds = reference._box([*(point for box in boxes for point in (box.min, box.max)), *states])
    return states, duplicate_count, bounds


def test_codec_is_injective_at_every_packing_boundary_and_large_integer():
    axes = (-2**90, -2**25 - 1, -2**25, -1, 0, 2**25 - 1, 2**25, 2**90)
    heights = (-2**90, -65, -64, -63, 319, 447, 448, 2**90)
    points = [Vec3(*point) for point in product(axes, heights, axes)]
    keys = [coordinate_key(point.x, point.y, point.z) for point in points]
    assert len(set(keys)) == len(points)
    assert [coordinate_from_key(key) for key in keys] == points


@pytest.mark.parametrize("single_domain", [False, True])
@pytest.mark.parametrize("kind", ["equal-support", "equal-active", "adjacent-active", "headroom", "conflicting-state"])
def test_existing_domain_acceptance_is_retained(single_domain, kind):
    point = Vec3(-3, 8, 7)
    rising = BlockState.of("minecraft:redstone_wire", south="up")
    pairs = {
        "equal-support": ((point, SUPPORT), (point, SUPPORT)),
        "equal-active": ((point, DUST), (point, DUST)),
        "adjacent-active": ((point, DUST), (point.offset(dx=1, dy=1), DUST)),
        "headroom": ((point, rising), (point.offset(dy=1), SUPPORT)),
        "conflicting-state": ((point, SUPPORT), (point, DUST)),
    }
    first, second = pairs[kind]
    domains = [_blocks(first, second)] if single_domain else [_blocks(first), _blocks(second)]
    try:
        expected, duplicates, bounds = _old_union(domains)
    except reference.PlacementError:
        union = PackedParentUnion()
        with pytest.raises(reference.PlacementError):
            for domain in domains:
                union.add_domain(domain)
        with pytest.raises(reference.PlacementError, match="cannot be reused"):
            union.add_domain([])
        return
    union = PackedParentUnion()
    for domain in domains:
        union.add_domain(domain)
    summary = union.finish(minimum_y=-64, maximum_y=319)
    assert dict(union.iter_states()) == expected
    assert (summary.child_duplicates, summary.bounds) == (duplicates, bounds)


def test_current_domain_retains_prior_owner_for_repeated_support_headroom():
    point = Vec3(7, 14, -3)
    rising = BlockState.of("minecraft:redstone_wire", east="up")
    first = _blocks((point.offset(dy=1), SUPPORT))
    second = _blocks((point.offset(dy=1), SUPPORT), (point, rising))
    with pytest.raises(reference.PlacementError, match="headroom"):
        _old_union([first, second])
    union = PackedParentUnion()
    union.add_domain(first)
    with pytest.raises(reference.PlacementError, match="headroom"):
        union.add_domain(second)


def test_child_overlap_and_repeated_emissions_count_each_shared_position_once():
    point = Vec3(10, -59, 9)
    support = point.offset(dy=-1)
    boxes = (Box(Vec3(0, -60, 0), point), Box(support, Vec3(20, -58, 20)))
    shared = {point: DUST, support: SUPPORT}
    domains = [_blocks((point, DUST), (support, SUPPORT)) * 5000,
               _blocks((support, SUPPORT)) * 5000]
    expected, duplicates, bounds = _old_union(domains, boxes, shared)
    union = PackedParentUnion(boxes, shared)
    for domain in domains:
        union.add_domain(iter(domain))
    summary = union.finish(minimum_y=-60, maximum_y=319)
    assert summary.unique_blocks == 2
    assert summary.child_duplicates == duplicates == 2
    assert summary.bounds == bounds
    assert summary.emitted_operations == 15000
    assert dict(union.iter_states()) == expected


def test_rejected_iterator_cannot_leave_a_reusable_partial_union():
    def failed_domain():
        yield Placement(Vec3(1, 1, 1), SUPPORT, "partial")
        raise RuntimeError("interrupted emission")
    union = PackedParentUnion()
    with pytest.raises(RuntimeError, match="interrupted emission"):
        union.add_domain(failed_domain())
    with pytest.raises(reference.PlacementError, match="cannot be reused"):
        list(union.iter_states())
    with pytest.raises(reference.PlacementError, match="cannot be reused"):
        union.finish(minimum_y=-64, maximum_y=319)


def test_every_completed_facade_parent_has_identical_states_bounds_and_counts(facade_pipeline):
    _, _, placed = facade_pipeline
    pending, checked = [placed], 0
    while pending:
        cluster = pending.pop()
        pending.extend(cluster.children)
        if not cluster.children:
            continue
        boxes = tuple(child.bounds for child in cluster.children)
        records = [record for record in (*cluster.shared_contacts.values(), *cluster.facade_contacts.values())
                   if record["parent_cluster"] == cluster.cluster_id]
        shared = {record["position"]: DUST for record in records}
        shared.update({point.offset(dy=-1): SUPPORT for point in tuple(shared)})
        tiles = (*cluster.modules.values(), *cluster.facade_modules.values())
        expected, duplicates, bounds = _old_union([list(tile.iter_placements()) for tile in tiles], boxes, shared)
        union = PackedParentUnion(boxes, shared)
        for tile in tiles:
            union.add_domain(tile.iter_placements())
        summary = union.finish(minimum_y=-60, maximum_y=319)
        assert dict(union.iter_states()) == expected
        assert (summary.unique_blocks, summary.child_duplicates, summary.bounds) == (len(expected), duplicates, bounds)
        assert bounds == cluster.bounds
        assert sum(child.unique_blocks for child in cluster.children) + summary.unique_blocks - duplicates == cluster.unique_blocks
        checked += 1
    assert checked >= 2


@pytest.mark.parametrize("domain_budget", [5, 16])
def test_complete_generation_matches_retained_original_guard_builder(domain_budget):
    from experiments.partition_placement.parent_union.baseline_egress import place_with_egress as original_builder
    from experiments.partition_placement.port_egress import place_with_egress
    path = Path(__file__).resolve().parents[1] / "experiments/partition_placement/raised_exports/evidence/pipeline-mapped.json"
    graph = Graph.read(path, "pipeline")
    plan = build_plan(graph, cell_budget=1, boundary_budget=8, domain_budget=domain_budget, arity=4)
    before, after = original_builder(graph, plan), place_with_egress(graph, plan)
    assert reference._literal_states(before.iter_placements()) == reference._literal_states(after.iter_placements())
    assert before.all_modules() == after.all_modules()
    assert before.all_facade_modules() == after.all_facade_modules()
    pending = [(before, after)]
    while pending:
        original, candidate = pending.pop()
        for name in ("cluster_id", "bounds", "terminals", "ports", "unique_blocks", "shared_contacts",
                     "exposed_ports", "facade_contacts"):
            assert getattr(original, name) == getattr(candidate, name)
        packing = dict(candidate.packing)
        if "horizontal_gap" in packing:
            assert packing.pop("horizontal_gap") == 16
        assert original.packing == packing
        assert len(original.children) == len(candidate.children)
        pending.extend(zip(original.children, candidate.children, strict=True))


@pytest.mark.parametrize("x,z", [(-33,-32), (-1,0), (0,31), (31,31), (32,-1),
    (2**30-1,0), (2**30,0), (-2**30,0), (-2**30-1,0),
    (0,2**30-1), (0,2**30), (0,-2**30), (0,-2**30-1), (2**60,-2**60)])
@pytest.mark.parametrize("y", [-65, -64, -63, 8, 446, 447, 448])
def test_page_edges_preserve_exact_active_neighborhood(x, y, z):
    point = Vec3(x, y, z)
    for dx, dy, dz in product(range(-2, 3), repeat=3):
        other = point.offset(dx, dy, dz)
        union = PackedParentUnion()
        union.add_domain(_blocks((point, DUST)))
        if abs(dx) + abs(dz) <= 1 and abs(dy) <= 1:
            with pytest.raises(reference.PlacementError, match="adjacent active"):
                union.add_domain(_blocks((other, DUST)))
        else:
            union.add_domain(_blocks((other, DUST)))
            assert dict(union.iter_states()) == {point: DUST, other: DUST}


def test_page_envelope_checks_state_and_exact_clipped_rectangle():
    box = Box(Vec3(-34, -60, 31), Vec3(32, -58, 33))
    ports = [Vec3(-34, -59, 33), Vec3(32, -59, 31)]
    outside = [Vec3(-35, -59, 31), Vec3(33, -58, 31), Vec3(0, -59, 30), Vec3(0, -57, 32)]
    shared = dict.fromkeys(ports, DUST)
    domain = _blocks(*shared.items(), *((p, SUPPORT) for p in outside))
    union = PackedParentUnion([box], shared)
    union.add_domain(domain)
    assert union.finish(minimum_y=-60, maximum_y=319).child_duplicates == 2
    for intruder in [Vec3(-34,-60,31), Vec3(32,-58,33), ports[0]]:
        union = PackedParentUnion([box], shared)
        with pytest.raises(reference.PlacementError, match="child envelope"):
            union.add_domain(_blocks((intruder, SUPPORT)))


def _inventory_literals(operations):
    """Expand the bulk descriptors through the ordinary physical emitters."""
    for operation in operations:
        if isinstance(operation, Placement):
            yield operation
            continue
        if isinstance(operation, packed._AxisWire):
            method = _wire_x if operation.axis == "x" else _wire_z
            placements = method(operation.start, operation.end,
                signal_forward=operation.signal_forward, component=operation.component,
                include_start=operation.include_start, include_end=operation.include_end)
            if isinstance(operation, packed._RepeatingLanding):
                from itertools import islice
                _,_,_,_,a,b,_ = operation.parameters()
                placements = islice(placements, 2*a, 2*(b+1))
        else:
            assert isinstance(operation, packed._TrunkWire)
            placements = _trunk(operation.source, operation.sinks,
                component=operation.component, toward_source=operation.toward_source)
        overrides = operation.overrides.points if operation.overrides is not None else {}
        for placement in placements:
            state = overrides.get(placement.pos)
            yield placement if state is None else replace(placement, block=state)


def _assert_same_pages(before, after):
    assert before._pages.keys() == after._pages.keys()
    for key, expected in before._pages.items():
        actual = after._pages[key]
        assert (expected.states, expected.occupied, expected.active, expected.climbing) == (
            actual.states, actual.occupied, actual.active, actual.climbing)


@pytest.mark.parametrize("axis,direction,start", tuple(product(("x", "z"), (-1, 1), (-33, 31, 2**60))))
def test_bulk_axes_preserve_literal_states_page_edges_and_endpoint_flags(monkeypatch, axis, direction, start):
    monkeypatch.setattr(packed, "_tile_inventory", iter)
    point = Vec3(start, 8, -33) if axis == "x" else Vec3(-33, 8, start)
    anchor = Placement(Vec3(0, -63, 0), SUPPORT, "nonempty-envelope")
    for length, include_start, include_end, forward in product(
            (0, 1, 2, 9, 10, 11, 31, 32, 33, 65), (False, True), (False, True), (False, True)):
        end = point.offset(dx=direction * length) if axis == "x" else point.offset(dz=direction * length)
        operation = packed._AxisWire(point, end, axis, forward, "bulk-axis", include_start, include_end)
        before, after = PackedParentUnion(), PackedParentUnion()
        before.add_domain(_inventory_literals([anchor, operation]))
        after.add_tile([anchor, operation])
        assert before.finish(minimum_y=-64, maximum_y=319) == after.finish(minimum_y=-64, maximum_y=319)
        _assert_same_pages(before, after)


@pytest.mark.parametrize("toward_source", [False, True])
@pytest.mark.parametrize("offsets", [
    (), (0,), (-1, 1), (-65, -64, -32, -31, -1, 0, 1, 2, 32, 33, 65),
    (301, 11, -1, -11, -12, 11, 12, 13, -303, -22, 33, -32, 0),
    tuple(range(33, -34, -1)),
])
def test_bulk_trunks_preserve_junction_diodes_and_sparse_overrides(monkeypatch, toward_source, offsets):
    monkeypatch.setattr(packed, "_tile_inventory", iter)
    point = Vec3(-33, 8, 31)
    overrides = packed._RouteOverrides({point: repeater("north", delay=4),
        point.offset(dy=-1): DUST, point.offset(dx=1): None,
        point.offset(dx=32): BlockState.of("minecraft:redstone_wire", east="up")})
    operation = packed._TrunkWire(point, tuple(point.offset(dx=offset) for offset in offsets),
        "bulk-trunk", toward_source, overrides)
    before, after = PackedParentUnion(), PackedParentUnion()
    before.add_domain(_inventory_literals([operation]))
    after.add_tile([operation])
    assert before.finish(minimum_y=-64, maximum_y=319) == after.finish(minimum_y=-64, maximum_y=319)
    _assert_same_pages(before, after)


def test_bulk_trunks_match_literal_random_taps_phases_and_overrides(monkeypatch):
    monkeypatch.setattr(packed, "_tile_inventory", iter)
    random = Random(8427)
    starts = (-2**60, -33, -32, -1, 0, 31, 32, 2**60)
    replacements = (None, SUPPORT, DUST, repeater("north", delay=4),
                    BlockState.of("minecraft:redstone_wire", north="up"))
    for _ in range(48):
        point = Vec3(random.choice(starts), 8, random.choice(starts))
        taps = [random.randint(-384, 384) for _ in range(random.randint(1, 24))]
        taps.extend(random.choices(taps, k=3))
        random.shuffle(taps)
        sinks = tuple(point.offset(dx=dx) for dx in taps)
        lo, hi = min(0, *taps), max(0, *taps)
        overrides = packed._RouteOverrides({
            point.offset(dx=random.randint(lo, hi), dy=random.choice((-1, 0))): random.choice(replacements)
            for _ in range(6)
        })
        for toward_source in (False, True):
            operation = packed._TrunkWire(point, sinks, "random-trunk", toward_source, overrides)
            before, after = PackedParentUnion(), PackedParentUnion()
            before.add_domain(_inventory_literals([operation]))
            after.add_tile([operation])
            assert before.finish(minimum_y=-64, maximum_y=319) == after.finish(minimum_y=-64, maximum_y=319)
            _assert_same_pages(before, after)


def test_long_trunk_uses_one_run_per_gap_and_shares_interior_pages():
    source = Vec3(-17, 8, 31)
    operation = packed._TrunkWire(source, (source.offset(dx=-100000), source.offset(dx=99999)), "long")
    lo, hi, runs = operation.parameters()
    assert (hi - lo + 1, len(runs)) == (200000, 2)
    current = {}
    PackedParentUnion()._add_trunk(current, operation)
    # The same phase returns after five 32-block pages. Both layers share
    # their immutable patterns even before isolation against earlier domains.
    for y in (7, 8):
        assert current[2, y, 0] is current[7, y, 0]
        assert current[-2, y, 0] is current[-7, y, 0]


@pytest.mark.parametrize("reverse", [False, True])
def test_bulk_trunk_shared_pages_keep_other_rows_local(monkeypatch, reverse):
    monkeypatch.setattr(packed, "_tile_inventory", iter)
    first, second, short = Vec3(-33, 8, -1), Vec3(545, 8, -2), Vec3(66, 8, -3)
    operations = [packed._TrunkWire(first, (first.offset(dx=600),), "east"),
                  packed._TrunkWire(second, (second.offset(dx=-600),), "west"),
                  packed._TrunkWire(short, (short.offset(dx=20),), "short")]
    if reverse:
        operations.reverse()
    before, after = PackedParentUnion(), PackedParentUnion()
    before.add_domain(_inventory_literals(operations))
    after.add_tile(operations)
    assert before.finish(minimum_y=-64, maximum_y=319) == after.finish(minimum_y=-64, maximum_y=319)
    _assert_same_pages(before, after)


@pytest.mark.parametrize("axis,direction", tuple(product(("x", "z"), (-1, 1))))
def test_bulk_axis_overrides_preserve_support_climbing_and_none_sentinels(monkeypatch, axis, direction):
    monkeypatch.setattr(packed, "_tile_inventory", iter)
    point = Vec3(31, 8, -33)
    end = point.offset(dx=direction * 94) if axis == "x" else point.offset(dz=direction * 94)
    overrides = packed._RouteOverrides({point: None, point.offset(dy=-1): None,
        end: BlockState.of("minecraft:redstone_wire", north="up"),
        end.offset(dy=-1): BlockState.of("minecraft:gold_block")})
    operation = packed._AxisWire(point, end, axis, True, "bulk-overrides", overrides=overrides)
    before, after = PackedParentUnion(), PackedParentUnion()
    before.add_domain(_inventory_literals([operation]))
    after.add_tile([operation])
    assert before.finish(minimum_y=-64, maximum_y=319) == after.finish(minimum_y=-64, maximum_y=319)
    _assert_same_pages(before, after)


@pytest.mark.parametrize("trunk", [False, True])
@pytest.mark.parametrize("kind", ["adjacent", "headroom", "reverse-headroom", "conflict", "child", "height"])
def test_bulk_tile_rejections_retain_all_literal_guards(monkeypatch, kind, trunk):
    monkeypatch.setattr(packed, "_tile_inventory", iter)
    point = Vec3(31, 8, -33)
    rising = BlockState.of("minecraft:redstone_wire", east="up")
    climb = point.offset(dx=64 if trunk else 32)
    overrides = packed._RouteOverrides({climb: rising})
    probe = point
    if trunk:
        # Check a clean interior page separately from the overridden one.
        probe = point.offset(dx=64)
        operation = packed._TrunkWire(point, (point.offset(dx=159),), "bulk-negative", overrides=overrides)
    else:
        operation = packed._AxisWire(point, point.offset(dx=94), "x", True, "bulk-negative", overrides=overrides)
    domains, boxes, maximum_y = [[operation]], (), 319
    if kind == "adjacent":
        domains.append(_blocks((probe.offset(dx=31, dy=1, dz=1), DUST)))
        message = "adjacent active"
    elif kind in ("headroom", "reverse-headroom"):
        domains.append(_blocks((climb.offset(dy=1), SUPPORT)))
        if kind == "reverse-headroom":
            domains.reverse()
        message = "headroom"
    elif kind == "conflict":
        domains[0].extend(_blocks((probe.offset(dx=33), SUPPORT)))
        message = "incompatible parent"
    elif kind == "child":
        boxes = (Box(probe.offset(dx=31, dy=-1), probe.offset(dx=33)),)
        message = "child envelope"
    else:
        maximum_y = 7
        message = "height envelope"
    for bulk in (False, True):
        union = PackedParentUnion(boxes)
        with pytest.raises(reference.PlacementError, match=message):
            for domain in domains:
                if bulk:
                    union.add_tile(domain)
                else:
                    union.add_domain(_inventory_literals(domain))
            union.finish(minimum_y=-64, maximum_y=maximum_y)
        with pytest.raises(reference.PlacementError, match="cannot be reused"):
            union.add_tile([])


def test_bulk_shared_contacts_and_repeated_emissions_keep_exact_counts(monkeypatch):
    monkeypatch.setattr(packed, "_tile_inventory", iter)
    point = Vec3(-33, 8, 31)
    support = point.offset(dy=-1)
    box = Box(support, point)
    shared = {point: DUST, support: SUPPORT}
    operation = packed._AxisWire(point, point.offset(dx=94), "x", True, "bulk-duplicates")
    before, after = PackedParentUnion((box, box), shared), PackedParentUnion((box, box), shared)
    for domain in ([operation, operation], _blocks((support, SUPPORT))):
        before.add_domain(_inventory_literals(domain))
        after.add_tile(domain)
    expected, actual = before.finish(minimum_y=-64, maximum_y=319), after.finish(minimum_y=-64, maximum_y=319)
    assert actual == expected
    assert (actual.unique_blocks, actual.child_duplicates, actual.emitted_operations) == (190, 2, 381)
    _assert_same_pages(before, after)


def test_interrupted_bulk_tile_cannot_expose_or_reuse_partial_pages(monkeypatch):
    def interrupted(_):
        yield packed._AxisWire(Vec3(-33, 8, 31), Vec3(65, 8, 31), "x", True, "interrupted")
        raise RuntimeError("interrupted inventory")
    monkeypatch.setattr(packed, "_tile_inventory", interrupted)
    union = PackedParentUnion()
    with pytest.raises(RuntimeError, match="interrupted inventory"):
        union.add_tile(None)
    assert not union._pages
    for action in (lambda: union.add_tile(None), lambda: union.add_domain([]),
                   lambda: union.finish(minimum_y=-64, maximum_y=319), lambda: list(union.iter_states())):
        with pytest.raises(reference.PlacementError, match="cannot be reused"):
            action()


def test_every_small_facade_tile_has_identical_ordered_literals_and_bulk_inventory(facade_pipeline):
    _, _, placed = facade_pipeline
    pending, checked, native = [placed], 0, 0
    while pending:
        cluster = pending.pop()
        pending.extend(cluster.children)
        boxes = tuple(child.bounds for child in cluster.children)
        records = [record for record in (*cluster.shared_contacts.values(), *cluster.facade_contacts.values())
                   if record["parent_cluster"] == cluster.cluster_id]
        shared = {record["position"]: DUST for record in records}
        shared.update({point.offset(dy=-1): SUPPORT for point in tuple(shared)})
        before, after = PackedParentUnion(boxes, shared), PackedParentUnion(boxes, shared)
        for tile in (*cluster.modules.values(), *cluster.facade_modules.values()):
            literal = list(tile.iter_placements())
            assert literal == list(_inventory_literals(packed._tile_inventory(tile)))
            before.add_domain(literal)
            after.add_tile(tile)
            _assert_same_pages(before, after)
            checked += 1
            native += bool(tile.physical.cell_types)
        assert before.finish(minimum_y=-64, maximum_y=319) == after.finish(minimum_y=-64, maximum_y=319)
    assert checked >= 5
    assert native >= 3


def test_repeated_page_patterns_share_storage_without_cross_page_mutation():
    first, second = Vec3(0, 8, 0), Vec3(64, 8, 0)
    union = PackedParentUnion()
    union.add_domain(_blocks((first, SUPPORT), (second, SUPPORT)))
    pages = list(union._pages.values())
    assert pages[0] is pages[1]
    with pytest.raises(TypeError):
        pages[0].states[SUPPORT] = 0
    extension = first.offset(dx=1)
    union.add_domain(_blocks((extension, SUPPORT)))
    assert list(union.iter_states()) == [(first, SUPPORT), (extension, SUPPORT), (second, SUPPORT)]
    assert pages[1].occupied == 1
    summary = union.finish(minimum_y=-64, maximum_y=319)
    assert (summary.unique_blocks, summary.domains, summary.emitted_operations) == (3, 2, 3)


def test_page_intern_eviction_keeps_previously_stored_geometry_and_order():
    first, second = Vec3(0, 8, 0), Vec3(64, 8, 0)
    union = PackedParentUnion()
    union.add_domain(_blocks((first, SUPPORT), (second, SUPPORT)))
    retained = list(union._pages.values())
    expected = [(first, SUPPORT), (second, SUPPORT)]
    for index in range(1100):
        # Each sparse pattern is distinct; ordinary page spacing keeps these
        # disconnected support blocks outside the first two stored pages.
        point = Vec3((index + 100) * 32, 8, 0)
        expected.extend((point.offset(dx=bit), SUPPORT)
                        for bit in range(11) if (index + 1) & (1 << bit))
    union.add_domain(_blocks(*expected[2:]))
    assert union._store.cache_info().currsize == 1024
    assert list(union.iter_states()) == expected
    extension = first.offset(dx=1)
    union.add_domain(_blocks((extension, SUPPORT)))
    assert list(union.iter_states()) == [expected[0], (extension, SUPPORT), *expected[1:]]
    assert retained[0] is retained[1]
    assert retained[1].occupied == 1
    # More than 1024 different old/new page pairs also exercise a bounded
    # merge memo after the corresponding intern entries have been evicted.
    extensions = [(Vec3((index + 100) * 32 + 16, 8, 0), SUPPORT)
                  for index in range(1100)]
    union.add_domain(_blocks(*extensions))
    assert dict(union.iter_states()) == dict([*expected, (extension, SUPPORT), *extensions])
    assert union._store.cache_info().currsize == 1024


@pytest.mark.parametrize("sign,forward,early", list(product((1,-1),(True,False),(True,False))))
def test_repeating_stair_tops_equal_every_directed_diode_and_literal_support(sign,forward,early):
    from shamaos.hardware.external_router import _corner_stair, _gate_turn
    from shamaos.hardware.routing import iter_stair
    from shamaos.hardware.local_router import _clock_axis
    for rise in (2,4,10,11,12,19,22,50,117,302):
        for length in (8, 108, 530, 631):
            start = Vec3(-37,-57,-410)
            stop = start.offset(dx=sign*(rise+rise//5+length),dy=rise,dz=15 if early else 0)
            def original():
                return list(_gate_turn(_corner_stair(start,stop),forward,"wire") if early else
                            iter_stair(start,stop,axis="x",signal_forward=forward,component="wire"))
            def shortened():
                return list(packed._stair_inventory(start,stop,signal_forward=forward,
                                                    component="wire",early=early))
            try:
                blocks = original()
            except ValueError:
                with pytest.raises(ValueError):
                    shortened()
                continue
            ops = shortened()
            assert blocks == list(_inventory_literals(ops))
            if length>500:
                assert sum(isinstance(p,packed._RepeatingLanding) for p in ops)==1
            old = sum(p.block.name=="minecraft:repeater" for p in blocks)
            new = sum(_clock_axis(p,stop.y+4,-100,100)[0] if isinstance(p,packed._AxisWire)
                      else p.block.name=="minecraft:repeater" for p in ops)
            assert new==old
