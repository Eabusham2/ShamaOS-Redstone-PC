"""Verify the production bridge's row staging, latch guards and storage cost."""
from collections import Counter
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]
RTL = ROOT / "rtl"

# A separate, full-width pending row models the original double-buffer
# behavior. The old output is observable at final acceptance and through
# setup, backpressure, unlock and relock. While the locks are closed the
# new output pins may transport the uncommitted partial row directly.
BENCH = r"""
module guarded_staging #(parameter integer W=320, H=180, parameter bit UPRIGHT=1);
    localparam integer B=(W%32==0)?32:1;
    localparam integer I=(W*H>1)?$clog2(W*H):1;
    localparam integer R=(H>1)?$clog2(H):1;
    reg clk=0, rst=1, pixel_valid=0, row_ready=0;
    reg [I-1:0] pixel_index=0;
    wire [R-1:0] pixel_row=pixel_index/W;
    wire [(W>B?$clog2(W/B):1)-1:0] pixel_column=(pixel_index/B)%(W/B);
    reg [B-1:0] pixel_data=0;
    wire pixel_ready,pixel_drained,row_commit;
    wire [H-1:0] row_select;
    wire [W-1:0] row_data;
    wire [R-1:0] row_index;
    shama_display_bridge #(.WIDTH(W),.HEIGHT(H),.UPRIGHT_PANEL(UPRIGHT)) dut(.*);

    reg [W-1:0] pending_data, latched_data;
    reg [R-1:0] visible_index;
    reg waiting, pulse, pending;
    reg [31:0] random_word = 32'h8fe3d7a7;
    integer accepted=0, count=0;
    task automatic tick(input bit reset, valid, ready, input reg [I-1:0] index,
                        input reg [B-1:0] data);
        integer slot, row;
        reg [H-1:0] strobes;
        reg [W-1:0] expected;
        begin
            rst=reset; pixel_valid=valid; row_ready=ready;
            pixel_index=index; pixel_data=data;
            #1;
            if (!reset && (pulse || waiting) && row_data!==latched_data)
                $fatal(1,"combinational path to the panel during a hold");
            if(reset) begin
                visible_index=0; pending_data=0; latched_data=0;
                waiting=0; pulse=0; pending=0;
            end else if (waiting) begin
                if(ready) begin
                    waiting=0; pulse=1; pending=0; pending_data=0;
                end
            end else if (pulse) pulse=0;
            else if (valid) begin
                accepted=accepted+1;
                slot=(index/B)%(W/B);
                row=index/W;
                pending=1;
                pending_data[slot*B+:B]=(UPRIGHT && ((H-1-row)%2==0)) ? ~data : data;
                if (slot==W/B-1) begin
                    latched_data=pending_data;
                    visible_index=row;
                    waiting=1;
                end
            end
            clk=1; #1;
            strobes='0;
            if (pulse && visible_index<H) strobes[visible_index]=1;
            expected=(pending && !waiting) ? pending_data : latched_data;
            if (row_select!==strobes || row_index!==visible_index || row_data!==expected ||
                row_commit!==pulse || pixel_ready!==(!waiting && !pulse) ||
                pixel_drained!==(!pending && !pulse))
                $fatal(1,"bridge mismatch edge=%0d address=%0d row=%0d pending=%b wait=%b pulse=%b",
                       count,index,visible_index,pending,waiting,pulse);
            clk=0; #1;
            count=count+1;
            random_word={random_word[30:0],random_word[31]^random_word[21]^random_word[1]^random_word[0]};
        end
    endtask

    initial begin
        tick(1,0,0,0,0);
        // All input codes, including invalid encodings and the low bits
        // of packed pixel indices. Exercise stalls and both guard edges.
        for(integer k=0;k<(1<<I);k=k+1) begin
            if (waiting) begin
                repeat(random_word[4:3]) tick(0,1,0,~k,~random_word);
                tick(0,1,1,~k,random_word);
                tick(0,1,1,~k,~random_word);
            end
            tick(0,1,random_word[0],k,random_word);
        end
        if (accepted!=(1<<I)) $fatal(1,"address sweep missed a word");

        // An isolated last beat must not retain data from the previous
        // row. Repeated and out-of-order writes update just their slots.
        tick(1,1,1,0,'1);
        for(integer k=0;k<W;k=k+B) tick(0,1,0,k,'1);
        tick(0,0,1,'x,'x); tick(0,1,1,W-B,0);
        tick(0,1,0,W*H-B,'1); tick(0,0,1,'x,'x); tick(0,0,0,'x,'x);
        if(W/B>2) begin
            tick(0,1,1,B,random_word); tick(0,1,1,0,random_word);
            tick(0,1,1,B,~random_word); tick(0,0,1,'x,'x);
            tick(0,1,1,W-B,random_word);
            tick(0,1,1,0,'1); tick(1,1,1,0,'1);
        end
        repeat(8192) tick(random_word[15:9]==17,random_word[4],random_word[21],
                          random_word[23:5], random_word);
        $display("GUARDED STAGING PASS");
        $finish;
    end
endmodule
"""


@pytest.mark.parametrize("width,height,upright", [
    (320, 180, 1), (320, 180, 0), (96, 17, 1), (32, 16, 0),
    (37, 23, 1), (8, 5, 1), (1, 1, 1),
])
def test_guarded_panel_on_every_accepted_address(tmp_path, width, height, upright):
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("guarded bridge simulation requires Icarus")
    bench = tmp_path / "staging.sv"
    bench.write_text(BENCH)
    binary = tmp_path / "staging.vvp"
    result = subprocess.run([
        "iverilog", "-g2012", "-I", RTL, "-s", "guarded_staging", "-o", binary,
        f"-Pguarded_staging.W={width}", f"-Pguarded_staging.H={height}",
        f"-Pguarded_staging.UPRIGHT={upright}", RTL / "shama_compact_display.svh", bench,
    ], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr[-1000:]
    run = subprocess.run(["vvp", binary], capture_output=True, text=True, timeout=40)
    assert run.returncode == 0 and "GUARDED STAGING PASS" in run.stdout, run.stdout + run.stderr


def test_guarded_panel_uses_one_registered_row_and_two_levels_of_guards(tmp_path):
    exe = shutil.which("yosys", path=str(Path(sys.executable).parent)) or shutil.which("yosys")
    if not exe:
        pytest.skip("bridge structure check requires Yosys")
    output = tmp_path / "bridge.json"
    # Stop at the source-level processes. No technology map or placement.
    script = ("read_verilog -sv -defer -I rtl rtl/shama_compact_display.svh; "
              "hierarchy -check -top shama_display_bridge; proc; opt -fast; check -assert; "
              f'write_json "{output}"')
    result = subprocess.run([exe, "-Qq", "-p", script], cwd=ROOT, capture_output=True,
                            text=True, timeout=30)
    assert result.returncode == 0, result.stderr[-1200:]
    design = json.loads(output.read_bytes())["modules"]["shama_display_bridge"]
    ports = {k: v["bits"] for k, v in design["ports"].items()}
    cells = list(design["cells"].values())
    regs = [c["connections"] for c in cells if "dff" in c["type"]]
    assert all(r["CLK"] == ports["clk"] for r in regs)
    stored = [q for r in regs for q in r["Q"]]
    # 320 columns + 8 address bits + the three handshake bits.
    assert len(stored) == len(set(stored)) == 331
    assert set(ports["row_data"] + ports["row_index"] + ports["row_commit"]) <= set(stored)
    guards = {c["connections"]["Y"][0]: c["connections"] for c in cells if c["type"] == "WRITE_GUARD"}
    assert len(guards) == 180 + 12
    banks = Counter()
    offsets = {}
    for i, pin in enumerate(ports["row_select"]):
        gate = guards[pin]
        bank, = gate["A"]
        assert guards[bank]["A"] == ports["row_commit"]
        banks[bank] += 1
        assert offsets.setdefault(i % 16, gate["B"]) == gate["B"]
    assert sorted(banks.values()) == [4] + [16]*11
    assert len({guards[b]["B"][0] for b in banks}) == 12
    assert len({b[0] for b in offsets.values()}) == 16
