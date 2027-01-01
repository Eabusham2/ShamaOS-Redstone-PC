"""Exercise the complete stacked clock, including all 64 timer bits.

The raw input, manual switches, divider opportunities and remote STEP reply
are test drives. Startup, release, counter, timer publication, reset, speed
selector and STEP control use the unmodified production redstone. The
fixture never invokes the saved-world writer.
"""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from shamaos.hardware.clock import PROFILE_42, PROFILE_56
from shamaos.hardware.clock_control import check_clock_rate
from shamaos.hardware.plate_clock import place_plate_clock
from shamaos.hardware.binary_counter import PUBLICATION_TICKS, TICKET_TICKS, VALID_TICKS
from shamaos.system_build import clock_control_artifacts

from tools.check_clock_rate_58 import _changes, _check, _edge_count, _stimuli
from tools.check_counter_publication import stream_case, REVISION


def _xyz(p):
    return p.x, p.y, p.z


def _fixture(control, stream, lead, width, *, control_only=False):
    control.audit()
    palette = {}
    blocks = {}
    for op in control.iter_placements():
        if control_only and op.pos.y > control.counter.origin.y + 8:
            continue
        key = _xyz(op.pos)
        if key in blocks:
            raise ValueError("duplicate clock block")
        blocks[key] = palette.setdefault(op.block, len(palette))
    if not control_only and len(blocks) != control.manifest()["literal_blocks"]:
        raise ValueError("truncated clock emitter")
    inputs = {name: _xyz(bus[0]) for name, bus in control.input_ports.items()}
    outputs = {"main." + key: pt for key, pt in inputs.items()}
    for key, bus in control.output_ports.items():
        if key == "time_counter":
            outputs.update({"bit." + str(i): _xyz(p) for i, p in enumerate(bus)})
        else:
            outputs["main." + key] = _xyz(bus[0])
    pins = control.probes
    outputs["selector"] = _xyz(pins["speed/guard.Y"])
    outputs["reset.source"] = _xyz(pins["reset.source"])
    outputs.update({k: _xyz(p) for k, p in pins.items() if k.startswith("u_") and "/" not in k})
    registers = {}
    for name, kind in control.cell_types.items():
        if kind == "DFF" and not name.startswith("u_raw_counter/"):
            for pin in "CDQ":
                registers[f"{name}_{pin}"] = _xyz(pins[f"{name}.{pin}"])
    replies = control.counter.probes
    for name in ("valid", "ticket"):
        for pin in "CDQ":
            registers[f"gate/{name}_{pin}"] = _xyz(replies[f"gate/{name}.{pin}"])
    if len(registers) != 33:
        raise ValueError("missing startup, STEP or release register")
    outputs.update(registers)
    states = [dict(name=s.name, properties=dict(s.properties)) for s in palette]
    stream_case(stream, dict(scope="stacked 64-bit timer and controller"), states, blocks)
    case = dict(
        inputs=inputs,
        outputs=outputs,
        steps=_stimuli(control.raw_period_ticks, lead, width),
        initial_ticks=1800,
        capture_trace=True,
    )
    return case, registers, len(blocks)


def _publications(traces, period=PROFILE_56):
    """Reconstruct each low-to-high clock transaction, including its two replies."""
    clock = traces["u_raw_counter.clk"]
    edges = [i for i in _changes(clock) if clock[i]]
    if len(edges) != _edge_count(period):
        raise ValueError("incomplete timer pulse train")
    before = 0
    last_valid = last_ticket = False
    expected = {f"bit.{i}": [] for i in range(64)}
    valid, ticket = [], []
    for t in edges:
        reset = traces["u_raw_counter.rst"][t]
        request = traces["u_raw_counter.request_ticket"][t - 9]
        value = 0 if reset else (before + 1) % (1 << 64)
        for i in range(64):
            if (before ^ value) & (1 << i):
                expected[f"bit.{i}"].append(t + PUBLICATION_TICKS)
        before = value
        if reset != last_valid:
            valid.append(t + VALID_TICKS)
        if request != last_ticket:
            ticket.append(t + TICKET_TICKS)
        last_valid, last_ticket = reset, request
    expected.update({"u_raw_counter.cleared_valid": valid, "u_raw_counter.cleared_ticket": ticket})
    for key, times in expected.items():
        if traces[key][0] or _changes(traces[key]) != times:
            raise ValueError(f"unexpected timer transitions at {key}")
    return dict(
        words=len(edges),
        bits=len(expected) - 2,
        skew_ticks=0,
        valid=valid,
        ticket=ticket,
        final_word=before,
    )


def compare(mapped, runner, lead, width, period=PROFILE_56):
    control = place_plate_clock(mapped, clock_control_artifacts(mapped), raw_period_ticks=period)
    clock = check_clock_rate(control, period)
    with TemporaryDirectory() as root:
        stream, events = Path(root) / "circuit.jsonl", Path(root) / "scenario.json"
        case, registers, count = _fixture(control, stream, lead, width)
        events.write_text(json.dumps(case, sort_keys=True), encoding="utf-8")
        samples = sum(row["ticks"] for row in case["steps"])
        limit = samples + case["initial_ticks"] + 1
        process = subprocess.run(
            [runner, stream, events, str(limit)], stdout=subprocess.PIPE, check=True, timeout=600
        )
        result = json.loads(process.stdout)
        if (
            result["status"] != "executed-trace-only"
            or result["engine_revision"] != REVISION
            or result["backend"] != "interpreted"
            or result["has_pending_ticks_after_scenario"]
            or result["initialized_nonair_blocks"] != count
            or result["decoded_nonair_blocks"] != count
            or result["scenario_sha256"] != sha256(events.read_bytes()).hexdigest()
            or result["imported_stream_sha256"] != sha256(stream.read_bytes()).hexdigest()
        ):
            raise ValueError("incomplete controller replay")
    traces = result["traces"]
    if traces.keys() != case["outputs"].keys() or any(len(v) != samples for v in traces.values()):
        raise ValueError("missing or truncated timing trace")
    captures = _check(traces, registers, lead, width, period, plate=True)
    words = _publications(traces, period)
    reset = _changes(traces["reset.source"])
    if len(reset) != 2 or reset[1] - reset[0] != width + 672:
        raise ValueError("reset pulse lost a delay stage")
    return dict(
        scope="Generated controller with external switch, raw clock, divider and receipt drives",
        controller=clock,
        engine=REVISION,
        backend="interpreted",
        samples=samples,
        contacts=len(traces),
        raw_period=period,
        power_lead_ticks=lead,
        reset_width=width,
        captures=sum(row["captures"] for row in captures.values()),
        registers=captures,
        blocks=count,
        publication=words,
        stretched_reset=reset,
        settled=True,
        world_generated=False,
        complete_machine_runtime_verified=False,
        signals={
            k: _changes(traces[k])
            for k in ("main.step_issue_ticket", "main.rst", "main.core_clk", "selector")
        },
        stream=result["imported_stream_sha256"],
        scenario=result["scenario_sha256"],
        trace=sha256(json.dumps(traces, sort_keys=True).encode()).hexdigest(),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mapped", type=Path, required=True)
    parser.add_argument("--runner", type=Path, required=True)
    parser.add_argument("--raw-period", type=int, choices=(PROFILE_42, PROFILE_56), default=PROFILE_56)
    parser.add_argument("--power-lead", type=int, required=True)
    parser.add_argument("--reset-width", type=int, choices=(94, 119), default=94)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    report = compare(args.mapped, args.runner, args.power_lead, args.reset_width, args.raw_period)
    args.report.write_text(json.dumps(report, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    print(report["captures"], "captures across", report["blocks"], "generated blocks")


if __name__ == "__main__":
    main()
