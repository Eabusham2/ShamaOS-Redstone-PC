"""Preserve every digit, release path, clock pulse and control landing."""
from dataclasses import replace
from hashlib import sha256
import json
import lzma

import pytest

from shamaos.hardware import clock_control as clock, raw_counter as raw, speed_selector
from shamaos.hardware.clock_height import check_tall_step
from shamaos.hardware.shell_columns import shell_prefixes, Approach
from shamaos.hardware.shell_clock import _check_step_source
from shamaos.model import Vec3
from shamaos.size_floor import clock_size,clock_shift,minimum_machine_size
from shamaos.system_build import clock_control_artifacts
from test_narrow_counter import mapped
from tools import check_clock_height as audit, fold_clock_height as fold


def test_fold_preserves_both_waveforms_and_regenerates_the_stored_layouts():
    header,records,legs = fold._pack_raw()
    wrapper,rows,rails = fold._pack_control(header)
    assert len(legs)==24 and len(rails)==7
    for meta,blocks,asset,digest in (
            (header,records,raw.TALL_TEMPLATE,raw.TALL_SHA),
            (wrapper,rows,clock.TALL_TEMPLATE,clock.TALL_SHA)):
        payload = asset.read_bytes()
        assert sha256(payload).hexdigest()==digest
        assert lzma.decompress(payload)==json.dumps(meta,sort_keys=True,separators=(",",":")).encode()+b"\n"+blocks
    for a,b,_,before,after in legs:
        fold.check_path(before,after,a.sign,b.sign)
    for _,forward,before,after in rails:
        fold.check_path(before,after,-1,1,forward)
    old = clock.COMPACT_TEMPLATE.read_bytes()
    assert check_tall_step(old,clock.TALL_TEMPLATE.read_bytes())==clock.TEMPLATE_SHA
    with pytest.raises(ValueError,match="unknown"):
        check_tall_step(old,clock.TALL_TEMPLATE.read_bytes()[:-1])


def test_size_floor_and_position_are_specific_to_the_tall_clock():
    view = clock_size(tall_clock=True)
    assert (view["blocks_x"],view["blocks_y"],view["blocks_z"])==(3920,342,2170)
    assert (view["least_stored_chunks"],view["greatest_stored_chunks"])==(8354,8905)
    device = dict(occupied_horizontal_chunks=123,chunk_width=10,chunk_depth=19)
    floor = minimum_machine_size(device,tall_clock=True)
    assert floor["minimum_occupied_chunks"]==8477 and floor["minimum_chunk_width"]==245
    assert floor["minimum_chunk_depth"]==155
    translation = Vec3(-3275,0,-3717)
    x,z = clock_shift(translation,tall_clock=True)
    assert view["counts"][(translation.x+x)%16][(translation.z+z)%16]==8354
    with pytest.raises(ValueError,match="only one"):
        clock_size(tall_clock=True,narrow_clock=True)
    with pytest.raises(ValueError,match="only one"):
        clock_size(tall_clock=1)


def test_contacts_survive_translation_and_reserve_the_complete_upper_digit(mapped):
    maps = clock_control_artifacts(mapped)
    prior = clock.place_clock_control(mapped,maps,narrow_clock=True)
    current = clock.place_clock_control(mapped,maps,tall_clock=True)
    assert current.tall_clock and current.folded and current.compact_clock and not current.narrow_clock
    assert current.native_cell_counts()==prior.native_cell_counts()
    assert current.manifest()["literal_blocks"]==1936404 < prior.manifest()["literal_blocks"]
    assert current.output_ports["core_clk"]==prior.output_ports["core_clk"]
    assert current.output_ports["step_issue_ticket"]==prior.output_ports["step_issue_ticket"]
    assert current.input_ports["step_delivered_ticket"]==prior.input_ports["step_delivered_ticket"]
    for name in speed_selector.INPUTS:
        assert current.input_ports[name]==prior.input_ports[name]
    old = dict(prior.children)["u_raw_counter"]
    new = dict(current.children)["u_raw_counter"]
    for name in ("cleared_valid","cleared_ticket"):
        assert old.output_ports[name]==new.output_ports[name]
    assert new.output_ports["value"]==current.output_ports["time_counter"]
    assert [p.z for p in new.output_ports["value"]]==[4617]*60+[5533]*4
    with pytest.raises(ValueError,match="only one"):
        clock.place_clock_control(mapped,maps,tall_clock=True,narrow_clock=True)
    with pytest.raises(ValueError,match="height"):
        clock.place_clock_control(mapped,maps,tall_clock=True,maximum_y=280)
    delta = Vec3(-3275,0,-3717)
    moved = current.translated(delta)
    assert moved.bounds.min==Vec3(0,-60,0) and moved.bounds.max==Vec3(3919,281,2169)
    assert moved.collision_boxes==(moved.bounds,)
    assert replace(moved,share_counter_space=True,counter_underpass=True,counter_shelf=True).collision_boxes==(moved.bounds,)
    for before,after in ((current.input_ports,moved.input_ports),(current.output_ports,moved.output_ports)):
        assert {k:tuple(p.offset(delta.x,delta.y,delta.z) for p in points) for k,points in before.items()}==after
    assert audit.controller_arrivals(moved)==audit.controller_arrivals(prior)
    _check_step_source(moved)
    routing = moved.routing_interfaces()
    assert len(routing.access)==78
    for pitch in (2,3):
        for hint in (Approach(),Approach(early=frozenset(routing.access),
                                         west=frozenset(moved.output_ports["core_clk"]))):
            exits = shell_prefixes(list(routing.access),routing.obstacles,access=routing.access,
                branch_y=301,minimum_y=-60,maximum_y=319,endpoint_bounds=routing.endpoint_bounds,
                boxes=routing.obstacle_bounds,register_bank=None,clock_pins=tuple(routing.access),
                pitch=pitch,approach=hint)
            assert len(exits)==len({e.branch_x for e in exits.values()})==78


def test_all_clock_arrivals_and_reserved_volumes(mapped):
    report = audit.compare(mapped)
    assert report["driver_arrivals_sha256"]=="0170495a41832ccd9870994f3da81b762f094efaca5456f32326e8960f56e8c0"
    assert report["after"]==dict(pins=2040,drivers=660,driven_contacts=1364,constant_inhibits=16,
                                 positions=807377,longest_dust_run=14)
    assert report["clock"]["source_to_clock_ticks"]==14302
    assert report["clock"]["latency_ticks"]==14313 and report["clock"]["skew_ticks"]==0
    assert report["routes"]["divider"]==[463,460]
    assert report["routes"]["issued_clock"]==[435]
    assert report["routes"]["reset"]==[783,508]
    assert report["routes"]["step"]==[866]
    assert (report["minimum_saved"],report["maximum_saved"])==(2012,2561)
