"""Sweep one complete reset phase on the generated controller and reply paths.

Only the 64 counter data stages and their matched publication tails are
omitted from this fixture. The first carry and reset clock arm includes
the full lead feeding the two real receipt registers. Switch to the
complete counter fixture for all data stages and the divided clock tests.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from hashlib import sha256
from itertools import groupby
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from shamaos.hardware.clock import PROFILE_42
from shamaos.hardware.plate_clock import place_plate_clock
from shamaos.system_build import clock_control_artifacts

from tools.check_clock_rate_58 import _changes, register_receipt
from tools.check_counter_publication import REVISION
from tools.check_plate_clock import _fixture


def scenario(lead, width, phases):
    if type(lead) is not int or lead < 0 or type(width) is not int or width not in (94, 119):
        raise ValueError("invalid power lead or reset pulse")
    if (
        not phases
        or len(set(phases)) != len(phases)
        or any(type(p) is not int or not 0 <= p < PROFILE_42 for p in phases)
    ):
        raise ValueError("invalid or repeated reset phase")
    drives = defaultdict(dict)
    drives[0].update(power_switch=True)
    starts = []
    for i, phase in enumerate(phases, 1):
        t = lead + PROFILE_42 * 300 * i + phase
        starts.append(t)
        drives[t].update(reset_button=True)
        drives[t + width].update(reset_button=False)
    finish = starts[-1] + 12600
    for t in range(lead, finish, PROFILE_42):
        drives[t].update(clk=True)
        drives[t + PROFILE_42 // 2].update(clk=False)
    times = sorted(drives)
    return [
        dict(drive=drives[t], ticks=end - t)
        for t, end in zip(times, times[1:] + [finish + 5000], strict=True)
    ], starts


def verify(traces, registers, starts, width):
    receipts = {}
    for key in sorted(set(name[:-2] for name in registers)):
        if key == "u_step/c11":
            if any(any(traces[key + "_" + p]) for p in ("C", "Q")):
                raise ValueError("a reset was mistaken for STEP")
        else:
            receipts[key] = register_receipt(traces, key)
    edge = {name: _changes(trace) for name, trace in traces.items() if name not in registers}
    if edge["main.reset_button"] != [u for v in starts for u in (v, v + width)] or edge["reset.source"] != [
        u for v in starts for u in (v + 1, v + width + 673)
    ]:
        raise ValueError("changed reset stretcher pulse")
    rst, raw = edge["main.rst"], edge["u_raw_counter.rst"]
    issue = edge["u_counter_release.request_ticket"]
    reply = edge["u_raw_counter.cleared_ticket"]
    valid = edge["u_raw_counter.cleared_valid"]
    n = len(starts)
    if (
        len(rst) != 2 * n + 1
        or len(raw) != 2 * n + 1
        or len(issue) != n
        or len(reply) != n
        or len(valid) != 2 * n + 2
        or not traces["main.rst"][0]
        or traces["main.rst"][-1]
        or not traces["main.clock_hold"][-1]
    ):
        raise ValueError("missing or duplicate reset ticket")
    for i, t in enumerate(starts):
        a, b = rst[1 + i * 2 : 3 + i * 2]
        c, d = raw[1 + i * 2 : 3 + i * 2]
        if not (
            rst[2 * i] < t < a < c < valid[2 * i + 2] < b < d < valid[2 * i + 3]
            and a < issue[i] < reply[i] < b
        ):
            raise ValueError("reset released before counter acknowledgment")
    intervals = [sum(1 for _ in group) for _, group in groupby(traces["main.core_clk"])]
    if len(intervals) < 3 or any(v < PROFILE_42 // 2 for v in intervals[1:-1]):
        raise ValueError("short clock interval during reset")
    return dict(
        registers=receipts,
        captures=sum(r["captures"] for r in receipts.values()),
        assertions=n,
        reply_edges=len(reply),
        final_reset=False,
    )


def run(control, runner, lead, width, phases):
    steps, starts = scenario(lead, width, phases)
    with TemporaryDirectory() as folder:
        stream = Path(folder) / "controls.jsonl"
        events = Path(folder) / "events.json"
        case, registers, blocks = _fixture(control, stream, lead, width, control_only=True)
        signals = (
            "main.rst",
            "main.core_clk",
            "main.clock_hold",
            "main.reset_button",
            "reset.source",
            "u_raw_counter.rst",
            "u_counter_release.request_ticket",
            "u_raw_counter.cleared_ticket",
            "u_raw_counter.cleared_valid",
        )
        case["outputs"] = {k: p for k, p in case["outputs"].items() if k in registers or k in signals}
        case["steps"] = steps
        events.write_bytes(json.dumps(case, sort_keys=True).encode())
        duration = sum(row["ticks"] for row in steps)
        limit = case["initial_ticks"] + duration + 1
        process = subprocess.run(
            [runner, stream, events, str(limit)], stdout=subprocess.PIPE, check=True, timeout=1200
        )
        result = json.loads(process.stdout)
        del process
        if (
            result["status"] != "executed-trace-only"
            or result["engine_revision"] != REVISION
            or result["backend"] != "interpreted"
            or result["has_pending_ticks_after_scenario"]
            or result["initialized_nonair_blocks"] != blocks
            or result["decoded_nonair_blocks"] != blocks
            or result["scenario_sha256"] != sha256(events.read_bytes()).hexdigest()
            or result["imported_stream_sha256"] != sha256(stream.read_bytes()).hexdigest()
        ):
            raise ValueError("unverified reset controller simulation")
    traces = result["traces"]
    if traces.keys() != case["outputs"].keys() or any(
        len(values) != duration for values in traces.values()
    ):
        raise ValueError("incomplete controller traces")
    report = verify(traces, registers, starts, width)
    return dict(
        phases=phases,
        lead=lead,
        width=width,
        engine=REVISION,
        blocks=blocks,
        samples=duration,
        stream=result["imported_stream_sha256"],
        events=result["scenario_sha256"],
        settled=True,
        **report,
    )


def compare(mapped, runner, lead):
    control = place_plate_clock(mapped, clock_control_artifacts(mapped), raw_period_ticks=PROFILE_42)
    results = []
    for width in (94, 119):
        for i in range(0, PROFILE_42, 7):
            phases = list(range(i, i + 7))
            results.append(run(control, runner, lead, width, phases))
            print("reset", width, "phases", i, "to", phases[-1], "passed", flush=True)
    return dict(
        scope="Physical control rows and timer reply paths, raw clock and user input driven",
        period=PROFILE_42,
        reset_count=sum(r["assertions"] for r in results),
        captures=sum(r["captures"] for r in results),
        cases=results,
        world_generated=False,
        complete_machine_runtime_verified=False,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mapped", type=Path, required=True)
    parser.add_argument("--runner", type=Path, required=True)
    parser.add_argument("--power-lead", type=int, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    result = compare(args.mapped, args.runner, args.power_lead)
    args.report.write_text(json.dumps(result, sort_keys=True, indent=2) + "\n")


if __name__ == "__main__":
    main()
