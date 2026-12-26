"""Boundary and stall behavior of the service controller's physical allocator."""
from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.mark.skipif(not shutil.which("iverilog") or not shutil.which("vvp"),
                    reason="Icarus Verilog required for allocator transactions")
def test_service_page_runs_and_pointer_rejection(tmp_path):
    rtl = Path(__file__).resolve().parents[1] / "rtl"
    image = tmp_path / "services.vvp"
    compiled = subprocess.run([
        "iverilog", "-g2012", "-I", rtl, "-s", "tb_compact_services", "-o", image,
        rtl / "shama_services.sv", rtl / "tb_compact_services.sv",
    ], text=True, capture_output=True, timeout=20)
    assert compiled.returncode == 0, compiled.stdout + compiled.stderr
    result = subprocess.run(["vvp", image], text=True, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "COMPACT SERVICES FRAGMENTATION ALIASES STALLS RESET TABLE PASS" in result.stdout
