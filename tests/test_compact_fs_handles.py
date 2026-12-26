"""All ownership bits and priority cases against the indexed reference."""
from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.mark.skipif(not shutil.which("iverilog") or not shutil.which("vvp"),
                    reason="Icarus Verilog required for filesystem handle testing")
def test_all_file_slots_and_owners(tmp_path):
    rtl = Path(__file__).resolve().parents[1] / "rtl"
    binary = tmp_path / "handles.vvp"
    compiled = subprocess.run([
        "iverilog", "-g2012", "-I", rtl, "-s", "tb_compact_fs_handles", "-o", binary,
        rtl / "shama_fs_accel.sv", rtl / "tb_compact_fs_handles.sv",
    ], capture_output=True, text=True, timeout=15)
    assert compiled.returncode == 0, compiled.stdout + compiled.stderr
    result = subprocess.run(["vvp", binary], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "SHAMAFS 64 SLOTS 16 OWNERS PASS" in result.stdout
