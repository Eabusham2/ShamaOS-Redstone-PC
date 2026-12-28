"""Follow the direct inter-module wire paths through planning, matching and emission."""
from dataclasses import replace
from random import Random

import pytest

from shamaos.hardware.cross_row import _between, _positions, interior_routes
from shamaos.hardware.interfaces import RoutingInterfaces
from shamaos.hardware.leaf_summary import leaf_summary
from shamaos.hardware.partition_placement import _literal_states, translate_tile
from shamaos.hardware.route_timing import iter_net_delays
from shamaos.hardware.shell_clock import check_clock_arrivals, shorten_data_trunks, wire_shell
from shamaos.model import Vec3
from shamaos.placement_footprint import ChunkFootprint
from shamaos.synthesis import Endpoint, PhysicalNetlist, RoutedNet
from test_fabric_routes import _check_emission, _literal_ticks
from test_wall_routes import _check_isolation


def _bus(width=16, span=800, *, reverse=False, clock=False, pitch=4):
    def pin(x, z, drive, name="datapath", label="d"):
        return Endpoint(f"macro:{name}[0]", label, Vec3(x,1,z), drive)
    nets = []
    for i in range(width):
        x = i*4
        drive = pin(x, -span, True)
        ends = (pin(x+260, 0, False), pin(x+410, 0, False))
        if reverse and i%2:
            drive = pin(x+410, 0, True)
            ends = (pin(x, -span, False), pin(x+260, 0, False))
        nets.append(RoutedNet(i+1, drive, ends, i))
    parts = {}
    if clock:
        class Receiver:
            input_ports = {"clk": (Vec3(800,1,0), Vec3(860,1,0))}

            def input_clock_loads(self):
                return {("clk",0): (30,4), ("clk",1): (77,8)}

        parts["receiver"] = Receiver()
        ends = tuple(pin(x,0,False,"receiver","clk") for x in (800,860))
        nets.append(RoutedNet(1000,pin(790,-span,True,"control","core_clk"),ends,999))
    physical = PhysicalNetlist("demo",Vec3(0,-60,0),{},{},{},{},tuple(nets),(),
                               routing_branch_y=36, routing_trunk_y=40, minimum_build_y=-60, track_pitch=pitch)
    access = {p.pos:("south",) for n in nets for p in (n.source,*n.sinks)}
    routing = RoutingInterfaces(access,(),{},(),-60)
    old = wire_shell(physical,routing,parts,maximum_y=319,compact_links=True)
    new = shorten_data_trunks(old,routing,maximum_y=319)
    return old, new, routing


@pytest.mark.parametrize('pitch', [3,4])
def test_nearest_interior_gap_matches_exhaustive_search(pitch):
    rng = Random(4208)
    for _ in range(550):
        ends = tuple(rng.randrange(-90,90) for _ in range(rng.randrange(2,9)))
        original = min(ends)-rng.randrange(12,80)
        blocked = set(rng.choices(range(-90,90), k=50))
        result = _between(ends,original,original%pitch,lambda z:z not in blocked,pitch=pitch)
        def cost(z):
            return sum(abs(x-z) for x in ends),z
        def distances(z):
            return [abs(ends[0]-z)+abs(p-z) for p in ends[1:]]
        baseline = distances(original)
        choices = [original]
        for z in range(min(ends)+12,max(ends)-11):
            if ((z-original)%pitch or z in blocked or min(abs(p-z) for p in ends)<12):
                continue
            if all(x<=y for x,y in zip(distances(z),baseline,strict=True)):
                choices.append(z)
        assert result == min(choices,key=cost)


def test_sweep_keeps_protected_trunks_and_separates_overlapping_intervals():
    intervals = [(0,80,(-100,0,0)),(40,120,(-100,0,0)),(84,150,(-100,0,0))]
    old = (-112,-116,-112)
    rows = _positions(intervals,old,{1})
    assert rows[0] == rows[2] > -100 and rows[1] == old[1]
    with pytest.raises(ValueError,match="overlapping"):
        _positions(intervals,(-112,)*3,set())
    with pytest.raises(ValueError,match="phase"):
        _positions(intervals,(-112,-113,-112),set())


@pytest.mark.parametrize("reverse", [False,True])
@pytest.mark.parametrize("pitch", [3,4])
def test_32_signal_multidrop_bus_preserves_every_directed_receiver(reverse,pitch):
    old, new, _ = _bus(32,reverse=reverse,pitch=pitch)
    assert old.routes.track_spacing == new.tile.row_pitch == pitch
    assert min(b-a for a,b in zip(sorted(new.routes.track_zs), sorted(new.routes.track_zs)[1:])) == pitch
    assert new.resources["interior_trunks"] == 32
    assert new.resources["emitted_route_placements"] < 0.60*old.resources["emitted_route_placements"]
    assert new.resources["exact_chunk_count"] < 0.60*old.resources["exact_chunk_count"]
    assert new.resources["maximum_single_net_repeater_ticks"] <= old.resources["maximum_single_net_repeater_ticks"]
    assert sum(1 for _ in new.iter_placements("direct")) == new.resources["emitted_route_placements"]
    assert all(e.branch_direction==-1 for e in old.tile.escapes.values())
    assert {e.branch_direction for e in new.tile.escapes.values()} == {-1,1}
    _check_isolation(new.routes,())
    _check_emission(new.routes)


@pytest.mark.parametrize("pitch", [3,4])
def test_mixed_direction_tile_clock_delays_and_chunk_union_are_exact(pitch):
    old,new,_ = _bus(4,320,reverse=True,clock=True,pitch=pitch)
    assert new is not old
    assert new.timing==old.timing==check_clock_arrivals(new.tile,new.loads)
    assert new.timing["registers"]==12
    assert new.tile.overrides and new.tile.overrides==old.tile.overrides
    assert new.tile.tracks[1000] == old.tile.tracks[1000]
    routed = _literal_states(new.iter_placements("audit"))
    assert routed == _literal_states(new.tile.iter_placements())
    for tile in (new.tile, translate_tile(new.tile,Vec3(-1145,7,73))):
        states = _literal_states(tile.iter_placements())
        assert leaf_summary(tile)[1] == len(states)
        expected = {(p.x//16,p.z//16) for p in states}
        fp = ChunkFootprint()
        fp.add_tile(tile)
        assert fp.report()["occupied_horizontal_chunks"] == len(expected)
        for net in tile.physical.nets:
            for row in iter_net_delays(tile,net):
                assert _literal_ticks(states,row.source.pos,row.sink.pos) == row.ticks


def test_no_gap_and_programmed_device_buses_keep_their_original_route():
    old,new,routing = _bus(3,4)
    assert new is old
    programmed = replace(old.routes, extra_ticks={old.routes.nets[0].sinks[0]:1})
    assert interior_routes(programmed, routing, set()) is programmed


@pytest.mark.parametrize("pitch", [3,4])
def test_bundling_two_way_routes_keeps_every_wire_and_contact(pitch):
    # A wide bank feeds a short connector. Both orientations use the same
    # pair of clearance rules, and their bends can move independently.
    def pin(x,z,drive):
        return Endpoint("macro:alu[0]", "data", Vec3(x,1,z), drive)
    nets = []
    for i in range(16):
        a, b = 35*i, 317+4*i
        if i%2:
            source, sink = pin(a,-384,True), pin(b,0,False)
        else:
            source, sink = pin(b,0,True), pin(a,-384,False)
        nets.append(RoutedNet(i+1, source, (sink,), i))
    physical = PhysicalNetlist("demo",Vec3(0,-60,0),{},{},{},{},tuple(nets),(),
                               routing_branch_y=36, routing_trunk_y=40, minimum_build_y=-60, track_pitch=pitch)
    access = {p.pos:("south",) for n in nets for p in (n.source,*n.sinks)}
    routing = RoutingInterfaces(access,(),{},(),-60)
    raw = wire_shell(physical,routing,{},maximum_y=319,compact_links=True)
    plain = shorten_data_trunks(raw,routing,maximum_y=319)
    moved = shorten_data_trunks(raw,routing,maximum_y=319,bundle=True)
    assert moved.resources["bundled_rows"]
    assert moved.resources["exact_chunk_count"] < plain.resources["exact_chunk_count"]
    assert moved.resources["emitted_route_placements"] == plain.resources["emitted_route_placements"]
    assert moved.routes.escapes == plain.routes.escapes
    _check_isolation(moved.routes,())
    _check_emission(moved.routes)
    states = _literal_states(moved.iter_placements("audit"))
    assert moved.resources["exact_chunk_count"] == len({(p.x//16,p.z//16) for p in states})
    for net in nets:
        (old,) = iter_net_delays(raw.tile,net)
        (new,) = iter_net_delays(moved.tile,net)
        assert _literal_ticks(states, net.source.pos, net.sinks[0].pos) == new.ticks <= old.ticks


def test_bundled_rows_preserve_phase_spans_and_every_protected_contact():
    from shamaos.hardware.bundle_routes import bundled_rows, _ticks

    rng = Random(724)
    for pitch in (3,4):
        for _ in range(80):
            points, rows = [], []
            for i in range(24):
                a,b = rng.randrange(-190,-50), rng.randrange(25,190)
                high,low = rng.randrange(460,600),rng.randrange(-400,-200)
                row = -140+pitch*i
                points.append([(a,low),(b,high)])
                rows.append(row)
            points[1].append((19,560))
            points[2][0] = (12,360)
            new = bundled_rows(points,rows,{0,22},pitch=pitch,prior=rows)
            assert all(rows[i] == new[i] for i in (0,1,2,22))
            assert len(set(new)) == len(rows)
            for arms, before, after in zip(points,rows,new,strict=True):
                ends = [z for x,z in arms]
                assert (before-after)%pitch == 0
                assert _ticks(ends,after) <= _ticks(ends,before)
                assert sum(abs(a-before) for a in ends) == sum(abs(a-after) for a in ends)
                assert min(abs(a-after) for a in ends) >= 12
    with pytest.raises(ValueError,match="overlapping"):
        bundled_rows(points,[0]*24,set(),pitch=3,prior=rows)


def test_nearby_connector_faces_share_chunks_without_lengthening_bends():
    from shamaos.hardware.bundle_routes import bundled_rows, _busy_columns, _slide_bends, _ticks

    points = [((88, -160), (388, 112)), ((172, -160), (276, 112)), ((4, -160), (344, 112)),
              ((52, -96), (396, 144)), ((156, -96), (272, 144)), ((60, -128), (308, 112))]
    rows = (-18, -15, -12, -9, -6, -3)
    prior = (-176, -179, -182, -185, -188, -191)

    def area(tracks):
        fp = ChunkFootprint()
        for pair, row in zip(points, tracks, strict=True):
            fp.horizontal(row, pair[0][0], pair[1][0])
            for x, z in pair:
                fp.vertical(x, z, row)
        return sum(mask.bit_count() for mask in fp.regions.values())

    long_first = _slide_bends(points, rows, set(), pitch=3, prior=prior)
    dense_first = _busy_columns(points, rows, set(), 3, prior)
    result = bundled_rows(points, rows, set(), pitch=3, prior=prior)
    assert area(result) == 106 < min(map(area, (rows, long_first, dense_first)))
    assert len(set(result)) == len(rows)
    for pair, start, row in zip(points, prior, result, strict=True):
        ends = [z for _, z in pair]
        assert ends[0]+12 <= row <= ends[1]-12
        assert _ticks(ends, row) <= _ticks(ends, start)


def test_adjacent_video_lanes_reduce_wire_area_and_preserve_directed_paths():
    """Measure the same two eight-bit buses on the two complete poses."""
    from shamaos.compact_placement import video_bus_offsets
    width=8
    boxes = {"u_cpu":(-400,399,-380,-200), "u_gpu":(-260,-65,-590,-450),
             "u_display_bridge":(130,249,-136,-64)}
    links = [(("u_cpu",4*i),(None,4*i+64)) for i in range(width)]
    links.extend((("u_gpu",4*i-200),("u_display_bridge",4*i+160)) for i in range(width))
    def route(offsets):
        nets=[]
        for i,(src,end) in enumerate(links):
            def point(spec,drive):
                k,x=spec
                pos=Vec3(x+offsets.get(k,0),1,boxes[k][3] if k else 0)
                return Endpoint("port:panel" if k is None else f"macro:{k}[{i%width}]", "data",pos,drive)
            nets.append(RoutedNet(i+2,point(src,True),(point(end,False),),0))
        board=PhysicalNetlist("demo",Vec3(0,-60,0),{},{},{},{},tuple(nets),(),
                              routing_branch_y=36,routing_trunk_y=40,minimum_build_y=-60,track_pitch=3)
        access={p.pos:("south",) for n in nets for p in (n.source,*n.sinks)}
        ports=RoutingInterfaces(access,(),{},(),-60)
        raw=wire_shell(board,ports,{},maximum_y=319,compact_links=True)
        final=shorten_data_trunks(raw,ports,maximum_y=319)
        _check_isolation(final.routes,())
        _check_emission(final.routes)
        states=_literal_states(final.iter_placements("video"))
        ticks=[]
        for n in nets:
            delay,=iter_net_delays(final.tile,n)
            assert delay.ticks==_literal_ticks(states,n.source.pos,n.sinks[0].pos)
            ticks.append(delay.ticks)
        return len({(p.x//16,p.z//16) for p in states}),len(states),ticks
    old = route({})
    new = route(video_bus_offsets(boxes,links))
    assert new[0] < old[0]
    assert new[1] < old[1]
    assert max(new[2]) <= max(old[2])
    assert len(new[2]) == len(old[2]) == 2*width


def test_signal_order_compacts_interleaved_south_returns_without_moving_the_clock():
    from shamaos.hardware.bundle_routes import _busy_columns, _ticks, bundled_rows
    from shamaos.placement_footprint import ChunkFootprint

    ends = [(-21,74),(-30,161),(-60,98),(-66,86),(-87,131),
            (-90,116),(-75,158),(-36,53),(-72,83),(-51,89)]
    points = [[(x,-380),(y,540)] for x,y in ends]
    original = [-217+3*i for i in range(len(ends))]
    prior = [-501+3*i for i in range(len(ends))]
    def measure(rows):
        fp = ChunkFootprint()
        for (x,y),z in zip(ends,rows,strict=True):
            fp.vertical(x,-380,z)
            fp.vertical(y,z,540)
            fp.horizontal(z,x,y)
        return sum(mask.bit_count() for mask in fp.regions.values())
    old = _busy_columns(points,original,{0},3,prior)
    logical = _busy_columns(points,original,{0},3,prior,signal_order=True)
    wide = _busy_columns(points,original,{0},3,prior,widest_first=True)
    chosen = bundled_rows(points,original,{0},pitch=3,prior=prior)
    assert measure(logical) == 422 < measure(old) == 427
    assert measure(chosen) == measure(wide) == 362 < measure(logical)
    assert chosen[0] == original[0]
    assert len(set(chosen)) == len(ends)
    for before,after in zip(prior,chosen,strict=True):
        assert -368 <= after <= 528 and (after-original[0])%3 == 0
        assert _ticks((-380,540),after) <= _ticks((-380,540),before)


def test_late_bus_neighbors_release_old_bends_without_moving_protected_legs():
    from shamaos.hardware.bundle_routes import bundled_rows, _ticks
    ends = [(-128,28), (-112,132), (-52,112), (-48,48), (-56,156), (-160,76),
            (-40,108), (-104,92), (-140,136), (-68,88), (-72,140), (-152,120)]
    points = [[(a,-512), (b,0)] for a,b in ends]
    # The first pass cannot see coverage by the wires at the end of this list.
    previous = (-498,-492,-27,-30,-24,-12,-33,-18,-495,-21,-489,-15)
    straight = tuple(-523-3*i for i in range(len(ends)))
    interior = tuple(-498+3*i for i in range(len(ends)))
    final = bundled_rows(points, interior, {0}, pitch=3, prior=straight)

    def chunks(rows):
        fp = ChunkFootprint()
        for (a,b),z in zip(ends,rows,strict=True):
            fp.vertical(a,-512,z)
            fp.vertical(b,z,0)
            fp.horizontal(z,a,b)
        return sum(bits.bit_count() for bits in fp.regions.values())

    assert chunks(final) <= 249 < chunks(previous) == 281
    assert final[0] == previous[0] == interior[0]
    assert len(set(final)) == len(ends)
    for old, new in zip(previous,final,strict=True):
        assert -500 <= new <= -12 and (new-old)%3 == 0
        assert _ticks((-512,0),new) <= _ticks((-512,0),old)
