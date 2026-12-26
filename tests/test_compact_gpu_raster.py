"""Check raster timing and VRAM requests in addition to whole-image comparison."""
from functools import lru_cache
from pathlib import Path
import shutil
import subprocess

import pytest

from shamaos.gpu import GPUOp as G
from test_gpu_execution import Scenario, run


RTL = Path(__file__).resolve().parents[1] / 'rtl'

# This observer runs beside the existing stalled-VRAM bench. It uses full
# signed integers, direct squares and the original Bresenham decisions.
MONITOR = r"""
`define GPU tb_gpu_cases.dut
module raster_monitor;
    integer x,y,x1,y1,x0,y0,left,dx,dy,sx,sy,err,twice,radius,dist2,inner2,pos;
    integer expected=-1;
    logic circle,inside_ring;
    logic [31:0] word;
    always @(posedge tb_gpu_cases.clk) if(!tb_gpu_cases.rst) begin
        if(expected!=-1 && `GPU.state!==expected)
            $fatal(1,"raster timing mismatch at cycle %d: expected %d, got %d",
                   tb_gpu_cases.cycle,expected,`GPU.state);
        if(expected==`GPU.ST_IDLE) expected=-1;
        if(`GPU.state==`GPU.ST_DISPATCH && (`GPU.cur_op==6 || `GPU.cur_op==23)) begin
            x0=`GPU.ca[0];y0=`GPU.ca[1];x1=`GPU.ca[2];y1=`GPU.ca[3];
            circle=`GPU.cur_op==23;
            if(x0 < -4096 || x0 > 4096 || y0 < -4096 || y0 > 4096 ||
               (circle && (x1 < 0 || x1 > 512)) ||
               (!circle && (x1 < -4096 || x1 > 4096 || y1 < -4096 || y1 > 4096)))
                expected=`GPU.ST_IDLE;
            else if(circle) begin
                radius=x1;
                inner2=radius==0 ? 0 : (radius-1)*(radius-1);
                left=x0-radius<0 ? 0 : x0-radius;
                x=left;y=y0-radius<0 ? 0 : y0-radius;
                x1=x0+radius<tb_gpu_cases.WIDTH ? x0+radius : tb_gpu_cases.WIDTH-1;
                y1=y0+radius<tb_gpu_cases.HEIGHT ? y0+radius : tb_gpu_cases.HEIGHT-1;
                expected=(x>x1 || y>y1) ? `GPU.ST_IDLE : `GPU.ST_CIRCLE_PIXEL;
            end else begin
                x=x0;y=y0;sx=x<x1 ? 1 : -1;sy=y<y1 ? 1 : -1;
                dx=x<x1 ? x1-x : x-x1;
                dy=y<y1 ? y-y1 : y1-y;
                err=dx+dy;
                expected=`GPU.ST_LINE_PIXEL;
            end
        end else if(expected!=-1) case(expected)
            `GPU.ST_LINE_PIXEL,`GPU.ST_CIRCLE_PIXEL:begin
                if(`GPU.raster_x!==x || `GPU.raster_y!==y)
                    $fatal(1,"raster coordinate mismatch at (%d,%d)",x,y);
                dist2=(x-x0)*(x-x0)+(y-y0)*(y-y0);
                inside_ring=!circle || (inner2<=dist2 && dist2<=radius*radius);
                if(inside_ring && x>=0 && x<tb_gpu_cases.WIDTH && y>=0 && y<tb_gpu_cases.HEIGHT &&
                   x>=`GPU.clip_x0 && x<=`GPU.clip_x1 && y>=`GPU.clip_y0 && y<=`GPU.clip_y1) begin
                    pos=y*tb_gpu_cases.WIDTH+x;
                    expected=`GPU.ST_PIXEL_READ;
                end else expected=circle ? `GPU.ST_CIRCLE_ADV : `GPU.ST_LINE_ADV;
            end
            `GPU.ST_PIXEL_READ,`GPU.ST_PIXEL_WRITE:begin
                if(!`GPU.vram_valid || `GPU.vram_we!==(expected==`GPU.ST_PIXEL_WRITE) ||
                   `GPU.vram_addr!==((`GPU.front_sel?0:tb_gpu_cases.FRAME_WORDS)+pos/32)*4 ||
                   `GPU.pixel_bit_index!==pos%32 || `GPU.vram_wstrb!==4'hf)
                    $fatal(1,"wrong VRAM request at (%d,%d)",x,y);
                if(expected==`GPU.ST_PIXEL_WRITE && `GPU.vram_wdata!==word)
                    $fatal(1,"wrong pixel write at (%d,%d)",x,y);
                if(`GPU.vram_ready) begin
                    if(expected==`GPU.ST_PIXEL_READ) begin
                        word=`GPU.vram_rdata;word[pos%32]=`GPU.draw_color;
                        expected=`GPU.ST_PIXEL_WRITE;
                    end else expected=circle ? `GPU.ST_CIRCLE_ADV : `GPU.ST_LINE_ADV;
                end
            end
            `GPU.ST_LINE_ADV:begin
                if(x==x1 && y==y1) expected=`GPU.ST_IDLE;
                else begin
                    twice=2*err;
                    if(twice>=dy) begin err=err+dy;x=x+sx;end
                    if(twice<=dx) begin err=err+dx;y=y+sy;end
                    expected=`GPU.ST_LINE_PIXEL;
                end
            end
            `GPU.ST_CIRCLE_ADV:begin
                if(x==x1 && y==y1) expected=`GPU.ST_IDLE;
                else begin
                    if(x==x1) begin x=left;y=y+1;end else x=x+1;
                    expected=`GPU.ST_CIRCLE_PIXEL;
                end
            end
        endcase
    end
endmodule
`undef GPU
"""


@pytest.fixture(scope='module')
def observed_gpu(tmp_path_factory):
    if not shutil.which('iverilog') or not shutil.which('vvp'):
        pytest.skip('GPU cycle comparison requires Icarus Verilog')
    directory = tmp_path_factory.mktemp('gpu-raster')
    monitor = directory / 'raster_monitor.sv'
    monitor.write_text(MONITOR)

    @lru_cache(None)
    def build(width, height, depth, bridge):
        binary = directory / f'gpu-{width}-{height}-{depth}-{int(bridge)}.vvp'
        result = subprocess.run([
            'iverilog', '-g2012', '-s', 'tb_gpu_cases', '-s', 'raster_monitor',
            f'-Ptb_gpu_cases.WIDTH={width}', f'-Ptb_gpu_cases.HEIGHT={height}',
            f'-Ptb_gpu_cases.QUEUE_DEPTH={depth}', f'-Ptb_gpu_cases.USE_UPRIGHT_BRIDGE={int(bridge)}',
            '-o', binary, RTL / 'shama_font5x7.sv', RTL / 'shama_gpu.sv',
            RTL / 'shama_display_bridge.sv', RTL / 'tb_gpu_cases.sv', monitor,
        ], capture_output=True, text=True, timeout=20)
        assert result.returncode == 0, result.stdout + result.stderr
        return binary

    return build


def test_maximum_line_deltas_and_twice_error(observed_gpu, tmp_path):
    s = Scenario()
    s.command(G.SET_CLIP, 1, 1, 35, 22)
    for line in [(-4096, 1, 4096, 2), (4096, 2, -4096, 1), (2, -4096, 1, 4096),
                 (1, 4096, 2, -4096), (-4096, -4096, 4096, 4096),
                 (4096, -4096, -4096, 4096), (12, 12, 12, 12)]:
        s.command(G.LINE, *line).check()
    s.command(G.SWAP_BUFFER).command(G.FENCE).check()
    run(observed_gpu, tmp_path, s)


def test_clipped_first_pixel_and_shared_sprite_product(observed_gpu, tmp_path):
    s = Scenario().seed_back(512)
    s.resource(1018, bytes([1, 0, 1, 0, 1, 0]), sprite=True)
    for i, circle in enumerate([(-1, -1, 2), (0, 0, 1), (36, 22, 0), (-512, 11, 512),
                                (512, 12, 512), (18, -512, 512), (17, 512, 512),
                                (511, 511, 512), (37, 23, 17), (4096, -4096, 512)]):
        s.command(G.SET_COLOR, i & 1).command(G.CIRCLE, *circle)
        s.command(G.BLIT, 1018, 10, 5, 2, 3).check().capacity_status(False)
    s.command(G.SPRITE, 1019, 10, 5, 2, 3).check().capacity_status(True, acknowledge=True)
    s.command(G.CIRCLE, 2, 2, 2).command(G.SWAP_BUFFER).command(G.FENCE).check()
    run(observed_gpu, tmp_path, s)


def test_native_word_edges_and_both_back_buffer_bases(observed_gpu, tmp_path):
    s = Scenario(320, 180).seed_back(320)
    s.command(G.SET_CLIP, 29, -4096, 319, 179).command(G.CIRCLE, 32, 9, 25)
    s.command(G.SET_COLOR, 0).command(G.LINE, 319, 179, 0, 1).command(G.SWAP_BUFFER).check()
    s.command(G.RESET_CLIP).command(G.SET_COLOR, 1).command(G.CIRCLE, 319, 179, 0)
    s.command(G.CIRCLE, 320, 180, 23).command(G.LINE, 0, 179, 319, 179)
    s.command(G.SWAP_BUFFER).command(G.FENCE).check()
    run(observed_gpu, tmp_path, s, bridge=True)


@pytest.mark.parametrize('op,args', [
    (G.LINE, (0x4001, 2, 3, 4)), (G.LINE, (0, 0, 0xffffc002, 3)),
    (G.CIRCLE, (0x4001, 2, 1)), (G.CIRCLE, (1, 2, 0x400)),
    (G.CIRCLE, (1, 2, 0x80000200)),
])
def test_high_argument_bits_cannot_alias_valid_shapes(observed_gpu, tmp_path, op, args):
    s = Scenario()
    s.command(op, *args).check().capacity_status(False)
    assert s.gpu.error
    s.command(G.LINE, 0, 0, 2, 2).command(G.CIRCLE, 3, 3, 0).check()
    run(observed_gpu, tmp_path, s)
