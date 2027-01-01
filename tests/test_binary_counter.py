"""Reconstruct the exact binary macro and exercise its genuine clock arms."""
from dataclasses import replace
from hashlib import sha256
import os
from pathlib import Path

import pytest

from shamaos.hardware import binary_counter as binary
from shamaos.hardware.binary_timing import trace_counter
from shamaos.hardware.memory import DUST, SUPPORT, repeater
from shamaos.model import Vec3
from shamaos.placement_footprint import ChunkFootprint
from shamaos.system_build import clock_control_artifacts
from test_narrow_counter import mapped
from tools.check_binary_counter import compare,logic_check


@pytest.fixture(scope="module")
def timer(mapped):
    return binary.place_binary_counter(clock_control_artifacts(mapped)["u_raw_counter"])


def test_original_counter_orbit_and_map(timer,mapped,tmp_path):
    assert logic_check()==dict(reachable_digit_states=16,digit_transitions=64)
    assert timer.source_cells==573 and timer.top=="shama_raw_counter"
    assert timer.source_digest==sha256(timer.mapped.read_bytes()).hexdigest()
    assert timer.native_cell_counts()["cell_types"]=={"DFF":194,"WRITE_GUARD":64,"XOR":64,"AND":64}
    with pytest.raises(ValueError):
        binary.place_binary_counter(clock_control_artifacts(mapped)["u_step"])
    source = tmp_path/"moved.json"
    source.write_bytes(timer.mapped.read_bytes())
    before = binary.place_binary_counter(source)
    source.write_bytes(source.read_bytes()+b"\n")
    with pytest.raises(ValueError,match="source changed"):
        before.audit()
    with pytest.raises(ValueError):
        replace(timer,maximum_y=205).audit()


def test_counter_rows_and_reserved_face(timer):
    assert timer.bounds.size==Vec3(169,267,217)
    assert timer.literal_blocks==190801
    moved = timer.translated(Vec3(-8320,0,-1254))
    assert moved.publication()==timer.publication()
    assert binary.counter_ports(moved.origin)==(moved.input_ports,moved.output_ports)
    ports = moved.routing_interfaces()
    assert len(ports.access)==69 and set(ports.access.values())=={("south",)}
    assert set(ports.endpoint_bounds.values())=={moved.bounds}
    size = ChunkFootprint()
    moved.add_footprint(size)
    blocks = {op.pos:op.block for op in moved.iter_placements()}
    assert len(blocks)==190801
    assert len({(p.x//16,p.z//16) for p in blocks})==size.report()["occupied_horizontal_chunks"]
    for p in ports.access:
        assert p.z==moved.bounds.max.z
        assert blocks[p]==DUST and blocks[p.offset(dy=-1)]==SUPPORT
        for z in range(4):
            assert all(p.offset(dx=dx,dz=-z) not in blocks for dx in (-1,1))
    for i,p in enumerate(moved.output_ports["value"]):
        j = min(i,63-i)
        x = 24+4*(j%8)
        assert p==moved.origin.offset(x if i<32 else 168-x,9+8*j,216)


def test_every_counter_route_and_publication(timer):
    proof = timer.publication()
    assert (proof["drivers"],proof["driven_contacts"],proof["traced_positions"])==(390,838,86516)
    assert (proof["storage_registers"],proof["internal_capture_paths"])==(194,382)
    assert (proof["minimum_setup"],proof["minimum_hold"],proof["longest_dust_run"])==(12,21,11)
    assert proof["skew_ticks"]==0 and proof["registers"]==64 and proof["latency_ticks"]==3729
    assert proof["valid_clock_data"]==[26,26] and proof["ticket_clock_data"]==[41,50]
    assert proof["cleared_ticket_ticks"]==3869 and proof["cleared_valid_ticks"]==3948
    assert (14313-3729)==(14453-3869)==(14532-3948)==189*56
    for i,(source,lead) in enumerate(zip(proof["source_to_clock_ticks"],proof["output_ticks"],strict=True)):
        assert source==82+56*i+8*(i>=32)
        assert source+7+lead==3729
    assert not proof["runtime_verified"]


def test_signal_walk_rejects_corrupt_clock_and_data():
    board = binary._build()
    cells = binary._inventory(board)
    p = board.probes["0/value"]
    near = p[0],p[1],p[2]-1
    stage = board.blocks[near]
    assert stage.name=="minecraft:repeater"
    previous = int(dict(stage.properties)["delay"])
    board.blocks[near] = repeater("south",delay=previous%4+1)
    with pytest.raises(ValueError,match="capture window"):
        trace_counter(board,cells)
    board.blocks[near] = stage
    tap = board.probes["0/q.C"]
    del board.blocks[tap[0],tap[1],tap[2]+1]
    with pytest.raises(ValueError,match="missing path"):
        trace_counter(board,cells)


def test_native_all_captures_cold_pause_and_64_bit_rollover(timer):
    runner = os.environ.get("SHAMA_MCHPRS_SPARSE_RUNNER")
    if not runner or not Path(runner).is_file():
        pytest.skip("native sparse interpreter unavailable")
    result = compare(timer.mapped,Path(runner).resolve())
    cases = result["cases"]
    assert not result["world_generated"] and not result["complete_machine_runtime_verified"]
    assert sum(v["captures"] for v in cases.values())==13774
    assert all(v["settled"] and v["probes"]==648 for v in cases.values())
    assert cases["cold"]["words"]==[0,0,*range(1,20),0,0,1,2,3]
    assert cases["pause"]["words"]==[1,2,3,0,0,1,2,0,1]
    assert cases["sign"]["words"][2:4]==[(1<<63)-1,1<<63]
    assert cases["wrap"]["words"][3:6]==[(1<<64)-1,0,1]
