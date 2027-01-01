"""A south return under the fixed 58-tick clock and two processor stacks."""
from dataclasses import replace
from hashlib import sha256
import json
import lzma
from pathlib import Path
from types import SimpleNamespace

import pytest

from shamaos.bounded_system import merge_interfaces
from shamaos.hardware import clock_control as clock, clock_return, raw_counter as raw
from shamaos.hardware.clock import PROFILE_58
from shamaos.hardware.memory import repeater
from shamaos.hardware.register_partition import place_register_bank
from shamaos.hardware.shell_columns import processor_approach, shell_prefixes
from shamaos.hardware.stack_bank import place_stack_bank
from shamaos.model import Box, Vec3
from shamaos.size_floor import clock_size
from shamaos.system_build import clock_control_artifacts
from test_narrow_counter import mapped
from tools.check_clock_height import controller_arrivals
from tools.fold_clock_return import payload


def test_exact_detector_and_every_controller_delay_stage():
    source = clock.TALL_TEMPLATE.read_bytes()
    target = clock.RETURN_TEMPLATE.read_bytes()
    assert lzma.decompress(target)==payload()
    assert sha256(target).hexdigest()==clock.RETURN_SHA
    assert clock_return.check_return_step(source,target)==clock.TEMPLATE_SHA
    with pytest.raises(ValueError,match="source"):
        clock_return.check_return_step(source,target+b"changed")

    _,before = clock_return._read(source,clock.TALL_SHA)
    _,after = clock_return._read(target,clock.RETURN_SHA)
    # Reversing one still-occupied diode must fail the independent walk.
    point = next(p for p,b in after.items() if p[0]==3533 and p[2]>=5152 and b==repeater("south"))
    after[point] = repeater("north")
    with pytest.raises(ValueError,match="clock return"):
        clock_return._inspect(before,after)


@pytest.fixture(scope="module")
def clocks(mapped):
    maps = clock_control_artifacts(mapped)
    return tuple(clock.place_clock_control(mapped,maps,tall_clock=True,return_clock=option,
                                            raw_period_ticks=PROFILE_58) for option in (False,True))


def test_all_contacts_routes_and_sizes(clocks):
    from shamaos.clock_profile import _selector_floor, PUBLICATION_RESERVE, WRAPPER_RESERVE, STEP_HIGH
    from shamaos.hardware.speed_selector import lead_delays
    old,new = clocks
    assert old.bounds.size==Vec3(3920,342,2170) and new.bounds.size==Vec3(3920,342,1817)
    assert old.input_ports==new.input_ports and old.output_ports==new.output_ports
    assert old.native_cell_counts()==new.native_cell_counts()
    assert dict(old.children)["u_raw_counter"].layout==dict(new.children)["u_raw_counter"].layout
    assert dict(new.children)["u_raw_counter"].layout==raw.TALL_58_TEMPLATE.read_bytes()
    assert old.manifest()["literal_blocks"]==1936404 and new.manifest()["literal_blocks"]==1929332
    assert clock.check_clock_rate(new,58)==clock.check_clock_rate(old,58)
    before = controller_arrivals(old)
    assert len(before)==14 and controller_arrivals(new)==before
    footprint = clock_size(tall_clock=True,return_clock=True)
    assert (footprint["blocks_x"],footprint["blocks_y"],footprint["blocks_z"])==(3920,342,1817)
    assert clock_size(tall_clock=True)["blocks_z"]==2170
    # The measured publication is common to all 64 timestamp bits.
    # A missing or merely claimed publication cannot lower the estimate.
    assert _selector_floor(new)==_selector_floor(old)==2*(WRAPPER_RESERVE+STEP_HIGH+lead_delays()[1]+12)
    assert _selector_floor(SimpleNamespace(skew_ticks=0))==_selector_floor(None)
    assert _selector_floor(None)==2*(PUBLICATION_RESERVE+lead_delays()[0]+12)
    assert _selector_floor(new)<_selector_floor(None)


def test_return_requires_the_58_tick_tall_source(mapped,clocks):
    maps = clock_control_artifacts(mapped)
    for opts in ({},{"tall_clock":True},{"tall_clock":True,"raw_period_ticks":64},
                 {"narrow_clock":True}):
        with pytest.raises(ValueError,match="return routing"):
            clock.place_clock_control(mapped,maps,return_clock=True,**opts)
    old,new = clocks
    for bad in (replace(new,return_clock=False),replace(old,return_clock=True),
                replace(new,stack_bay=True,east_stack_bay=True)):
        with pytest.raises(ValueError):
            bad.audit()
    with pytest.raises(ValueError,match="return routing"):
        clock_size(return_clock=True)


def test_return_replay_uses_both_the_selected_ring_and_physical_return(clocks):
    from shamaos.hardware.logic import template_for
    from tools.check_counter_publication import REVISION
    record = json.loads((Path(__file__).resolve().parents[1]/
                         "docs/evidence/raw-clock/return/power-688.json").read_bytes())
    proof = clock.check_clock_rate(clocks[1],58)
    assert record["controller"]==dict(proof,return_routing_sha256=clock.RETURN_SHA)
    assert record["engine"]==REVISION and record["settled"]
    assert record["power_lead_ticks"]==688 and record["reset_width"]==94
    assert record["world_generated"] is record["complete_machine_runtime_verified"] is False
    assert record["signals"]==78 and record["raw_edges"]==860
    regs = record["registers"]
    assert len(regs)==11 and sum(r["captures"] for r in regs.values())==record["captures"]==5560
    gate = template_for("DFF")
    for r in regs.values():
        assert r["captures"]>0 and r["minimum_setup"]>=gate.setup_ticks
        assert r["minimum_hold"]>=gate.hold_ticks
        assert r["minimum_phase"]>=gate.minimum_clock_half_period


def test_exposed_clock_face_routes_both_stacks_and_registers(clocks):
    # Model only the relevant approach. All CPU and GPU positions are
    # reserved as solid, including the area left above the clock's south face.
    source = clocks[1]
    timer = replace(source.translated(Vec3(-3275,0,-3717)),stack_bay=True)
    timer.audit()
    first = place_stack_bank(surface_y=-61,maximum_y=285,staggered=True,decoder_branches=1)
    a,b = (first.translated(Vec3(x,y+60,245)) for x,y in ((328,173),(344,190)))
    assert a.isolated_from(b)
    for bank in (a,b):
        assert bank.bounds.max.z<=timer.bounds.max.z
        assert not any(bank.bounds.intersects(box) for box in timer.collision_boxes)
    base = place_register_bank()
    regs = base.translated(Vec3(2910-base.bounds.min.x,-60-base.bounds.min.y,4590-base.bounds.max.z))
    views = [part.routing_interfaces() for part in (timer,a,b,regs)]
    assert [len(v.access) for v in views]==[78,73,73,849]
    view = merge_interfaces(*views)
    cpu = Box(Vec3(6,-60,1951),Vec3(13574,285,3761))
    gpu = Box(Vec3(4407,-60,-1473),Vec3(15000,285,41))
    parts = dict(u_clock_control=timer,u_cpu=SimpleNamespace(bounds=cpu),
                 u_gpu=SimpleNamespace(bounds=gpu),u_registers=regs,u_call_stack=a,u_data_stack=b)
    approach = processor_approach(parts,Vec3(5348,281,4981),layered="short-tiers",nets=())
    legs = shell_prefixes(list(view.access),view.obstacles,access=view.access,branch_y=299,
                          minimum_y=-60,maximum_y=319,endpoint_bounds=view.endpoint_bounds,
                          boxes=(*view.obstacle_bounds,cpu,gpu),register_bank=regs,
                          clock_pins=set(views[0].access),pitch=2,center=5348,approach=approach)
    assert len(legs)==1073 and legs.keys()==view.access.keys()
    for p in timer.output_ports["time_counter"][-4:]:
        assert p.z==timer.bounds.max.z and p.z<legs[p].escape_z<cpu.min.z
