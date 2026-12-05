"""Replay the actual production JSON and the source against an independent FIFO oracle."""
import json
from pathlib import Path
import re
import shutil
import subprocess

import pytest

from shamaos.synthesis import synthesize_json
from test_input_eviction import Queue, write_cases

ROOT = Path(__file__).resolve().parents[1]
DEPTH = 16


def assert_raw_capture_boundary(module):
    """Every raw data bit first reaches its own real register on the raw clock."""
    raw_bits = [bit for name in ("kb_rows", "kb_cols", "controller", "event_ack", "event_ack_data")
                for bit in module["ports"][name]["bits"]]
    outputs = {bit for port in module["ports"].values() if port["direction"] == "output"
               for bit in port["bits"]}
    consumers = {}
    for name, cell in module["cells"].items():
        for pin, bits in cell["connections"].items():
            if pin not in ("Q", "Y"):
                for bit in bits:
                    consumers.setdefault(bit, []).append((name, pin))
    frontier = set()
    for raw_bit in raw_bits:
        pending, seen, first_registers = [raw_bit], set(), set()
        while pending:
            bit = pending.pop()
            if bit in seen:
                continue
            seen.add(bit)
            assert bit not in outputs, "raw input bypasses capture to a public output"
            for name, pin in consumers.get(bit, ()):
                cell = module["cells"][name]
                if cell["type"] == "DFF":
                    assert pin == "D" and cell["connections"]["C"] == module["ports"]["clk"]["bits"]
                    first_registers.add(name)
                else:
                    pending.extend(cell["connections"]["Y"])
        assert len(first_registers) == 1, "raw input reaches history/admission before capture"
        frontier.update(first_registers)
    assert len(raw_bits) == len(frontier) == 53, "the complete input/ACK bundle needs independent capture storage"


def write_snapshot_cases(vectors):
    # Each controller snapshot persists after physical release and can be ACKed
    # by its full payload. Include the reset-reachable sixteen-A/Editor witness.
    with vectors.open("a") as stream:
        queue = Queue(DEPTH, stream)
        for occupancy in range(DEPTH + 1):
            for control in range(10):
                queue.edge(reset=True)
                for _ in range(occupancy):
                    queue.type_key(0)
                mask = 1 << control
                queue.edge(controller=mask)
                queue.edge()
                queue.edge(ack=True, payload=mask << 16 | (0x10 + control))
                queue.edge()
        return queue.edges


@pytest.mark.skipif(any(shutil.which(tool) is None for tool in ("yosys", "iverilog", "vvp")),
                    reason="Yosys and Icarus Verilog required for mapped input transactions")
def test_production_mapped_fifo_preserves_controller_snapshots_and_stored_records(tmp_path):
    source = ROOT / "rtl/shama_input.sv"
    bench = ROOT / "tests/rtl/input_eviction_tb.sv"
    mapped = synthesize_json([source], top="shama_input", output_json=tmp_path / "input.json", repo_root=ROOT)
    module = json.loads(mapped.read_bytes())["modules"]["shama_input"]
    assert_raw_capture_boundary(module)
    names = [f"fifo[{i}]" for i in range(DEPTH)]
    assert all(len(module["netnames"][name]["bits"]) == 26 for name in names)
    probes = [f"assign observed[{37 + 26 * i}+:26]=dut.\\{name} ;" for i, name in enumerate(names)]
    (tmp_path / "fifo_slot_probes.svh").write_text("\n".join(probes) + "\n")

    # Yosys writes combinational primitives directly. Read the production Liberty
    # file so the generated Verilog also uses its actual positive-edge DFF model.
    subprocess.run(["yosys", "-Qq", "-p", f'read_liberty "{ROOT.as_posix()}/synth/redstone.lib"; '
                    "read_json input.json; write_verilog -noattr mapped.v"], cwd=tmp_path,
                   capture_output=True, text=True, check=True, timeout=60)
    vectors = tmp_path / "vectors.hex"
    edges = write_cases(vectors, DEPTH) + write_snapshot_cases(vectors)
    for variant, files in (("source", [str(source)]),
                           ("mapped", ["-DSHAMA_INPUT_MAPPED", "mapped.v", str(ROOT / "rtl/shama_native_cells.svh")])):
        subprocess.run(["iverilog", "-g2012", "-I", str(ROOT / "rtl"), "-s", "input_eviction_tb", "-o", variant, *files, str(bench)],
                       cwd=tmp_path, capture_output=True, text=True, check=True, timeout=60)
        result = subprocess.run(["vvp", variant, "+VECTORS=vectors.hex"], cwd=tmp_path,
                                capture_output=True, text=True, timeout=180)
        assert result.returncode == 0, f"{variant}\n{result.stdout}{result.stderr}"
        assert f"FIFO TRANSACTIONS PASS depth={DEPTH} edges={edges}" in result.stdout


@pytest.mark.skipif(any(shutil.which(tool) is None for tool in ("yosys", "iverilog", "vvp")),
                    reason="Yosys and Icarus Verilog required for mapped input timing model")
def test_mapped_ack_and_key_epoch_settles_within_raw_clock_budget(tmp_path):
    """A zero-wire gate model is a necessary gate, not native qualification."""
    synthesize_json([ROOT / "rtl/shama_input.sv"], top="shama_input",
                    output_json=tmp_path / "input.json", repo_root=ROOT)
    subprocess.run(["yosys", "-Qq", "-p", f'read_liberty "{ROOT.as_posix()}/synth/redstone.lib"; '
                    "read_json input.json; write_verilog -noattr mapped.v"], cwd=tmp_path,
                   capture_output=True, text=True, check=True, timeout=60)
    mapped = (tmp_path / "mapped.v").read_text()
    head, logic = mapped.split("module shama_input(", 1)
    delayed = {2: 0, 3: 0}

    def local_delay(match):
        lhs, expression = match.groups()
        if expression.startswith("~("):
            delay = 3  # Measured local NAND/NOR; external routes are omitted.
        elif expression.startswith("~"):
            delay = 2
        else:
            return match.group(0)
        delayed[delay] += 1
        return lhs.replace("assign ", f"assign #{delay} ") + expression

    logic = re.sub(r"(  assign [^\n=]+= )(.*?;)", local_delay, logic)
    assert all(delayed.values()), "the production gate assignments were not delayed"
    assert head.count("IQ <= D;") == 1
    head = head.replace("IQ <= D;", """begin
      if (ack_credit_equivalence_witness.timing_epoch && $time - last_d_change < 8)
        $fatal(1, "raw input setup violation at %m: setup=%0t", $time-last_d_change);
      if (ack_credit_equivalence_witness.timing_epoch &&
          $time-last_d_change < ack_credit_equivalence_witness.minimum_setup)
        ack_credit_equivalence_witness.minimum_setup = $time-last_d_change;
      last_rise = $time;
      seen_rise = 1;
      IQ <= #7 D;
    end""")
    head = head.replace("  reg IQ;", """  reg IQ;
  time last_d_change = 0, last_rise = 0, last_clock_change = 0;
  reg seen_rise = 0, seen_clock = 0;
  always @(D) begin
    if (ack_credit_equivalence_witness.timing_epoch && seen_rise && $time-last_rise < 2)
      $fatal(1, "raw input hold violation at %m: hold=%0t", $time-last_rise);
    if (ack_credit_equivalence_witness.timing_epoch && seen_rise &&
        $time-last_rise < ack_credit_equivalence_witness.minimum_hold)
      ack_credit_equivalence_witness.minimum_hold = $time-last_rise;
    last_d_change = $time;
  end
  always @(C) begin
    if (ack_credit_equivalence_witness.timing_epoch && seen_clock && $time-last_clock_change < 12)
      $fatal(1, "raw input half-period violation at %m");
    if (ack_credit_equivalence_witness.timing_epoch && seen_clock &&
        $time-last_clock_change < ack_credit_equivalence_witness.minimum_half_period)
      ack_credit_equivalence_witness.minimum_half_period = $time-last_clock_change;
    seen_clock = 1;
    last_clock_change = $time;
  end""")
    native = """
module CLOCK_OR(input wire A,B,output wire Y);
  assign #2 Y=A|B;
endmodule
module WRITE_GUARD(input wire A,B,output wire Y);
  assign #2 Y=A&&!B;
endmodule
"""
    (tmp_path / "timed.v").write_text("`timescale 1ns/1ps\n" + head + "module shama_input(" + logic + native)
    witness = ROOT / "experiments/input_epoch_capture/evidence/ack-credit-equivalence-witness.sv"
    subprocess.run(["iverilog", "-g2012", "-DSHAMA_INPUT_MAPPED", "-DSHAMA_INPUT_TIMING",
                    "-s", "ack_credit_equivalence_witness", "-o", "timed", "timed.v", str(witness)],
                   cwd=tmp_path, capture_output=True, text=True, check=True, timeout=60)
    result = subprocess.run(["vvp", "timed"], cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "ACK CREDIT WITNESS PASS" in result.stdout
    assert "URGENT ACK CONSENSUS HAZARD CHECK PASS" in result.stdout
    assert "RAW INPUT TIMING WITNESS PASS" in result.stdout
