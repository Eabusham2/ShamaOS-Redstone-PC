"""Verify raw event capture against the actual slow shama_input FIFO in Icarus."""
from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.mark.skipif(not shutil.which("iverilog") or not shutil.which("vvp"),
                    reason="Icarus Verilog required for the two-clock capture test")
def test_raw_input_capture_and_stopped_queue(tmp_path):
    rtl = Path(__file__).resolve().parents[1] / "rtl"
    image = tmp_path / "capture.vvp"
    compile_result = subprocess.run([
        "iverilog", "-g2012", "-I", rtl, "-s", "tb_input_capture", "-o", image,
        rtl / "shama_input_capture.sv", rtl / "shama_input.sv", rtl / "tb_input_capture.sv",
    ], text=True, capture_output=True, timeout=20)
    assert compile_result.returncode == 0, compile_result.stdout + compile_result.stderr
    result = subprocess.run(["vvp", image], text=True, capture_output=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr
    for section in ("140 PHASES", "16 TAP BURST", "CONCURRENT WRAPS", "HELD CHORD SHIFT PRIORITY",
                    "STOPPED RESET AND OVERFLOW"):
        assert f"CAPTURE {section} PASS" in result.stdout
