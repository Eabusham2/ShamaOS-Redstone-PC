"""Check every CPU streaming round against the independent parallel loader."""
from hashlib import sha256
from pathlib import Path
from random import Random
import shutil
import subprocess

import pytest

from shamaos.sha256 import IV


@pytest.mark.parametrize("structure,lanes,ports", [
    (False, 0, 0), (True, 0, 0), (False, 1, 0), (True, 1, 0),
    (True, 0, 1), (True, 1, 1),
])
def test_two_adder_retirement_and_schedule_reuse(tmp_path,structure,lanes,ports):
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Icarus Verilog required")
    rng = Random(835)
    calls = []
    for length in (80,64,64,80,80,64):
        for m in [bytes(length),b"\xff"*length,bytes(range(length)),
                  *(rng.randbytes(length) for _ in range(6))]:
            digest = sha256(m).digest()
            if length == 80:
                digest = sha256(digest).digest()
            calls.append(f"run({int(length==80)},640'h{m.ljust(80,bytes(1)).hex()},256'h{digest.hex()});")
    initial = "".join(f"{n:08x}" for n in IV)
    source = BENCH.replace("IV_BITS",initial).replace("// calls","\n        ".join(calls))
    source = source.replace("MODE_LANES", str(lanes)).replace("MODE_PORTS", str(ports))
    bench = tmp_path/"stream_feed.sv"
    bench.write_text(source)
    dut = Path(__file__).resolve().parents[1]/"rtl/sha256_compress.sv"
    if structure:
        # Load the real truth tables before selecting the native branch.
        dut = tmp_path/"stream_gates.sv"
        dut.write_text('`include "shama_native_cells.svh"\n`define SYNTHESIS\n'
                       '`include "sha256_compress.sv"\n`undef SYNTHESIS\n')
    exe = tmp_path/"feed.vvp"
    rtl = Path(__file__).resolve().parents[1]/"rtl"
    proc = subprocess.run(["iverilog","-g2012","-I",rtl,"-s","feed","-o",exe,dut,bench],
                          capture_output=True,text=True,timeout=20)
    assert proc.returncode == 0, proc.stderr[-1800:]
    # The structural lane trace evaluates the native carry circuits for
    # every round of 54 inputs. Keep all vectors on slower shared runners.
    seconds = 120 if structure and lanes else 60
    proc = subprocess.run(["vvp",exe],cwd=tmp_path,capture_output=True,text=True,timeout=seconds)
    assert proc.returncode == 0 and "STREAM OK" in proc.stdout,proc.stdout+proc.stderr


BENCH = r"""
module feed;
    localparam [255:0] IV=256'hIV_BITS;
    reg clk=0,rst=1,start=0,take=0,tail=0,long_message=0;
    reg [31:0] input_word;
    reg [1:0] phase;
    reg [2:0] idx;
    reg [255:0] seed;
    reg [511:0] raw;
    wire [31:0] result;
    wire [255:0] working,check_state,reference,completed;
    wire [5:0] step,check_step;
    wire busy,done,executing,ready;
    always #5 clk=~clk;
    sha256_datapath #(.CPU_STREAM(1),.INITIAL(IV),
                      .LOCAL_LANES(MODE_LANES),.LOCAL_PORTS(MODE_PORTS)) tight(
        .clk(clk),.rst(rst),.start(start),.state_in('x),.seed('x),.block_in('x),
        .preloaded(1'b1),.take_word(take),.take_tail(tail),.word_in(input_word),
        .manual(phase==0),.operands('x),.next_a(),.next_e(),.compare_word(),
        .first_block(phase==1),.chained(phase==2),.rehash(phase==3),.long_message(long_message),
        .read_index(idx),.read_word(result),.busy(busy),.done(done),
        .state_out(completed),.debug_state(working),.debug_round(step));
    sha256_compress direct(
        .clk(clk),.rst(rst),.start(start),.block_in(raw),.state_in(seed),
        .busy(executing),.done(ready),.state_out(reference),
        .debug_round(check_step),.debug_state(check_state));

    task automatic run(input reg longer, input reg [639:0] msg, input reg [255:0] expected);
        integer i,j,k;
        begin
            phase=0;long_message=longer;
            for(i=0;i<(longer?20:16);i=i+1) begin
                input_word='x;take=0;tail=0;
                repeat((3*i+7)%4) @(negedge clk);
                input_word=msg[639-32*i-:32];take=i<16;tail=i>=16;
                @(negedge clk);
            end
            take=0;tail=0;input_word='x;
            for(j=1;j<=(longer?3:2);j=j+1) begin
                phase=j;start=1;
                seed=j==2?reference:IV;
                if(j==1) raw=msg[639:128];
                if(j==2) raw=longer?{msg[127:0],8'h80,312'b0,64'd640}:{8'h80,440'b0,64'd512};
                if(j==3) raw={reference,8'h80,184'b0,64'd256};
                @(negedge clk);
                start=0;
                for(i=0;i<64;i=i+1) begin
                    if(!busy || !executing || done || ready || working!==check_state ||
                       check_step!==step || step!==i || ^working===1'bx)
                        $fatal(1,"phase %0d round %0d state mismatch",j,i);
                    idx=i%8;
                    @(negedge clk);
                end
                if(busy || executing || !done || !ready || reference!==completed)
                    $fatal(1,"publication at phase %0d",j);
            end
            phase=0;
            for(k=0;k<8;k=k+1) begin
                idx=k;
                repeat(k%3+1) begin
                    @(negedge clk);
                    if(result!==expected[255-32*k-:32] || busy || done)
                        $fatal(1,"digest word or hold mismatch at %0d",k);
                end
            end
        end
    endtask

    initial begin
        phase=0;idx=0;
        repeat(2) @(negedge clk);
        rst=0;
        // Abort into reset with a partly drained tail, then start a fresh block.
        take=1;input_word='1;
        repeat(16) @(negedge clk);
        take=0;tail=1;
        repeat(4) @(negedge clk);
        tail=0;start=1;phase=1;long_message=1;
        @(negedge clk);start=0;
        repeat(50) @(negedge clk);
        rst=1;@(negedge clk);
        if(busy || done || step!==0 || completed!==0) $fatal(1,"reset");
        rst=0;
        // calls
        $display("STREAM OK");
        $finish;
    end
endmodule
"""
