"""Full register prefix geometry, timing and actual native wire checks."""
from dataclasses import replace
from itertools import chain
from typing import Optional

import pytest

from shamaos.hardware.external_router import _endpoint_path, _PrefixReservations, ExternalNet
from shamaos.hardware.fabric_routes import _bounds, FabricRoutes
from shamaos.hardware.memory import DUST, SUPPORT
from shamaos.hardware.partition_placement import _literal_states
from shamaos.hardware.register_bank_boundary import plan_register_prefixes
from shamaos.hardware.register_partition import place_register_bank
from shamaos.hardware.register_leads import RegisterEscape, RegisterShellTile
from shamaos.hardware.route_timing import delay_reader
from shamaos.hardware.packed_parent_union import PackedParentUnion
from shamaos.hardware.shell_clock import _program_shell
from shamaos.model import Vec3, Placement, Box
from shamaos.placement_footprint import ChunkFootprint
from shamaos.synthesis import Endpoint, PhysicalNetlist, RoutedNet
from test_fabric_routes import _literal_ticks
from test_mchprs_runtime import run_case


@pytest.fixture(scope="module")
def register_routes():
    bank = place_register_bank().translated(Vec3(-5220,0,606))
    interface = bank.routing_interfaces()
    pool = _PrefixReservations(interface.access, interface.obstacles)
    # The actual shell logic's southern face ends at Z 416.
    blocks = (bank.bounds, Box(Vec3(-6970,-56,59),Vec3(-3765,203,416)))
    return bank, plan_register_prefixes(bank, branch_y=299, pool=pool, boxes=blocks, parallel=True,compact=True)


def test_compact_does_not_drop_a_single_contact(register_routes):
    bank, paths = register_routes
    assert len(paths) == 849 and paths.keys() == bank.access_faces().keys()
    xs = sorted(e.branch_x for e in paths.values())
    zs = [z for p,e in paths.items() for z in (p.z,e.escape_z,e.escape_z-6)]
    assert max(zs)-min(zs)+1 <= 210
    assert xs[-1]-xs[0]+1 <= 2100
    assert min(b-a for a,b in zip(xs,xs[1:])) >= 2
    assert all(isinstance(e, RegisterEscape) and e.endpoint == p for p,e in paths.items())
    blocked = next(p for p in bank.output_ports["debug_registers"] if p.y > 120)
    pool = _PrefixReservations(bank.access_faces(), bank.routing_interfaces().obstacles)
    pool.blocked_wires.add(blocked.offset(dz=4))
    with pytest.raises(ValueError, match="lead obstructed"):
        plan_register_prefixes(bank, branch_y=299, pool=pool, boxes=(bank.bounds,), parallel=True,compact=True)


def test_fabric_tile_and_packed_inventory_agree(register_routes):
    bank, entries = register_routes
    pairs = [(bank.output_ports[k][i], bank.input_ports[j][i])
             for k,j in (("read_a","round_e"),("read_b","write_data"),("read_d","trap_data"))
             for i in (0,15,31)]
    pairs.extend((bank.output_ports["debug_registers"][i],bank.input_ports["select_d"][j])
                 for j,i in enumerate((30, 32, 250, 257, 510)))
    arms = {p:entries[p] for pair in pairs for p in pair}
    nets = tuple(ExternalNet(f"shell-bit-{i}",a,(b,)) for i,(a,b) in enumerate(pairs))
    turns = tuple(510-4*i for i in range(len(nets)))
    plan = FabricRoutes(nets, "register",299,303,4,turns,arms,_bounds(arms,turns,299,303),column_pitch=2)
    local_nets = tuple(RoutedNet(i,Endpoint("source",f"Q{i}",a,True),(Endpoint("sink",f"D{i}",b,False),),i)
                       for i,(a,b) in enumerate(pairs))
    physical = PhysicalNetlist("probe",bank.origin,{}, {}, {}, {}, local_nets, (),
                               routing_branch_y=299,routing_trunk_y=303,minimum_build_y=-60)
    shell = _program_shell(physical, {}, plan)
    assert isinstance(shell.tile, RegisterShellTile)
    literal = list(shell.iter_placements("register"))
    states = _literal_states(iter(literal))
    assert states == _literal_states(shell.tile.iter_routes())
    assert shell.resources["emitted_route_placements"] == len(literal)
    expected = {(p.x//16,p.z//16) for p in states}
    assert shell.resources["exact_chunk_count"] == len(expected)
    mask = ChunkFootprint()
    mask.add_tile(shell.tile)
    assert mask.report()["occupied_horizontal_chunks"] == len(expected)
    packed = PackedParentUnion()
    packed.add_tile(shell.tile)
    assert packed.finish(minimum_y=-60,maximum_y=319).unique_blocks == len(states)
    read = delay_reader(shell.tile)
    for path, net in zip(plan.iter_delays(), local_nets, strict=True):
        arc, = read(net)
        assert path.ticks == arc.ticks == _literal_ticks(states, path.source, path.sink)


@pytest.mark.parametrize("outbound", (True,False))
def test_native_levels_directions_and_neighbor_isolation(register_routes, outbound):
    bank, entries = register_routes
    if outbound:
        pins = [bank.output_ports[k][i] for k in ("read_a","read_b","read_d") for i in (0,31)]
        pins += [bank.output_ports["debug_registers"][i] for i in (0,1,31,33,224,255,256,287,479,510,511)]
    else:
        pins = [bank.input_ports[k][i] for k in ("round_a","write_data","bypass_data") for i in (0,31)]
        pins += [bank.input_ports[k][i] for k in ("keep","from_bus","select_a","select_d") for i in (0,14)]
        pins.append(bank.clock)
    wires, drivers, samples, starts = [], {}, {}, {}
    for i,p in enumerate(pins):
        key = f"lane{i}"
        e = entries[p]
        far = Vec3(e.branch_x,299,e.escape_z-14)
        wire = e.bind(_endpoint_path)
        wires.extend(wire(p,e.escape_z,e.branch_x,299,far.z,source=outbound,component=key))
        wires.extend((Placement(far.offset(dy=-1),SUPPORT,key),Placement(far,DUST,key)))
        if outbound:
            drivers[key] = p.offset(-1,0,-1) if bank.access_faces()[p]==("east",) else p.offset(dz=-2)
            starts[key], samples[key] = p,far
        else:
            drivers[key] = far.offset(dz=-2)
            starts[key], samples[key] = far,p
    states = _literal_states(iter(wires))
    delays = {k:_literal_ticks(states,starts[k],samples[k]) for k in drivers}
    wait = max(delays.values())+12
    steps = [dict(ticks=wait,drive={k:bool(mask >> i & 1) for i,k in enumerate(drivers)})
             for mask in (0xFFFFF,0x55555,0xAAAAA,0x38D11,0)]
    shift = tuple(8-min(getattr(p,k) for p in states) for k in "xyz")
    def moved(points):
        return {k:p.offset(*shift) for k,p in points.items()}
    blocks = (replace(b,pos=b.pos.offset(*shift)) for b in wires)
    result = run_case(blocks,moved(drivers),moved(samples),steps,capture_trace=True)
    for key,ticks in delays.items():
        expected = [False]*(ticks-1)+[step["drive"][key] for step in steps for _ in range(wait)]
        assert result["traces"][key] == expected[:len(steps)*wait]
