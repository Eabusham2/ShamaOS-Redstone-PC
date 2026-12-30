"""Check both clock folds from literal records, logical bindings and small pulse fixtures."""
from dataclasses import replace
from hashlib import sha256
import json
import lzma
from pathlib import Path
import shutil
from types import SimpleNamespace

import pytest

from shamaos.hardware import clock_control as clock, raw_counter as raw, speed_selector
from shamaos.hardware.memory import DUST, SUPPORT
from shamaos.hardware.shell_clock import _check_step_source
from shamaos.model import Placement, Vec3
from shamaos.system_build import clock_control_artifacts, synthesize_partition
from test_mchprs_runtime import run_case
from tools import fold_clock_corridors as fold

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def rebuilt():
    return fold.pack(), fold.pack(counter=False)


def test_every_record_and_all_256_chunk_alignments(rebuilt):
    counter, tower = rebuilt
    result = fold.verify(counter, tower)
    assert result["counter"] == dict(lines=527, detours=188, diodes=7221, ticks=24498, blocks_saved=17034)
    assert result["controller"] == dict(lines=14, detours=14, diodes=624, ticks=624, blocks_saved=128)
    assert result["dimensions"] == [20390,213,2170]
    assert result["alignments"] == 256
    assert (result["minimum_chunks"],result["maximum_chunks"]) == (16396,17561)
    assert (result["minimum_saved"],result["maximum_saved"]) == (357,546)
    assert result["runtime_verified"] is False


def test_counter_refuses_moved_receipt_and_changed_wire(rebuilt):
    counter,_ = rebuilt
    header = json.loads(json.dumps(counter.header))
    header["source_tag"]["C"][0] += 1
    with pytest.raises(ValueError,match="contact or role"):
        fold.verify_counter(replace(counter, header=header))
    records = bytearray(counter.records)
    records[0] ^= 1
    with pytest.raises(ValueError,match="outside"):
        fold.verify_counter(replace(counter, records=records))


@pytest.mark.parametrize("inside,message", [(True,"diode"),(False,"outside")])
def test_step_replay_rejects_wrong_diode_even_if_digest_was_registered(monkeypatch,inside,message):
    original=clock.COMPACT_TEMPLATE.read_bytes()
    header, records=lzma.decompress(original).split(b"\n",1)
    data = bytearray(records)
    palette = json.loads(header)["palette"]
    for i,(x,y,z,k) in enumerate(clock.RECORD.iter_unpack(data)):
        item = palette[k]
        if (5862<=z<5886)!=inside or item["name"]!="minecraft:repeater":
            continue
        wrong = next(n for n,p in enumerate(palette) if p["name"]==item["name"]
                     and p["properties"]["facing"]!=item["properties"]["facing"])
        clock.RECORD.pack_into(data,i*clock.RECORD.size,x,y,z,wrong)
        break
    else:
        pytest.fail("no curved STEP lane found")
    altered = lzma.compress(header+b"\n"+data,preset=1)
    fake = SimpleNamespace(folded=True,compact_clock=True,layout=altered,
                           manifest=lambda:dict(layout_sha256=clock.COMPACT_SHA))
    with pytest.raises(ValueError,match="unrecognized compact"):
        _check_step_source(fake)
    monkeypatch.setattr(clock,"COMPACT_SHA",sha256(altered).hexdigest())
    with pytest.raises(ValueError,match=message):
        _check_step_source(fake)


def test_step_replay_rejects_side_branch_or_missing_support():
    from shamaos.hardware.memory import repeater
    line = [DUST,repeater("south"),DUST,DUST,repeater("south"),DUST]
    blocks = {(0,1,i):b for i,b in enumerate(line)}
    blocks.update({(0,0,i):SUPPORT for i in range(len(line))})
    args = dict(axis=2,start=0,stop=len(line))
    assert clock.check_detours({(0,1):line},blocks,**args)["diodes"]==2
    damaged = dict(blocks)
    damaged[1,1,3]=DUST
    damaged[1,0,3]=SUPPORT
    with pytest.raises(ValueError,match="branch"):
        clock.check_detours({(0,1):line},damaged,**args)
    del blocks[0,0,3]
    with pytest.raises(ValueError,match="support"):
        clock.check_detours({(0,1):line},blocks,**args)


def test_real_controller_retains_dffs_step_and_all_original_contacts(tmp_path):
    from shamaos.hardware.counter_publication import publication
    if not shutil.which("yosys"):
        pytest.skip("Yosys required for mapped clock pins")
    path = tmp_path/"controller.json"
    synthesize_partition(ROOT,"shama_clock_control",path)
    maps = clock_control_artifacts(path)
    with pytest.raises(ValueError,match="folded"):
        clock.place_clock_control(path,maps,compact_clock=True)
    control = clock.place_clock_control(path,maps,folded=True,compact_clock=True)
    _check_step_source(control)
    assert control.translation == Vec3(0,0,0)
    assert control.bounds.size == Vec3(20390,213,2170)
    assert control.manifest()["literal_blocks"] == 1941154
    assert not control.manifest()["complete_machine_runtime_verified"]
    assert control.native_cell_counts()["physical_native_cells"] == 736
    children = dict(control.children)
    assert children["u_step"].native_geometry_fingerprint() == control.metadata["step_native_geometry_sha256"]
    assert children["u_counter_release"].native_geometry_fingerprint() == raw.RELEASE_GEOMETRY_SHA256
    assert control.input_ports["fast_tap"] == (Vec3(*speed_selector.INPUTS["fast_tap"]),)
    assert control.output_ports["time_counter"][17] == Vec3(6005,-27,4617)
    old = raw.RawCounterPartition.from_mapped(maps["u_raw_counter"],origin=Vec3(-124,-60,3653),
                                              surface_y=-61,maximum_y=285,folded=True)
    new = children["u_raw_counter"]
    assert new.literal_blocks == 1666220
    assert new.input_ports == old.input_ports
    assert new.output_ports["value"] == control.output_ports["time_counter"]
    for bit,point in enumerate(old.output_ports["value"]):
        assert new.output_ports["value"][bit] == point.offset(dx=-29*max(0,bit//4-4))
    for pin in ("cleared_valid","cleared_ticket"):
        assert new.output_ports[pin] == old.output_ports[pin]
        assert new.cell_origins[new.role_to_cell[pin]] == old.cell_origins[old.role_to_cell[pin]]
    # Compare all native register and gate template positions after the
    # rigid section translations. This also checks each auxiliary rotation.
    previous,kinds,count = old._native_cell_inventory()
    current,new_kinds,new_count = new._native_cell_inventory()
    assert kinds==new_kinds and count==new_count==57388
    assert {Vec3(*fold.counter_point(p.x,p.y,p.z)) for p in previous} == current
    shifted = replace(control,share_counter_space=True,counter_underpass=True,counter_shelf=True)
    assert len(shifted.collision_boxes)==4
    assert len(shifted.routing_interfaces().access)==78
    moved = shifted.translated(Vec3(41,0,-143))
    assert moved.bounds.min == control.bounds.min.offset(41,0,-143)
    assert moved.output_ports["time_counter"] == tuple(
        p.offset(41,0,-143) for p in control.output_ports["time_counter"])
    for gate in (control,moved,clock.place_clock_control(path,maps,folded=True)):
        paths = publication(gate)
        assert paths["registers"]==64 and paths["source_to_clock_ticks"]==14302
        assert paths["register_ticks"]==7 and paths["output_ticks"]==4
        assert paths["latency_ticks"]==14313 and paths["skew_ticks"]==0
        assert paths["longest_dust_run"]==13
        assert paths["traced_positions"]==(193507 if gate.compact_clock else 193646)
        assert not paths["runtime_verified"]
        paths["skew_ticks"]=999
        assert publication(gate)["skew_ticks"]==0
    assert publication(SimpleNamespace()) is None


def test_publication_tracer_stops_at_contacts_and_rejects_a_missing_refresh_or_support():
    from shamaos.hardware.counter_publication import _walk,_Y
    wire,stone,diode = range(3)
    cells = {i:wire for i in range(30)}
    cells.update({i-_Y:stone for i in range(30)})
    cells[14] = diode
    network = (cells, [(0,0),None,(-1,4)],stone)
    assert _walk(network,0,{28})[0]=={28:4}
    del cells[20-_Y]
    with pytest.raises(ValueError,match="unsupported"):
        _walk(network,0,{28})
    cells[20-_Y]=stone
    cells[14]=wire
    with pytest.raises(ValueError,match="lost power"):
        _walk(network,0,{28})


def test_all_counters_publish_the_same_four_words_and_waveforms():
    from tools.check_counter_publication import MASKS, REVISION, verify
    result = json.loads((ROOT/"docs/evidence/counter-publication.json").read_bytes())
    assert result["engine"]==REVISION and result["backend"]=="interpreted"
    assert not result["world_generated"] and not result["complete_machine_runtime_verified"]
    records = result["layouts"]
    for key, digest in (("compact",raw.COMPACT_SHA),("folded",raw.FOLDED_SHA)):
        item = records[key]
        assert item["static"]["layout"]==item["template_sha256"]==digest
        assert item["assertions"]==256 and item["clock_pulses"]==len(MASKS)
        assert item["samples"]==14562 and item["signals"]==128 and item["settled"]
        assert item["static"]["latency_ticks"]==14313
        assert item["static"]["skew_ticks"]==0
    assert records["compact"]["trace_sha256"]==records["folded"]["trace_sha256"]
    # A single extra tick at any output is a failure, even if the final
    # values of all words still match.
    proof = dict(source_to_clock_ticks=30,latency_ticks=41)
    n = 300
    traces = {}
    for i in range(64):
        traces[f"C{i}"] = [29<=t<29+70*4 and (t-29)%70<35 for t in range(n)]
        traces[f"Q{i}"] = [t>=40 and bool(MASKS[(t-40)//70]&(1<<i)) for t in range(n)]
    verify(traces,proof,n)
    traces["Q63"][40] = False
    with pytest.raises(ValueError,match="bit 63"):
        verify(traces,proof,n)


def _probe(line):
    """Two isolated rows per fixture, exactly as oriented in the templates."""
    cut,_,_,old,path,states = line
    straight = tuple((n,0) if cut.axis==0 else (0,n) for n in range(len(old)))
    dx,dz = (1,0) if cut.axis==0 else (0,1)
    diode = next(b for b in old if b!=DUST)
    reverse = dict(diode.properties)["facing"] == fold.CARDINAL[dx,dz]
    if reverse:
        dx,dz = -dx,-dz
    delay = sum(int(dict(b.properties)["delay"]) for b in old if b!=DUST)
    def fixture(trace,parts,y):
        first,last = (trace[-1],trace[0]) if reverse else (trace[0],trace[-1])
        launch = first[0]-dx,first[1]-dz
        end = last[0]+dx,last[1]+dz
        blocks = []
        for (x,z),state in [*zip(trace,parts,strict=True),(launch,DUST),(end,DUST)]:
            p=Vec3(x+16,y,z+16)
            blocks.extend((Placement(p.offset(dy=-1),SUPPORT,"lane"),Placement(p,state,"lane")))
        # The runner drives the block immediately south of an input.
        drive = Vec3(launch[0]+16-dx,y,launch[1]+15-dz)
        return blocks,drive,Vec3(end[0]+16,y,end[1]+16)
    a,ain,aout = fixture(straight,old,8)
    b,bin_,bout = fixture(path,states,12)
    levels = [(True,35),(False,35),(True,35),(False,70),(True,70),(False,delay+10)]
    steps = [dict(drive=dict(old=q,compact=q), ticks=n) for q,n in levels]
    result = run_case(a+b,dict(old=ain,compact=bin_),dict(old=aout,compact=bout),
                      steps,capture_trace=True)
    expected = [False]*(delay-1)+[q for q,n in levels for _ in range(n)]
    assert result["traces"]["old"] == result["traces"]["compact"] == expected[:sum(n for _,n in levels)]
    assert not result["has_pending_ticks_after_scenario"]


def test_every_distinct_repacked_waveform_in_mchprs(rebuilt):
    counter, tower = rebuilt
    unique = {(cut.axis,old,path,states):line for line in counter.lines+tower.lines
              for cut,_,_,old,path,states in (line,)}
    assert len(unique)==166
    for line in unique.values():
        _probe(line)
