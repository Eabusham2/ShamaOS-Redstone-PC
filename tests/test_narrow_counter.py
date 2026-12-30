"""All raw counter pins, all static gate paths, and six in-memory stair replays."""
from dataclasses import replace
from hashlib import sha256
import json
import lzma
from pathlib import Path
import shutil
import sys

import pytest

from shamaos.hardware import raw_counter as raw, clock_control as clock, counter_publication
from shamaos.hardware.memory import SUPPORT, DUST, repeater
from shamaos.hardware.shell_columns import shell_prefixes, Approach
from shamaos.model import Vec3, Placement
from shamaos.system_build import clock_control_artifacts, synthesize_partition
from test_mchprs_runtime import run_case
from tools import check_counter_levels as check, fold_counter_levels as folding


@pytest.fixture(scope="module")
def mapped(tmp_path_factory):
    yosys = shutil.which("yosys",path=str(Path(sys.executable).parent)) or shutil.which("yosys")
    if not yosys:
        pytest.skip("Yosys required for the mapped controller")
    target = tmp_path_factory.mktemp("clock-maps")/"controller.json"
    synthesize_partition(Path(raw.__file__).resolve().parents[3],"shama_clock_control",target,yosys=yosys)
    return target


@pytest.fixture(scope="module")
def bridges():
    header, records, legs = folding.pack()
    stored = raw.NARROW_TEMPLATE.read_bytes()
    assert sha256(stored).hexdigest() == raw.NARROW_SHA
    canonical = json.dumps(header,sort_keys=True,separators=(",",":")).encode() + b"\n" + records
    assert lzma.decompress(stored) == canonical
    assert header["assigned"] == 1_663_218
    assert header["stacking"]["blocks_saved"] == 3002
    assert len(legs) == 6
    return legs


def test_every_gate_pin_delay_and_chunk_phase(mapped):
    report = check.compare(mapped)
    assert report["template"]["stable_blocks"] == 1_653_692
    assert report["template"]["raw_contacts"] == 69
    assert report["new_extent"]["blocks_x"] == 7667
    assert report["new_extent"]["blocks_y"] == 213
    assert report["new_extent"]["blocks_z"] == 2170
    assert report["matching_phases"] == 256
    assert (report["minimum_saved"], report["maximum_saved"]) == (5770, 6513)
    assert report["driver_arrivals_sha256"] == "0170495a41832ccd9870994f3da81b762f094efaca5456f32326e8960f56e8c0"
    assert report["after"] == dict(pins=2040, drivers=660, driven_contacts=1364,
                                   constant_inhibits=16, positions=808517, longest_dust_run=14)
    assert report["publication"]["latency_ticks"] == 14313
    assert report["publication"]["skew_ticks"] == 0
    assert not report["world_generated"] and not report["full_machine_measured"]


def test_published_roles_receipt_and_every_controller_contact(mapped):
    maps = clock_control_artifacts(mapped)
    prior = clock.place_clock_control(mapped,maps,folded=True,compact_clock=True)
    current = clock.place_clock_control(mapped,maps,narrow_clock=True)
    old = dict(prior.children)["u_raw_counter"]
    new = dict(current.children)["u_raw_counter"]
    assert not prior.narrow_clock and current.narrow_clock and current.compact_clock
    assert prior.layout == current.layout and current.input_ports == prior.input_ports
    assert current.manifest()["literal_blocks"] == 1_938_152
    assert current.native_cell_counts() == prior.native_cell_counts()
    assert new.input_ports == old.input_ports
    for name in ("cleared_ticket","cleared_valid"):
        assert old.output_ports[name] == new.output_ports[name]
        assert old.cell_origins[old.role_to_cell[name]] == new.cell_origins[new.role_to_cell[name]]
    a, _, _ = old._native_cell_inventory()
    b, _, _ = new._native_cell_inventory()
    assert {Vec3(*check._move(p.x,p.y,p.z)) for p in a} == b
    old_pins = prior.output_ports["time_counter"]
    pins = current.output_ports["time_counter"]
    assert pins[:20] == old_pins[:20]
    for bit,p in enumerate(old_pins):
        assert pins[bit] == Vec3(*check._move(p.x,p.y,p.z))
    assert pins[17] == Vec3(6005,-27,4617)
    assert counter_publication.publication(current.translated(Vec3(194,0,-3717))) == counter_publication.publication(current)
    for shared in (False,True):
        control = replace(current,share_counter_space=shared,counter_underpass=shared,counter_shelf=shared)
        routing = control.routing_interfaces()
        assert len(routing.access) == 78
        if shared:
            assert control.collision_boxes[1].max.y == 137
        west = control.collision_boxes[0].max.x
        early = frozenset(p for p in routing.access if p.x<=west)
        for pitch in (2,3):
            hint = Approach(early=early,west=frozenset(control.output_ports["core_clk"]))
            exits = shell_prefixes(list(routing.access),routing.obstacles,access=routing.access,
                branch_y=301,minimum_y=-60,maximum_y=319,endpoint_bounds=routing.endpoint_bounds,
                boxes=routing.obstacle_bounds,register_bank=None,clock_pins=tuple(routing.access),
                pitch=pitch,approach=hint)
            assert len(exits) == len({v.branch_x for v in exits.values()}) == 78


def test_reject_changed_stair_delay_and_climbing_arm(bridges):
    for lower,_,_,source,line in bridges:
        damaged = list(line)
        i = next(i for i,(_,block) in enumerate(line) if block.name=="minecraft:repeater")
        old_delay = int(dict(line[i][1].properties)["delay"])
        damaged[i] = (line[i][0],repeater("east" if lower.sign>0 else "west",delay=old_delay%4+1))
        with pytest.raises(ValueError, match="diode"):
            check._verify_stair(damaged,source,lower.sign)
        damaged = list(line)
        i = next(i for i,(_,block) in enumerate(line) if block.name==DUST.name and block!=DUST)
        damaged[i] = (line[i][0],DUST)
        with pytest.raises(ValueError, match="climbing"):
            check._verify_stair(damaged,source,lower.sign)


def test_reject_tier_collision():
    low, high = {}, {}
    check._put(low,0,1,3800)
    check._put(high,1,2,3801)
    with pytest.raises(ValueError,match="unrelated"):
        check._separate([low,high])
    with pytest.raises(ValueError,match="duplicate"):
        check._put(low,0,1,3800)


def _fixture(line, before, after, base_y, z0):
    """Translate a seam without rotating or changing its native block states."""
    delta = Vec3(10-min(x for (x,y,z),_ in line), base_y-line[0][0][1], z0-line[0][0][2])
    start = delta.offset(*line[0][0]).offset(dx=-before)
    end = delta.offset(*line[-1][0]).offset(dx=after)
    blocks = []
    for p,state in [(start,DUST),*((delta.offset(*p),b) for p,b in line),(end,DUST)]:
        blocks.extend((Placement(p.offset(dy=-1),SUPPORT,"lane"), Placement(p,state,"lane")))
    # The interpreter toggles a redstone block one step south of the named input.
    return blocks,start.offset(dx=-before,dz=-1),end


def test_six_native_bridges_match_both_normal_and_short_pulses(bridges):
    blocks, probes, outputs = [],{},{}
    for i,(lower,upper,_,source,line) in enumerate(bridges):
        for key,trace,d0,d1,level in (("compact",source,1,1,8),
                                      ("stacked",line,lower.sign,upper.sign,20)):
            fixtures,begin,end = _fixture(trace,d0,d1,level,12+32*i)
            blocks.extend(fixtures)
            probes[f"{key}{i}"] = begin
            outputs[f"{key}{i}"] = end
    wave = [(True,35),(False,35),(True,70),(False,70),(True,35),(False,180)]
    for width in range(1,15):
        wave.extend([(True,width),(False,max(width,5)),(True,35),(False,35)])
    wave.append((False,1300))
    steps = [dict(drive=dict.fromkeys(probes,v),ticks=n) for v,n in wave]
    result = run_case(blocks, probes, outputs, steps, capture_trace=True)
    assert not result["has_pending_ticks_after_scenario"]
    for i,(_,_,_,source,_) in enumerate(bridges):
        baseline = result["traces"][f"compact{i}"]
        assert baseline == result["traces"][f"stacked{i}"]
        assert len(baseline) == 2925
        delay = sum(folding.signature(source,1,1)[2])
        expected = [False]*(delay-1) + [q for q,n in wave for _ in range(n)]
        assert baseline[:delay+350] == expected[:delay+350]
