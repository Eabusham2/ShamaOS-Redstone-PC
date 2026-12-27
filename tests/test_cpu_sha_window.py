"""The CPU staging path must feed the same rounds as a parallel block load."""
from pathlib import Path
from random import Random
import shutil
import subprocess

import pytest


def test_cpu_message_load_stalls_and_reuses_schedule(tmp_path):
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Icarus Verilog is required for the SHA datapath")
    rng = Random(77)
    trials = [f"        compare(256'h{rng.getrandbits(256):064x}, 512'h{rng.getrandbits(512):0128x});"
              for _ in range(8)]
    source = tmp_path / "stream.sv"
    source.write_text(BENCH.replace("// vectors", "\n".join(trials)))
    rtl = Path(__file__).resolve().parents[1] / "rtl" / "sha256_compress.sv"
    binary = tmp_path / "stream.vvp"
    subprocess.run(["iverilog", "-g2012", "-s", "stream", "-o", binary, rtl, source],
                   timeout=20, check=True, capture_output=True)
    run = subprocess.run(["vvp", binary], cwd=tmp_path, timeout=15, capture_output=True, text=True)
    assert run.returncode == 0 and "WINDOW PASS" in run.stdout, run.stdout + run.stderr


BENCH = r"""
module stream;
    reg clk=0, rst=1, start=0, load=0;
    reg [31:0] word_in;
    reg [255:0] seed;
    reg [511:0] block_data;
    wire [31:0] compare_word;
    wire [255:0] result, expected, debug, debug_ref;
    wire [5:0] round, round_ref;
    wire busy, busy_ref, done, done_ref;
    always #5 clk=~clk;
    sha256_window serial(
        .clk(clk), .rst(rst), .start(start), .state_in(seed), .seed(seed),
        .block_in(~block_data), .preloaded(1'b1), .take_word(load), .word_in(word_in),
        .manual(busy), .operands({320{1'bx}}), .next_a(), .next_e(),
        .compare_word(compare_word), .busy(busy), .done(done), .state_out(result),
        .debug_state(debug), .debug_round(round)
    );
    sha256_compress parallel_core(
        .clk(clk), .rst(rst), .start(start), .state_in(seed), .block_in(block_data),
        .busy(busy_ref), .done(done_ref), .state_out(expected),
        .debug_state(debug_ref), .debug_round(round_ref)
    );
    task automatic compare(input [255:0] s, input [511:0] block);
        integer i;
        begin
            seed=s;
            block_data=block;
            for(i=0; i<16; i=i+1) begin
                load=0;
                word_in='x;
                repeat((i*7)%5) @(negedge clk);
                // Eight accepted loads replace exactly the comparison word lane.
                if(i>=8 && compare_word!==block[511-(i-8)*32-:32])
                    $fatal(1,"word lane changed across a stall");
                load=1;
                word_in=block[511-i*32-:32];
                @(negedge clk);
            end
            start=1;
            word_in='x;
            @(negedge clk);
            start=0;
            for(i=0; i<64; i=i+1) begin
                load=i[0];
                if (busy!==1 || done!==0 || round!==i || debug!==debug_ref ||
                    busy!==busy_ref || done!==done_ref || round!==round_ref || result!==expected)
                    $fatal(1,"round mismatch %0d",i);
                @(negedge clk);
            end
            load=0;
            if(busy!==0 || done!==1 || result!==expected || ^result===1'bx)
                $fatal(1,"publication mismatch");
        end
    endtask
    initial begin
        repeat(2) @(negedge clk);
        rst=0;
        word_in='1; load=1;
        repeat(7) @(negedge clk);
        rst=1;
        @(negedge clk);
        rst=0;
        // vectors
        $display("WINDOW PASS");
        $finish;
    end
endmodule
"""
