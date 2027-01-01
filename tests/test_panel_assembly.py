"""Probe the full external strip, register panel and saved-coordinate readers."""
from dataclasses import asdict,replace
from types import SimpleNamespace as NS

import pytest

from shamaos import system_build as system
from shamaos.hardware.appearance import appearance_for_system
from shamaos.hardware.clock import system_clock_origin
from shamaos.hardware.debug import debug_ports,iter_debug_panel
from shamaos.hardware.device_columns import device_columns
from shamaos.hardware.register_panel import with_register_panel
from shamaos.hardware.register_partition import place_register_bank
from shamaos.layout import debug_origin,default_origins,geometry_from_hardware,plan_machine,with_memory_outlets
from shamaos.model import Vec3
from shamaos.native_console_scenario import _diagnostics
from shamaos.worldio import WorldWriteError
from test_component_casing import _run
from test_storage_outlets import _base


def _placed():
    g = with_memory_outlets(_base(),cache=(-795,-3483),vram=(-779,-4823),processor_ram=True,
                            processor_flash=True,graphics_socket=True,register_panel=True)
    return g,with_register_panel(place_register_bank()).translated(Vec3(-4539,0,-797))


def _vectors(g):
    origin = debug_origin(g,default_origins(g).input)
    full = debug_ports(origin,display_signals=True,capture_signal=True)
    count = {key:len(row) for key,row in full.items()}
    count.update(display_row_data=320,display_row_select=180,clock_hold=1)
    pin = iter(range(-32000,32000,4))
    def ports(values):
        return {k:tuple(Vec3(next(pin),293,-448) for _ in range(n)) for k,n in values.items()}
    return ports(dict(clk=1,reset_button=1,power_switch=1,step_button=1,pause_switch=1,turbo_switch=1,
                      controller=10,kb_rows=8,kb_cols=8,display_row_ready=1)),ports(count)


def test_register_lamps_and_shorter_console_keep_every_other_device_lane():
    g,bank = _placed()
    assert geometry_from_hardware(asdict(g))==g
    pin = default_origins(g).input
    eye = debug_origin(g,pin)
    full = debug_ports(eye,display_signals=True,capture_signal=True)
    local = debug_ports(eye,display_signals=True,capture_signal=True,register_panel=True)
    assert len(bank.panel_ports)+sum(map(len,local.values()))==sum(map(len,full.values()))==1004
    assert local["debug_sha_state"]==tuple(p.offset(dy=-64) for p in full["debug_sha_state"])
    assert all(local[k]==full[k] for k in local if k!="debug_sha_state")
    wall = next(c.box for c in plan_machine(g).components if c.name=="debug-panel")
    assert wall.size==Vec3(125,90,4)
    inputs,outputs = _vectors(g)
    complete = device_columns(replace(g,register_panel=False),inputs,outputs)
    removed = set(outputs.pop("debug_registers"))
    kept = device_columns(g,inputs,outputs)
    assert kept=={p:x for p,x in complete.items() if p not in removed}
    assert (min(kept.values()),max(kept.values()))==(min(complete.values()),max(complete.values()))
    route = system.system_routing_interfaces(g,inputs,outputs,clock_origin=system_clock_origin(pin),
                                             constant_high=pin.offset(300,1,0))
    cells = [p for p in route.obstacles if p.component.startswith("debug-panel:")]
    assert cells==list(iter_debug_panel(eye,display_signals=True,capture_signal=True,register_panel=True))
    assert all(route.access[p]==("wall-south",) for row in local.values() for p in row)
    with pytest.raises(ValueError,match="remote debug"):
        system.system_routing_interfaces(g,inputs,{**outputs,"debug_registers":tuple(removed)},
            clock_origin=system_clock_origin(pin),constant_high=pin.offset(300,1,0))


def test_register_view_and_contact_order_derive_from_the_mounted_bank():
    g,bank = _placed()
    pin = default_origins(g).input
    face = debug_ports(debug_origin(g,pin),register_panel=True)
    panel = bank.panel_manifest()
    data = dict(register_panel=panel,logic=dict(partitions={"u_registers":bank.manifest()}),
                debug_panel={"debug_registers":list(map(asdict,bank.panel_ports))})
    manifest = dict(system_build=data,memory_packing={"raised_debug_panel":True})
    ports,lamps = _diagnostics(manifest,pin)
    assert ports["debug_registers"]==bank.panel_ports and lamps["debug_registers"]==bank.panel_lamps
    assert lamps["debug_sha_state"]==tuple(p.offset(dz=-3) for p in face["debug_sha_state"])
    logic = NS(shell=NS(source={"local_register_lamps":512}),partitions=[("u_registers",bank)],output_ports={})
    assert system._register_readout(logic,g) is bank
    with pytest.raises(ValueError,match="missing register"):
        system._register_readout(NS(partitions=[],output_ports={}),g)
    data["debug_panel"]["debug_registers"].reverse()
    with pytest.raises(WorldWriteError,match="register readout"):
        _diagnostics(manifest,pin)
    with pytest.raises(ValueError,match="graphics"):
        replace(g,graphics_socket=False)


def test_register_case_leaves_the_south_face_lit_and_open():
    from shamaos.hardware.appearance import AppearancePlan
    g,bank = _placed()
    region = next(r for r in appearance_for_system(g,partitions=[("u_registers",bank)]).regions
                  if r.name.startswith("u_registers"))
    shell,report = _run(AppearancePlan((region,)),list(bank.iter_panel()))
    assert report["added_blocks"] and report["added_chunks"]==0
    assert region.name=="u_registers:readout"
    assert all(lamp.offset(dz=z) not in shell for lamp in bank.panel_lamps for z in (1,2))
