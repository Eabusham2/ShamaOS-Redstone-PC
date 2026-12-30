"""Count actual scheduled ticks and sampled state changes on small paired routes."""
from __future__ import annotations

import argparse
from dataclasses import replace
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/"tests"), str(ROOT/"src")]

from shamaos.hardware.partition_placement import _literal_states
from shamaos.hardware.route_timing import iter_route_delays
from shamaos.model import Vec3
from test_shared_clock_arms import clocks
from test_mchprs_runtime import run_case
from test_native_orientations import chain, OPTIONS, _routed


def _readback(ops, inputs, outputs, steps):
    ops = list(ops)
    occupied = _literal_states(ops)
    if any(point.offset(dz=1) in occupied for point in inputs.values()):
        raise ValueError("stimulus would replace a circuit block")
    report = run_case(ops,inputs,outputs,steps,initial_ticks=300,measure_activity=True,capture_trace=True)
    if report["backend"] != "interpreted" or report["has_pending_ticks_after_scenario"]:
        raise ValueError("activity sweep must finish every scheduled transition")
    a = report["activity"]
    if a["positions"]!=len(occupied) or a["ticks"]!=sum(step["ticks"] for step in steps):
        raise ValueError("activity sweep missed a coordinate or tick")
    return dict(**a, chunks=len({(p.x//16,p.z//16) for p in occupied})),report["traces"]


def clock_sample(tail):
    old, new, arrival, shorter = clocks(tail)
    steps = [dict(drive={"clk":value},ticks=35) for value in (True,False)*3]
    steps.append(dict(drive={"clk":False},ticks=arrival+10))
    raw = [s["drive"]["clk"] for s in steps for _ in range(s["ticks"])]
    metrics = {}
    for label,tile,when in (("reference",old,arrival),("shared",new,shorter)):
        net = tile.physical.nets[-1]
        # Translate by whole chunks. The runner puts power one step south
        # of its drive pin, so drive the source dust from the north.
        def move(p):
            return p.offset(-432,16,208)
        ops = [replace(op,pos=move(op.pos)) for op in tile.iter_placements()
               if op.component.endswith("net-1000")]
        stats,traces = _readback(ops,{"clk":move(net.source.pos).offset(dz=-2)},
            {"near":move(net.sinks[0].pos),"far":move(net.sinks[1].pos)},steps)
        for pin,ticks in (("near",when-tail),("far",when)):
            if traces[pin] != ([False]*(ticks-1)+raw)[:len(raw)]:
                raise ValueError("clock edge or pulse width changed")
        metrics[label] = dict(stats, matched_arrival_ticks=when)
    return metrics


def gate_sample(tmp):
    graph = chain(tmp)
    metrics = {}
    for name in ("reference","local"):
        circuit,_ = _routed(graph,native=name=="local",**OPTIONS)
        circuit = circuit.translated(Vec3(48,96,128))
        inputs = {f"i{i}":p for i,p in enumerate(circuit.input_ports["in"])}
        steps = []
        # One changing source per step. Excite every load, including all
        # sensitized paths, without input-order dependent glitches.
        bits = 0
        for i in (*range(9), *range(8,-1,-1), *range(8,-1,-1), *range(9)):
            bits ^= 1 << i
            value = bool(bits & 256)
            for j in range(8):
                value = not (value and bool(bits & (1<<j)))
            steps.append(dict(drive={f"i{i}":bool(bits & (1<<i))},ticks=240,expect={"out":value}))
        stats,_ = _readback(circuit.iter_placements(),inputs,{"out":circuit.output_ports["out"][0]},steps)
        metrics[name] = dict(stats,longest_wire_ticks=max(d.ticks for d in iter_route_delays(
            circuit.plan,circuit.placed)))
    return metrics


def register_sample(tmp):
    """Two edges per pixel mask. Include all transitions and the final settle."""
    from test_facing_register_rows import MASKS
    from test_level_exports import _masked_word
    from shamaos.hardware.register_timing import analyze_register_timing

    def bus(name,value):
        return {f"{name}{i}":bool(value & (1 << i)) for i in range(8)}

    graph = _masked_word(tmp,8)
    steps = []
    last = 0
    for old,incoming,mask in MASKS:
        drive = bus("old_word",old) | bus("incoming",incoming) | bus("mask",mask)
        steps.append(dict(ticks=120,drive=drive,expect=bus("out",last),continuous=True))
        steps.extend(dict(ticks=120,drive={"clk0":high}) for high in (True,False,True,False))
        last = (old & ~mask) | (incoming & mask)
        steps[-1]["expect"] = bus("out",last)
    result = {}
    for name in ("reference","local"):
        part,chunks = _routed(graph,native=name=="local",**OPTIONS)
        timing = analyze_register_timing(part.plan,part.placed)
        lo = part.bounds.min
        unit = part.translated(Vec3(32-(lo.x//16)*16,16-lo.y,32-(lo.z//16)*16))
        inputs = {f"{k}{i}":p for k,pins in unit.input_ports.items() for i,p in enumerate(pins)}
        outputs = {f"out{i}":p for i,p in enumerate(unit.output_ports["out"])}
        stats,_ = _readback(unit.iter_placements(),inputs,outputs,steps)
        if stats["chunks"]!=chunks or not timing["hold_ok"]:
            raise ValueError("unverified registered mask layout")
        result[name] = dict(stats, minimum_period_ticks=timing["minimum_clock_period_ticks"])
    return result


def measure():
    if not Path(os.environ.get("SHAMA_MCHPRS_RUNNER","")).is_file():
        raise ValueError("set SHAMA_MCHPRS_RUNNER to the interpreted test runner")
    with TemporaryDirectory() as tmp:
        return dict(scope="Small matched MCHPRS fixtures, excluding initialization. No full-machine inference.",
                    counters="Scheduled redstone tick callbacks and distinct placed block states changed "
                             "between consecutive end-of-tick samples. Intra-tick neighbor calls excluded.",
                    gates=gate_sample(Path(tmp)),registered_mask=register_sample(Path(tmp)),
                    clock={str(t):clock_sample(t) for t in (50,135,200,350,500)})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report",type=Path,required=True)
    args = parser.parse_args()
    result = measure()
    args.report.parent.mkdir(parents=True,exist_ok=True)
    args.report.write_text(json.dumps(result,indent=2)+"\n")
    print(json.dumps(result["gates"]))
