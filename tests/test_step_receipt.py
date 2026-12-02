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
    assert island["core_clk_received"] == island["core_clk"] == shell["cells"]["u_cpu"]["connections"]["clk"]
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
