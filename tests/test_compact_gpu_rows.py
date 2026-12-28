"""Compare the rolling cursor mask against absolute row sets and GPUReference."""
from functools import lru_cache
from pathlib import Path
import shutil
import subprocess

import pytest

from shamaos.gpu import GPUOp as G
from test_gpu_execution import Scenario, run


RTL = Path(__file__).resolve().parents[1] / 'rtl'

# Sample the existing stalled-bus fixture before each edge. The oracle keeps
# the original absolute bitmaps and full signed cursor tests, independent of
# the new row decoder and sliding five-row window. GPUReference also checks
# every front, back and visible pixel after each scenario checkpoint.
MONITOR = r"""
`define GPU tb_gpu_cases.dut
module row_monitor #(parameter integer W=320,H=180);
    localparam integer BEAT=(W%32==0)?32:1;
    reg [H-1:0] pending,diff;
    integer expected=-1,row,shown,x,y,pos,bit_no;
    reg [31:0] word;
    reg overlay, dense;
    always @(posedge tb_gpu_cases.clk) begin
        if(tb_gpu_cases.rst) begin
            pending='1;diff='1;row=0;shown=0;expected=-1;dense=1;
        end else begin
            if(`GPU.buffer_diff_rows!==diff || `GPU.push_row!==row || `GPU.presented_rows!==shown)
                $fatal(1,"row tracking diverged at cycle %0d",tb_gpu_cases.cycle);
            if(expected!=-1 && `GPU.state!==expected)
                $fatal(1,"present timing mismatch at row %0d state %d expected %d",row,`GPU.state,expected);
            case(`GPU.state)
                `GPU.ST_IDLE:expected=-1;
                `GPU.ST_DISPATCH:begin
                    case(`GPU.cur_op)
                        `GPU.GPU_SET_CURSOR:begin
                            for(integer i=0;i<H;i=i+1)
                                if((`GPU.cursor_enabled && i>=`GPU.cursor_y-2 && i<=`GPU.cursor_y+2) ||
                                   (`GPU.ca[2][0] && i>=$signed(`GPU.ca[1])-2 && i<=$signed(`GPU.ca[1])+2))
                                    pending[i]=1;
                        end
                        `GPU.GPU_SCROLL:begin diff='1;dense=1;end
                        `GPU.GPU_COPY_BUFFER:begin
                            pos=0;
                            if(dense || BEAT==1) expected=`GPU.ST_COPY_READ;
                            else begin row=0;expected=`GPU.ST_COPY_FIND;end
                        end
                        `GPU.GPU_SWAP_BUFFER,`GPU.GPU_PUSH_DIRTY,`GPU.GPU_NOTICE:begin
                            if(`GPU.cur_op==`GPU.GPU_SWAP_BUFFER) pending=pending|diff;
                            if(`GPU.cur_op==`GPU.GPU_NOTICE)
                                for(integer i=0;i<H;i=i+1)
                                    if(i>=`GPU.NOTICE_Y && i<`GPU.NOTICE_Y+72) pending[i]=1;
                            row=0;shown=0;expected=`GPU.ST_PUSH_FIND;
                        end
                    endcase
                end
                `GPU.ST_CLEAR_WRITE:if(`GPU.vram_ready) begin diff='1;dense=1;end
                `GPU.ST_COPY_FIND:begin
                    if(`GPU.vram_valid || `GPU.disp_valid) $fatal(1,"transfer during copy lookup");
                    if(row==H) begin
                        diff='0;expected=`GPU.ST_IDLE;
                    end else if(!diff[row]) row=row+1;
                    else begin pos=row*W/32;expected=`GPU.ST_COPY_READ;end
                end
                `GPU.ST_COPY_READ:begin
                    if(!`GPU.vram_valid || `GPU.vram_we || `GPU.work_word!==pos)
                        $fatal(1,"incorrect copy read at %0d",pos);
                    if(`GPU.vram_ready) expected=`GPU.ST_COPY_WRITE;
                end
                `GPU.ST_COPY_WRITE:begin
                    if(!`GPU.vram_valid || !`GPU.vram_we || `GPU.work_word!==pos)
                        $fatal(1,"incorrect copy write at %0d",pos);
                    if(`GPU.vram_ready) begin
                        pos=pos+1;
                        if(pos==(W*H+31)/32) begin
                            diff='0;dense=0;expected=`GPU.ST_IDLE;
                        end else if(!dense && BEAT==32 && pos*32==(row+1)*W) begin
                            row=row+1;expected=`GPU.ST_COPY_FIND;
                        end else expected=`GPU.ST_COPY_READ;
                    end
                end
                `GPU.ST_PIXEL_WRITE:if(`GPU.vram_ready) diff[`GPU.pix_y]=1;
                `GPU.ST_PUSH_FIND:begin
                    if(row==H) begin
                        if(pending!='0) $fatal(1,"missed pending rows");
                        if(`GPU.disp_drained) expected=`GPU.ST_IDLE;
                    end else if(!pending[row]) row=row+1;
                    else begin pos=row*W;shown=shown+1;expected=`GPU.ST_PUSH_READ;end
                end
                `GPU.ST_PUSH_READ:if(`GPU.vram_ready) begin
                    word=`GPU.vram_rdata;
                    x=pos%W;y=row;
                    overlay=(`GPU.cursor_enabled && `GPU.cursor_x>=0 && `GPU.cursor_x<W &&
                             `GPU.cursor_y>=0 && `GPU.cursor_y<H &&
                             y>=`GPU.cursor_y-2 && y<=`GPU.cursor_y+2 &&
                             x+31>=`GPU.cursor_x-2 && x<=`GPU.cursor_x+2) ||
                            (`GPU.notice_code!=0 && y>=`GPU.NOTICE_Y && y<`GPU.NOTICE_Y+72 &&
                             x+31>=`GPU.NOTICE_X && x<`GPU.NOTICE_X+272);
                    bit_no=0;
                    expected=(BEAT==32 && overlay) ? `GPU.ST_PUSH_COMPOSE : `GPU.ST_PUSH_SEND;
                end
                `GPU.ST_PUSH_COMPOSE:begin
                    if(`GPU.push_word!==word || `GPU.push_bit_index!==bit_no)
                        $fatal(1,"scanout copy diverged at bit %0d",bit_no);
                    word[bit_no]=`GPU.visible_pixel;
                    bit_no=bit_no+1;
                    if(bit_no==32) expected=`GPU.ST_PUSH_SEND;
                end
                `GPU.ST_PUSH_SEND:begin
                    if(!`GPU.disp_valid || `GPU.disp_index!==pos || `GPU.push_word!==word)
                        $fatal(1,"incorrect transfer at %0d",pos);
                    if(`GPU.disp_ready) begin
                        pos=pos+BEAT;
                        if(pos==(row+1)*W) begin pending[row]=0;row=row+1;expected=`GPU.ST_PUSH_FIND;end
                        else if(pos%32==0) expected=`GPU.ST_PUSH_READ;
                    end
                end
            endcase
        end
    end
endmodule
`undef GPU
"""


@pytest.fixture(scope='module')
def rows_gpu(tmp_path_factory):
    if not shutil.which('iverilog') or not shutil.which('vvp'):
        pytest.skip('GPU row tests require Icarus Verilog')
    directory = tmp_path_factory.mktemp('gpu-rows')
    monitor = directory / 'row_monitor.sv'
    monitor.write_text(MONITOR)

    @lru_cache(None)
    def build(width, height, depth, bridge):
        binary = directory / f'rows-{width}-{height}-{depth}-{int(bridge)}.vvp'
        result = subprocess.run([
            'iverilog', '-g2012', '-s', 'tb_gpu_cases', '-s', 'row_monitor',
            f'-Prow_monitor.W={width}', f'-Prow_monitor.H={height}',
            f'-Ptb_gpu_cases.WIDTH={width}', f'-Ptb_gpu_cases.HEIGHT={height}',
            f'-Ptb_gpu_cases.QUEUE_DEPTH={depth}', f'-Ptb_gpu_cases.USE_UPRIGHT_BRIDGE={int(bridge)}',
            '-o', binary, RTL / 'shama_font5x7.sv', RTL / 'shama_gpu.sv',
            RTL / 'shama_display_bridge.sv', RTL / 'tb_gpu_cases.sv', monitor,
        ], capture_output=True, text=True, timeout=20)
        assert result.returncode == 0, result.stdout + result.stderr
        return binary

    return build


@pytest.mark.parametrize('height', [1, 4, 12, 13, 28, 29, 128, 180])
def test_signed_centers_and_repeated_clean_push(rows_gpu, tmp_path, height):
    s = Scenario(1, height).command(G.PUSH_DIRTY).check()
    for i, y in enumerate([*range(-3, height+3), 0x7fffffff, 0x80000000, 0x80000001,
                           0x7ffffffe, 0x10000, 0xffff0001, -257, 254, 255, 256]):
        # An off-screen X still marks rows, even in single-pixel mode.
        x = (0, -1, 1, 0x80000000)[i % 4]
        s.command(G.SET_CURSOR, x, y, 1 if i % 2 else 0xffffffff)
        s.command(G.PUSH_DIRTY).check().read(0x34, x).read(0x38, y)
        s.command(G.SET_CURSOR, 0, 0, 0).command(G.PUSH_DIRTY).check()
        s.command(G.PUSH_DIRTY).check()
    run(rows_gpu, tmp_path, s, depth=3)


@pytest.mark.parametrize('width', [37, 64])
def test_all_pixel_bits_and_queued_cursor_moves(rows_gpu, tmp_path, width):
    s = Scenario(width, 19).seed_back(821)
    s.command(G.SWAP_BUFFER).command(G.COPY_BUFFER).check()
    for lane in range(32):
        y = (lane * 11) % 19
        s.command(G.SET_PIXEL, lane, y).command(G.INVERT_PIXEL, lane, y)
        s.command(G.CLEAR_PIXEL, lane + 1, y).command(G.READ_PIXEL, lane, y).check()
        s.command(G.SET_CURSOR, 31, 1, 1).command(G.SET_CURSOR, 32, 18, 3)
        s.command(G.SET_CURSOR, lane, 9, 1).command(G.PUSH_DIRTY).check()
    s.command(G.SWAP_BUFFER).check().command(G.SWAP_BUFFER).check()
    s.command(G.COPY_BUFFER).command(G.SWAP_BUFFER).check()
    run(rows_gpu, tmp_path, s, depth=4, bridge=True)


def test_native_sparse_rows_notice_and_final_fence(rows_gpu, tmp_path):
    s = Scenario(320, 180).seed_back(192)
    s.command(G.SWAP_BUFFER).command(G.COPY_BUFFER).check()
    s.command(G.FILL_RECT, 0, 0, 32, 1).command(G.SET_PIXEL, 319, 179)
    s.command(G.SET_CURSOR, 31, -2, 1).command(G.SET_CURSOR, 32, 181, 3)
    s.command(G.SET_CURSOR, 0x7fffffff, 16, 1).command(G.SET_CURSOR, 319, 179, 3)
    s.command(G.NOTICE, 6).check().command(G.NOTICE, 0).check()
    s.command(G.SWAP_BUFFER).command(G.FENCE).check().read(0x30, 1)
    run(rows_gpu, tmp_path, s, depth=256, drain_delay=31)
