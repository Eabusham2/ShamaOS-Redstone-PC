"""Check the shared GPU paths directly, including values on command boundaries."""
from pathlib import Path
import shutil
import subprocess

import pytest

from shamaos.gpu import GPUOp as G
from test_gpu_execution import Scenario, run
from test_private_gpu_queue import private_gpu


RTL = Path(__file__).resolve().parents[1] / "rtl"


def test_command_transitions_reuse_traversal_counters(private_gpu, tmp_path):
    # Each command starts right after a dissimilar shape. Exercise the
    # terminal offsets of 4095, 1023 and -512, clipped negative starts,
    # complete 32-pixel writes and dirty row presentation under stalls.
    s = Scenario(96, 11).seed_back(8314)
    s.resource(0, bytes(range(256)) * 4, sprite=True)
    s.resource(251, b"ABCDE")
    s.command(G.RECT, -4095, -4095, 4096, 4096)
    s.command(G.LINE, 90, -7, -40, 8)
    s.command(G.CIRCLE, 512, 1, 512)
    s.command(G.SPRITE, 0, -975, 4, 1024, 1)
    s.command(G.DRAW_CHAR, 65, 4, -1)
    s.command(G.FILL_RECT, -4000, 8, 4096, 3)
    s.command(G.CIRCLE, -512, 7, 512)
    s.command(G.BLIT, 0, 7, -1018, 1, 1024)
    s.command(G.DRAW_TEXT, 251, 5, -3, 2)
    s.command(G.SWAP_BUFFER).command(G.COPY_BUFFER).check()
    s.command(G.SCROLL, 31, 0).command(G.SCROLL, -1, -1)
    s.command(G.SET_CURSOR, 35, 10, 1).command(G.SWAP_BUFFER).check()
    s.command(G.SET_CURSOR, 5, -2, 1).command(G.PUSH_DIRTY).check()
    s.command(G.SET_CURSOR, 0, 0, 0).command(G.PUSH_DIRTY).command(G.FENCE).check()
    run(private_gpu, tmp_path, s, depth=7, bridge=True, drain_delay=19)


BENCH = r"""
module gpu_core_area;
    logic clk=0, rst=1, mmio_valid=0;
    logic [11:0] mmio_addr;
    wire [31:0] mmio_rdata, vram_wdata;
    wire mmio_ready, vram_valid, capacity_fault;
    shama_gpu #(.QUEUE_DEPTH(1)) dut(
        .clk,.rst,.mmio_valid,.mmio_we(1'b0),.mmio_addr,.mmio_wdata(32'd0),.mmio_wstrb(4'hf),
        .mmio_ready,.mmio_rdata,.capacity_fault,.clear_capacity_fault(1'b0),
        .vram_valid,.vram_wdata,.vram_ready(1'b0),.vram_rdata(32'd0),
        .disp_ready(1'b0),.disp_drained(1'b0));

    task automatic tick;
        begin #2;clk=1;#1;clk=0;#1;end
    endtask

    // Exercise the real queue packer, then issue the captured command.
    // A failing check must atomically reject the entire transfer, even
    // when the discarded high bits would alias a valid staging address.
    task automatic dispatch(input [7:0] op,input [31:0] src,w,h,input logic fault);
        integer clocks;
        begin
            dut.command_reg=op;
            dut.arg_reg[0]=src;
            dut.arg_reg[1]=(op==dut.GPU_DRAW_TEXT) ? w : 0;
            dut.arg_reg[2]=0;
            dut.arg_reg[3]=(op==dut.GPU_DRAW_TEXT) ? 0 : w;
            dut.arg_reg[4]=h;
            #1;dut.current=dut.submitted;dut.state=dut.ST_DISPATCH;
            dut.capacity_fault=0;
            tick();clocks=1;
            while(dut.state==dut.ST_DISPATCH && clocks<10) begin
                if(vram_valid || capacity_fault) $fatal(1,"DMA escaped span validation");
                tick();clocks=clocks+1;
            end
            if(dut.state==dut.ST_DISPATCH || (!dut.SERIAL_RASTER && clocks!=1))
                $fatal(1,"span validation stalled");
            if(capacity_fault!==fault || (fault && (vram_valid || dut.state!=dut.ST_IDLE)))
                $fatal(1,"bad span %d %h %h %h",op,src,w,h);
        end
    endtask

    integer j,k,code,x,line_no;
    logic [63:0] pair;
    logic [255:0] expected;
    initial begin
        tick();rst=0;
        // All one-bit inputs at every possible cross-word alignment.
        dut.state=dut.ST_SCROLL_WORD_WRITE;
        dut.scroll_row=0;dut.scroll_column=0;
        for(k=0;k<32;k=k+1) begin
            dut.current[31:0]=-k;
            for(j=0;j<64;j=j+1) begin
                pair=64'd1<<j;
                {dut.pixel_word,dut.copy_word}=pair;
                #1;
                if(vram_wdata!==pair[k+:32]) $fatal(1,"scroll k=%d j=%d",k,j);
            end
        end
        // Compare every lane of every possible warning, including its
        // unsaved-data and fallback choices, to the literal notice text.
        for(code=0;code<256;code=code+1) begin
            dut.notice_code=code;
            for(line_no=0;line_no<4;line_no=line_no+1) begin
                dut.push_row=dut.NOTICE_Y+8+16*line_no;
                expected=dut.notice_message(code,line_no);
                for(j=0;j<32;j=j+1) begin
                    x=dut.NOTICE_X+8+6*j;
                    dut.push_word_column=x/32;dut.push_bit_index=x%32;
                    #1;
                    if(dut.notice_byte!==expected[(31-j)*8+:8])
                        $fatal(1,"message %d, line %d, character %d",code,line_no,j);
                end
            end
        end
        // Unaligned offsets and high aliases must not decode as registers.
        dut.state=dut.ST_IDLE;dut.command_reg=8'h5a;mmio_valid=1;
        for(j=0;j<4096;j=j+1) begin
            mmio_addr=j;
            #1;
            if(j==4 && mmio_rdata!==32'h5a) $fatal(1,"command read");
            if((j>=1024 && j<1280) || (j>=2048 && j<3072)) begin
                if(mmio_ready || !vram_valid) $fatal(1,"staging window %h",j);
            end else if(j%4!=0 || j>92) begin
                if(!mmio_ready || mmio_rdata!==0 || vram_valid) $fatal(1,"register alias %h",j);
            end
        end
        mmio_valid=0;
        for(k=0;k<=1024;k=k+1) begin
            dispatch(dut.GPU_BLIT,1024-k,k,1,0);
            dispatch(dut.GPU_SPRITE,1025-k,1,k,1);
        end
        dispatch(dut.GPU_BLIT,0,1024,1024,1);
        dispatch(dut.GPU_BLIT,0,1024,2,1);
        dispatch(dut.GPU_BLIT,1,1,1024,1);
        dispatch(dut.GPU_BLIT,0,1,1024,0);
        dispatch(dut.GPU_BLIT,1024,0,1024,0);
        dispatch(dut.GPU_BLIT,1024,1024,0,0);
        dispatch(dut.GPU_BLIT,0,1023,1023,1);
        for(k=2;k<=512;k=k+1) begin
            dispatch(dut.GPU_BLIT,1024-(1024/k)*k,k,1024/k,0);
            dispatch(dut.GPU_SPRITE,1025-(1024/k)*k,1024/k,k,1);
        end
        dispatch(dut.GPU_BLIT,0,1025,0,1);
        dispatch(dut.GPU_BLIT,0,0,1025,1);
        dispatch(dut.GPU_SPRITE,32'h80000000,0,0,1);
        dispatch(dut.GPU_SPRITE,0,32'hffff0001,1,1);
        dispatch(dut.GPU_SPRITE,0,1,32'h80000001,1);
        dispatch(dut.GPU_DRAW_TEXT,256,0,0,0);
        dispatch(dut.GPU_DRAW_TEXT,0,256,0,0);
        dispatch(dut.GPU_DRAW_TEXT,255,2,0,1);
        dispatch(dut.GPU_DRAW_TEXT,32'h80000000,0,0,1);
        dispatch(dut.GPU_DRAW_TEXT,0,32'h80000000,0,1);
        $display("GPU SHARED PATHS PASS");
        $finish;
    end
endmodule
"""


@pytest.mark.parametrize("mode", ["reference", "packed", "serial"])
def test_all_scroll_lanes_notice_bytes_and_staging_guards(tmp_path, mode):
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("GPU arithmetic needs Icarus Verilog")
    source = tmp_path / "gpu_core_area.sv"
    source.write_text(BENCH)
    binary = tmp_path / "gpu_core.vvp"
    result = subprocess.run(["iverilog", "-g2012", "-s", "gpu_core_area",
                             *(["-DSHAMA_PACKED_GPU"] if mode!="reference" else []),
                             *(["-DSHAMA_SERIAL_GPU_PRODUCT"] if mode=="serial" else []),
                             "-o", binary, RTL / "shama_font5x7.sv", RTL / "shama_gpu.sv", source],
                            text=True, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    result = subprocess.run(["vvp", binary], text=True, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "GPU SHARED PATHS PASS" in result.stdout
