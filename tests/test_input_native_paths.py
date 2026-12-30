"""Replay the compact input maps and exercise the native join templates."""
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from shamaos.hardware.logic import template_for
from shamaos.hardware.partition_planner import Graph
from shamaos.hardware.register_timing import _GATE
from shamaos.model import Vec3
from shamaos.system_build import synthesize_partition
from test_compact_input_queue import BENCH, vectors
from test_input_compaction import SLOTS
from test_input_packing import PRODUCER
from test_mchprs_runtime import run_case

ROOT = Path(__file__).resolve().parents[1]
RTL = ROOT / "rtl"


@pytest.mark.parametrize("size", [4, 8])
@pytest.mark.parametrize("packed", [False, True])
def test_input_join_native_delay_on_every_code(size, packed):
    name = f"OR{size}"
    template = template_for(name, narrow=packed, packed=packed)
    origin = Vec3(32, 32, 32)
    pins = {k: origin.offset(p.x, p.y, p.z) for k, p in template.pins.items()}
    result_pin = pins.pop("Y")
    steps, expected = [], []
    previous = False
    for value in range(1 << size):
        for code in (value, 0):
            drive = {key: bool(code & (1 << i)) for i, key in enumerate("ABCDEFGH"[:size])}
            steps.append(dict(drive=drive, ticks=4))
            expected.extend([previous] * (_GATE[name]-1) + [bool(code)] * (5-_GATE[name]))
            previous = bool(code)
    result = run_case(template.emitter(origin, name), pins, {"Y": result_pin, **pins},
                      steps, capture_trace=True)
    assert result["traces"]["Y"] == expected
    for key in pins:
        assert result["traces"][key] == [row["drive"][key] for row in steps for _ in range(4)]


def _mapped(tmp_path, name, registers):
    yosys = shutil.which("yosys", path=str(Path(sys.executable).parent)) or shutil.which("yosys")
    if not yosys or not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Mapped input checks require Yosys and Icarus")
    path = tmp_path / "input.json"
    synthesize_partition(ROOT, name, path, private_stores=True, yosys=yosys)
    module = json.loads(path.read_bytes())["modules"][name]
    assert Graph.read(path, name).cell_count == len(module["cells"])
    kinds = [c["type"] for c in module["cells"].values()]
    assert kinds.count("DFF") == registers
    assert "OR8" in kinds and "OR4" in kinds
    # Keep the native black boxes for Icarus and import the project's
    # positive-edge DFF behavior from the mapping library.
    script = (f'read_json input.json; read_liberty -nooverwrite "{ROOT}/synth/redstone.lib"; '
              'write_verilog -noattr mapped.v')
    subprocess.run([str(Path(yosys).resolve()), "-Qq", "-p", script],
                   cwd=tmp_path, check=True, timeout=30)


def _run(tmp_path, top, source, passed, *params):
    (tmp_path / "bench.sv").write_text(source)
    build = subprocess.run([
        "iverilog", "-g2012", "-s", top, "-o", "input.vvp",
        RTL / "shama_native_cells.svh", RTL / "shama_input_cells.svh", "mapped.v", "bench.sv",
    ], cwd=tmp_path, capture_output=True, text=True, timeout=30)
    assert build.returncode == 0, build.stderr
    run = subprocess.run(["vvp", "input.vvp", *params], cwd=tmp_path, capture_output=True,
                         text=True, timeout=70)
    assert run.returncode == 0 and passed in run.stdout, run.stdout + run.stderr


def test_physical_fifo_map_retains_every_slot_and_ack(tmp_path):
    _mapped(tmp_path, "shama_input", 344)
    # Compare the actual stored 17-bit representation in every slot,
    # including the unused suffix, alongside all 26 visible payload bits.
    probes = "\n".join(f"assign observed[{37+26*i}+:26]={{9'b0,dut.\\compact_fifo[{i}] }};"
                       for i in range(16))
    source = BENCH.replace("shama_input #(.FIFO_DEPTH(DEPTH))", "shama_input").replace(
        "for(genvar i=0;i<DEPTH;i=i+1) assign observed[37+26*i+:26]=dut.fifo[i];", probes)
    edges = vectors(tmp_path / "logical.hex", 16)
    with (tmp_path / "queue.hex").open("w") as out:
        for row in (tmp_path / "logical.hex").read_text().splitlines():
            pins, value = row.split()
            expected = int(value, 16)
            for i in range(16):
                offset = 37 + 26*i
                event = (expected >> offset) & ((1<<26)-1)
                symbol = ((event >> 8) if (event & 255) == 1 else event) & 127
                stored = ((event >> 16) << 7) | symbol
                expected ^= (event ^ stored) << offset
            out.write(f"{pins} {expected:x}\n")
    _run(tmp_path, "compact_queue_tb", source, f"QUEUE PASS {edges}", "+vectors=queue.hex")


def test_physical_capture_map_retains_changes_retries_and_releases(tmp_path):
    _mapped(tmp_path, "shama_input_capture", 1156)
    probes = "wire [25:0] retained [0:31];\n" + "\n".join(
        f"assign retained[{i}]=dut.\\payload[{i}] ;" for i in range(32))
    for top, bench in (("slots", SLOTS), ("producer", PRODUCER)):
        source = bench.replace("dut.payload[", "retained[").replace(
            "shama_input_capture dut(.*);", "shama_input_capture dut(.*);\n" + probes)
        # Mapped DFFs have no implicit simulator initialization. The bench
        # supplies six reset edges before presenting its first real event.
        source = source.replace("changes, resets=0", "changes, resets")
        _run(tmp_path, top, source, f"{top} PASS")
