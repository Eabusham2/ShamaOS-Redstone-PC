"""Compare the 3D search to exhaustive coordinates and exact emitted geometry."""
from dataclasses import replace
from random import Random

import pytest

from shamaos import bounded_checkpoint as checkpoint
from shamaos.bounded_system import _contains
from shamaos.component_build import place_component
from shamaos.hardware.contours import isolated, profile_boxes
from shamaos.interlock_placement import _adjacent, _free, _sum_distance
from shamaos.model import Vec3, Box
from test_io_compaction import _registers
from test_low_profile_wiring import _routed
from test_machine_build import CHILD


def test_only_empty_intervals_are_free():
    assert list(_free(-4, 20, [(18, 21), (-12, -7), (-2, 2), (4, 11), (3, 9), (13, 16)])) == [
        (-4, -3), (12, 12), (17, 17)]
    assert not list(_free(0, 5, [(0, 5)]))
    assert list(_free(4, 4, ())) == [(4, 4)]
    ends = [4, 4, -5, -5, 7, -31, 92]
    evaluate, center = _sum_distance(ends)
    assert center == 4
    for x in range(-50, 51):
        assert evaluate(x) == sum(abs(x-a) for a in ends)


def test_sweep_matches_every_legal_integer_translation():
    rng = Random(6743)
    moving = (Box(Vec3(0,0,0),Vec3(3,2,5)), Box(Vec3(1,3,0),Vec3(1,7,3)))
    still = Vec3(0,0,0)
    for _ in range(60):
        fixed = []
        for _ in range(4):
            start = Vec3(rng.randrange(-16,21), rng.randrange(-4,18), rng.randrange(-8,17))
            fixed.append(Box(start, start.offset(rng.randrange(0,5),rng.randrange(1,7),1)))
        ends = [rng.randrange(-25, 25) for _ in range(10)]
        rises = rng.randrange(1, 6)
        bounds = (-10, 14, -2, 12)
        expected = {(sum(abs(a) for a in ends),0,0,0)}
        for dx in range(-10, 15):
            for dy in range(-2, 13):
                if all(b.min.x-a.max.x-dx > 4 or a.min.x+dx-b.max.x > 4 or
                       b.min.y-a.max.y-dy > 2 or a.min.y+dy-b.max.y > 2 or
                       b.min.z-a.max.z > 4 or a.min.z-b.max.z > 4 for a in moving for b in fixed):
                    expected.add((sum(abs(a-dx) for a in ends)-2*rises*dy, abs(dx)+abs(dy), dx,dy))
        actual = _adjacent(moving, fixed, prev=still, ends=ends, rises=rises, bounds=bounds)
        assert (actual.x, actual.y) == min(expected)[2:]


def test_interlocked_envelopes_keep_ascending_dust_and_cases_apart():
    body = (Box(Vec3(0,0,0), Vec3(99,14,10)), Box(Vec3(0,15,0), Vec3(40,39,10)))
    controller = (Box(Vec3(110,0,0), Vec3(151,19,10)),)
    best = _adjacent(controller, body, prev=Vec3(0,0,0), ends=[-110,-110], rises=1,
                     bounds=(-110,0,0,20))
    moved = (checkpoint.move_box(controller[0],best),)
    assert moved[0].min == Vec3(45,20,0)
    assert moved[0].intersects(Box(Vec3(0,0,0),Vec3(99,39,10)))
    assert isolated(moved, body)
    assert not isolated((checkpoint.move_box(moved[0], Vec3(0,-4,0)),), body)


@pytest.mark.parametrize("count,budget", [(12, 4), (20, 6)])
def test_collision_bands_cover_every_parent_route_and_support(tmp_path, count, budget):
    graph, *_ = _registers(tmp_path, count, 8)
    part, _ = _routed(graph, low=True, budget=budget, dense=True, native=True)
    bands = profile_boxes(part.placed)
    assert 1 < len(bands) <= 8
    assert all(a.max.y < b.min.y for a,b in zip(bands,bands[1:]))
    assert sum(b.size.x*b.size.y*b.size.z for b in bands) < (
        part.bounds.size.x*part.bounds.size.y*part.bounds.size.z)
    for item in part.iter_placements():
        assert sum(_contains(box, item.pos) for box in bands) == 1


def test_sealed_contour_poses_preserve_all_ports_and_emitted_blocks(tmp_path):
    pins = place_component(mapped=CHILD, top="pipeline", directory=tmp_path/"parts", port_budget=2,
                           stacked_logic=True, reserve_bytes=0)
    part = checkpoint.seal_placement(**pins, cache=tmp_path/"seal")
    try:
        assert part.collision_boxes == (part.bounds,)
        assert "collision_bands" not in part.manifest()
        delta = Vec3(-37,11,17)
        pose = replace(part, use_contours=True).translated(delta)
        contract = pose.routing_interfaces()
        assert pose.collision_boxes == contract.obstacle_bounds
        assert set(contract.access) == set(contract.endpoint_bounds)
        assert all(_contains(b, p) and p.z == b.max.z for p,b in contract.endpoint_bounds.items())
        assert pose.input_clock_loads() == part.input_clock_loads()
        original = {b.pos:b.block for b in part.iter_placements()}
        assert {b.pos:b.block for b in pose.iter_placements()} == {
            checkpoint.move(p, delta): state for p, state in original.items()}
        assert pose.manifest()["collision_bands"]
    finally:
        part.close()


def test_depth_sweep_matches_exhaustive_branched_trunks():
    from shamaos.interlock_placement import _depth
    from shamaos.fold_placement import _distance

    moving = (Box(Vec3(-4,-4,-3), Vec3(2,2,1)),)
    fixed = (Box(Vec3(0,0,-24), Vec3(10,5,-15)),)
    rng = Random(2290)
    for _ in range(100):
        nets = []
        for _ in range(7):
            net = []
            for i in (0,1,-1):
                z = [rng.randrange(-40, 41) for _ in range(rng.randrange(1,8))]
                net.append((i,0,0,min(z),sum(z),len(z)))
            nets.append(net)
        dz = rng.randrange(-7, 8)
        actual = _depth(moving, fixed, bounds=(-40,40), current=0, index=0, nets=nets,
                        shifts=[Vec3(0,0,z) for z in (0,dz,0)])
        expected = min((_distance(nets,[(0,z),(0,dz),(0,0)]), abs(z), z)
                       for z in range(-40,41) if z < -29 or z > -8)
        assert actual == expected[2]


def test_optional_interlock_survives_real_route_comparison(tmp_path):
    import json
    from copy import deepcopy
    from contextlib import ExitStack
    from shamaos.machine_build import connect_components
    from shamaos.machine_timing import CORE_PERIOD
    from test_machine_build import SHELL

    # Each different port budget yields a different body around the same
    # two-register pipeline. Expose every bit and chain all three stages.
    data = json.loads(SHELL.read_text())
    mod = data["modules"]["pipeline_system"]
    template = mod["cells"].pop("u_pipeline")
    for key in ("q","one","zero"):
        del mod["ports"][key]
    parts = {}
    with ExitStack() as resources:
        for i, budget in enumerate((2,8,4)):
            name = f"p{i}"
            pins = place_component(mapped=CHILD, top="pipeline", directory=tmp_path/name,
                                   port_budget=budget, stacked_logic=True, maximum_y=287, reserve_bytes=0)
            part = checkpoint.seal_placement(**pins, period_ticks=CORE_PERIOD, cache=tmp_path/name/"seal")
            resources.callback(part.close)
            parts[name] = part
            k = 10 + 4*i
            cell = deepcopy(template)
            cell["connections"] = dict(clk=[2], d=[4 if i == 0 else k-4], q=[k,k+1], one=[k+2], zero=[k+3])
            mod["cells"][name] = cell
            mod["ports"][f"outputs{i}"] = {"direction":"output", "bits":list(range(k,k+4))}
        path = tmp_path/"shell.json"
        path.write_text(json.dumps(data))
        results = []
        for search in (False,True):
            logic = connect_components(parts, path, shell_top="pipeline_system", origin=Vec3(0,-60,0),
                                       minimum_y=-60, native_search=search)
            report = logic.shell.source["layout_comparison"]
            assert any(row["layout"].startswith("tight-contour-") for row in report["trials"]) == search
            row, = [r for r in report["trials"] if r["layout"] == report["selected"]]
            # This external-clock fixture has no controller. It reports the
            # required clock interval. A direct 70-tick clock is too fast.
            for r in row["checked_handoffs"]:
                assert r["minimum_hold_margin_ticks"] >= 0
                assert r["period_ticks"] < r["minimum_period_ticks"] <= CORE_PERIOD
                assert r["setup_ok"] is False
            from shamaos.machine_timing import qualify_interconnect
            with pytest.raises(ValueError, match="unsafe component handoffs"):
                qualify_interconnect(logic)
            results.append(row)
        old, new = results
        assert max(r["minimum_period_ticks"] for r in new["checked_handoffs"]) <= max(
            r["minimum_period_ticks"] for r in old["checked_handoffs"])
        for key in ("chunks", "wire_placements", "wire_chunks"):
            assert new[key] <= old[key]
        assert new["width"]*new["depth"] <= old["width"]*old["depth"]


def test_cavity_cover_preserves_long_runs_and_exposes_clear_gate_space():
    from shamaos.hardware.contours import _Pockets, volume
    from itertools import combinations
    bounds = Box(Vec3(-164,-60,-95), Vec3(187,225,105))
    shape = _Pockets(bounds)
    boxes = [
        Box(Vec3(-164,-60,-95),Vec3(-14,178,-23)),
        Box(Vec3(127,15,-95),Vec3(180,210,5)),
        Box(Vec3(-164,180,0),Vec3(187,181,0)),
        Box(Vec3(-13,-60,-65),Vec3(-13,-59,105)),
        Box(Vec3(110,-54,103),Vec3(111,32,105)),
    ]
    for b in boxes:
        shape.include(b.min.x,b.min.y,b.min.z,b.max.x,b.max.y,b.max.z)
    cover = shape.finish()
    assert volume(cover) < volume([bounds])//2
    assert not any(a.intersects(b) for a,b in combinations(cover,2))
    for b in boxes:
        # The sum of disjoint intersections must recover each whole cuboid,
        # including both supports in the crossing wires.
        overlap = 0
        for p in cover:
            if p.intersects(b):
                size = [min(getattr(p.max,i),getattr(b.max,i))-max(getattr(p.min,i),getattr(b.min,i))+1
                        for i in "xyz"]
                overlap += size[0]*size[1]*size[2]
        assert overlap == volume((b,))
    cavity = Box(Vec3(8,0,-65),Vec3(98,155,-6))
    assert bounds.intersects(cavity) and isolated(cover,(cavity,))


def test_real_routed_subtree_can_use_a_3d_cover_without_losing_a_single_support(tmp_path):
    from shamaos.hardware.contours import volume
    graph, *_ = _registers(tmp_path, 16, 8)
    part, _ = _routed(graph, low=True, budget=6, dense=True, native=True)
    cover = profile_boxes(part.placed,pockets=True)
    assert volume(cover) <= volume(profile_boxes(part.placed))
    assert len(cover) <= 4*16*3+1
    for block in part.iter_placements():
        assert sum(_contains(box,block.pos) for box in cover)==1


def test_joint_cavity_search_matches_every_xyz_translation_with_real_fanout_weights():
    from shamaos.interlock_placement import _cavity
    from shamaos.fold_placement import _distance
    rng = Random(3319)
    shapes = [Box(Vec3(0,0,0),Vec3(1,1,2)), Box(Vec3(0,2,0),Vec3(3,2,1))]
    still = Vec3(0,0,0)
    def legal(x,y,z):
        return all(b.min.x-a.max.x-x>4 or a.min.x+x-b.max.x>4 or
                   b.min.y-a.max.y-y>2 or a.min.y+y-b.max.y>2 or
                   b.min.z-a.max.z-z>4 or a.min.z+z-b.max.z>4
                   for b in fixed for a in shapes)
    for _ in range(18):
        fixed = []
        for i in range(7):
            p = Vec3(rng.randrange(-10,11),rng.randrange(-6,11),rng.randrange(-12,13))
            fixed.append(Box(p,p.offset(2,3,1)))
            if not legal(0,0,0):
                fixed.pop()
        nets = []
        for i in range(3):
            contacts = []
            for key in (0,1,-1):
                xs = [rng.randrange(-11,12) for j in range(rng.randrange(1,4))]
                zs = [rng.randrange(-11,12) for j in xs]
                contacts.append((key,min(xs),max(xs),min(zs),sum(zs),len(xs)))
            nets.append(contacts)
        n = sum(net[0][-1] for net in nets)
        expected = min((_distance(nets,[(x,z),(0,0),(0,0)])-n*y,abs(x)+abs(y)+abs(z),x,y,z)
                       for x in range(-7,8) for y in range(-4,6) for z in range(-6,7) if legal(x,y,z))
        optimum = _cavity(shapes,fixed,bounds=((-7,-4,-6),(7,5,6)),prev=still,index=0,nets=nets,
                          shifts=[still]*3,budget=4096)
        assert optimum == Vec3(*expected[2:])
