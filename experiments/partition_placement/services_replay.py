"""Rebuild and run the retained combinational services parent in native redstone.

Run with the complete 1c0626f Yosys/ABC services mapping, an empty output
directory and SHAMA_MCHPRS_TERRAIN_RUNNER set to the pinned executable.
"""
from __future__ import annotations

import argparse
from functools import cache
import hashlib
import json
import os
from pathlib import Path
import subprocess

from shamaos.bounded_build import _LiteralUnion
from shamaos.hardware.bounded_facade import place_egress_subtree
from shamaos.hardware.netlist_cut import mapped_cell_cut
from shamaos.hardware.partition_planner import Graph, build_plan, load_mapped_module
from shamaos.mchprs_import import export_world
from shamaos.model import Vec3
from shamaos.worldio import NativeWorldReader, NativeWorldWriter, validate_native_world


EVIDENCE = Path(__file__).resolve().parents[2] / "docs/evidence/services-subtree-native.json"


def _sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _boundary(plan, placed):
    inputs, outputs = {}, {}
    cluster = placed.cluster_id
    parent = plan["clusters"][cluster]["parent"]
    for signal in plan["signals"]:
        for link in signal["boundary_links"]:
            source, sink = link["source"], link["sink"]
            endpoints = source["cluster"], sink["cluster"]
            if endpoints == (parent, cluster):
                inputs[signal["bit"]] = placed.terminals[sink["terminal_id"]]
            elif endpoints == (cluster, parent):
                outputs[signal["bit"]] = placed.terminals[source["terminal_id"]]
    if placed.ports or any(point.z != placed.bounds.max.z for point in (*inputs.values(), *outputs.values())):
        raise ValueError("expected a graph-only boundary on the accessible south face")
    return inputs, outputs


def _scenario(module, inputs, outputs, fixture):
    stimuli = fixture["stimuli"]
    for pins, direction in ((inputs, "input"), (outputs, "output")):
        original = sorted(port["bits"][0] for port in module["ports"].values() if port["direction"] == direction)
        if sorted(pins) != original or original != stimuli[f"{direction}_bits_lsb_first"]:
            raise ValueError(f"physical {direction} terminals differ from the original mapped cut")
    drivers = {cell["connections"]["Y"][0]: cell for cell in module["cells"].values()}

    def evaluate_outputs(vector):
        @cache
        def value(bit):
            if bit in ("0", "1"):
                return bit == "1"
            if bit in vector:
                return vector[bit]
            cell = drivers[bit]
            connection = cell["connections"]
            a = value(connection["A"][0])
            if cell["type"] == "$_NOT_":
                return not a
            b = value(connection["B"][0])
            if cell["type"] == "$_NAND_":
                return not (a and b)
            if cell["type"] == "$_NOR_":
                return not (a or b)
            raise ValueError(f"unexpected gate {cell['type']} in combinational services cut")
        return {str(bit): value(bit) for bit in sorted(outputs)}

    steps = []
    for pattern, expected_word in zip(stimuli["input_words_hex"], stimuli["expected_output_words_hex"], strict=True):
        word = int(pattern, 16)
        vector = {bit: bool(word & (1 << i)) for i, bit in enumerate(sorted(inputs))}
        expected = evaluate_outputs(vector)
        actual_word = sum(expected[str(bit)] << i for i, bit in enumerate(sorted(outputs)))
        if actual_word != int(expected_word, 16):
            raise ValueError("original cell truth functions differ from the retained expectations")
        steps.append({"drive": {str(bit): state for bit, state in vector.items()},
                      "ticks": fixture["ticks_per_vector"], "expect": expected})
    if any(len({step["expect"][str(bit)] for step in steps}) != 2 for bit in outputs):
        raise ValueError("vector set fails to exercise both levels at every boundary output")

    def xyz(point):
        return [point.x, point.y, point.z]

    # The engine places the source south of its anchor. Drive each boundary
    # terminal from its free west side without disturbing its N/S connection.
    return {"inputs": {str(bit): xyz(inputs[bit].offset(-1, 0, -1)) for bit in sorted(inputs)},
            "outputs": {str(bit): xyz(outputs[bit]) for bit in sorted(outputs)},
            "initial_ticks": fixture["ticks_per_vector"], "steps": steps}


def run(mapped, destination, runner):
    fixture = json.loads(EVIDENCE.read_text())
    graph = Graph.read(mapped, "shama_services")
    plan = build_plan(graph, domain_budget=128, shared_prefix_budget=4096, facade=True)
    if plan["summary"]["topology_sha256"] != fixture["topology"]:
        raise ValueError("complete services topology differs from the retained mapping")
    if _sha(runner) != fixture["runner_sha256"]:
        raise ValueError("native runtime executable differs from the tested build")
    destination.mkdir(parents=True, exist_ok=False)
    placed = place_egress_subtree(graph, plan, fixture["cluster"], surface_y=-61,
                                  maximum_y=285, local_data_tracks=True)
    cells = [name for tile in placed.all_modules().values() for name in tile.physical.cell_types]
    module, _ = load_mapped_module(mapped, "shama_services")
    cut = mapped_cell_cut(module, cells, name="services_cut")["modules"]["services_cut"]
    inputs, outputs = _boundary(plan, placed)
    scenario = _scenario(cut, inputs, outputs, fixture)
    scenario_path = destination / "scenario.json"
    scenario_path.write_text(json.dumps(scenario, separators=(",", ":")))
    world = destination / "world"
    union = _LiteralUnion(destination / "literal.sqlite")
    try:
        geometry = union.collect(placed.iter_placements(), surface_y=-61, maximum_y=285,
                                 bounds=placed.bounds, expected_unique=fixture["unique_blocks"])
        with NativeWorldWriter(world, spawn=Vec3(-16, -59, -16), spawn_platform=False,
                               surface_y=-61, max_cached_chunks=3) as writer:
            writer.set_blocks(union.placements())
        saved = validate_native_world(world)
        if saved["assigned_blocks"] != geometry["unique_blocks"] or saved["chunks"] != geometry["occupied_chunks"]:
            raise ValueError("saved subtree differs from the emitted literal inventory")
        reader = NativeWorldReader(world)
        for placement in union.placements():
            if reader.get_block(placement.pos) != placement.block:
                raise ValueError(f"saved block differs at {placement.pos}")
    finally:
        union.close()
    stream = destination / "world.jsonl"
    export_world(world, stream)
    proc = subprocess.run([str(runner), str(stream), str(scenario_path), str(saved["chunks"] + len(inputs))],
                          capture_output=True, text=True)
    if proc.returncode:
        raise RuntimeError(f"native services replay exited {proc.returncode}: {proc.stderr or proc.stdout}")
    native = json.loads(proc.stdout)
    if (native["status"] != "passed" or native["assertions"] != len(outputs) * len(scenario["steps"])
            or native["imported_stream_sha256"] != _sha(stream) or native["scenario_sha256"] != _sha(scenario_path)
            or native["decoded_nonair_blocks"] != native["initialized_nonair_blocks"]):
        raise ValueError("native run does not match the saved input or required output assertions")
    (destination / "replay.json").write_text(json.dumps({"mapped_sha256": graph.source["sha256"],
        "geometry": geometry, "runtime": native}, indent=2) + "\n")
    return native


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mapped", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--runner", type=Path, default=os.environ.get("SHAMA_MCHPRS_TERRAIN_RUNNER"))
    args = parser.parse_args()
    if not args.runner:
        parser.error("supply --runner or SHAMA_MCHPRS_TERRAIN_RUNNER")
    result = run(args.mapped, args.output, args.runner)
    print(json.dumps({key: result[key] for key in ("status", "steps", "assertions", "ticks")}))
