"""Build and execute the production STEP controller with the measured startup island."""
import argparse
from bisect import bisect_right
import gzip
import hashlib
import json
from pathlib import Path
import shutil
import subprocess

from shamaos.bounded_system import place_startup_control, place_step_control
from shamaos.hardware.logic import template_for
from shamaos.hardware.memory import SUPPORT, repeater
from shamaos.hardware.partition_planner import load_mapped_module
from shamaos.hardware.pulse import rotate_block
from shamaos.hardware.routing import _wire_for_point
from shamaos.mchprs_import import export_world
from shamaos.model import Placement, Vec3
from shamaos.synthesis import synthesize_json
from shamaos.worldio import NativeWorldWriter

ROOT = Path(__file__).resolve().parents[2]
RUNNER_SHA256 = "c8032089622501cb57f9edbb0ea7e3be24e3a23fd0b2b80653b0ed4f07045610"
DIVIDER_STARTS = (24900, 28900, 36000, 40500, 45800, 50300,
                  65400, 69800, 75000, 79400, 85000, 89400)
ADMITTED = (0, 2, 3, 4, 7, 8, 10)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def approach(start, level, dz, crossing):
    points = [start]
    while points[-1].z != crossing:
        # Leave isolated horizontal repeater sites along each rising approach.
        i = len(points)
        rise = points[-1].y < level and i > 4 and i % 8 in (1, 2, 3, 4)
        points.append(points[-1].offset(dy=int(rise), dz=dz))
    assert points[-1].y == level
    return points


def connect(points):
    straight = {i for i in range(1, len(points) - 1)
                if points[i - 1].y == points[i].y == points[i + 1].y and
                (points[i - 1].x == points[i].x == points[i + 1].x or
                 points[i - 1].z == points[i].z == points[i + 1].z)}
    refresh = [1]
    assert 1 in straight and len(points) - 2 in straight
    while len(points) - 1 - refresh[-1] > 12:
        refresh.append(max(i for i in straight if refresh[-1] < i <= refresh[-1] + 12))
    repeaters = {*refresh, len(points) - 2}
    for i, p in enumerate(points[1:-1], 1):
        if i in repeaters:
            q = points[i + 1]
            direction = {(1, 0): "east", (-1, 0): "west", (0, 1): "south", (0, -1): "north"}
            state = repeater(direction[q.x - p.x, q.z - p.z])
        else:
            state = _wire_for_point(points, i)
        yield Placement(p.offset(dy=-1), SUPPORT, "step-link")
        yield Placement(p, state, "step-link")


def build(directory):
    step_top = "shama_step_control"
    mapped = directory / "step.json"
    synthesize_json([ROOT / "rtl/shama_soc.sv"], top=step_top, output_json=mapped, repo_root=ROOT)
    startup_map = directory / "startup.json"
    synthesize_json([ROOT / "rtl/shama_startup_control.sv"], top="shama_startup_control",
                    output_json=startup_map, repo_root=ROOT)
    startup = place_startup_control(startup_map, surface_y=-61, maximum_y=285)
    step = place_step_control(mapped, surface_y=-61, maximum_y=285)
    step_pins = {name: p for name, (p,) in (step.input_ports | step.output_ports).items()}
    start_pins = {name: p for name, (p,) in (startup.input_ports | startup.output_ports).items()}
    crossing = max(p.z for p in step_pins.values()) + 140
    start_z = crossing + 140 + start_pins["rst"].z

    def turn(point):
        return Vec3(600 - point.x, point.y, start_z - point.z)

    start_pins = {name: turn(p) for name, p in start_pins.items()}
    with NativeWorldWriter(directory / "world", surface_y=-61, spawn_platform=False) as writer:
        writer.set_blocks(step.iter_placements())
        writer.set_blocks(Placement(turn(b.pos), rotate_block(b.block, 2), b.component)
                          for b in startup.iter_placements())
        # Fan out the common power and divider from the actual driven input.
        # The other three routes link a real output to the receiving component.
        for index, name in enumerate(("power_switch", "divider_high", "core_gate", "rst", "core_clk")):
            a = step_pins[name]
            if name in ("power_switch", "divider_high"):
                a = a.offset(dz=1)
            level = -59 + index * 4
            left = approach(a, level, 1, crossing)
            right = approach(start_pins[name], level, -1, crossing)
            assert left[-1].x < right[-1].x
            bridge = [Vec3(x, level, crossing) for x in range(left[-1].x + 1, right[-1].x)]
            points = left + bridge + right[::-1]
            writer.set_blocks(connect(points[::-1] if name in ("rst", "core_clk") else points))
        geometry = writer.validate()
        assert geometry["status"] == "passed"
    exported = export_world(directory / "world", directory / "world.jsonl")
    inputs = {k: step_pins[k] for k in ("power_switch", "divider_high", "pause_switch", "step_button")}
    inputs.update({k: start_pins[k].offset(dz=-2) for k in ("clk", "reset_button", "shutdown_ready")})
    outputs = dict(step_pins)
    outputs.update({"startup_" + k: p for k, p in start_pins.items()})
    module, _ = load_mapped_module(mapped, step_top)
    for role in ("request_ticket", "delivered_ticket"):
        bit = module["netnames"][role]["bits"]
        name, = (n for n, c in module["cells"].items() if c["type"] == "DFF" and c["connections"]["Q"] == bit)
        for pin, offset in template_for("DFF").pins.items():
            outputs[role + "_" + pin] = step.cell_origins[name].offset(offset.x, offset.y, offset.z)
    def coordinates(points):
        return {name: [p.x, p.y, p.z] for name, p in points.items()}
    return coordinates(inputs), coordinates(outputs), {
        "native_geometry": geometry, "step_cells": step.graph.cell_count,
        "startup_cells": len(startup.cell_types), "world_sha256": exported["stream_sha256"],
        "step_geometry_sha256": step.native_geometry_fingerprint(),
        "startup_geometry_sha256": startup.native_geometry_fingerprint(),
        "step_mapping_sha256": digest(mapped), "startup_mapping_sha256": digest(startup_map),
    }


def make_scenario(inputs, outputs):
    events = {}
    def at(tick, **values):
        events.setdefault(tick, {}).update(values)

    at(0, pause_switch=True, power_switch=True)
    for tick in range(2030, 93000, 70):
        if 18000 <= tick < 24000:
            continue
        at(tick, clk=True)
        at(tick + 35, clk=False)
    # The second press occurs during a denied high phase. The third occurs
    # during a delivered high phase. The fourth outlasts a complete pulse.
    for tick, width in ((14017, 119), (29500, 119), (36900, 119), (44100, 4700),
                        (56000, 119), (62000, 119), (73000, 119), (83500, 119)):
        at(tick, step_button=True)
        at(tick + width, step_button=False)
    for tick in DIVIDER_STARTS:
        at(tick, divider_high=True)
        at(tick + 2100, divider_high=False)
    at(59000, reset_button=True)
    at(63000, reset_button=False)
    at(68000, pause_switch=False)
    at(72500, pause_switch=True)
    ordered = sorted(events)
    steps = [{"ticks": end - start, "drive": events[start]}
             for start, end in zip(ordered, ordered[1:] + [98000])]
    return {"inputs": inputs, "outputs": outputs, "initial_ticks": 0, "capture_trace": True, "steps": steps}


def edges(samples):
    return [i for i in range(1, len(samples)) if samples[i] != samples[i - 1]]


def qualify_ticket_transport(*, source_clock, source_data, source_q,
                             remote_clock, remote_data, remote_q):
    """Check complete C/D transport and each native DFF's pre-edge ticket.

    This does not qualify setup/hold, the return route, or unrelated storage.
    Both clocks and both data polarities must actually be exercised before
    pairing edges, so missing or empty traces cannot qualify by truncation.
    """
    traces = (source_clock, source_data, source_q, remote_clock, remote_data, remote_q)
    if (not source_clock or any(len(values) != len(source_clock) for values in traces)
            or any(type(value) is not bool for values in traces for value in values)):
        raise ValueError("ticket transport requires complete equally sized boolean traces")
    if source_clock[0] or remote_clock[0]:
        raise ValueError("ticket transport requires an observed initial low clock phase")
    delays, counts = [], []
    for name, source, receiver in (("C", source_clock, remote_clock),
                                   ("D", source_data, remote_data)):
        issued, received = edges(source), edges(receiver)
        if len(issued) < 4 or len(issued) != len(received):
            raise ValueError(f"ticket transport {name} needs matching non-vacuous edge counts")
        if ({source[t] for t in issued} != {False, True}
                or any(source[a] != receiver[b] for a, b in zip(issued, received))):
            raise ValueError(f"ticket transport {name} changed edge polarity")
        measured = {b - a for a, b in zip(issued, received)}
        if len(measured) != 1 or min(measured) <= 0:
            raise ValueError(f"ticket transport {name} needs one positive delay for every edge")
        delay = min(measured)
        if source[:-delay] != receiver[delay:]:
            raise ValueError(f"ticket transport {name} changed the complete source waveform")
        delays.append(delay)
        counts.append(len(issued))
    if delays[0] != delays[1]:
        raise ValueError("ticket transport C and D delays differ")

    issued = [t for t in edges(source_clock) if source_clock[t]]
    received = [t for t in edges(remote_clock) if remote_clock[t]]
    if not issued or len(issued) != len(received):
        raise ValueError("ticket transport needs every issued rising edge at the receiver")
    tickets = []
    for a, b in zip(issued, received):
        ticket = source_data[a]
        if (a + 7 >= len(source_q) or b + 7 >= len(remote_q)
                or source_q[a + 7] != ticket or remote_data[b] != ticket
                or remote_q[b + 7] != ticket):
            raise ValueError(f"ticket transport changed issued edge identity at {a}/{b}")
        tickets.append(ticket)
    return {"delay_rt": delays[0], "clock_edges": counts[0], "data_edges": counts[1],
            "issued_edges": len(issued), "tickets": tickets}


def check(trace):
    assert trace["ticks"] == 98000 and trace["pending_ticks_after_scenario"] == 0
    signals = trace["traces"]
    clock = signals["startup_core_clk"]
    transitions = edges(clock)
    assert not clock[0] and not clock[-1] and len(transitions) % 2 == 0
    pulses = list(zip(transitions[::2], transitions[1::2]))
    startup_reset = signals["startup_rst"]
    divided = [(a, b) for a, b in pulses if not startup_reset[a]]
    assert len(divided) == len(ADMITTED)
    for (a, b), index in zip(divided, ADMITTED):
        assert DIVIDER_STARTS[index] < a < DIVIDER_STARTS[index] + 2100
        assert b - a == 2100
    reset_pulses = [(a, b) for a, b in pulses if startup_reset[a]]
    assert reset_pulses and all(b - a == 35 for a, b in reset_pulses)
    assert any(59000 < a < 64000 for a, b in reset_pulses)
    assert len(edges(signals["request_ticket_Q"])) == 7
    assert len(edges(signals["delivered_ticket_Q"])) == 7
    assert not any(18000 < t < 24000 for t in edges(signals["delivered_ticket_Q"]))
    apertures = {}
    for role in ("request_ticket", "delivered_ticket"):
        data, clk, out = (signals[role + "_" + pin] for pin in "DCQ")
        clocks = [t for t in edges(clk) if clk[t]]
        changes = edges(data)
        setup, hold = [], []
        for t in clocks:
            i = bisect_right(changes, t)
            setup.append(t - (changes[i - 1] if i else 0))
            hold.append((changes[i] if i < len(changes) else len(data)) - t)
            assert out[t + 7] == data[t]
        predicted_changes = []
        previous = out[0]
        for t in clocks:
            if data[t] != previous:
                predicted_changes.append(t + 7)
                previous = data[t]
        assert edges(out) == predicted_changes
        assert min(setup) >= 8 and min(hold) >= 2
        apertures[role] = {"edges": len(clocks), "minimum_setup_rt": min(setup), "minimum_hold_rt": min(hold)}
    receiving_edges = edges(signals["delivered_ticket_C"])
    assert len(receiving_edges) == len(transitions)
    return_delays = {b - a for a, b in zip(transitions, receiving_edges)}
    assert len(return_delays) == 1 and min(return_delays) > 0
    return {"normal_pulses": divided, "raw_reset_pulses": len(reset_pulses), "apertures": apertures,
            "core_output_to_receipt_clock_rt": min(return_delays),
            "pending_ticks_at_end": 0, "complete_machine_runtime_verified": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--runner", type=Path, required=True)
    args = parser.parse_args()
    if digest(args.runner) != RUNNER_SHA256:
        raise ValueError("unexpected terrain runner")
    args.output.mkdir(parents=True, exist_ok=False)
    inputs, outputs, receipt = build(args.output)
    scenario = args.output / "scenario.json"
    scenario.write_text(json.dumps(make_scenario(inputs, outputs)))
    raw = args.output / "trace.json.gz"
    with gzip.open(raw, "wb", compresslevel=1) as dest, subprocess.Popen(
        [str(args.runner.resolve()), str(args.output / "world.jsonl"), str(scenario), "2500"],
        stdout=subprocess.PIPE,
    ) as proc:
        shutil.copyfileobj(proc.stdout, dest)
        if proc.wait():
            raise RuntimeError(f"terrain runner failed ({proc.returncode})")
    with gzip.open(raw, "rb") as source:
        trace = json.load(source)
    assert digest(scenario) == trace["scenario_sha256"]
    assert receipt["world_sha256"] == trace["imported_stream_sha256"]
    receipt.update(check(trace))
    receipt.update(scenario_sha256=digest(scenario), runner_sha256=RUNNER_SHA256)
    (args.output / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
    print(json.dumps(receipt, indent=2))


if __name__ == "__main__":
    main()
