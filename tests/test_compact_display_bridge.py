"""Cycle equivalence to the pre-compaction bridge, including invalid index codes."""
from hashlib import sha256
from pathlib import Path
import shutil
import subprocess

import pytest


RTL = Path(__file__).resolve().parents[1] / 'rtl'

# Frozen b89a7a2 implementation, executable even in a source ZIP without Git.
ORIGINAL = r"""module shama_display_bridge #(
    parameter integer WIDTH = 320,
    parameter integer HEIGHT = 180,
    parameter bit UPRIGHT_PANEL = 1'b1,
    localparam integer SCAN_BITS = (WIDTH % 32 == 0) ? 32 : 1
)(
    input  logic                  clk,
    input  logic                  rst,
    input  logic                  pixel_valid,
    input  logic [((WIDTH*HEIGHT>1)?$clog2(WIDTH*HEIGHT):1)-1:0] pixel_index,
    input  logic [SCAN_BITS-1:0]  pixel_data,
    output logic                  pixel_ready,
    output logic                  pixel_drained,

    output logic [WIDTH-1:0]      row_data,
    output logic [((HEIGHT>1)?$clog2(HEIGHT):1)-1:0] row_index,
    output logic                  row_commit,
    input  logic                  row_ready
);
    logic waiting_commit,pixels_pending;
    // The upright column torch tower alternates polarity with physical Y.
    // pixel_index addresses the first pixel in the beat, including after a
    // skipped clean row. The least significant bit is the leftmost pixel.
    localparam integer ROW_BEATS = WIDTH / SCAN_BITS;
    wire [(ROW_BEATS > 1 ? $clog2(ROW_BEATS) : 1)-1:0] slot = (pixel_index / SCAN_BITS) % ROW_BEATS;
    wire row_inverted = UPRIGHT_PANEL && (((HEIGHT-1)-(pixel_index/WIDTH)) % 2 == 0);
    wire [SCAN_BITS-1:0] encoded = pixel_data ^ {SCAN_BITS{row_inverted}};
    wire [WIDTH-1:0] completed_row;
    assign completed_row[WIDTH-1 -: SCAN_BITS] = encoded;
    // Decode one write enable per word. The last beat feeds the output
    // register directly, so it does not need a second storage register.
    for (genvar i = 0; i < ROW_BEATS-1; i++) begin : buffer_slot
        logic [SCAN_BITS-1:0] stored;
        always_ff @(posedge clk) begin
            if (rst || (waiting_commit && row_ready)) stored <= '0;
            else if (pixel_valid && pixel_ready && slot == i) stored <= encoded;
        end
        assign completed_row[i*SCAN_BITS +: SCAN_BITS] = stored;
    end

    assign pixel_ready = !waiting_commit;
    // A ready input can accept more data while an earlier row commit is
    // visible. Drained means every accepted pixel has reached that commit,
    // including any partial row still being assembled.
    assign pixel_drained = !pixels_pending && !row_commit;

    always_ff @(posedge clk) begin
        if (rst) begin
            row_data <= '0;
            row_index <= '0;
            row_commit <= 1'b0;
            waiting_commit <= 1'b0;
            pixels_pending <= 1'b0;
        end else begin
            row_commit <= 1'b0;
            if(waiting_commit && row_ready) pixels_pending <= 1'b0;
            else if(pixel_valid && pixel_ready) pixels_pending <= 1'b1;

            if (waiting_commit) begin
                if (row_ready) begin
                    row_commit <= 1'b1;
                    waiting_commit <= 1'b0;
                end
            end else if (pixel_valid && slot == ROW_BEATS-1) begin
                row_data <= completed_row;
                row_index <= pixel_index / WIDTH;
                waiting_commit <= 1'b1;
            end
        end
    end
endmodule
"""

BENCH = r"""
module tb_compare_bridge #(
    parameter integer W=320,H=180,
    parameter bit UPRIGHT=1
);
    localparam integer B=(W%32==0)?32:1;
    localparam integer R=(H>1)?$clog2(H):1;
    localparam integer I=(W*H>1)?$clog2(W*H):1;
    logic clk=0,rst,pixel_valid,row_ready;
    logic [I-1:0] pixel_index;
    logic [B-1:0] pixel_data;
    wire pixel_ready,pixel_drained,row_commit;
    wire [W-1:0] row_data;
    wire [R-1:0] row_index;
    wire ref_ready,ref_drained,ref_commit;
    wire [W-1:0] ref_data;
    wire [R-1:0] ref_index;
    shama_display_bridge #(.WIDTH(W),.HEIGHT(H),.UPRIGHT_PANEL(UPRIGHT)) dut(.*);
    original_bridge #(.WIDTH(W),.HEIGHT(H),.UPRIGHT_PANEL(UPRIGHT)) baseline(
        .clk,.rst,.pixel_valid,.pixel_index,.pixel_data,.row_ready,
        .pixel_ready(ref_ready),.pixel_drained(ref_drained),
        .row_commit(ref_commit),.row_data(ref_data),.row_index(ref_index)
    );
    integer cycles=0,accepted=0;
    logic [31:0] noise=32'h9e3779b9;
    task automatic beat(input logic reset,valid,ready,input logic [I-1:0] index,
                        input logic [B-1:0] payload);
        logic [R-1:0] expected_row;
        begin
            rst=reset;pixel_valid=valid;row_ready=ready;pixel_index=index;pixel_data=payload;
            expected_row=index/W;
            #1;
            if(dut.address_row!==expected_row || dut.slot!==baseline.slot ||
               dut.row_inverted!==baseline.row_inverted || dut.encoded!==baseline.encoded)
                $fatal(1,"address decode mismatch index=%0d row=%0d slot=%0d",index,dut.address_row,dut.slot);
            if(!rst && pixel_valid && pixel_ready) accepted=accepted+1;
            clk=1;
            #1;
            if({row_data,row_index,row_commit,pixel_ready,pixel_drained} !==
               {ref_data,ref_index,ref_commit,ref_ready,ref_drained} ||
               dut.completed_row!==baseline.completed_row ||
               dut.pixels_pending!==baseline.pixels_pending)
                $fatal(1,"state mismatch cycle=%0d index=%0d valid=%b ready=%b",cycles,index,valid,ready);
            clk=0;
            cycles=cycles+1;
            noise={noise[30:0],noise[31]^noise[21]^noise[1]^noise[0]};
        end
    endtask
    initial begin
        beat(1,0,0,0,0);
        // Every input address gets a real acceptance, including every low
        // five-bit offset on packed ports and out-of-panel index encodings.
        for(integer i=0;i<(1<<I);i=i+1) begin
            if(!pixel_ready) beat(0,1,1,~i,noise);
            beat(0,1,noise[7],i,noise);
        end
        if(accepted!=(1<<I)) $fatal(1,"skipped an input index");
        // Repeated writes to one slot, missing slots, invalid final strobes,
        // and a stalled completed row that must not change on newer beats.
        beat(1,0,0,0,0);
        beat(0,1,1,0,'1);
        beat(0,1,1,0,'0);
        beat(0,0,1,W-B,'1);
        beat(0,1,0,W-B,noise);
        repeat(5) beat(0,1,0,noise,~noise);
        beat(0,0,1,'x,'x);
        beat(0,1,1,W*H-1,noise);
        beat(1,1,1,W-B,'1);
        // Also allow invalid inputs to toggle while backpressured and reset
        // in the middle of a partial row or the panel commit pulse.
        repeat(4096) beat(noise[15:9]==7,noise[0],noise[1],noise[23:5],noise);
        $display("BRIDGE MATCH cycles=%0d exhaustive=%0d",cycles,1<<I);
        $finish;
    end
endmodule
"""


@pytest.mark.parametrize('width,height,upright', [
    (320, 180, 1), (320, 180, 0), (320, 3, 1), (96, 7, 1), (64, 9, 0),
    (32, 1, 1), (37, 23, 1), (8, 3, 0), (1, 5, 1), (1, 1, 1),
])
def test_cycle_equivalence_all_indices_and_strobes(tmp_path, width, height, upright):
    if not shutil.which('iverilog') or not shutil.which('vvp'):
        pytest.skip('display bridge equivalence requires Icarus Verilog')
    assert sha256(ORIGINAL.encode()).hexdigest() == 'fa807a32482ced3daf14b2bd499aca0ae5cc3924d8f34b51e281c3c4589c19fe'
    bench = tmp_path / 'compare.sv'
    bench.write_text(ORIGINAL.replace('module shama_display_bridge', 'module original_bridge', 1) + BENCH)
    binary = tmp_path / 'compare.vvp'
    build = subprocess.run([
        'iverilog', '-g2012', '-s', 'tb_compare_bridge', '-o', binary,
        f'-Ptb_compare_bridge.W={width}', f'-Ptb_compare_bridge.H={height}',
        f'-Ptb_compare_bridge.UPRIGHT={upright}', RTL / 'shama_display_bridge.sv', bench,
    ], capture_output=True, text=True, timeout=30)
    assert build.returncode == 0, build.stdout + build.stderr
    result = subprocess.run(['vvp', binary], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'BRIDGE MATCH' in result.stdout
