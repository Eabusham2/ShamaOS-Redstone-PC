"""Generated geometry, mapped roles and exact timing of the three control shelves."""

from dataclasses import replace
import os
from pathlib import Path

import pytest

from shamaos.hardware import plate_clock
from shamaos.hardware.clock_binding import bind_row, verify_phases
from shamaos.hardware.clock_control import check_clock_rate, CHILD_TOPS
from shamaos.hardware.counter_publication import publication
from shamaos.hardware.clock_shelves import SHELVES, unit
from shamaos.hardware.memory import DUST, SUPPORT
from shamaos.hardware.partition_planner import load_mapped_module
from shamaos.hardware.shell_clock import _check_step_source
from shamaos.model import Vec3
from shamaos.placement_footprint import ChunkFootprint
from shamaos.system_build import clock_control_artifacts
from tools.check_plate_clock import compare
from test_narrow_counter import mapped as mapped


@pytest.fixture(scope="module")
def control(mapped):
    return plate_clock.place_plate_clock(mapped, clock_control_artifacts(mapped))


def test_assembled_geometry_and_real_terminals(control):
    assert control.bounds.size == Vec3(253, 310, 243)
    assert control.bounds.min.y == -60 and control.bounds.max.y == 249
    assert control.manifest()["control_rows"] == dict(
        gates=79, timed_paths=148, wire_positions=19735, longest_dust_run=14
    )
    assert control.native_cell_counts()["cell_types"]["DFF"] == 203
    contract = control.routing_interfaces()
    seen = {}
    for op in control.iter_placements():
        assert op.pos not in seen
        seen[op.pos] = op.block
        p = op.pos
        assert any(
            b.min.x <= p.x <= b.max.x and b.min.y <= p.y <= b.max.y and b.min.z <= p.z <= b.max.z
            for b in control.collision_boxes
        )
    assert len(seen) == 234281 == control.manifest()["literal_blocks"]
    assert len(contract.access) == len(contract.endpoint_bounds) == 78
    for point, face in contract.access.items():
        assert face == ("south",) and seen[point] == DUST and seen[point.offset(dy=-1)] == SUPPORT
        assert point.offset(dz=1) not in seen
        assert point.z == contract.endpoint_bounds[point].max.z
    for delta in (Vec3(0, 0, 0), Vec3(-767, 0, -1394)):
        moved = control.translated(delta)
        fp = ChunkFootprint()
        fp.add_component(moved)
        literal = {((p.x + delta.x) // 16, (p.z + delta.z) // 16) for p in seen}
        assert len(literal) == fp.report()["occupied_horizontal_chunks"]
        assert moved.output_ports["time_counter"] == moved.counter.output_ports["value"]
    assert control.resource_counts()["routing"]["minimum_emitted_route_placements"] > 0


def test_emitted_diode_directions_and_gate_phases():
    board = unit()
    assert board.check() == (19735, 14)
    assert verify_phases(board) == 148
    # A changed route cannot qualify by modifying the planned delay alone.
    driver = next(key for key in board.proof if key.endswith("/c14.Y"))
    point = next(iter(board.proof[driver]))
    board.proof[driver][point] += 1
    with pytest.raises(ValueError, match="phase"):
        verify_phases(board)
    with pytest.raises(ValueError):
        board.check()
    board = unit()
    where = next(
        p for p, b in board.blocks.items() if p not in board.native and b.name == "minecraft:repeater"
    )
    board.blocks[where] = DUST
    with pytest.raises(ValueError):
        board.check()


def test_no_external_repeater_locks(control):
    # Every lateral locking input on the emitted wires must belong to
    # an actual gate, never an adjacent delay line or timer connection.
    directions = {"north": (0, -1), "south": (0, 1), "east": (1, 0), "west": (-1, 0)}
    locked = set()
    diodes = {
        op.pos: op.block
        for op in control.iter_placements()
        if op.block.name in ("minecraft:repeater", "minecraft:comparator")
    }
    cells = control._native_cell_inventory()[0]
    for p, b in diodes.items():
        dx, dz = directions[dict(b.properties)["facing"]]
        end = p.offset(-dx, 0, -dz)
        if end not in diodes:
            continue
        a, b = directions[dict(diodes[end].properties)["facing"]]
        if a * dx + b * dz:
            continue
        assert p in cells and end in cells
        locked.add((p, end))
    assert len(locked) >= 388


@pytest.mark.parametrize("name", list(SHELVES))
def test_driver_and_gate_identity_on_fresh_map(mapped, name):
    m, _ = load_mapped_module(clock_control_artifacts(mapped)[name], CHILD_TOPS[name])
    assert len(bind_row(name, m)) == len(m["cells"])
    # Equivalent internal names are accepted. Swapping public inputs is not.
    m["cells"] = {f"gate{i}": v for i, v in enumerate(m["cells"].values())}
    assert len(bind_row(name, m)) == len(m["cells"])
    i, j, *_ = [p for p in m["ports"].values() if p["direction"] == "input"]
    i["bits"], j["bits"] = j["bits"], i["bits"]
    with pytest.raises(ValueError):
        bind_row(name, m)


def test_guard_rejects_changed_source_or_displaced_counter(control, mapped, tmp_path):
    assert check_clock_rate(control, 56)["startup_sha256"] == plate_clock.PLATE_SHA
    assert publication(control)["latency_ticks"] == 3729
    assert publication(control)["skew_ticks"] == 0
    with pytest.raises(ValueError):
        check_clock_rate(control, 58)
    with pytest.raises(ValueError):
        replace(control, maximum_y=248).audit()
    detached = replace(control, counter=control.counter.translated(Vec3(0, 0, 1)))
    with pytest.raises(ValueError):
        publication(detached)
    with pytest.raises(ValueError):
        _check_step_source(detached)
    children = clock_control_artifacts(mapped)
    path = tmp_path / "step.json"
    path.write_bytes(children["u_step"].read_bytes())
    children["u_step"] = path
    copied = plate_clock.place_plate_clock(mapped, children)
    path.write_bytes(path.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="source changed"):
        copied.audit()


def test_native_controller_when_requested(mapped):
    runner = os.environ.get("SHAMA_FULL_CONTROLLER_RUNNER")
    if not runner:
        pytest.skip("optional complete controller replay")
    proof = compare(mapped, Path(runner), 1000, 94)
    assert proof["settled"] and proof["blocks"] == 234281
    assert proof["publication"]["words"] == 860 and proof["publication"]["bits"] == 64
    assert not proof["complete_machine_runtime_verified"] and not proof["world_generated"]
