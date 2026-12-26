"""Trace small literal pulse layouts and check the long-line analytical inventory."""
from collections import Counter, defaultdict
from graphlib import TopologicalSorter

import pytest

from shamaos.hardware import input_pulse_bank as pulse
from shamaos.hardware.external_router import ExternalNet, _plan_escapes
from shamaos.hardware.fabric_routes import plan_fabric_routes
from shamaos.hardware.memory import DUST, SUPPORT
from shamaos.hardware.pulse import iter_pulse_stretcher, pulse_ports
from shamaos.model import Vec3
from shamaos.placement_footprint import ChunkFootprint
from shamaos.resource_accounting import physical_netlist_resource_lower_bound
from shamaos.worldio import WorldWriteError


DIRECTIONS = {"west": (-1, 0), "east": (1, 0), "north": (0, -1), "south": (0, 1)}


def pulse_interval(states, source, sink, width):
    """Collapse connected dust, then propagate intervals through directed diodes.

    This only checks the acyclic static pulse paths, not Java tick scheduling.
    No formula for the number of taps, rows, or bridge delays is used here.
    """
    dust = {p for p, s in states.items() if s.name == "minecraft:redstone_wire"}
    diodes = {p: dict(s.properties) for p, s in states.items() if s.name == "minecraft:repeater"}
    assert len(states) == 2 * (len(dust) + len(diodes))
    assert all(states[p.offset(dy=-1)] == SUPPORT for p in dust | diodes.keys())
    clusters = {}
    for start in dust:
        if start in clusters:
            continue
        pending = [start]
        clusters[start] = start
        while pending:
            p = pending.pop()
            for face, (dx, dz) in DIRECTIONS.items():
                for dy in (-1, 0, 1):
                    q = p.offset(dx, dy, dz)
                    if q not in dust:
                        continue
                    if dy == 1:
                        assert dict(states[p].properties)[face] == "up"
                        assert p.offset(dy=1) not in states
                    if q not in clusters:
                        clusters[q] = start
                        pending.append(q)
    # Even a single powered tap must reach every diode on its dust segment.
    # Each connected group contains fewer dust blocks than the power limit.
    assert max(Counter(clusters.values()).values()) <= 15
    incoming = defaultdict(list)
    order = TopologicalSorter()
    for p, props in diodes.items():
        dx, dz = DIRECTIONS[props["facing"]]
        before = clusters[p.offset(dx=dx, dz=dz)]
        after = clusters[p.offset(dx=-dx, dz=-dz)]
        incoming[after].append((before, int(props["delay"])))
        order.add(after, before)
    assert set(clusters.values()) == {clusters[source]} | incoming.keys()
    intervals = {clusters[source]: (0, width)}
    for node in order.static_order():
        if node == clusters[source]:
            assert not incoming[node]
            continue
        arrivals = sorted((intervals[a][0] + t, intervals[a][1] + t) for a, t in incoming[node])
        first, last = arrivals[0]
        for rising, falling in arrivals[1:]:
            assert rising < last, "pulse had a gap between delayed copies"
            last = max(last, falling)
        intervals[node] = first, last
    return intervals[clusters[sink]]


def test_interval_tracer_matches_existing_twenty_tap_button_fixture():
    origin = Vec3(0, 0, 0)
    states = {p.pos: p.block for p in iter_pulse_stretcher(origin, taps=20, quarter_turns=3)}
    start, end = pulse_ports(origin, quarter_turns=3)
    rising, falling = pulse_interval(states, start, end, 10)
    assert rising == 2 and falling - rising == 94


@pytest.mark.parametrize("roof,folds", [(45, (1, 1)), (161, (2, 4)), (287, (3, 6))])
def test_native_blocks_bounds_projection_and_continuous_pulses(roof, folds):
    bank = pulse.place_input_pulse_bank(period_ticks=140, maximum_y=roof)
    bank = bank.translated(Vec3(-63, 0, 15))
    assert (bank.sample_lines, bank.reset_lines) == folds
    assert bank.top == "shama_input_pulse_bank"
    assert {k: len(v) for k, v in bank.input_ports.items()} == {"sample": 26, "rst": 1}
    assert {k: len(v) for k, v in bank.output_ports.items()} == {"held": 26, "held_reset": 1}
    blocks = list(bank.iter_placements())
    states = {b.pos: b.block for b in blocks}
    assert len(states) == len(blocks) == bank.circuit_blocks
    for axis in "xyz":
        coordinates = [getattr(p, axis) for p in states]
        assert (min(coordinates), max(coordinates)) == (
            getattr(bank.bounds.min, axis), getattr(bank.bounds.max, axis))
    assert bank.bounds.min.y == bank.surface_y + 1
    assert bank.bounds.max.y <= roof
    report = physical_netlist_resource_lower_bound(bank)
    assert report["block_counts"] == Counter(b.block.name for b in blocks)
    assert report["timing"]["native_runtime_verified"] is False
    assert report["literal_unique_cell_blocks"] + report["routing"]["minimum_emitted_route_placements"] == len(states)
    exact, projected = ChunkFootprint(), ChunkFootprint()
    for p in states:
        exact.point(p.x, p.z)
    bank.add_footprint(projected)
    assert projected.regions == exact.regions
    assert bank.leading_ticks.keys() == bank.hold_ticks.keys() == {
        (name, index) for name, pins in bank.output_ports.items() for index in range(len(pins))}
    lanes = defaultdict(dict)
    for b in blocks:
        lanes[b.component][b.pos] = b.block
    assert len(lanes) == 27
    previous = None
    for name, output in bank.output_ports.items():
        source = bank.input_ports["rst" if name == "held_reset" else "sample"]
        for index, (a, y) in enumerate(zip(source, output, strict=True)):
            lane = lanes[f"{bank.top}:{name}[{index}]"]
            if previous is not None:
                assert min(p.y for p in lane) - previous >= 3
            previous = max(p.y for p in lane)
            assert states[a] == states[y] == DUST
            assert a.z == bank.bounds.max.z and y.z == bank.bounds.min.z
            assert (y.x, y.z) == (a.x + 2, a.z - 3)
            leading, falling = pulse_interval(lane, a, y, 35)
            assert leading == bank.leading_ticks[name, index]
            assert falling - 35 == bank.hold_ticks[name, index]
            assert falling - leading == report["timing"]["outputs"][name]["minimum_high_ticks"]
            assert falling - leading >= (2 if name == "held_reset" else 1) * 140 + 24


def test_all_access_faces_and_representative_routed_joins():
    bank = pulse.place_input_pulse_bank(period_ticks=140)
    contract = bank.routing_interfaces()
    states = {p.pos: p.block for p in bank.iter_placements()}
    assert all(states[p.pos] == p.block for p in contract.obstacles)
    escapes = _plan_escapes(contract.access, 300, **vars(contract))
    assert len(escapes) == 54
    for pin in escapes:
        assert contract.endpoint_bounds[pin] == bank.bounds
        if pin.z == bank.bounds.max.z:
            assert contract.access[pin] == ("south",) and escapes[pin].escape_z > pin.z
        else:
            assert contract.access[pin] == ("north",) and escapes[pin].escape_z < pin.z
    io = (bank.input_ports["sample"][0], bank.output_ports["held"][0],
          bank.input_ports["rst"][0], bank.output_ports["held_reset"][0])
    external = [Vec3(-160 - i * 16, 30, 80) for i in range(4)]
    nets = []
    for i, (outside, pin) in enumerate(zip(external, io, strict=True)):
        src, dst = (outside, pin) if i % 2 == 0 else (pin, outside)
        nets.append(ExternalNet(f"input{i}", src, (dst,)))
    routes = plan_fabric_routes(nets, branch_y=300, trunk_y=304, **vars(contract))
    touched = set()
    for p in routes.iter_placements():
        if p.pos in states:
            assert states[p.pos] == p.block
            touched.add(p.pos)
        assert p.pos.y > bank.surface_y
    assert touched == set(io) | {p.offset(dy=-1) for p in io}


def test_long_period_reports_and_footprint_never_emit_delay_lines(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("metadata requested a literal pulse line")
    monkeypatch.setattr(pulse, "iter_pulse_stretcher", unexpected)
    period = 70 * (1 << 10)
    bank = pulse.place_input_pulse_bank(period_ticks=period)
    report = bank.resource_counts()
    assert bank.bounds.size == Vec3(11976, 334, 4)
    assert report["literal_blocks"] == sum(report["block_counts"].values()) == 6032412
    assert bank.leading_ticks["held", 0] == 10 and bank.leading_ticks["held_reset", 0] == 22
    assert bank.hold_ticks["held", 25] >= period + 24
    assert bank.hold_ticks["held_reset", 0] >= 2 * period + 24
    footprint = ChunkFootprint()
    bank.add_footprint(footprint)
    assert footprint.report()["occupied_horizontal_chunks"] == 749
    assert len(bank.routing_interfaces().obstacles) == 108


def test_translation_preserves_grass_and_fixed_height_limits():
    bank = pulse.place_input_pulse_bank(period_ticks=280, surface_y=63)
    raised = bank.translated(Vec3(100, 2, -30))
    assert raised.surface_y == bank.surface_y
    assert raised.maximum_y == bank.maximum_y
    assert raised.input_ports["sample"][0] == bank.input_ports["sample"][0].offset(100, 2, -30)
    for dy in (-1, 3):
        with pytest.raises(ValueError, match="above-grass"):
            bank.translated(Vec3(0, dy, 0))
    with pytest.raises(WorldWriteError, match="border"):
        bank.translated(Vec3(-30000000, 0, 0))
    with pytest.raises(ValueError, match="27 isolated"):
        pulse.place_input_pulse_bank(period_ticks=70, surface_y=63, maximum_y=168)
    for invalid in (0, -1, False, 5.5):
        with pytest.raises(ValueError, match="positive integer"):
            pulse.place_input_pulse_bank(period_ticks=invalid)
