"""Check the external register wiring with every architectural tap present."""
from dataclasses import replace
import pytest

from shamaos.hardware.external_router import _endpoint_path
from shamaos.hardware.memory import DUST, SUPPORT
from shamaos.hardware.partition_placement import _literal_states
from shamaos.hardware.register_bank import RegisterBank
from shamaos.hardware.register_bank_boundary import plan_register_prefixes
from shamaos.hardware.register_partition import place_register_bank
from shamaos.model import Placement, Vec3
from test_fabric_routes import _literal_ticks
from test_mchprs_runtime import run_case


@pytest.fixture(scope="module")
def paths():
    bank = place_register_bank(surface_y=-61,maximum_y=287)
    return bank, plan_register_prefixes(bank, branch_y=299, parallel=True)


def _span(escapes):
    depth = [z for p,e in escapes.items() for z in (p.z,e.escape_z,e.wall_lead_z) if z is not None]
    width = [e.branch_x for e in escapes.values()]
    steps = sum(abs(p.x-e.branch_x) + (abs(p.z-e.escape_z) if e.wall_lead_z is None
                else abs(p.z-e.wall_lead_z)+abs(e.wall_lead_z-e.escape_z)) for p,e in escapes.items())
    return max(width)-min(width)+1,max(depth)-min(depth)+1,steps


def test_pack_all_register_taps_in_fewer_rows_without_changing_identity(paths):
    bank, entries = paths
    ordinary = plan_register_prefixes(bank,branch_y=299)
    assert len(entries) == 849
    assert entries.keys() == ordinary.keys() == bank.access_faces().keys()
    assert all(left < right for left,right in zip(_span(entries),_span(ordinary),strict=True))
    assert _span(entries)[1] <= 730
    xs = sorted(e.branch_x for e in entries.values())
    assert min(b-a for a,b in zip(xs,xs[1:])) >= 2
    outputs = set(bank.output_ports["debug_registers"])
    assert len(outputs)==512
    assert outputs == {p for p,e in entries.items() if e.wall_lead_z is not None}
    assert all(p.z < entries[p].wall_lead_z and entries[p].escape_z < p.z for p in outputs)
    assert len({entries[p].wall_lead_z for p in outputs}) <= 8
    with pytest.raises(ValueError,match="centered"):
        plan_register_prefixes(RegisterBank(Vec3(0,0,0),centered_clock=True),branch_y=299,parallel=True)


@pytest.mark.parametrize("selected", ((0,1,32,33,224), (30,31,62,63,255),
                                      (256,448,449,480,481), (287,478,479,510,511)))
def test_parallel_outputs_keep_both_polarities_and_full_signal_strength(paths, selected):
    bank, escapes = paths
    bits = bank.output_ports["debug_registers"]
    # Adjacent levels, both halves, and the two longest climbs.
    lines, outputs, inputs = [], {}, {}
    for i in selected:
        p = bits[i]
        e = escapes[p]
        key = f"q{i}"
        stop = Vec3(e.branch_x,299,e.escape_z-12)
        lines.extend(_endpoint_path(p,e.escape_z,e.branch_x,299,stop.z,source=True,
                    component=key,wall_lead_z=e.wall_lead_z))
        lines.extend((Placement(stop.offset(dy=-1),SUPPORT,key),Placement(stop,DUST,key)))
        inputs[key],outputs[key]=p.offset(dz=-2),stop
    states = _literal_states(iter(lines))
    delays = {f"q{i}":_literal_ticks(states,bits[i],outputs[f"q{i}"]) for i in selected}
    wait = max(delays.values())+10
    phases = [dict(ticks=wait,drive={f"q{i}":bool(mask & (1<<j)) for j,i in enumerate(selected)})
              for mask in (31,0x15,0x0a,0x18,7,0)]
    # The interpreter requires nonnegative coordinates. Translate the
    # entire fixture, including the driver and probe, as one rigid unit.
    delta = tuple(8-min(getattr(b.pos,axis) for b in lines) for axis in "xyz")
    def move(ports):
        return {k:v.offset(*delta) for k,v in ports.items()}
    blocks = (replace(b,pos=b.pos.offset(*delta)) for b in lines)
    result = run_case(blocks,move(inputs),move(outputs),phases,capture_trace=True)
    for key, ticks in delays.items():
        expected = [False]*(ticks-1) + [s["drive"][key] for s in phases for _ in range(wait)]
        assert result["traces"][key] == expected[:wait*len(phases)]
