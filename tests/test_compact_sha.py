"""Check the shared native compression unit independently of the CPU loader."""
import hashlib
from pathlib import Path
from random import Random
import shutil
import subprocess

import pytest

from shamaos.sha256 import IV, _pad, compress

ROOT = Path(__file__).resolve().parents[1]


def _hex(state):
    return "".join(f"{word:08x}" for word in state)


def test_schedule_reload_and_timing_under_reset_and_overlapping_start(tmp_path):
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("requires Icarus Verilog")
    rng = Random(818)
    vectors = []
    for n in (0, 1, 3, 55, 56, 63, 64, 65, 80, 119, 120, 127, 128, 1000):
        message = rng.randbytes(n)
        padded, state = _pad(message), IV
        for offset in range(0, len(padded), 64):
            block = padded[offset:offset+64]
            result = compress(state, block)
            vectors.append(f"        check_block(256'h{_hex(state)},512'h{block.hex()},256'h{_hex(result)});")
            state = result
        assert _hex(state) == hashlib.sha256(message).hexdigest()
    bench = tmp_path / "schedule.sv"
    bench.write_text(BENCH.replace("// vectors", "\n".join(vectors)))
    binary = tmp_path / "schedule.vvp"
    result = subprocess.run(["iverilog", "-g2012", "-s", "schedule_check", "-o", binary,
                             ROOT/"rtl/sha256_compress.sv", bench],
                            cwd=tmp_path, text=True, capture_output=True, timeout=20)
    assert result.returncode == 0, result.stderr[-1500:]
    run = subprocess.run(["vvp", binary], cwd=tmp_path, text=True, capture_output=True, timeout=15)
    assert run.returncode == 0 and "SCHEDULE PASS" in run.stdout, run.stdout + run.stderr


BENCH = r"""
module schedule_check;
    reg clk=0, rst=1, start=0;
    reg [255:0] state_in;
    reg [511:0] block_in;
    wire [255:0] state_out, debug_state;
    wire [5:0] debug_round;
    wire busy, done;
    sha256_compress dut(.*);
    always #5 clk=~clk;

    task automatic check_block(input [255:0] seed, input [511:0] data, input [255:0] expected);
        integer tick;
        reg [255:0] retained;
        begin
            retained=state_out;
            start=1; state_in=seed; block_in=data;
            @(negedge clk);
            if(debug_state!==seed || debug_round!==0 || !busy || done) $fatal(1,"start");
            // Move both input buses and issue other requests while occupied.
            state_in=~seed; block_in=~data;
            for(tick=0; tick<64; tick=tick+1) begin
                if (busy!==1 || done!==0 || debug_round!==tick || state_out!==retained)
                    $fatal(1,"timing or early publication %0d",tick);
                start=(tick%7==0);
                @(negedge clk);
            end
            start=0;
            if (busy!==0 || done!==1 || state_out!==expected) $fatal(1,"result");
        end
    endtask

    initial begin
        repeat(2) @(negedge clk);
        rst=0; start=1; state_in='1; block_in='1;
        repeat(23) @(negedge clk);
        rst=1;
        @(negedge clk);
        if (busy!==0 || done!==0 || debug_round!==0 || debug_state!==0 || state_out!==0)
            $fatal(1,"reset aborted block");
        rst=0;
        // vectors
        @(negedge clk);
        if (done!==0 || busy!==0) $fatal(1,"stale completion");
        $display("SCHEDULE PASS");
        $finish;
    end
endmodule
"""
