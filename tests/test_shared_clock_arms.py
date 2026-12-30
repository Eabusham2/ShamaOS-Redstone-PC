"""Exercise programmed branch and trunk delays on complete emitted nets."""
from dataclasses import replace
from itertools import product
from random import Random

import pytest

from shamaos.hardware.local_router import _trunk_gaps
from shamaos.hardware.route_timing import iter_net_delays
from shamaos.hardware.partition_placement import _literal_states
from shamaos.hardware.shell_clock import match_shell_clocks, check_clock_arrivals
from shamaos.hardware.short_clock import _share_plan
from shamaos.model import Vec3
from test_fabric_routes import _literal_ticks
from test_mchprs_runtime import run_case
from test_short_clock import _clock_bus


@pytest.mark.parametrize("limit", (1,4))
def test_minimum_shared_delay_matches_exhaustive_clock_fanout(limit):
    rng = Random(9)
    for _ in range(100):
        source = Vec3(0,0,0)
        arms = (rng.randrange(-9,-4),rng.randrange(5,10),rng.randrange(11,16))
        gaps = tuple(_trunk_gaps(source,tuple(Vec3(x,0,0) for x in arms)))
        needs = {x:rng.randrange(0,10) for x in arms}
        capacity = {x:rng.randrange(0,8) for x in arms}
        def room(a,b,s,first,*_):
            return sum(limit-int((x-first)%10==0) for x in range(a+2*s,b-s,s))
        best = None
        for values in product(*(range(max(0,needs[x]-capacity[x]),needs[x]+1) for x in arms)):
            plan = dict(zip(arms,values,strict=True))
            if all(0<=plan[g[1]]-plan.get(g[0],0)<=room(*g) for g in gaps):
                if not best or sum(values)<sum(best.values()):
                    best = plan
        assert _share_plan(gaps,needs,capacity,delay_limit=limit) == best


def clocks(tail, *, at=600):
    bus,_ = _clock_bus(1,0)
    loads = {p:replace(v,ticks=tail if p.x==at else 0) for p,v in bus.loads.items()}
    base = replace(bus.tile,overrides={},clock_delays={},_balanced_positions={})
    first,before = match_shell_clocks(base,loads)
    last,after = match_shell_clocks(base,loads,shared=True)
    assert not base.overrides and not base._balanced_positions
    assert check_clock_arrivals(last,loads)==after
    assert after["registers"] == before["registers"] == 17
    return first, last, before["domains"][0]["ticks"], after["domains"][0]["ticks"]


@pytest.mark.parametrize("tail", [50,135,200,350,500])
def test_shared_paths_reduce_clock_wiring_and_arrival_time(tail):
    old, new, t0,t1 = clocks(tail)
    clock = new.physical.nets[-1]
    assert new.track_z(clock.bit)>old.track_z(clock.bit)
    assert t1 < t0
    states = _literal_states(new.iter_placements())
    assert len(states)<len(_literal_states(old.iter_placements()))
    for net in new.physical.nets:
        for d in iter_net_delays(new,net):
            assert _literal_ticks(states,d.source.pos,d.sink.pos)==d.ticks
    assert [r.ticks for r in iter_net_delays(new,clock)] == [t1-tail, t1]


def test_no_slack_beyond_early_tap_keeps_private_delay():
    first,last,*_ = clocks(200,at=720)
    assert first == last


@pytest.mark.parametrize("tail", [50,135,200,350,500])
def test_physical_clock_pulses_remain_matched_on_both_edges(tail):
    _,tile,_,arrival = clocks(tail)
    net = tile.physical.nets[-1]
    def placed(p):
        return p.offset(-432,16,144)
    blocks = [replace(p,pos=placed(p.pos)) for p in tile.iter_placements() if p.component.endswith("net-1000")]
    steps = [dict(drive={"clk":True}, ticks=35),dict(drive={"clk":False},ticks=35)]*3
    steps.append(dict(drive={"clk":False},ticks=arrival+10))
    # The runner puts a power block one step south of the named drive.
    # Inject from the north to leave the first southbound diode intact.
    drive = placed(net.source.pos).offset(dz=-2)
    assert all(b.pos != drive.offset(dz=1) for b in blocks)
    result = run_case(blocks, {"clk":drive},
                      {"near":placed(net.sinks[0].pos),"far":placed(net.sinks[1].pos)},
                      steps, capture_trace=True)
    signal = [step["drive"]["clk"] for step in steps for _ in range(step["ticks"])]
    for name,delay in (("near",arrival-tail),("far",arrival)):
        assert result["traces"][name] == ([False]*(delay-1)+signal)[:len(signal)]
