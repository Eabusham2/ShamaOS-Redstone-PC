"""Check that the actual STEP circuit retains its measured geometry and clock feedback."""
import json
from pathlib import Path
import shutil
import subprocess

import pytest

from shamaos.bounded_system import STEP_NATIVE_GEOMETRY_SHA256, StepPartition, prepare_from_artifacts
from shamaos.model import Vec3
from shamaos.synthesis import synthesize_json
from shamaos.system_build import PARTITION_SPECS, SOC_RTL_FILES, partition_rtl_files, place_flat_partition

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def mappings(tmp_path_factory):
    if not shutil.which("yosys"):
        pytest.skip("Yosys is required for physical STEP mapping")
    out = tmp_path_factory.mktemp("step-maps")
    step = out / "step.json"
    synthesize_json(partition_rtl_files(ROOT, "shama_step_control"), top="shama_step_control",
                    output_json=step, repo_root=ROOT)
    shell = out / "shell.json"
    synthesize_json([ROOT / name for name in SOC_RTL_FILES], top="shama_soc", output_json=shell,
                    repo_root=ROOT, blackbox_modules=[top for _, top in PARTITION_SPECS])
    return step, json.loads(shell.read_bytes())["modules"]["shama_soc"]


def test_step_receives_actual_startup_edge_and_divider(mappings):
    _, shell = mappings
    start = shell["cells"]["u_startup"]["connections"]
    step = shell["cells"]["u_step"]["connections"]
    assert set(step) == {"step_button", "divider_high", "core_clk", "pause_switch", "power_switch", "rst", "core_gate"}
    for pin in ("divider_high", "core_clk", "rst", "core_gate", "power_switch"):
        assert step[pin] == start[pin]
    assert step["divider_high"] == shell["netnames"]["core_div_counter"]["bits"][-1:]
    assert step["core_clk"] == shell["cells"]["u_cpu"]["connections"]["clk"]
    for pin in ("power_switch", "pause_switch", "step_button"):
        assert step[pin] == shell["ports"][pin]["bits"]


@pytest.mark.parametrize("backend", ["flat", "bounded"])
def test_step_placement_retains_measured_wiring(mappings, backend, tmp_path):
    mapped, shell = mappings
    if backend == "flat":
        part = place_flat_partition(mapped, top="shama_step_control",
                                    origin=Vec3(-3900, -60, 4570), minimum_build_y=-60)
    else:
        # Preserve the real shell's macro identity and every physical pin in
        # this single-partition placement. Other system routes remain separate.
        macro = shell["cells"]["u_step"]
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
