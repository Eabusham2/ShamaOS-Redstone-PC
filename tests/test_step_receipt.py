"""Check that the actual STEP circuit retains its measured geometry and clock feedback."""
import json
from pathlib import Path
import shutil
import subprocess

import pytest

from shamaos.bounded_system import STEP_NATIVE_GEOMETRY_SHA256, StepPartition, prepare_from_artifacts
from shamaos.model import Vec3
from shamaos.synthesis import synthesize_json
from shamaos.system_build import (clock_control_artifacts, place_flat_partition,
                                 synthesize_partition, synthesize_soc_shell)

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def mappings(tmp_path_factory):
    if not shutil.which("yosys"):
        pytest.skip("Yosys is required for physical STEP mapping")
    out = tmp_path_factory.mktemp("step-maps")
    control = out / "partition-u_clock_control-shama_clock_control.json"
    synthesize_partition(ROOT, "shama_clock_control", control)
    step = clock_control_artifacts(control)["u_step"]
    shell = out / "shell.json"
    synthesize_soc_shell(ROOT, shell)
    return (step, json.loads(shell.read_bytes())["modules"]["shama_soc"],
            json.loads(control.read_bytes())["modules"]["shama_clock_control"])


def test_step_receives_actual_startup_edge_and_divider(mappings):
    _, shell, control = mappings
    start = control["cells"]["u_startup"]["connections"]
    step = control["cells"]["u_step"]["connections"]
    island = shell["cells"]["u_clock_control"]["connections"]
    assert set(step) == {"step_button", "divider_high", "core_clk", "pause_switch", "power_switch", "rst", "core_gate"}
    for pin in ("divider_high", "core_gate", "power_switch"):
        assert step[pin] == start[pin]
    assert step["divider_high"] == control["ports"]["time_counter"]["bits"][17:18]
    assert step["core_clk"] == control["ports"]["core_clk_received"]["bits"]
    receipt = shell["cells"]["bus_owner_receipt"]
    assert receipt["type"] == "DFF_CLOCK_RECEIPT"
    assert receipt["connections"]["C"] == island["core_clk"] == shell["cells"]["u_cpu"]["connections"]["clk"]
    assert receipt["connections"]["Y"] == island["core_clk_received"] != island["core_clk"]
    assert receipt["connections"]["Q"] == shell["netnames"]["bus_owner"]["bits"][:1]
    assert receipt["connections"]["D"] == shell["netnames"]["bus_owner_next"]["bits"][:1]
    hold = control["cells"]["reset_hold_join"]["connections"]
    request = control["cells"]["reset_request_join"]["connections"]
    qualifier = control["cells"]["reset_qualifier"]["connections"]
    counter_qualifier = control["cells"]["counter_reset_qualifier"]["connections"]
    assert step["rst"] == hold["Y"] == control["ports"]["rst"]["bits"]
    assert hold["A"] == request["Y"]
    assert request["A"] == start["rst"]
    assert request["B"] == qualifier["B"] == control["ports"]["reset_button"]["bits"]
    assert qualifier["Q"] == start["reset_button"]
    assert counter_qualifier["B"] == step["rst"]
    assert counter_qualifier["Q"] == control["cells"]["u_raw_counter"]["connections"]["rst"]
    for instance in ("u_cpu", "u_services"):
        assert shell["cells"][instance]["connections"]["time_counter"] == ["0"] * 17 + ["1"] + island["time_counter"][18:]
    for pin in ("power_switch", "pause_switch", "step_button"):
        assert step[pin] == control["ports"][pin]["bits"]
        assert island[pin] == shell["ports"][pin]["bits"]


@pytest.mark.parametrize("fault", ["source-loopback", "wrong-data", "wrong-owner", "separate-cpu-clock"])
def test_strict_shell_rejects_disconnected_core_clock_receipt(mappings, tmp_path, fault):
    from copy import deepcopy
    from shamaos.bounded_system import _strict_shell

    shell = deepcopy(mappings[1])
    pins = shell["cells"]["bus_owner_receipt"]["connections"]
    control = shell["cells"]["u_clock_control"]["connections"]
    if fault == "source-loopback":
        control["core_clk_received"] = control["core_clk"]
    elif fault == "wrong-data":
        pins["D"] = ["0"]
    elif fault == "wrong-owner":
        pins["Q"] = shell["netnames"]["bus_owner"]["bits"][1:2]
    else:
        shell["cells"]["u_cpu"]["connections"]["clk"] = shell["ports"]["clk"]["bits"]
    mapped = tmp_path / "shell.json"
    mapped.write_text(json.dumps({"modules": {"shama_soc": shell}}))
    with pytest.raises(ValueError, match="actual bus-owner register"):
        _strict_shell(mapped, "shama_soc", {"u_clock_control": None})


@pytest.mark.parametrize("backend", ["flat", "bounded"])
def test_step_placement_retains_measured_wiring(mappings, backend, tmp_path):
    mapped, _, control = mappings
    if backend == "flat":
        part = place_flat_partition(mapped, top="shama_step_control",
                                    origin=Vec3(-3900, -60, 4570), minimum_build_y=-60)
    else:
        # Preserve the real shell's macro identity and every physical pin in
        # this single-partition placement. Other system routes remain separate.
        macro = control["cells"]["u_step"]
        ports = {k: {"direction": v, "bits": macro["connections"][k]}
                 for k, v in macro["port_directions"].items()}
        cut = tmp_path / "step-cut.json"
        cut.write_text(json.dumps({"modules": {"shama_soc": {"ports": ports, "cells": {"u_step": macro}}}}))
        logic = prepare_from_artifacts([("u_step", "shama_step_control", mapped)], cut)
        part = dict(logic.partitions)["u_step"]
    assert isinstance(part, StepPartition)
    assert part.graph.cell_count == 19
    assert part.native_geometry_fingerprint() == STEP_NATIVE_GEOMETRY_SHA256
    assert not part.manifest()["external_clock_return_verified"]


def test_step_receipt_with_actual_startup_rtl(tmp_path):
    if not all(shutil.which(tool) for tool in ("iverilog", "vvp")):
        pytest.skip("Icarus Verilog is required for STEP protocol timing")
    binary = tmp_path / "step.vvp"
    subprocess.run(["iverilog", "-g2012", "-I", str(ROOT / "rtl"), "-s", "tb_step_receipt",
                    "-o", str(binary), str(ROOT / "rtl/shama_startup_control.sv"),
                    str(ROOT / "rtl/shama_soc.sv"), str(ROOT / "tests/rtl/tb_step_receipt.sv")], check=True)
    result = subprocess.run(["vvp", str(binary)], capture_output=True, text=True, timeout=15, check=True)
    assert "STEP receipt PASS" in result.stdout


@pytest.mark.parametrize("delivered", [True, False], ids=["connected", "open-clock-branch"])
def test_saved_mapped_arbiter_returns_only_delivered_clock_edges(mappings, tmp_path, delivered):
    from shamaos.bounded_system import BoundedShell, _sha
    from shamaos.hardware.interfaces import RoutingInterfaces
    from shamaos.hardware.logic import template_for
    from shamaos.hardware.netlist_cut import mapped_cell_cut
    from shamaos.hardware.partition_placement import _literal_states
    from shamaos.mchprs_import import export_world
    from shamaos.model import Placement
    from shamaos.synthesis import build_physical_netlist
    from shamaos.worldio import NativeWorldReader, NativeWorldWriter
    from test_mchprs_runtime import west_driver
    from test_mchprs_sparse_runtime import _run_sparse, _runner

    runner = _runner("SHAMA_MCHPRS_TERRAIN_RUNNER")
    _, module, _ = mappings
    cell = "bus_owner_receipt"
    cut = mapped_cell_cut(module, [cell], name="arbiter_register")
    bits = {pin: value[0] for pin, value in module["cells"][cell]["connections"].items()}
    assert {"cell": "u_clock_control", "pin": "core_clk_received", "index": 0} in (
        cut["cut_boundary"]["outgoing"][str(bits["Y"])]["outside_consumers"])
    path = tmp_path / "arbiter-cut.json"
    path.write_text(json.dumps(cut))
    physical = build_physical_netlist(path, top="arbiter_register", origin=Vec3(0, -56, 0),
        routing_branch_y=-20, routing_trunk_y=-16, minimum_build_y=-60)
    access = {p: ("north",) for ports in (physical.input_ports, physical.output_ports)
              for pins in ports.values() for p in pins}
    routing = RoutingInterfaces(access, tuple(physical._iter_local_placements("arbiter")), {}, (), -60)
    shell = BoundedShell(physical, routing, {"path": str(path), "sha256": _sha(path)}, 319, -160)
    origin = physical.cell_origins[cell]
    pins = {pin: origin.offset(pos.x, pos.y, pos.z)
            for pin, pos in template_for(physical.cell_types[cell]).pins.items()}
    states = _literal_states(shell.iter_placements())
    # Remove the last delivery repeater, leaving the source and return wires intact.
    last_clock_repeater = pins["C"].offset(dz=1)
    assert states[last_clock_repeater].name == "minecraft:repeater"
    if not delivered:
        del states[last_clock_repeater]
    world = tmp_path / "world"
    with NativeWorldWriter(world, surface_y=-61, spawn_platform=False) as writer:
        for position, state in states.items():
            writer.set_block(Placement(position, state, "arbiter"))
        assert writer.validate()["status"] == "passed"
    reader = NativeWorldReader(world)
    assert all(reader.get_block(pos) == state for pos, state in states.items())
    stream = tmp_path / "world.jsonl"
    export_world(world, stream)

    inputs = {pin: physical.input_ports[f"i{bits[pin]}"][0] for pin in ("C", "D")}
    outputs = {**pins, "source": inputs["C"], "returned": physical.output_ports[f"o{bits['Y']}"][0]}
    def coords(point):
        return [point.x, point.y, point.z]
    steps = []
    for data in (True, False, True, False):
        steps.extend([{"drive": {"C": False, "D": data}, "ticks": 256},
                      {"drive": {"C": True}, "ticks": 256,
                       "expect": {"returned": delivered, "Q": delivered and data}},
                      {"drive": {"C": False}, "ticks": 256}])
    scenario = {"inputs": {name: coords(west_driver(pin)) for name, pin in inputs.items()},
                "outputs": {name: coords(pin) for name, pin in outputs.items()},
                "initial_ticks": 128, "steps": steps, "capture_trace": True}
    traces = _run_sparse(runner, stream, scenario, tmp_path)["traces"]
    def transitions(name):
        trace = traces[name]
        return [i for i in range(1, len(trace)) if trace[i - 1] != trace[i]]
    assert len(transitions("source")) == 8
    if not delivered:
        assert all(not any(traces[name]) for name in ("C", "Q", "Y", "returned"))
        return
    edges = transitions("C")
    assert len(edges) == 8
    assert transitions("Y") == [i + 1 for i in edges]
    returns = transitions("returned")
    assert len(returns) == len(edges) and returns[0] > edges[0] + 1
    assert returns == [i + returns[0] - edges[0] for i in edges]
    assert transitions("Q") == [i + 7 for i in edges[::2]]
