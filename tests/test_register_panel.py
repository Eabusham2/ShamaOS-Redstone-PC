"""A real south-facing register readout with every CPU tap still connected."""
from dataclasses import replace
from types import SimpleNamespace

import pytest

from shamaos.hardware.external_router import _PrefixReservations
from shamaos.hardware.memory import DUST, SUPPORT
from shamaos.hardware.register_bank_boundary import plan_register_prefixes
from shamaos.hardware.register_panel import with_register_panel, bind_register_panel
from shamaos.hardware.register_partition import place_register_bank
from shamaos.model import Vec3, Placement
from shamaos.placement_footprint import ChunkFootprint
from shamaos.synthesis import Endpoint, PhysicalNetlist, RoutedNet
from test_mchprs_runtime import run_case
from test_register_bank import _write, _debug, _reads, _pins


FIELD = "debug_registers"


def panel():
    return with_register_panel(place_register_bank(surface_y=3)).translated(Vec3(8,0,8))


def test_native_lamps_and_live_processor_taps_on_successive_matched_edges():
    bank = panel()
    inputs,outputs = _pins(bank)
    outputs.update({f"lamp:{i}":p for i,p in enumerate(bank.panel_lamps)})
    outputs.update({f"contact:{i}":p for i,p in enumerate(bank.panel_ports)})
    # Include the real first southbound flat at every live Q, exactly
    # where an accidental connection to a neighboring lamp would occur.
    placements = list(bank.iter_placements())
    active = bank.access_faces()
    for i,p in enumerate(bank.output_ports[FIELD]):
        if p not in active:
            continue
        for j in range(1,5):
            placements.append(Placement(p.offset(0,-1,j),SUPPORT,"operand"))
            placements.append(Placement(p.offset(dz=j),DUST,"operand"))
        outputs[f"cpu:{i}"] = p.offset(dz=4)
    assert sum(key.startswith("cpu:") for key in outputs)==352

    def expected(words):
        result = _debug(words)
        for i in range(512):
            value = result[f"{FIELD}:{i}"]
            for name in ("lamp","contact","cpu"):
                if f"{name}:{i}" in outputs:
                    result[f"{name}:{i}"] = value
        return result

    phase, count = bank.input_clock_loads()["clk",0]
    assert (phase,count)==(56,480)
    operations = [dict(destination=r,data=(r*0x9E3779B9)&0xFFFFFFFF) for r in range(1,16)]
    operations += [dict(shift=True, a=0xFFFFFFFF, e=0x15555555),
                   dict(trap=True, trap_data=0xBAD0CAB1),
                   dict(shift=True, a=0xAAAAAAAA, e=0x1, destination=9, data=0xFFFFFFFF),
                   dict(hold=True, destination=4, data=0), dict(clear=True), dict(hold=True)]
    words = [0]*16
    cycles = []
    for i, operation in enumerate(operations):
        updated, control = _write(bank,words,**operation)
        reads, values = _reads(words,(i%16,15-i%16,(i+5)%16),wb=3 if i%2 else 0,bypass_data=0x31FA720E)
        cycles.append((control|reads, values|expected(words), expected(updated)))
        words = updated
    steps = [dict(ticks=176,drive=cycles[0][0])]
    for i, (_,before,after) in enumerate(cycles):
        following = cycles[(i+1)%len(cycles)][0]
        steps.extend([
            dict(ticks=phase-8,drive={"clk:0":True},expect=before),
            dict(ticks=15),
            dict(ticks=88-phase-7,drive=following,expect=after),
            dict(ticks=88,drive={"clk:0":False},expect=after,continuous=True),
        ])
    steps.append(dict(ticks=176))
    native=run_case(placements,inputs,outputs,steps,initial_ticks=176)
    assert not native["has_pending_ticks_after_scenario"]


def test_panel_fits_inside_registers_and_leaves_every_view_and_approach_open():
    original = place_register_bank().translated(Vec3(-5400,0,706))
    bank = with_register_panel(original)
    assert bank.input_ports==original.input_ports and bank.output_ports==original.output_ports
    assert bank.bounds==original.bounds and bank.input_clock_loads()==original.input_clock_loads()
    assert bank.manifest()["register_panel"]==bank.panel_manifest()
    assert bank.panel_manifest()["viewing_direction"]=="north"
    assert bank.panel_manifest()["wire_steps"]==3072
    assert bank.circuit_blocks==original.circuit_blocks+5632
    blocks = list(bank.iter_placements())
    states = {b.pos:b.block for b in blocks}
    assert len(states)==len(blocks)==bank.circuit_blocks
    assert bank.clock_receipt(states)["clock_skew_ticks"]==0
    projection = ChunkFootprint()
    bank.add_footprint(projection)
    assert projection.report()["occupied_horizontal_chunks"]==len({(p.x//16,p.z//16) for p in states})
    assert len(bank.panel_ports)==len(set(bank.panel_lamps))==512
    lanes = bank.viewing_lanes
    assert len(lanes)==32
    for i,(contact,lamp) in enumerate(zip(bank.panel_ports,bank.panel_lamps,strict=True)):
        assert contact==bank.origin.offset(1+8*(i//32),8*(i%32),26)
        assert lamp==contact.offset(5,3)
        assert states[contact].name=="minecraft:redstone_wire"
        assert states[lamp].name=="minecraft:redstone_lamp"
        lane = lanes[i%32]
        assert lane.min.x<lamp.x<lane.max.x and lane.min.y==lamp.y-1 and lane.max.y==lamp.y+1
        assert lane.min.z==lamp.z+1 and lane.max.z==lamp.z+96
    interface = bank.routing_interfaces()
    assert set(lanes)<=set(interface.obstacle_bounds)
    assert len(interface.access)==689
    pool = _PrefixReservations(interface.access,interface.obstacles)
    paths = plan_register_prefixes(bank,branch_y=299,pool=pool,boxes=interface.obstacle_bounds,
                                   parallel=True,compact=True)
    assert paths.keys()==interface.access.keys()
    assert len({e.branch_x for e in paths.values()})==689


def _original_shell(bank):
    operands = {"rf_operands":tuple(Vec3(3*i,248,-80) for i in range(320)),
                "rf_r15":tuple(Vec3(3*i,251,-80) for i in range(32))}
    cpu = SimpleNamespace(input_ports=operands)
    exterior = tuple(Vec3(3*i,293,1055) for i in range(512))
    nets = []
    for i,q in enumerate(bank.output_ports[FIELD]):
        source = Endpoint(f"macro:u_registers[{i}]",FIELD,q,True)
        sinks = [Endpoint(f"port:{FIELD}[{i}]",FIELD,exterior[i],False)]
        if 32<=i<352 or i>=480:
            pin, offset = ("rf_operands",i-32) if i<352 else ("rf_r15",i-480)
            sinks.append(Endpoint(f"macro:u_cpu[{offset}]",pin,operands[pin][offset],False))
            if i%2:
                sinks.reverse()
        nets.append(RoutedNet(5000+i,source,tuple(sinks),i))
    extras = {"debug_pc":(Vec3(1700,293,1055),)}
    nets.append(RoutedNet(7,Endpoint("macro:u_cpu[0]","pc",Vec3(0,254,-80),True),
                          (Endpoint("port:debug_pc[0]","debug_pc",extras["debug_pc"][0],False),),0))
    physical = PhysicalNetlist("shama_soc",bank.origin,{}, {}, {},extras|{FIELD:exterior},tuple(nets),())
    return physical,cpu


def test_binding_checks_every_consumer_and_preserves_physical_identity():
    bank = panel()
    original,cpu = _original_shell(bank)
    result = bind_register_panel(original,bank,cpu)
    assert len(original.nets)==513 and len(result.nets)==353
    assert set(result.output_ports)=={"debug_pc"} and result.nets[-1] is original.nets[-1]
    for net in result.nets[:-1]:
        previous = original.nets[net.bit-5000]
        assert net.source==previous.source and net.track==previous.track
        assert net.sinks==tuple(p for p in previous.sinks if p.pin!=FIELD)
    assert result.nets[0].bit==5032 and result.nets[-2].bit==5511
    with pytest.raises(ValueError,match="missing physical"):
        bind_register_panel(original,place_register_bank(),cpu)
    with pytest.raises(ValueError,match="incomplete"):
        bind_register_panel(replace(original,nets=original.nets[1:]),bank,cpu)
    with pytest.raises(ValueError,match="repeated"):
        bind_register_panel(replace(original,nets=original.nets+(original.nets[0],)),bank,cpu)
    with pytest.raises(ValueError,match="tied high"):
        bind_register_panel(replace(original,north_constant_high=(original.output_ports[FIELD][9],)),bank,cpu)
    for i,j,message in ((0,0,"bit order"),(33,0,"receiver"),(480,1,"receiver")):
        change = original.nets[i]
        sinks = list(change.sinks)
        sinks[j] = replace(sinks[j],pos=sinks[j].pos.offset(dx=3))
        malformed = original.nets[:i]+(replace(change,sinks=tuple(sinks)),)+original.nets[i+1:]
        with pytest.raises(ValueError,match=message):
            bind_register_panel(replace(original,nets=malformed),bank,cpu)


def test_split_exterior_strip_reserves_only_matching_internal_gaps():
    bank = panel()
    slots = (*range(-3508,-2964,3),*range(-1858,-354,3),-55,173,
             *range(534,1294,3),*range(1728,1888,3))
    pool = SimpleNamespace(terminals={Vec3(x-2,293,1055) for x in slots},branch_x=set(slots))
    gaps = bank.front_turn_gaps(pool,299)
    assert gaps==(*range(-2962,-1858,3),*range(1296,1728,3))
    pool.terminals.add(Vec3(1294,293,1055))
    pool.branch_x.add(1296)
    assert bank.front_turn_gaps(pool,299)==()
