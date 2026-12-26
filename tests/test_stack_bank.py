"""Small full-width fixtures for the physical CPU stack, without a world."""
from collections import Counter
from itertools import chain
import json

import pytest

from shamaos.bounded_system import merge_interfaces, prepare_bounded_logic
from shamaos.generator import _memory_sections
from shamaos.hardware.appearance import _logic_region
from shamaos.hardware.external_router import _plan_escapes
from shamaos.hardware.logic import REDSTONE_BLOCK
from shamaos.hardware.memory import DUST, SUPPORT, comparator, repeater
from shamaos.hardware.memory_backbone import fabric_tile_ports, iter_memory_backbone
from shamaos.hardware.stack_bank import STACK_PHASE_TICKS, place_stack_bank
from shamaos.model import Vec3
from shamaos.placement_footprint import ChunkFootprint
from shamaos.resource_accounting import physical_netlist_resource_lower_bound
from shamaos.worldio import WorldWriteError


def states_of(blocks):
    states = {}
    for block in blocks:
        assert states.setdefault(block.pos, block.block) == block.block
    return states


@pytest.mark.parametrize("words,offset", [
    (2, Vec3(0, 0, 0)), (8, Vec3(-137, 35, -529)), (16, Vec3(7, 0, 11)),
])
def test_same_native_tile_decoder_and_isolated_feeds(words, offset):
    part = place_stack_bank(words=words).translated(offset)
    assert part.origin == Vec3(offset.x, -60 + offset.y, offset.z)
    assert part.surface_y == -61 and part.maximum_y == 287
    assert part.top == "shama_stack_bank"
    assert {k: len(v) for k, v in part.input_ports.items()} == {
        "write_commit": 1, "write_data": 32, "row_address": words.bit_length() - 1,
    }
    assert {k: len(v) for k, v in part.output_ports.items()} == {"selected_word": 32}
    sections = tuple(_memory_sections(name="reference", origin=part.base,
                                      fabric=part.fabric, initial=None))
    assert len(sections) == 1 and sections[0].metadata["bytes"] == words * 4
    expected = states_of(chain(sections[0].factory(),
                               iter_memory_backbone(part.base, fabric=part.fabric)))
    blocks = list(part.iter_placements())
    actual = states_of(blocks)
    pins, = fabric_tile_ports(part.base, part.fabric)
    assert not pins.row_select
    assert part.input_ports == {"row_address": pins.row_address, "write_data": pins.write_data,
                                "write_commit": (pins.write_enable,)}
    assert part.output_ports == {"selected_word": pins.selected_word}
    for supply, target in ((pins.bank_select[0].offset(dz=-1), pins.bank_select[0]),
                           (pins.read_enable.offset(dx=-1), pins.read_enable)):
        assert supply not in expected and expected[target] == DUST
        expected[supply] = REDSTONE_BLOCK
        adjacent = {supply.offset(*d) for d in ((1, 0, 0), (-1, 0, 0), (0, 1, 0),
                                                (0, -1, 0), (0, 0, -1), (0, 0, 1))}
        assert adjacent & actual.keys() == {target}
    assert expected == actual
    for axis in "xyz":
        coordinates = [getattr(p, axis) for p in actual]
        assert min(coordinates) == getattr(part.bounds.min, axis)
        assert max(coordinates) == getattr(part.bounds.max, axis)
    counts = Counter(actual.values())
    assert counts[repeater("east", locked=True)] == counts[comparator("east")] == words * 32
    assert counts[REDSTONE_BLOCK] == 2
    report = physical_netlist_resource_lower_bound(part)
    assert report["storage_bytes"] == words * 4
    assert report["emitted_placements"] == len(blocks)
    assert report["literal_blocks"] == part.circuit_blocks == len(actual)
    assert report["cell_types"]["LOCKED_REPEATER_BIT"] == words * 32
    assert report["cell_types"]["AND"] == len(part.cell_types) == 2 * words + 2
    assert report["timing"]["local_phase_redstone_ticks"] == STACK_PHASE_TICKS >= 454
    assert report["timing"]["native_runtime_verified"] is False
    assert _logic_region("u_cpu", part).palette == "cpu"
    projected, literal = ChunkFootprint(), ChunkFootprint()
    part.add_footprint(projected)
    for point in actual:
        literal.point(point.x, point.z)
    assert projected.regions == literal.regions


def test_joint_escapes_on_two_rigid_tiers():
    lower = place_stack_bank(words=8, surface_y=63)
    upper = lower.translated(Vec3(0, lower.bounds.size.y + 4, 0))
    assert not upper.bounds.intersects(lower.bounds)
    contract = merge_interfaces(lower.routing_interfaces(), upper.routing_interfaces())
    assert contract.minimum_y == 64
    assert len(contract.access) == 2 * (3 + 32 + 1 + 32)
    actual = states_of(chain(lower.iter_placements(), upper.iter_placements()))
    assert all(actual[b.pos] == b.block for b in contract.obstacles)
    assert all(actual[p] == DUST and actual[p.offset(dy=-1)] == SUPPORT for p in contract.access)
    escapes = _plan_escapes(contract.access, upper.bounds.max.y + 14, **vars(contract))
    assert escapes.keys() == contract.access.keys()
    for bank in (lower, upper):
        for pins in bank.input_ports.values():
            for pin in pins:
                assert contract.access[pin] == ("north",)
                assert escapes[pin].escape_z < contract.endpoint_bounds[pin].min.z
        for pin in bank.output_ports["selected_word"]:
            assert contract.access[pin] == ("south",)
            assert escapes[pin].escape_z > bank.bounds.max.z


def test_small_mapped_shell_routes_every_stack_pin(tmp_path):
    part = place_stack_bank(words=8)
    ports = {}
    next_bit = 2
    for direction, groups in (("input", part.input_ports), ("output", part.output_ports)):
        for name, pins in groups.items():
            ports[name] = {"direction": direction, "bits": list(range(next_bit, next_bit + len(pins)))}
            next_bit += len(pins)
    cell = {"type": part.top, "connections": {k: v["bits"] for k, v in ports.items()}}
    path = tmp_path / "shell.json"
    path.write_text(json.dumps({"modules": {"stack_test": {"ports": ports, "cells": {"stack": cell}}}}))
    branch = part.bounds.max.y + 14
    logic = prepare_bounded_logic(path, shell_top="stack_test", partitions={"stack": part},
                                  shell_origin=Vec3(-320, -60, 0), branch_y=branch,
                                  trunk_y=branch + 4, compact_routes=True)
    assert len(logic.shell.physical.nets) == 68
    bank = states_of(part.iter_placements())
    shell = states_of(logic.shell.iter_placements())
    terminals = set(part.routing_interfaces().access)
    shared = terminals | {point.offset(dy=-1) for point in terminals}
    assert bank.keys() & shell.keys() == shared
    assert all(bank[p] == shell[p] for p in shared)
    assert min(p.y for p in shell) > part.surface_y
    for p, state in shell.items():
        if "up" in dict(state.properties).values():
            assert p.offset(dy=1) not in bank and p.offset(dy=1) not in shell


@pytest.mark.parametrize("depth", (0, 1, 3, 257, 512, True, 8.0))
def test_no_partial_or_aliased_depths(depth):
    with pytest.raises(ValueError, match="power of two"):
        place_stack_bank(words=depth)


def test_grass_roof_and_border_remain_protected_after_translation():
    part = place_stack_bank(words=8, maximum_y=-32)
    for dy in (-1, 1):
        with pytest.raises(ValueError, match="above-grass"):
            part.translated(Vec3(0, dy, 0))
    with pytest.raises(WorldWriteError, match="border"):
        part.translated(Vec3(29_999_983, 0, 0))


def _stack_group(words,side):
    from shamaos.shell_placement import layer_components
    proto = place_stack_bank(words=words)
    row = {f"bank{i}": proto.translated(Vec3(side*(340+289*i),0,-proto.bounds.max.z)) for i in range(4)}
    limits = dict(shell_origin=Vec3(0,-60,0), native_width=44, minimum_y=-60, roof=287)
    return row, layer_components(row,**limits), layer_components(row,stagger_banks=True,**limits)


@pytest.mark.parametrize("side",[-1,1])
def test_four_actual_256_by_32_planes_and_their_decoders_stagger(side):
    from itertools import combinations
    from shamaos.model import BuildPlan
    from shamaos.generator import bind_component_bounds
    from types import SimpleNamespace
    row,regular,staggered = _stack_group(256,side)

    def count(placements):
        mask = ChunkFootprint()
        for bank in placements.values():
            mask.add_component(bank)
        return mask.report()

    a,b = count(regular),count(staggered)
    assert b["occupied_horizontal_chunks"] < a["occupied_horizontal_chunks"]*0.65
    assert b["chunk_width"] < a["chunk_width"] and b["chunk_depth"] == a["chunk_depth"]
    assert sum(bank.fabric.total_bytes for bank in staggered.values()) == 4096
    assert sorted(p.bounds.min.y for p in staggered.values()) == [-60,-44,-28,-12]
    assert all(a.bounds.intersects(b.bounds) and a.isolated_from(b)
               for a,b in combinations(staggered.values(),2))
    plan = BuildPlan()
    bind_component_bounds(plan,SimpleNamespace(partitions=tuple(staggered.items())))
    assert len(plan.components)==4
    assert all(len(c.collision_boxes)==3 for c in plan.components)
    for name,bank in staggered.items():
        assert bank.bounds.size == row[name].bounds.size
        assert len(bank.routing_interfaces().access)==73
        assert (bank.base.x-row[name].base.x)%16 == 0
    first, second, *_ = sorted(staggered.values(),key=lambda part:part.base.y)
    assert not first.isolated_from(second.translated(Vec3(first.base.x-second.base.x,0,0)))


def test_staggered_private_memory_isolated_blocks_and_access():
    from itertools import combinations
    _,_,stacked = _stack_group(8,1)
    owners = {}
    for name,bank in stacked.items():
        for point in states_of(bank.iter_placements()):
            assert point not in owners
            owners[point] = name
            assert any(all(getattr(box.min,c)<=getattr(point,c)<=getattr(box.max,c) for c in "xyz")
                       for box in bank.collision_boxes)
    assert all(p.isolated_from(q) for p,q in combinations(stacked.values(),2))
    contract = merge_interfaces(*(part.routing_interfaces() for part in stacked.values()))
    paths = _plan_escapes(contract.access,51,contract.obstacles,access=contract.access,
        minimum_y=contract.minimum_y,endpoint_bounds=contract.endpoint_bounds,
        obstacle_bounds=contract.obstacle_bounds,north_lane_limit=len(contract.access))
    assert len(set(e.branch_x for e in paths.values()))==len(paths)==272
