"""Check the SHA tap wiring and all externally visible streaming signals."""
from pathlib import Path
import shutil
import subprocess

import pytest

from shamaos.sha256 import IV
from test_cpu_compaction import _prove

RTL = Path(__file__).resolve().parents[1]/"rtl"


def test_wired_taps_equal_the_standard_rotations_and_shifts(tmp_path):
    text = (RTL/"sha256_compress.sv").read_text()
    functions = text[text.index("    function automatic logic [31:0] bsig0"):
                     text.index("    function automatic logic [31:0] kval")]
    _prove(tmp_path, """
module verify(input [31:0] x,output mismatch);
""" + functions + """
    function automatic [31:0] rotate(input [31:0] v,input integer shift);
        rotate=(v>>shift)|(v<<(32-shift));
    endfunction
    assign mismatch =
        bsig0(x)!=(rotate(x,2)^rotate(x,13)^rotate(x,22)) ||
        bsig1(x)!=(rotate(x,6)^rotate(x,11)^rotate(x,25)) ||
        ssig0(x)!=(rotate(x,7)^rotate(x,18)^(x>>3)) ||
        ssig1(x)!=(rotate(x,17)^rotate(x,19)^(x>>10));
endmodule
""")


def test_every_edge_preserves_manual_results_and_busy_state(tmp_path):
    if not (shutil.which("iverilog") and shutil.which("vvp")):
        pytest.skip("Icarus Verilog required")
    bench = tmp_path/"compare.sv"
    bench.write_text(BENCH.replace("IV_DATA", "".join(f"{v:08x}" for v in IV)))
    binary = tmp_path/"compare.vvp"
    proc = subprocess.run(["iverilog", "-g2012", "-I", RTL, "-s", "compare", "-o", binary, bench],
                          text=True, capture_output=True, timeout=20)
    assert proc.returncode == 0, proc.stderr[-1500:]
    run = subprocess.run(["vvp", binary], text=True, capture_output=True, timeout=25)
    assert run.returncode == 0 and "LANES PASS" in run.stdout, run.stdout + run.stderr


BENCH = """
`include "shama_native_cells.svh"
`define SYNTHESIS
`include "sha256_compress.sv"
`undef SYNTHESIS
module compare;
    reg clk=0, rst, start, take_word, take_tail, manual;
    reg [1:0] phase;
    reg [2:0] read_index;
    reg [31:0] word_in;
    reg [319:0] operands;
    integer tick, position;
    wire [1159:0] state [0:2];
    for (genvar n=0;n<3;n++) begin : variants
        wire [31:0] next_a,next_e,compare_word,read_word;
        wire busy,done;
        wire [5:0] debug_round;
        wire [255:0] state_out,debug_state;
        sha256_datapath #(.CPU_STREAM(1),.INITIAL(256'hIV_DATA),
                          .LOCAL_LANES(n!=0),.LOCAL_PORTS(n==2)) dut(
            .clk,.rst,.start,.state_in(256'd0),.seed(256'd0),.block_in(512'd0),
            .preloaded(1'b1),.take_word,.take_tail,.word_in,.manual,.operands,
            .first_block(phase==0),.chained(phase==1),.rehash(phase==2),
            .long_message(tick[8]),.read_index,.read_word,.next_a,.next_e,
            .compare_word,.busy,.done,.debug_round,.debug_state,.state_out);
        assign state[n]={dut.schedule,state_out,debug_state,next_a,next_e,
                         compare_word,read_word,busy,done,debug_round};
    end

    task automatic check;
        if (tick>=21 && (^state[0]===1'bx || state[1]!==state[0] || state[2]!==state[0]))
            $fatal(1,"SHA state or port mismatch at edge %0d clock %b",tick,clk);
    endtask

    initial begin
        // Overwrite all 16 unreset schedule words before comparing.
        // Change manual operands and the read port even while busy.
        for (tick=0;tick<1621;tick=tick+1) begin
            position = tick<21 ? 79 : (tick-21)%80;
            phase = tick<21 ? 0 : ((tick-21)/80)%3;
            rst = tick==0 || tick==313 || tick==650;
            start = position==0 || position==18;
            manual = tick<21 || position>=64;
            take_word = tick<21 || position%3==1;
            take_tail = tick>=21 && position%5==2;
            word_in=$random;
            read_index=$random;
            for(integer i=0;i<10;i++) operands[32*i+:32]=$random;
            #2; check();
            clk=1; #2; check();
            clk=0; #2;
        end
        $display("LANES PASS");
        $finish;
    end
endmodule
"""
