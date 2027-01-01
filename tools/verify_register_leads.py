"""Run the actual register file and all 849 compact lead wires in memory."""
from __future__ import annotations

import argparse
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "src")]

from shamaos.hardware.external_router import _PrefixReservations, _endpoint_path
from shamaos.hardware.local_router import _axis_ticks
from shamaos.hardware.memory import DUST, SUPPORT
from shamaos.hardware.packed_parent_union import _AxisWire, _endpoint_inventory
from shamaos.hardware.register_bank_boundary import plan_register_prefixes
from shamaos.hardware.register_partition import place_register_bank
from shamaos.model import Box, Placement, Vec3
from test_register_bank import _debug, _reads, _write


LEVEL = 299
PHASE = 420


def _steps(bank):
    words, steps = [0] * 16, []
    operations = [dict(destination=r, data=(r*0x9E3779B9) & 0xFFFFFFFF) for r in range(1, 16)]
    operations.extend([
        dict(shift=True, a=0xA501FFFF, e=0x5AFE0000),
        dict(shift=True, a=0x80000001, e=0x7FFFFFFE),
        dict(hold=True, destination=13, data=0xFFFFFFFF),
        dict(trap=True, trap_data=0xD736248C),
        dict(clear=True),
    ])
    for i, operation in enumerate(operations):
        new, drive = _write(bank, words, **operation)
        indices = (i % 16, (i+5) % 16, (15-i) % 16)
        bypass = indices[2] if i in (3, 7) else 0
        select, before = _reads(words, indices, wb=bypass, bypass_data=0xA506FFFF)
        _, after = _reads(new, indices, wb=bypass, bypass_data=0xA506FFFF)
        steps.extend([
            dict(drive=drive | select, ticks=PHASE, expect=_debug(words) | before),
            dict(drive={"clk:0": True}, ticks=PHASE, expect=_debug(new) | after),
            dict(drive={"clk:0": False}, ticks=PHASE, expect=_debug(new) | after, continuous=True),
        ])
        words = new
    return steps


def _emit(bank, routes, far, sources, delays):
    yield from bank.iter_placements()
    for pin, arm in routes.items():
        stop = far[pin]

        def render(path):
            return arm.bind(path)(pin, arm.escape_z, arm.branch_x, LEVEL, stop.z,
                                  source=pin in sources, component="register-lead")

        count = ticks = 0
        for operation in render(_endpoint_inventory):
            if isinstance(operation, _AxisWire):
                _, _, length, _, first, last, _ = operation.parameters()
                count += 2 * max(0, last-first+1)
                ticks += _axis_ticks(length, first, last)
            else:
                count += 1
                if operation.block.name == "minecraft:repeater":
                    ticks += int(dict(operation.block.properties)["delay"])
        actual_count = actual_ticks = 0
        for block in render(_endpoint_path):
            actual_count += 1
            if block.block.name == "minecraft:repeater":
                actual_ticks += int(dict(block.block.properties)["delay"])
            yield block
        if (actual_count, actual_ticks) != (count, ticks):
            raise ValueError(f"wire inventory or delay mismatch at {pin}")
        delays.append(ticks)
        yield Placement(stop.offset(dy=-1), SUPPORT, "probe")
        yield Placement(stop, DUST, "probe")


def run(runner):
    bank = place_register_bank().translated(Vec3(-5220, 0, 606))
    interface = bank.routing_interfaces()
    pool = _PrefixReservations(interface.access, interface.obstacles)
    boxes = (bank.bounds, Box(Vec3(-6970, -56, 59), Vec3(-3765, 203, 416)))
    routes = plan_register_prefixes(bank, branch_y=LEVEL, pool=pool, boxes=boxes, parallel=True,compact=True)
    del pool
    sources = {p: f"{k}:{i}" for k, pins in bank.output_ports.items() for i, p in enumerate(pins)}
    sinks = {p: f"{k}:{i}" for k, pins in bank.input_ports.items() for i, p in enumerate(pins)}
    columns = sorted(e.branch_x for e in routes.values())
    if (len(sources) != 608 or len(sinks) != 241 or routes.keys() != sources.keys() | sinks.keys()
            or min(b-a for a, b in zip(columns, columns[1:])) < 2):
        raise ValueError("register route coverage or separation changed")
    far = {p: Vec3(e.branch_x, LEVEL, e.escape_z-14) for p, e in routes.items()}
    edges = [z for p, e in routes.items() for z in (p.z, e.escape_z)]
    delta = (8 - min(columns), 8 - bank.bounds.min.y, 8 - min(p.z for p in far.values()))

    def coords(point):
        return [point.x+delta[0], point.y+delta[1], point.z+delta[2]]

    def key(point):
        x, y, z = coords(point)
        if not (0 <= x < 65536 and 0 <= y < 512 and 0 <= z < 65536):
            raise ValueError("fixture exceeds its nonnegative coordinate bounds")
        return (x << 25) | (y << 16) | z

    inputs = {label: coords(far[p].offset(dz=-2)) for p, label in sinks.items()}
    outputs = {label: coords(far[p]) for p, label in sources.items()}
    steps = _steps(bank)
    if any(set(step["expect"]) != outputs.keys() for step in steps):
        raise ValueError("every phase must check the entire read and debug bus")
    payload = dict(inputs=inputs, outputs=outputs, steps=steps, initial_ticks=PHASE)
    states, occupied, delays = {}, {}, []
    digest = hashlib.sha256()

    @lru_cache(maxsize=256)
    def suffix(block):
        fields = dict(name=block.name, properties=dict(block.properties))
        return json.dumps(fields, separators=(",", ":"))[1:]

    count = 0
    with subprocess.Popen([str(runner)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE) as process:
        def send(data):
            encoded = data.encode("utf-8")
            digest.update(encoded)
            process.stdin.write(encoded)
        try:
            send('{"blocks":[')
            for item in _emit(bank, routes, far, sources, delays):
                state = states.setdefault(item.block, len(states))
                if occupied.setdefault(key(item.pos), state) != state:
                    raise ValueError(f"conflicting literal block at {item.pos}")
                x, y, z = coords(item.pos)
                send((',{' if count else '{') + f'"pos":[{x},{y},{z}],' + suffix(item.block))
                count += 1
            if any(key(far[p].offset(dz=-1)) in occupied for p in sinks):
                raise ValueError("driver replaces a literal circuit block")
            send('],' + json.dumps(payload, sort_keys=True, separators=(",", ":"))[1:])
            stdout, stderr = process.communicate(timeout=180)
        except BaseException:
            process.kill()
            process.wait()
            raise
    if process.returncode:
        raise RuntimeError(stderr.decode(errors="replace")[-1800:])
    result = json.loads(stdout)
    if (result["runtime"] != "MCHPRS redstone" or result["backend"] != "interpreted"
            or result["status"] != "passed" or result["steps"] != len(steps)
            or result["ticks"] != PHASE * (len(steps)+1) or result["has_pending_ticks_after_scenario"]):
        raise ValueError("incomplete native register lead run")
    return dict(schema="shamaos-register-leads-v1", status="passed",
                scope="Full register bank to isolated probe pads. No CPU, other shell nets or Minecraft save.",
                case_sha256=digest.hexdigest(), runtime=result["runtime"], revision=result["revision"],
                backend=result["backend"], steps=result["steps"], ticks=result["ticks"],
                phase_ticks=PHASE, pending_ticks=result["has_pending_ticks_after_scenario"],
                contact_count=len(routes), inputs=len(inputs), outputs_checked_per_phase=len(outputs),
                initial_and_final_words_zero=True, scalar_destinations=15, parallel_round_writes=2,
                exercises=["three concurrent reads", "bypass", "hold", "trap replacement", "clear"],
                placements=count, unique_blocks=len(occupied), checked_lead_inventories=len(delays),
                test_pad_wire_ticks=[min(delays), max(delays)], branch_x=[columns[0], columns[-1]],
                landing_and_pin_z=[min(edges), max(edges)], test_pad_separation=14,
                horizontal_prefix_steps=sum(abs(p.x-e.branch_x) + abs(p.z-e.escape_z) for p,e in routes.items()),
                complete_machine_runtime_verified=False, full_shell_timing_verified=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runner", default=os.environ.get("SHAMA_MCHPRS_RUNNER"))
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    if not args.runner or not Path(args.runner).is_file():
        parser.error("provide --runner or set SHAMA_MCHPRS_RUNNER to the native checker")
    data = json.dumps(run(args.runner), indent=2, sort_keys=True) + "\n"
    if args.report:
        args.report.write_text(data, encoding="utf-8")
    print(data, end="")
