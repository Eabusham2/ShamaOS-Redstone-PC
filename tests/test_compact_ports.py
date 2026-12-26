"""Bind just the real port declarations and outer assignments. No component mapping."""
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

import pytest

from shamaos import system_build as system
from shamaos.input_schedule import InputSchedule, bind_panel_clocks, verify_panel_links
from shamaos.stack_links import verify_stack_links

ROOT = Path(__file__).resolve().parents[1]


def _ports(tmp_path):
    yosys = shutil.which("yosys", path=str(Path(sys.executable).parent)) or shutil.which("yosys")
    if not yosys or not shutil.which("iverilog"):
        pytest.skip("interface elaboration requires Icarus and Yosys")
    sources = system._private_store_sources([ROOT / path for path in system.SOC_RTL_FILES], ROOT)
    text = subprocess.check_output(
        ["iverilog", "-g2012", "-DSYNTHESIS", "-I", "rtl", "-E", "-o", "-", *sources],
        cwd=ROOT, text=True)
    text = re.sub(r"//[^\n]*|/\*.*?\*/", "", text, flags=re.S)
    declarations = {name: rest for name, rest in re.findall(r"\bmodule\s+(\w+)\b(.*?)\bendmodule\b", text, re.S)}
    names = [top for _, top in (*system.PARTITION_SPECS, *system.INPUT_HELPERS)]
    names.extend(("shama_stack_bank", "shama_input_pulse_bank", "DFF_CLOCK_RECEIPT"))
    source = tmp_path / "ports.sv"
    with source.open("w") as stream:
        for name in names:
            header = declarations[name].split(";", 1)[0]
            print(f"(* blackbox *) module {name}{header}; endmodule", file=stream)
        print("module shama_soc" + declarations["shama_soc"] + "endmodule", file=stream)
    # Only the wiring between the opaque ports is elaborated, with no
    # technology mapping, cell placement, checkpoints or world data.
    cmd = "read_verilog -sv ports.sv; hierarchy -check -top shama_soc; proc; opt_clean; write_json ports.json"
    subprocess.run([yosys, "-q", "-p", cmd], cwd=tmp_path, check=True, timeout=20)
    return tmp_path / "ports.json"


def test_compact_source_wiring(tmp_path):
    initial = _ports(tmp_path)
    module = json.loads(initial.read_bytes())["modules"]["shama_soc"]
    assert verify_stack_links(module, full=True)["private_signals"] == 516
    assert verify_panel_links(module) == InputSchedule(0, 1)
    selected = InputSchedule(8, 15)
    rebound = bind_panel_clocks(initial, tmp_path/"bound.json", selected)
    actual = json.loads(rebound.read_bytes())["modules"]["shama_soc"]
    assert verify_stack_links(actual, full=True)["private_signals"] == 516
    assert verify_panel_links(actual) == selected
    changed = {(name, pin) for name, cell in actual["cells"].items()
               for pin, bits in cell["connections"].items() if bits != module["cells"][name]["connections"][pin]}
    assert changed == {("u_input_capture", "clk"), ("u_input_capture", "queue_clk"), ("u_input", "clk")}
    # Faults are introduced one at a time into the original, elaborated pins.
    from copy import deepcopy
    for fault in ("clock", "extra", "short", "swap", "reset", "detached", "alias", "public"):
        broken = deepcopy(actual)
        nets = {k: cell["connections"] for k, cell in broken["cells"].items()}
        bridge = nets["u_input_capture"]
        if fault == "clock":
            nets["u_input"]["clk"] = bridge["clk"]
        elif fault == "extra":
            nets["u_cpu"]["stray"] = bridge["queue_clk"]
        elif fault == "short":
            nets["u_panel_sample"]["sample"].pop()
        elif fault == "swap":
            nets["u_input"]["kb_cols"].reverse()
        elif fault == "reset":
            bridge["rst"] = nets["u_clock_control"]["rst"]
        elif fault == "detached":
            bridge["input_busy"] = ["0"]
        elif fault == "alias":
            nets["u_services"]["tap"] = bridge["controller_out"]
        else:
            broken["ports"]["tap"] = dict(direction="output", bits=bridge["clk"])
        with pytest.raises(ValueError):
            verify_panel_links(broken)
