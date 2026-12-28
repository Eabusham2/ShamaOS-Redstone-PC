from collections import deque

import pytest

from shamaos.hardware.controls import (
    KEYBOARD_OFFSET, control_actuators, control_bounds, control_collision_bounds, control_interaction_bounds,
    control_interaction_descriptor, control_ports, control_route_access,
    controller_buttons, control_switches, iter_controls, keyboard_buttons,
)
from shamaos.hardware.appearance import AppearancePlan, CONCRETE
from shamaos.hardware.external_router import _plan_escapes
from shamaos.hardware.memory import DUST, SUPPORT, repeater
from shamaos.model import BlockState, Vec3


@pytest.mark.parametrize("surface",(-61,63))
def test_all_80_controls_are_reachable_on_one_connected_deck_above_grass(surface):
    origin=Vec3(900,surface+5,-8)
    kb=origin.offset(KEYBOARD_OFFSET.x,KEYBOARD_OFFSET.y,KEYBOARD_OFFSET.z)
    blocks={}
    placements=list(iter_controls(origin))
    for placement in placements:
        assert blocks.setdefault(placement.pos,placement.block)==placement.block
    solid={point for point,state in blocks.items()
           if state.name in ("minecraft:stone","minecraft:target")}
    # A standing player's two-block space is clear above every connected
    # deck position; buttons/levers have no collision box. The slim torch
    # columns occupy the deliberately omitted floor cells between keys.
    deck={kb.offset(x,1,z) for x in range(16) for z in range(-1,21)
          if kb.offset(x,0,z) in solid
          and kb.offset(x,1,z) not in solid and kb.offset(x,2,z) not in solid}
    reached={kb.offset(1,1,-1)}
    pending=deque(reached)
    while pending:
        current=pending.popleft()
        for dx,dz in ((1,0),(-1,0),(0,1),(0,-1)):
            neighbor=current.offset(dx=dx,dz=dz)
            if neighbor in deck and neighbor not in reached:
                reached.add(neighbor);pending.append(neighbor)
    assert reached==deck
    assert kb.offset(7,1,20) in reached
    buttons=[point for row in keyboard_buttons(origin) for point in row]
    actuators=[*buttons,*control_actuators(origin).values()]
    assert len(set(actuators))==80
    assert all(Vec3(point.x,kb.y+1,point.z) in reached for point in actuators)
    for distance in range(1,5):
        feet=kb.offset(1,1-distance,-1-distance)
        assert feet.offset(dy=-1) in solid
        assert feet not in solid and feet.offset(dy=1) not in solid
    envelope=control_bounds(origin)
    assert envelope.min==Vec3(min(p.x for p in blocks),min(p.y for p in blocks),min(p.z for p in blocks))
    assert envelope.max==Vec3(max(p.x for p in blocks),max(p.y for p in blocks),max(p.z for p in blocks))
    assert envelope.min.y==surface+1
    collision_boxes=control_collision_bounds(origin)
    assert all(any(all(getattr(box.min,axis)<=getattr(p,axis)<=getattr(box.max,axis)
                       for axis in ("x","y","z")) for box in collision_boxes) for p in blocks)
    interaction=control_interaction_bounds(origin)
    assert interaction.size.x==interaction.size.z==16
    assert interaction.min==Vec3(min(p.x for p in actuators),min(p.y for p in actuators),min(p.z for p in actuators))
    assert interaction.max==Vec3(max(p.x for p in actuators),max(p.y for p in actuators),max(p.z for p in actuators))
    descriptor=control_interaction_descriptor(origin)
    assert descriptor["activation_count"]==80
    assert descriptor["perimeter_controls"]==16
    assert descriptor["speed_lever"] == {
        "name":"TURBO", "off":"normal", "on":"turbo", "position":vars(kb.offset(15,2,-1))}
    assert descriptor["stairs_lowest_support_y"]==surface+1
    assert len({(point.x//16,point.z//16) for point in blocks})==47


def test_exported_console_ports_and_access_contract_match_literal_backend():
    origin=Vec3(900,-56,-8)
    blocks={p.pos:p.block for p in iter_controls(origin)}
    ports=control_ports(origin)
    pins=(*ports.controller,*ports.keyboard_rows,*ports.keyboard_cols,
          ports.power,ports.reset,ports.pause,ports.step,ports.turbo)
    assert len(set(pins))==31
    assert all(blocks[pin]==DUST for pin in pins)
    assert set(control_route_access(origin))==set(pins)


def test_turbo_is_reachable_and_has_an_isolated_maintained_east_output():
    origin = Vec3(900, -56, -8)
    kb = origin.offset(KEYBOARD_OFFSET.x, KEYBOARD_OFFSET.y, KEYBOARD_OFFSET.z)
    pin = control_ports(origin).turbo
    controls = control_actuators(origin)
    lever = controls["TURBO"]
    assert controls["EXIT"] == kb.offset(14, 2, -1)
    assert controls["SHIFT"] == kb.offset(15, 2, 13)
    assert set(control_switches(origin)) == {"POWER", "PAUSE", "TURBO"}
    assert "TURBO" not in controller_buttons(origin)
    assert pin == lever.offset(dx=3) == kb.offset(18, 2, -1)
    assert control_route_access(origin)[pin] == ("east",)

    placements = list(iter_controls(origin))
    blocks = {p.pos: p.block for p in placements}
    # An eye at (x+.5,y+.62,z+1.5) and the west-side lever face share
    # a single X/Y cell. The whole approach is air until the lever cell.
    feet = lever.offset(dy=-1, dz=1)
    assert blocks[feet.offset(dy=-1)] == SUPPORT
    assert feet not in blocks and feet.offset(dy=1) not in blocks
    assert blocks[lever] == BlockState.of("minecraft:lever", face="wall", facing="west", powered="false")
    assert blocks[lever.offset(dx=1)] == SUPPORT
    assert AppearancePlan(console_origin=origin).support_at(lever.offset(dx=1)) == CONCRETE["pink"]
    # Mounted lever -> its solid backing -> one east diode -> dust.
    # No pulse stretcher, inversion or adjacent repeater side lock.
    assert blocks[lever.offset(dx=2)] == repeater("east")
    assert blocks[pin] == DUST
    for x in (2, 3):
        assert blocks[lever.offset(x, -1)] == SUPPORT
        assert lever.offset(x, 1) not in blocks
        for dz in (-1, 1):
            assert all(lever.offset(x, dy, dz) not in blocks for dy in (-1, 0, 1))
    assert pin.offset(dx=1) not in blocks
    assert len(placements) == 13_260 and len(blocks) == 13_012


def test_turbo_output_keeps_original_keyboard_and_controller_export_lanes():
    origin = Vec3(2064, 32, 5000)
    access = control_route_access(origin)
    turbo = control_ports(origin).turbo
    prior = {point: faces for point, faces in access.items() if point != turbo}
    native = list(iter_controls(origin))
    bounds = control_bounds(origin)

    def escapes(pins):
        return _plan_escapes(pins, 96, native, access=pins, endpoint_bounds=dict.fromkeys(pins, bounds),
                             obstacle_bounds=(bounds,))

    current = escapes(access)
    assert current[turbo].escape_x > bounds.max.x
    assert {point: current[point] for point in prior} == escapes(prior)
