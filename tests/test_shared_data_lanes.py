"""Check common physical pairs, including the synthesized constant reader."""
from pathlib import Path
import shutil
import subprocess

import pytest

from shamaos.sha256 import K


ROOT = Path(__file__).resolve().parents[1]


def test_structural_constant_reader_selects_every_original_word(tmp_path):
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Icarus required")
    # Load the concrete gate truth tables, then select the same structural
    # branch that Yosys sees. Bypass only the clocked round state.
    source, binary = tmp_path/"lookup.sv", tmp_path/"lookup.vvp"
    source.write_text("""
`include "shama_native_cells.svh"
`define SYNTHESIS
`include "sha256_compress.sv"
module probe;
    sha256_datapath #(.CPU_STREAM(1)) dut();
    integer i;
    initial for (i=0;i<64;i=i+1) begin
        force dut.round=i[5:0];
        #1 $display("%08x",dut.round_k);
        release dut.round;
    end
endmodule
""")
    subprocess.run(["iverilog","-g2012","-I",ROOT/"rtl","-s","probe","-o",binary,source],
                   check=True, capture_output=True, timeout=20)
    result = subprocess.run(["vvp",binary],check=True,capture_output=True,text=True,timeout=20)
    assert tuple(int(word, 16) for word in result.stdout.split()) == tuple(K)


def test_registered_lane_reduces_the_routed_area_with_the_same_state(tmp_path):
    from tools.measure_density import measure, synthesize_json
    import json
    if not shutil.which("yosys"):
        pytest.skip("Yosys required")
    samples = []
    for key, expression in [
        ("separate","assign d[i]=(q[i]&keep)|(data[i]&write);"),
        ("joined","AO22 pair(.A(q[i]),.B(keep),.C(data[i]),.D(write),.Y(d[i]));"),
    ]:
        source = tmp_path/f"{key}.sv"
        source.write_text(f"""`include "shama_native_cells.svh"
        module registered(input clk,keep,write,input [7:0] data,output reg [7:0] q);
        wire [7:0] d;
        for (genvar i=0;i<8;i=i+1) begin : columns
            {expression}
        end
        always @(posedge clk) q <= d;
        endmodule
        """)
        path = tmp_path/f"{key}.json"
        synthesize_json([source], top="registered",
                        output_json=path, mapping_mode="abc-data")
        if key == "joined":
            cells = json.loads(path.read_bytes())["modules"]["registered"]["cells"]
            assert sum(c["type"] == "AO22" for c in cells.values()) == 8
        # The eight-register test does not need full-machine workspace.
        samples.append(measure(path, "registered", tmp_path/key, "dense", reserve_bytes=256 << 20))
    old, new = samples
    assert new["registers"] == old["registers"] == 8
    assert new["occupied_chunks"] < old["occupied_chunks"]
    assert new["unique_blocks"] < old["unique_blocks"]
    assert new["minimum_period_ticks"] <= old["minimum_period_ticks"]
    assert new["minimum_hold_margin_ticks"] > 0
