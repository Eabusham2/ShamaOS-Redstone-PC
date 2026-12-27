"""Count actual directed redstone repeaters after device timing compensation."""
from types import SimpleNamespace
import pytest

from shamaos.hardware.bus_timing import match_bus_routes, program_wire, shell_offsets
from shamaos.hardware.external_router import ExternalNet, _wire_z
from shamaos.hardware.fabric_routes import plan_fabric_routes
from shamaos.hardware.partition_placement import _literal_states
from shamaos.model import Vec3
from shamaos.synthesis import Endpoint, PhysicalNetlist, RoutedNet
from shamaos.hardware.local_router import LocalTile
from test_fabric_routes import _literal_ticks


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("length", [6, 11, 22, 97])
def test_private_range_exact_capacity_in_both_directions(length, reverse):
    a = Vec3(-17, 31, -32)
    b = a.offset(dz=length)
    start, end = (b, a) if reverse else (a, b)
    wire = list(_wire_z(start, end, signal_forward=True,
                        component="test", include_start=False, include_end=False))
    delay = lambda blocks: sum(int(dict(p.block.properties).get("delay", 0)) for p in blocks)
    capacity = 4*(length-1) - delay(wire)
    for n in (1, 3, 4, capacity-1, capacity):
        actual = list(program_wire(wire, x=a.x, y=a.y, lo=a.z, hi=b.z, reverse=reverse, ticks=n))
        assert [p.pos for p in actual] == [p.pos for p in wire]
        assert delay(actual) == delay(wire) + n
        assert {dict(p.block.properties)["facing"] for p in actual if p.block.name == "minecraft:repeater"} == (
            {"south"} if reverse else {"north"})
    with pytest.raises(ValueError, match="insufficient"):
        list(program_wire(wire, x=a.x, y=a.y, lo=a.z, hi=b.z, reverse=reverse, ticks=capacity+1))


@pytest.mark.parametrize("backwards", [False, True])
def test_match_broadcast_and_return_paths_to_each_real_bank(backwards):
    family = "ram_selected_word" if backwards else "ram_write_data"
    nets = [ExternalNet(f"{family}[{i}]", Vec3(64*i, 1, 0),
                        (Vec3(64*i+16, 1, 0), Vec3(64*i+32, 1, 0)), wired_or=backwards)
            for i in range(3)]
    nets.append(ExternalNet("ram_write_commit", Vec3(224, 1, 0), (Vec3(256, 1, 0),)))
    plan = plan_fabric_routes(nets, branch_y=19, trunk_y=23)
    tails = {net.source: 130*i for i, net in enumerate(nets)}
    result = match_bus_routes(plan, tails)
    assert plan.track_zs != result.track_zs
    assert result.track_zs[-1] == plan.track_zs[-1]
    assert result.extra_ticks
    states = _literal_states(result.iter_placements())
    actual = []
    for wire in result.iter_delays():
        assert wire.ticks == _literal_ticks(states, wire.source, wire.sink)
        if wire.name.startswith(family):
            actual.append(wire.ticks + tails[wire.sink if backwards else wire.source])
    assert len(actual) == 6 and set(actual) == {result.bus_timing[family]["matched_ticks"]}
    assert result.report()["bus_timing"][family]["before_skew_ticks"] > 0
    with pytest.raises(ValueError, match="already programmed"):
        match_bus_routes(result, tails)


def test_keyboard_column_and_row_include_real_shell_wires_and_share_one_capture_epoch():
    signals = ("kb_cols", "kb_rows", "controller")
    ports = [Vec3(100*i, 1, 0) for i in range(3)]
    ends = [p.offset(dx=30+10*i, dz=40) for i, p in enumerate(ports)]
    nets = tuple(RoutedNet(i, Endpoint(f"port:{pin}[0]", pin, p, True),
                      (Endpoint("macro:u_input[0]", pin, e, False),), i)
                 for i, (pin, p, e) in enumerate(zip(signals, ports, ends)))
    physical = PhysicalNetlist("ports", Vec3(0, 0, 0), {}, {}, {}, {}, nets, ())
    layout = plan_fabric_routes([ExternalNet(str(i), p, (e,)) for i, (p, e) in enumerate(zip(ports, ends))],
                                branch_y=19, trunk_y=23)
    base = min(layout.track_zs)
    tile = LocalTile(physical, dict(layout.escapes), {i:(z-base)//4 for i,z in enumerate(layout.track_zs)},
                     base, 19, 23)
    offsets = shell_offsets(tile)
    assert offsets == {path.source:path.ticks for path in layout.iter_delays()}
    inputs = [ExternalNet(f"{name}[0]", p.offset(dx=32, dz=90+i*12), (p,))
              for i, (name, p) in enumerate(zip(signals, ports))]
    external = plan_fabric_routes(inputs, branch_y=37, trunk_y=41)
    matched = match_bus_routes(external, offsets)
    report = matched.report()["bus_timing"]["input_capture"]
    assert report["direct_shell_paths"] == 3
    assert {p.ticks + offsets[p.sink] for p in matched.iter_delays()} == {report["matched_ticks"]}


def test_input_epoch_matches_all_26_paths_through_the_capture_gates():
    ports, inner, timings, nets = {}, {}, [], []
    for name, width in (("kb_rows", 8), ("kb_cols", 8), ("controller", 10)):
        ports[name], inner[name] = [], []
        for i in range(width):
            p = Vec3(48*len(nets), 1, 0)
            q = p.offset(dx=16, dz=48)
            ports[name].append(p)
            inner[name].append(q)
            timings.append(dict(port=name, index=i, min_ticks=30*i, max_ticks=30*i,
                                clock=dict(port="clk", index=0)))
            nets.append(RoutedNet(len(nets), Endpoint(f"port:{name}[{i}]", name, p, True),
                                  (Endpoint(f"macro:u_input[{i}]", name, q, False),), 0))
    part = SimpleNamespace(input_ports=inner, register_timing=lambda: {"input_to_register":timings})
    physical = PhysicalNetlist("capture", Vec3(0,0,0), {}, {}, ports, {}, tuple(nets), ())
    fabric = [ExternalNet(str(n.bit), n.source.pos, (n.sinks[0].pos,)) for n in nets]
    plan = plan_fabric_routes(fabric, branch_y=19, trunk_y=23)
    base = min(plan.track_zs)
    tile = LocalTile(physical, dict(plan.escapes), {i:(z-base)//4 for i,z in enumerate(plan.track_zs)},
                     base, 19, 23)
    offsets = shell_offsets(tile, {"u_input":part})
    for wire, row in zip(plan.iter_delays(), timings, strict=True):
        assert offsets[wire.source] == wire.ticks + row["max_ticks"]
    inner["kb_cols"].reverse()
    with pytest.raises(ValueError, match="swapped"):
        shell_offsets(tile, {"u_input":part})


@pytest.mark.parametrize("reverse", [False,True])
def test_tighter_rows_retain_every_arrival_and_never_need_longer_repeaters(reverse):
    from shamaos.hardware.device_rows import tighten_device_rows
    from shamaos.hardware.interfaces import RoutingInterfaces
    from test_wall_routes import _check_isolation
    from test_fabric_routes import _check_emission

    family = "vram_selected_word" if reverse else "vram_write_data"
    nets = [ExternalNet(f"{family}[{i}]",Vec3(5*i,1,0),
                        (Vec3(264+5*i,1,0),Vec3(478+5*i,1,41)),wired_or=reverse)
            for i in range(24)]
    nets += [ExternalNet("power_switch",Vec3(121,1,0),(Vec3(716,1,0),))]
    access = {p:("south",) for net in nets for p in (net.source,*net.sinks)}
    plan = plan_fabric_routes(nets,branch_y=36,trunk_y=40,access=access,short_landings=True)
    offsets = {n.source:2*i for i,n in enumerate(nets[:-1])}
    before = match_bus_routes(plan,offsets)
    routing = RoutingInterfaces(access,(),{},(),-60)
    after = tighten_device_rows(before,routing)
    assert after.track_spacing == 3 and after.escapes is before.escapes
    assert after.report()["emitted_route_placements"] < before.report()["emitted_route_placements"]
    assert after.report()["exact_chunk_count"] <= before.report()["exact_chunk_count"]
    assert before.bus_timing == after.bus_timing
    assert all(new >= old for new,old in zip(after.track_zs,before.track_zs,strict=True))
    assert all(after.delay_limits[p] == min(4,before.extra_ticks.get(p,0)+1) for p in after.extra_ticks)
    assert list(after.iter_delays()) == list(before.iter_delays())
    assert tighten_device_rows(after,routing) is after
    _check_emission(after)
    _check_isolation(after,())
    states = _literal_states(after.iter_placements())
    for wire in before.iter_delays():
        assert _literal_ticks(states,wire.source,wire.sink) == wire.ticks


def test_row_sweep_exact_intersections_with_staggered_and_negative_coordinates():
    from random import Random
    from shamaos.hardware.device_rows import _sweep
    from shamaos.hardware.fabric_routes import _assign

    rng = Random(819)
    for _ in range(30):
        contacts = [(rng.randint(-100,100),rng.randint(3,62),rng.randint(-90,30)) for _ in range(100)]
        spans = [(left,left+w) for left,w,z in contacts]
        original = _assign([(a,b,contacts[i][2],i) for i,(a,b) in enumerate(spans)],4)
        def ceiling(i,z):
            return contacts[i][2] if z is None else min(z,contacts[i][2])
        result = _sweep(spans,original,ceiling)
        for i,(a,b) in enumerate(spans):
            assert original[i] <= result[i] <= contacts[i][2]
            occupied = [result[j] for j,(c,d) in enumerate(spans)
                        if original[j]>original[i] and d+4>a and b+4>c]
            assert result[i] == min([contacts[i][2],*(z-3 for z in occupied)])


def test_device_layout_preserves_an_exact_timing_and_projection_fallback(monkeypatch):
    from shamaos import system_build, system_compaction as opt
    from shamaos.hardware.interfaces import RoutingInterfaces
    nets = tuple(ExternalNet(f"display_row_data[{i}]",Vec3(4*i,1,0),(Vec3(320+4*i,1,0),))
                 for i in range(32))
    access = {p:("south",) for n in nets for p in (n.source,*n.sinks)}
    routed = match_bus_routes(plan_fabric_routes(nets,access=access,branch_y=34,trunk_y=38),{})
    routing = RoutingInterfaces(access,(),{},(),-64)
    origin = Vec3(0,0,0)
    board = PhysicalNetlist("ports",origin,{}, {}, {}, {}, (), ())
    tile = LocalTile(board,{}, {},0,30,34)
    shell = SimpleNamespace(wiring=SimpleNamespace(tile=tile))
    logic = SimpleNamespace(partitions=[],shell=shell)
    machine = system_build.PreparedSystem(logic,nets,origin,origin,
        {"external_wiring":routed.report(),"device_connections":len(access)},routing,routed,object())
    monkeypatch.setattr(opt,"planned_bounds",lambda p:None)
    monkeypatch.setattr(opt,"logic_interfaces",lambda *a:RoutingInterfaces({},(),{},(),-64))
    monkeypatch.setattr(opt,"_shorter_devices",lambda p:None)
    monkeypatch.setattr(opt,"_devices",lambda g:())
    monkeypatch.setattr(system_build,"check_device_connections",lambda p:len(p.routing.access))
    (placed,chosen),(prior,old) = opt._device_options(machine,None)
    assert placed.fabric_routes.track_spacing == 3 and prior is machine
    assert chosen["device_wire_comparison"]["selected"] and not old["device_wire_comparison"]["selected"]
    assert list(placed.fabric_routes.iter_delays()) == list(routed.iter_delays())
    assert chosen["computer"]["occupied_horizontal_chunks"] < old["computer"]["occupied_horizontal_chunks"]
