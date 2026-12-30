"""Compare actual 32-slot reader logic independently of any memory layout."""
from collections import Counter
from functools import lru_cache
import json
from pathlib import Path
import shutil
import sys

import pytest

from shamaos.hardware.logic import normalize_cell_type
from shamaos.hardware.register_timing import _GATE
from shamaos.synthesis import synthesize_json


ROOT = Path(__file__).resolve().parents[1]
RTL = ROOT/"rtl"
HEADER = """
module readout(input queue_clk,queue_reset,input [31:0] issued,
 input [831:0] payload_bus, output reg [31:0] received, output [7:0] rows_out, cols_out, output [9:0] controller_out);
 (* async_reg = "true", keep *) reg [31:0] token_meta, token_sync;
 wire [25:0] payload [0:31];
 for(genvar k=0;k<32;k++) assign payload[k]=payload_bus[26*k+:26];
"""

# Indexed read used before the decoded input fanout. Both versions have
# exactly the same two synchronization stages and output bus.
REFERENCE = """
    reg [4:0] read_index;
    (* keep *) reg [25:0] presented;
    assign {controller_out, cols_out, rows_out} = presented;
    always @(posedge queue_clk) begin
        if (queue_reset) begin
            token_meta <= 0;
            token_sync <= 0;
            received <= 0;
            read_index <= 0;
            presented <= 0;
        end else begin
            token_meta <= issued;
            token_sync <= token_meta;
            if (token_sync[read_index] != received[read_index]) begin
                presented <= payload[read_index];
                received[read_index] <= token_sync[read_index];
                read_index <= read_index + 1'b1;
            end
        end
    end
endmodule
"""


def _measure(module):
    drivers = {}
    cells = list(module["cells"].values())
    for cell in cells:
        for pin in ("Q","Y"):
            for bit in cell["connections"].get(pin, ()):
                assert bit not in drivers
                drivers[bit] = cell

    @lru_cache(None)
    def longest(bit):
        if bit not in drivers:
            return 0
        cell = drivers[bit]
        kind = normalize_cell_type(cell["type"])
        if kind == "DFF":
            return 0
        return _GATE[kind] + max(longest(b) for p,bs in cell["connections"].items()
                                 if p not in ("Q","Y") for b in bs)

    counts = Counter(cell["type"] for cell in cells)
    assert counts["DFF"] == 127
    depth = max(longest(c["connections"]["D"][0]) for c in cells if c["type"]=="DFF")
    return len(cells),depth


def test_whole_capture_reader_with_all_26_lanes(tmp_path):
    yosys = shutil.which("yosys",path=str(Path(sys.executable).parent)) or shutil.which("yosys")
    if not yosys:
        pytest.skip("requires Yosys for the isolated reader")
    source = (RTL/"shama_input_capture.sv").read_text()
    current = source[source.index("    reg [4:0] read_index;"):]
    results = []
    for name,body in (("indexed",REFERENCE),("decoded",current)):
        unit = tmp_path / (name+".sv")
        output = unit.with_suffix(".json")
        unit.write_text((RTL/"shama_native_cells.svh").read_text()+
                        (RTL/"shama_input_cells.svh").read_text()+HEADER+body)
        synthesize_json([unit], top="readout", output_json=output, repo_root=ROOT, yosys=yosys)
        results.append(_measure(json.loads(output.read_bytes())["modules"]["readout"]))
    (before,old_delay),(after,new_delay) = results
    assert after < before and new_delay < old_delay, results
    output = tmp_path/"compact-reader.json"
    synthesize_json([tmp_path/"decoded.sv"], top="readout", output_json=output,
                    repo_root=ROOT, yosys=yosys, mapping_mode="abc-capture")
    compact = _measure(json.loads(output.read_bytes())["modules"]["readout"])
    assert compact[0] < after and compact[1] <= new_delay, (results, compact)
    results.append(compact)
    print("capture reader (cells, logic ticks)", results)
