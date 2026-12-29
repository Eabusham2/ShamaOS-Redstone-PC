"""Audit the actual wires that cross a stacked word boundary."""
import pytest

from shamaos.hardware import parent_density as density
from shamaos.hardware.partition_placement import _literal_states
from shamaos.hardware.register_timing import analyze_register_timing
from shamaos.hardware.route_timing import input_clock_loads, iter_route_delays
from shamaos.machine_timing import period_for
from shamaos.model import Vec3
from test_dense_routes import _literal
from test_low_profile_wiring import _routed
from test_partition_density import _read


def test_only_single_front_data_contacts_keep_their_tiers():
    a, b, c, d, e = (Vec3(100*i, -40, 8) for i in range(5))
    pins = {1:[a], 2:[b], 3:[c, d], 4:[e.offset(dz=-1)]}
    ext = [({"bit":k, "source":{"terminal_id":f"net{k}"}}, "source") for k in pins]
    ports = {1:(None, e), 2:(None, e.offset(dx=100))}
    levels, _ = density.level_exports(pins, ext, ports, 8, 0, {2}, {1})
    assert levels == {"net1":a, 2:e.offset(dx=100)}
    assert density.level_exports(pins, ext, {}, 8, 0, {1,2}, set()) == ({}, {})


@pytest.mark.parametrize("side", [-1, 1])
def test_crossing_stairs_use_the_free_side_and_keep_refresh_headroom(side):
    foot = Vec3(18, -47, 20)
    high = foot.offset(dx=14*side, dy=12)
    direct = {"hi":high}
    assert density._clear_stairs(direct, {foot}, -20) == {foot:-side}
    assert direct == {"hi":high}
    direct["opposite"] = foot.offset(dx=-14*side, dy=12)
    density._clear_stairs(direct, {foot}, -20)
    assert len(direct) == 1
    with pytest.raises(ValueError, match="share a position"):
        density._clear_stairs({1:high, 2:high}, set(), -20)


def _masked_word(folder, width):
    cells = {}
    ports = {"clk":{"direction":"input", "bits":[2]}}
    for i, name in enumerate(("old_word","incoming","mask")):
        bits = list(range(10+100*i, 10+100*i+width))
        ports[name] = {"direction":"input", "bits":bits}
        for j, d in enumerate(bits):
            cells[f"{name}_{j}"] = {"type":"$_DFF_P_", "connections":{"C":[2], "D":[d], "Q":[d+300]}}
    ports["out"] = {"direction":"output", "bits":list(range(710, 710+width))}
    for j in range(width):
        cells[f"choose_{j}"] = {"type":"$_MUX_", "connections":{
            "A":[310+j], "B":[410+j], "S":[510+j], "Y":[610+j]}}
        cells[f"out_{j}"] = {"type":"$_DFF_P_", "connections":{"C":[2], "D":[610+j], "Q":[710+j]}}
    return _read(folder, cells, ports)


def test_registered_pixel_word_keeps_all_four_banks_and_exact_routes(tmp_path, monkeypatch):
    graph = _masked_word(tmp_path, 16)
    options = dict(low=True, dense=True, inline=True, budget=64, port_budget=120, domain_budget=128)
    part, area = _routed(graph, **options)
    with monkeypatch.context() as patch:
        patch.setattr(density, "level_exports", lambda *args, **kwargs: ({},{}))
        original, old_area = _routed(graph, **options)
    assert part.placed.packing["level_exports"] >= 60
    assert area < old_area and part.placed.unique_blocks < original.placed.unique_blocks
    assert part.plan == original.plan
    assert input_clock_loads(part.plan, part.placed)["clk", 0][1] == 64
    assert len(list(iter_route_delays(part.plan, part.placed))) == part.plan["summary"]["original_sink_uses"]
    assert all(p.z == part.bounds.max.z for p in part.placed.exposed_ports.values())
    assert len({p.y for p in part.placed.exposed_ports.values()}) >= 2
    for tile in (*part.placed.all_modules().values(), *part.placed.all_facade_modules().values()):
        _literal(tile)
    states = _literal_states(part.placed.iter_placements())
    assert len(states) == part.placed.unique_blocks
    assert len({(p.x//16, p.z//16) for p in states}) == area
    timing = analyze_register_timing(part.plan, part.placed, period_ticks=period_for("u_cpu"))
    assert timing["registers"] == 64
    assert all(timing[k] for k in ("complete", "setup_ok", "hold_ok", "clock_period_ok"))


@pytest.mark.parametrize("side", (-1, 1))
def test_inset_climb_uses_one_upper_lane_to_remove_full_chunk_overhang(side):
    foot = Vec3(side*64, -59, 8)
    near = foot.offset(dx=-side*36, dy=30)
    far = Vec3(-side*68, -29, 8)
    lanes = {"near":near, "far":far}
    assert density._clear_stairs(lanes, {foot}, 1)[foot] == side
    assert lanes == {"near":near, "far":far}
    assert density._clear_stairs(lanes, {foot}, 1, inset=True)[foot] == -side
    # The obstructed straight lane needs its own climb. The other remains.
    assert lanes == {"far":far}
    narrow = {"near":near}
    assert density._clear_stairs(narrow, {foot}, 1, inset=True)[foot] == side
    assert narrow == {"near":near}
