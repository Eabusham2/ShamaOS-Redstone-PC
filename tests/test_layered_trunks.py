"""Cross a 16-bit bus on two X wiring levels using the real route emitters."""
import pytest

from shamaos.hardware.partition_placement import translate_tile
from shamaos.placement_footprint import ChunkFootprint
from shamaos.model import Box
from shamaos.hardware.shell_clock import wire_shell
from shamaos.hardware.layered_trunks import stack_data_trunks
from shamaos.hardware.interfaces import RoutingInterfaces
from shamaos.hardware.partition_placement import _literal_states
from shamaos.hardware.route_timing import iter_net_delays
from shamaos.model import Vec3
from shamaos.synthesis import PhysicalNetlist,Endpoint,RoutedNet
from test_mchprs_runtime import run_case
from test_wall_routes import _check_isolation
from test_fabric_routes import _literal_ticks
from dataclasses import replace

def _bus(n,pitch):
    def pin(x,source):
        return Endpoint(f"macro:l{x}[0]","d",Vec3(16+x,5,100),source)
    nets = tuple(RoutedNet(i+1,pin(4*i,True),(pin(4*n+60+4*i,False),),i) for i in range(n))
    physical=PhysicalNetlist("demo",Vec3(0,2,0),{},{},{},{},nets,(),routing_branch_y=24,
        routing_trunk_y=28,minimum_build_y=2,track_pitch=pitch)
    routing=RoutingInterfaces({p.pos:("south",) for net in nets for p in (net.source,*net.sinks)},(),{},(),2)
    return wire_shell(physical,routing,{},maximum_y=319,compact_links=True),routing


@pytest.mark.parametrize("pitch,old,new", [(3,49,42),(4,57,49)])
def test_lower_stairs_and_trunks_agree_with_directed_timing_and_every_block(pitch,old,new):
    prev,r = _bus(16,pitch)
    curr = stack_data_trunks(prev,r)
    assert curr.tile.lower_bits == {13,14,15,16}
    assert prev.resources["exact_chunk_count"] == old
    assert curr.resources["exact_chunk_count"] == new
    assert curr.resources["emitted_route_placements"] < prev.resources["emitted_route_placements"]
    assert curr.resources["maximum_single_net_repeater_ticks"] < prev.resources["maximum_single_net_repeater_ticks"]
    assert curr.timing == prev.timing
    assert len(set(curr.routes.track_zs)) < len(curr.routes.nets)
    assert curr.resources["tracks"] == 16
    assert stack_data_trunks(curr,r) is curr
    _check_isolation(curr.routes,())
    ops = list(curr.iter_placements("layer"))
    assert len(ops) == curr.resources["emitted_route_placements"]
    st = _literal_states(ops)
    assert st == _literal_states(curr.tile.iter_placements())
    assert len({(p.x//16,p.z//16) for p in st}) == new
    fp = ChunkFootprint()
    fp.add_tile(curr.tile)
    assert fp.report()["occupied_horizontal_chunks"] == new
    for net in curr.tile.physical.nets:
        d, = iter_net_delays(curr.tile,net)
        old_d, = iter_net_delays(prev.tile,net)
        assert _literal_ticks(st,d.source.pos,d.sink.pos) == d.ticks <= old_d.ticks
    for shifted in (Vec3(-31,0,76),Vec3(0,0,0)):
        trial = translate_tile(curr.tile,shifted)
        assert _literal_states(trial.iter_placements()) == {
            p.offset(shifted.x,shifted.y,shifted.z):v for p,v in st.items()}
    with pytest.raises(ValueError,match="routes changed"):
        list(replace(curr,tile=replace(curr.tile,lower_bits=frozenset())).iter_placements("bad"))


@pytest.mark.parametrize("pitch", [3,4])
def test_real_all_lanes_alternate_with_no_neighbor_glitches(pitch):
    prev,r = _bus(16,pitch)
    curr = stack_data_trunks(prev,r)
    nets = curr.tile.physical.nets
    assert curr.tile.lower_bits
    src = {str(net.bit):net.source.pos.offset(dz=-2) for net in nets}
    dst = {str(net.bit):net.sinks[0].pos for net in nets}
    steps = [dict(drive={k:bool(mask&1<<(int(k)-1)) for k in src},ticks=60)
             for mask in (0xaaaa,0x5555,0xffff,0)]
    res = run_case(curr.iter_placements("level"),src,dst,steps,capture_trace=True)
    for net in nets:
        d, = iter_net_delays(curr.tile,net)
        k = str(net.bit)
        expect = [False]*(d.ticks-1)+[s["drive"][k] for s in steps for _ in range(s["ticks"])]
        assert res["traces"][k] == expect[:240]


def test_lower_obstacle_rejects_candidate_without_moving_original_wires():
    prev,r = _bus(16,3)
    changed = stack_data_trunks(prev,r)
    point = next(p.pos for p in changed.iter_placements("level")
                 if p.component.endswith("bit-16") and p.pos.y==20 and p.pos.z==85)
    blocked = replace(r,obstacle_bounds=(Box(point,point),))
    assert stack_data_trunks(prev,blocked) is prev
    assert not prev.tile.lower_bits and not prev.routes.lowered


def test_fanout_clock_never_enters_data_underpass():
    from test_short_clock import _clock_bus
    original,r = _clock_bus(16,20)
    improved = stack_data_trunks(original,r)
    assert improved.tile.lower_bits and 1000 not in improved.tile.lower_bits
    assert improved.timing == original.timing
    assert improved.tile.overrides == original.tile.overrides
    assert improved.tile.track_z(1000) == original.tile.track_z(1000)


def test_sealed_component_reader_rejects_shell_only_tracks():
    from shamaos.bounded_checkpoint import checked_dataclass
    from shamaos.hardware.local_router import LocalTile
    prev,r = _bus(16,3)
    changed = stack_data_trunks(prev,r)
    with pytest.raises(ValueError,match="lower system trunk"):
        checked_dataclass(changed.tile, LocalTile)
    del prev.tile.lower_bits
    checked_dataclass(prev.tile,LocalTile)
    assert prev.tile.lower_bits == frozenset()
