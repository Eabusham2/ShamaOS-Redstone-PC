"""Interleaved pulses on the stacked control rows and the 64-bit time bus."""

from dataclasses import replace
from itertools import groupby

import pytest
from shamaos.clock_profile import _selector_floor
from shamaos.hardware import clock, clock_control, raw_counter
from shamaos.hardware.clock_binding import ADMITTED_TICKS, verify_phases
from shamaos.hardware.clock_shelves import unit
from shamaos.hardware.memory import repeater
from shamaos.hardware.plate_clock import PLATE_42_SHA, place_plate_clock
from shamaos.model import Vec3
from shamaos.system_build import clock_control_artifacts
from test_mchprs_runtime import run_case
from test_narrow_counter import mapped as mapped
from tools.check_clock_sweep import scenario


def test_new_rate_uses_the_same_physical_ring():
    o = Vec3(64, 32, 96)
    normal, fast = (tuple(clock.iter_clock(o, raw_period_ticks=n)) for n in (56, 42))
    assert all(a.pos == b.pos for a, b in zip(normal, fast, strict=True))
    assert {b.pos: b.block for a, b in zip(normal, fast, strict=True) if a != b} == {
        o.offset(32, 1, 1): repeater("south", delay=2),
        o.offset(32, 1, 3): repeater("south", delay=1),
        o.offset(32, 1, 5): repeater("south", delay=1),
    }
    for invalid in (40, 41, 42.0, 43, True):
        with pytest.raises(ValueError):
            list(clock.iter_clock(o, raw_period_ticks=invalid))


def test_only_phase_matched_controller_can_use_shorter_pulses(mapped):
    children = clock_control_artifacts(mapped)
    old = place_plate_clock(mapped, children)
    fast = place_plate_clock(mapped, children, raw_period_ticks=42)
    assert old.bounds == fast.bounds
    assert old.input_ports == fast.input_ports and old.output_ports == fast.output_ports
    assert old.cell_types == fast.cell_types
    assert len(fast.output_ports["time_counter"]) == 64
    assert old.counter.layout == fast.counter.layout
    report = fast.counter.publication()
    assert (report["minimum_setup"], report["minimum_hold"]) == (8, 7)
    assert report["latency_ticks"] == 3729 and report["skew_ticks"] == 0
    assert report["raw_period_ticks"] == 42
    assert ADMITTED_TICKS == 877
    assert _selector_floor(fast) == 2 * (ADMITTED_TICKS + 2100 + 12)
    assert clock_control.check_clock_rate(fast, 42)["startup_sha256"] == PLATE_42_SHA
    for controller, rate in ((old, 42), (fast, 56)):
        with pytest.raises(ValueError):
            clock_control.check_clock_rate(controller, rate)
    with pytest.raises(ValueError):
        replace(fast.counter, raw_period_ticks=40).audit()
    with pytest.raises(ValueError):
        clock_control.place_clock_control(mapped, children, tall_clock=True, raw_period_ticks=42)
    with pytest.raises(ValueError):
        raw_counter.RawCounterPartition.from_mapped(
            children["u_raw_counter"],
            origin=Vec3(0, -60, 0),
            surface_y=-61,
            maximum_y=285,
            folded=True,
            compact_clock=True,
            tall_clock=True,
            raw_period_ticks=42,
        )


def test_timing_table_cannot_be_reused_across_the_two_periods():
    a, b = unit(56), unit(42)
    assert a.contacts == b.contacts and a.templates == b.templates
    assert verify_phases(b, 42) == verify_phases(a, 56) == 148
    with pytest.raises(ValueError, match="phase"):
        verify_phases(a, 42)
    with pytest.raises(ValueError, match="phase"):
        verify_phases(b, 56)


def test_all_start_and_stop_phases_on_the_generated_ring():
    o = Vec3(64, 32, 96)
    ports = clock.clock_ports(o)
    blocks = list(clock.iter_clock(o, raw_period_ticks=42))
    for phase in range(42):
        lead = 480 + phase
        report = run_case(
            blocks,
            {"enable": ports.enable, "hold": ports.hold},
            {"clock": ports.clock},
            [
                dict(ticks=lead, expect={"clock": False}, continuous=True),
                dict(ticks=lead, drive={"enable": True}),
                dict(ticks=84, drive={"hold": True}),
                dict(ticks=210, drive={"enable": False}),
                dict(ticks=450, drive={"hold": False}, expect={"clock": False}),
                dict(ticks=42, expect={"clock": False}, continuous=True),
            ],
            capture_trace=True,
            initial_ticks=0,
        )
        trace = report["traces"]["clock"]
        assert not report["has_pending_ticks_after_scenario"]
        assert trace.index(True) + 1 - lead == 129
        assert sum(trace[2 * lead + 84 : 2 * lead + 294]) == 105
        groups = [(k, len(list(g))) for k, g in groupby(trace)]
        assert not groups[0][0] and not groups[-1][0]
        assert all(length == 21 for _, length in groups[1:-1])


def test_reset_sweep_drives_both_widths_at_all_relative_phases():
    for width in (94, 119):
        steps, starts = scenario(987, width, range(42))
        assert [(t - 987) % 42 for t in starts] == list(range(42))
        elapsed = 0
        pulses = []
        for step in steps:
            if "reset_button" in step["drive"]:
                pulses.append((elapsed, step["drive"]["reset_button"]))
            elapsed += step["ticks"]
        assert pulses == [(t + d, v) for t in starts for d, v in ((0, True), (width, False))]
