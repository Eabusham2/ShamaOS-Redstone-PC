"""Check the paired read buses and the native panel's base-four address decoder."""
from collections import Counter
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from test_input_compaction import run_bench


ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("source,top,store,select,depth,width", [
    ("shama_compact_input.svh", "shama_input", "compact_fifo", "present", 16, 17),
    ("shama_input_capture.sv", "shama_input_capture", "payload", "selected", 32, 26),
])
def test_each_read_gate_joins_same_bit_of_adjacent_slots(tmp_path, source, top, store, select, depth, width):
    yosys = shutil.which("yosys", path=str(Path(sys.executable).parent)) or shutil.which("yosys")
    if not yosys:
        pytest.skip("Yosys required for the source-level wiring check")
    output = tmp_path / "pairs.json"
    script = (f"read_verilog -sv -defer -I rtl rtl/{source}; hierarchy -check -top {top}; "
              f'proc; opt -fast; check -assert; write_json "{output}"')
    subprocess.run([yosys, "-Qq", "-p", script], cwd=ROOT, check=True, timeout=30)
    module = json.loads(output.read_bytes())["modules"][top]
    nets = module["netnames"]
    enables = nets[select]["bits"]
    words = [nets[f"{store}[{i}]"]["bits"] for i in range(depth)]
    cells = module["cells"].values()
    state = {bit for c in cells if "dff" in c["type"] for bit in c["connections"]["Q"]}
    stored = {bit for word in words for bit in word}
    assert len(stored) == depth * width and stored <= state
    assert len(set(enables)) == depth
    pairs = Counter(tuple(c["connections"][pin][0] for pin in "ABCD")
                    for c in cells if c["type"] == "AO22")
    for i in range(0, depth, 2):
        for b in range(width):
            assert pairs[words[i][b], enables[i], words[i+1][b], enables[i+1]] == 1


def test_all_pair_addresses_have_exact_one_hot_remainders(tmp_path):
    run_bench(tmp_path, "shama_compact_display.svh", "decoder", r"""
module decoder;
    reg [15:0] pixel_index;
    shama_display_bridge dut(.pixel_index(pixel_index));
    integer beat, stage, prefix;
    initial begin
        // Include the 248 beats beyond the visible screen. They must still
        // have their own row number so no in-range lamp is selected.
        for(beat=0;beat<2048;beat=beat+1) begin
            pixel_index=beat*32;
            #1;
            for(stage=0;stage<=4;stage=stage+1) begin
                prefix=beat>>(9-2*stage);
                if(dut.native_address.remainder[stage] !== (5'b1 << (prefix%5)))
                    $fatal(1,"wrong remainder at beat %0d stage %0d",beat,stage);
            end
            if(dut.address_row!==beat/10 || dut.selected_word!==(10'b1<<(beat%10)))
                $fatal(1,"wrong row or word at beat %0d",beat);
        end
        $display("decoder PASS");
        $finish;
    end
endmodule
""")
