"""Check the GPU's bounded arithmetic against full-width pixel operations."""
from pathlib import Path
import shutil
import subprocess

import pytest


RTL = Path(__file__).resolve().parents[1] / 'rtl'


# Drive the actual datapath with the clock stopped. This covers every native
# horizontal displacement without redrawing a frame for every combination.
BENCH = r"""
module gpu_arithmetic;
    localparam integer W=320,H=180;
    shama_gpu #(.WIDTH(W),.HEIGHT(H),.QUEUE_DEPTH(1)) dut(.clk(1'b0));
    integer x,y,dx,dy,j,k,lane,sx,sy,source,code,line_number;
    reg [31:0] mask;
    reg [255:0] message;
    integer edge_case[0:15];

    initial begin
        dut.current=0;
        for(j=0;j<3;j=j+1) begin
            y=j==0 ? 0 : j==1 ? H/2 : H-1;
            dut.scroll_row=y;
            for(k=0;k<5;k=k+1) begin
                dy=k==0 ? 1-H : k==4 ? H-1 : k-2;
                dut.current[63:32]=dy;
                // Sweep all x offsets at the center. Cross the vertical
                // boundaries with both whole and partial word movements.
                for(dx=1-W;dx<W;dx=dx+1) if((j==1 && dy==0) ||
                        dx==1-W || dx==W-1 || dx==-32 || dx==32 ||
                        dx==-1 || dx==1 || dx==0) begin
                    dut.current[31:0]=dx;
                    for(x=0;x<W;x=x+32) begin
                        dut.scroll_column=x;
                        dut.work_word=(y*W+x)/32;
                        #1;
                        sy=y-dy;
                        source=sy*W+x-dx;
                        for(lane=0;lane<32;lane=lane+1) begin
                            sx=x+lane-dx;
                            mask[lane]=sx>=0 && sx<W && sy>=0 && sy<H;
                        end
                        if(dut.scroll_word_mask!==mask ||
                           $signed(dut.scroll_source_word)!==(source>>>5) ||
                           $signed(dut.scroll_neighbor)!==(source>>>5)+1 ||
                           dut.scroll_shift!==source[4:0] ||
                           dut.move_backwards!==(dy*W+dx>0))
                            $fatal(1,"scroll at (%0d,%0d) by (%0d,%0d)",x,y,dx,dy);
                    end
                end
            end
        end

        // Every character and spacer column, on all three lines of every
        // distinct message, including the unsaved-data flag.
        for(k=0;k<16;k=k+1) begin
            code=(k&7)|((k>>3)<<7);
            dut.notice_code=code;
            for(line_number=0;line_number<3;line_number=line_number+1) begin
                dut.push_row=dut.NOTICE_Y+8+line_number*16;
                message=dut.notice_message(code,line_number);
                for(j=0;j<192;j=j+1) begin
                    x=dut.NOTICE_X+8+j;
                    dut.push_word_column=x/32;
                    dut.push_bit_index=x%32;
                    #1;
                    if(dut.notice_character!==j/6 || dut.notice_column!==j%6 ||
                       dut.notice_byte!==message[(31-j/6)*8+:8])
                        $fatal(1,"notice %0d line %0d column %0d",code,line_number,j);
                end
            end
        end

        // Narrow comparisons must never turn out-of-range MMIO arguments
        // into visible coordinates, even when their low bits are identical.
        edge_case[0]='h80000000;edge_case[1]=-4097;edge_case[2]=-4096;
        edge_case[3]=-1;edge_case[4]=0;edge_case[5]=1;
        edge_case[6]=30;edge_case[7]=31;edge_case[8]=32;
        edge_case[9]=H-1;edge_case[10]=W-1;edge_case[11]=W;
        edge_case[12]=4096;edge_case[13]=4097;
        edge_case[14]='h40000001;edge_case[15]='h7fffffff;
        dut.state=dut.ST_DISPATCH;
        for(j=0;j<16;j=j+1) begin
            x=edge_case[j];
            dut.current[31:0]=x;
            if(dut.valid_coord(x)!==(x>=-4096 && x<=4096))
                $fatal(1,"coordinate guard %0d",x);
            for(k=0;k<16;k=k+1) begin
                y=edge_case[k];
                dut.current[63:32]=y;
                for(lane=0;lane<32;lane=lane+1) begin
                    if(lane<16) begin
                        dut.clip_x0=edge_case[lane];
                        dut.clip_y0=edge_case[(lane+1)%16];
                        dut.clip_x1='h7fffffff;
                        dut.clip_y1='h7fffffff;
                    end else begin
                        dut.clip_x0='h80000000;
                        dut.clip_y0='h80000000;
                        dut.clip_x1=edge_case[lane-16];
                        dut.clip_y1=edge_case[(lane+1)%16];
                    end
                    #1;
                    if(dut.raster_visible!==(x>=0 && x<W && y>=0 && y<H &&
                            x>=dut.clip_x0 && x<=dut.clip_x1 &&
                            y>=dut.clip_y0 && y<=dut.clip_y1))
                        $fatal(1,"clip at (%0d,%0d), case %0d",x,y,lane);
                    if(dut.raster_visible && dut.word_inside!==((x|31)<=dut.clip_x1))
                        $fatal(1,"last pixel in word at x=%0d",x);
                end
            end
        end
        $display("GPU arithmetic passed");
        $finish;
    end
endmodule
"""


def test_native_scroll_notice_and_clip_arithmetic(tmp_path):
    if not shutil.which('iverilog') or not shutil.which('vvp'):
        pytest.skip('Icarus Verilog required for GPU datapath tests')
    bench = tmp_path / 'arithmetic.sv'
    bench.write_text(BENCH)
    binary = tmp_path / 'arithmetic.vvp'
    build = subprocess.run([
        'iverilog', '-g2012', '-s', 'gpu_arithmetic', '-o', binary,
        RTL / 'shama_font5x7.sv', RTL / 'shama_gpu.sv', bench,
    ], capture_output=True, text=True, timeout=30)
    assert build.returncode == 0, build.stdout + build.stderr
    result = subprocess.run(['vvp', binary], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'GPU arithmetic passed' in result.stdout


def test_fence_and_pixel_readback_alternate_across_wrap_and_stalls(tmp_path):
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Icarus Verilog required for GPU tests")
    fixture = tmp_path / "readback.sv"
    fixture.write_text(r"""
module readback_test;
    reg clk=0, rst=1, ready=0;
    reg [31:0] value;
    always #5 clk=~clk;
    shama_gpu #(.QUEUE_DEPTH(1)) dut(.clk(clk),.rst(rst),.mmio_valid(1'b0),
        .vram_ready(ready),.vram_rdata(value),.clear_capacity_fault(1'b0));
    task automatic fence(input [31:0] expected);
        begin
            dut.current=0; dut.current[127:123]=5'h16;
            dut.state=dut.ST_DISPATCH;
            @(negedge clk);
            if(dut.readback!==expected || dut.fence_count!==expected) $fatal(1,"fence");
        end
    endtask
    initial begin
        repeat(2) @(negedge clk);
        if(dut.readback!==0) $fatal(1,"reset");
        rst=0;
        dut.fence_count=32'hfffffffe;
        fence(32'hffffffff);
        dut.state=dut.ST_PIXEL_READ; dut.pixel_action=dut.PIX_READ;
        dut.pixel_return=dut.ST_IDLE; dut.pixel_bit_index=31;
        value=32'h80000000;
        repeat(3) @(negedge clk);
        if(dut.readback!==32'hffffffff) $fatal(1,"stalled pixel");
        ready=1;
        @(negedge clk);
        if(dut.readback!==1 || dut.fence_count!==32'hffffffff) $fatal(1,"pixel");
        fence(0); fence(1); fence(2);
        dut.state=dut.ST_DISPATCH;
        dut.current=0;dut.current[127:123]=5'h05;dut.current[31:0]=32'h80000000;
        @(negedge clk);
        if(dut.readback!==0 || dut.fence_count!==2) $fatal(1,"clipped read");
        fence(3);
        $display("READBACK PASS");
        $finish;
    end
endmodule
""")
    out = tmp_path / "readback.vvp"
    built = subprocess.run(["iverilog", "-g2012", "-s", "readback_test", "-o", out,
                            RTL/"shama_font5x7.sv", RTL/"shama_gpu.sv", fixture],
                           text=True, capture_output=True, timeout=20)
    assert built.returncode == 0, built.stderr
    run = subprocess.run(["vvp", out], text=True, capture_output=True, timeout=10)
    assert run.returncode == 0 and "READBACK PASS" in run.stdout, run.stdout + run.stderr
