"""Replay compact processor landings, open air and actual register captures."""
from dataclasses import replace
from types import SimpleNamespace

import pytest

from shamaos import bounded_checkpoint as cp, placement_restart
from shamaos.bounded_system import BoundedPartition
from shamaos.geometry_archive import ChunkedWriter
from shamaos.hardware import pin_array, tiered_columns, tiered_processor as tiers
from shamaos.hardware.memory import DUST, SUPPORT
from shamaos.hardware.parent_density import _Columns
from shamaos.hardware.partition_placement import PlacementError, _literal_states
from shamaos.hardware.route_timing import iter_net_delays
from shamaos.model import Vec3, Box
from test_fabric_routes import _literal_ticks
from test_interior_rows import _processor
from test_mchprs_runtime import run_case


def test_competing_stairs_can_rehome_an_earlier_request():
    # The first request reserves one side. A second can only land on that
    # side. Rehome the first without losing exact pin IDs.
    p = Vec3(0, 0, 0)
    q = Vec3(0, 0, 20)
    destinations = {p:1, q:2}
    requests = lambda pin,side:side*2
    chosen = tiered_columns._assign([p,q], {p:None, q:1}, requests, destinations, -10, 10)
    assert chosen == {p:-2,q:2}


@pytest.mark.parametrize("mode", ["grid", "balanced"])
def test_columns_have_room_for_climbs_and_do_not_leak(mode):
    pins = {Vec3(x,-50,z):480 for z in (3,11) for x in range(101,201,2)}
    boxes = [Box(Vec3(-100,-60,0), Vec3(520,100,11))]
    with tiered_columns.landings(mode):
        slots, sides = tiered_columns.allocate(pins, _Columns(2), 54, {}, boxes)
        assert slots.keys() == pins.keys()
        assert all(x % 2 == 0 and abs(x-p.x) >= 118 for p,x in slots.items())
        assert len(set(slots.values())) == len(pins)
        assert all(x < p.x for p,x in slots.items() if p.x < 199)
        assert len(sides) == len(pins)-2
    assert tiered_columns.allocate(pins, _Columns(), 54, {}, boxes) == ({}, {})


def test_stagger_does_not_let_an_extra_layer_cross_the_ceiling():
    sizes = {1:Vec3(24,60,40), 2:Vec3(30,60,43), 3:Vec3(33,75,50)}
    fit = tiers.Band((((1, 2), (3,)),), 70, 24, stagger=((1,12),), top_align=True, close=True)
    pos = tiers._positions(sizes, fit, -60)
    assert pos == {1:Vec3(12,0,10), 2:Vec3(0,61,7), 3:Vec3(40,46,0)}
    with pytest.raises(PlacementError, match="too tall"):
        tiers._positions(sizes, replace(fit, close=False), -60)
    with pytest.raises(PlacementError):
        tiers._positions(sizes, replace(fit, rows=(((1,2),),)), -60)


def test_inert_floor_and_unobstructed_headroom_are_required():
    def tier(y,state):
        p = Vec3(0,y,0)
        module = SimpleNamespace(iter_placements=lambda:iter([SimpleNamespace(pos=p, block=state)]))
        return SimpleNamespace(bounds=Box(p,p), children=(), exposed_ports={}, modules={0:module})
    def check(y,state):
        root = SimpleNamespace(children=(tier(0,DUST),tier(y,state)), exposed_ports={})
        return tiers.check_interfaces(root)
    assert check(2,SUPPORT) == {"seams":1, "roof_blocks":1, "floor_supports":1}
    with pytest.raises(PlacementError, match="live upper"):
        check(2,DUST)
    with pytest.raises(PlacementError, match="missing air"):
        check(1,SUPPORT)


def _small_chip(tmp_path):
    part, ctx = _processor(tmp_path)
    body, = [c for c in part.placed.children if not c.exposed_ports]
    ids = [c.cluster_id for c in body.children]
    rows = tuple(tuple((i,) for i in pair) for pair in (ids[:2], ids[2:]))
    plan = {body.cluster_id:tiers.Band(rows, 102, 95, gap=44, top_align=True)}
    for c in body.children:
        plan[c.cluster_id] = tiers.Band(((tuple(v.cluster_id for v in c.children),),),
                                         90, 90, close=True)
    shape = pin_array.PATTERNS["u_cpu"]
    new = tiers.assemble(ctx, part.placed, 114, plan, shape, fold=False)
    return part, ctx, new


def test_processor_roundtrip_literals_and_timing(tmp_path):
    part, ctx, new = _small_chip(tmp_path)
    assert tiers.check_interfaces(new)["seams"] == 12
    path = tmp_path/"tiered.pickle"
    with path.open("wb") as stream:
        ChunkedWriter(stream, protocol=5).dump(new)
    restored = placement_restart._read(path, cp.sha(path), cp.geometry_reader(path.stat().st_size, path))
    assert restored == new
    placement_restart._verify_subtree(ctx, restored, restored.cluster_id, 114)
    chip = BoundedPartition(part.graph, part.plan, restored, -61, 287)
    chip.audit()
    assert chip.native_cell_counts() == part.native_cell_counts()
    assert chip.input_clock_loads()["clk",0][1] == 16
    literal = _literal_states(restored.iter_placements())
    for key,tile in restored.all_modules().items():
        if key[0] == "domain":
            for net in tile.physical.nets:
                for arc in iter_net_delays(tile, net):
                    assert _literal_ticks(literal, arc.source.pos, arc.sink.pos) == arc.ticks


def test_narrow_air_seams_keep_live_registers_independent(tmp_path):
    part, _, new = _small_chip(tmp_path)
    p = new.bounds.min
    unit = BoundedPartition(part.graph, part.plan, new, -61, 287).translated(
        Vec3(16-p.x, 16-p.y, 16-p.z))
    inputs = {f"{k}{i}":v for k,pins in unit.input_ports.items() for i,v in enumerate(pins)}
    outputs = {f"q{i}":v for i,v in enumerate(unit.output_ports["q"])}
    ticks = unit.input_clock_loads()["clk",0][0]+300
    steps = []
    for word in (255, 0, 119, 219, 63, 170, 110, 129):
        steps.append(dict(ticks=ticks, drive={f"d{i}":bool(word & (1<<i)) for i in range(8)}))
        for _ in range(2):
            word &= (word << 1) | (word >> 7)
            steps.extend((dict(ticks=ticks, drive={"clk0":True}), dict(ticks=ticks, drive={"clk0":False})))
        steps[-1]["expect"] = {f"q{i}":bool(word & (1<<i)) for i in range(8)}
    result = run_case(unit.iter_placements(), inputs, outputs, steps, initial_ticks=ticks*2)
    assert not result["has_pending_ticks_after_scenario"]


def test_candidate_checks_local_hold_and_bit_inventory():
    from shamaos.processor_terraces import _eligible
    before = dict(registers=8, minimum_hold_margin_ticks=22, minimum_clock_period_ticks=128,
                  constant_outputs=[], input_to_register=[dict(port="a", index=0, max_ticks=30)],
                  register_to_output=[], input_to_output=[])
    assert _eligible(before, dict(before, minimum_clock_period_ticks=120))
    assert not _eligible(before, dict(before, minimum_hold_margin_ticks=21))
    assert not _eligible(before, dict(before, input_to_register=[]))
    assert not _eligible(before, dict(before, registers=7))


def test_clock_return_moves_on_phase_without_merging_the_lower_plane():
    from shamaos.hardware.tiered_rails import _rows
    from shamaos.hardware.external_router import _Escape

    def wire(bit, x):
        a,b = Vec3(x, 4, 200), Vec3(x+40, 4, 300)
        return SimpleNamespace(bit=bit, source=SimpleNamespace(pos=a), sinks=(SimpleNamespace(pos=b),))

    def bank(nets, lower, clock):
        escapes = {p.pos:_Escape(p.pos, p.pos.z+6, p.pos.x+2)
                   for n in nets for p in (n.source, *n.sinks)}
        return SimpleNamespace(physical=SimpleNamespace(nets=nets), escapes=escapes,
                               track_z=lambda bit:(bit-1)*4, tracks={n.bit for n in nets},
                               lower_bits=frozenset(lower), clock_delays=set(clock))

    tiles = {1:bank((wire(1,1),wire(2,5)), (), (1,)),
             2:bank((wire(3,3),wire(4,7)), (3,4), ())}
    body = SimpleNamespace(bounds=Box(Vec3(0, 0, 0), Vec3(50, 20, 320)), children=[
        SimpleNamespace(bounds=Box(Vec3(1, 0, 120), Vec3(49, 4, 200)))])
    rows = _rows(body, tiles, 200)
    assert rows == {1:176, 2:120, 3:120, 4:124}
    tiles[1].clock_delays.clear()
    with pytest.raises(PlacementError, match="one upper"):
        _rows(body, tiles, 200)
