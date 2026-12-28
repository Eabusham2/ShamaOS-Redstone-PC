"""Prove the GPU's shared arithmetic and queue tag paths independently of rendering."""
from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]
GPU = (ROOT / "rtl/shama_gpu.sv").read_text()


def _section(first, end):
    start = GPU.index(first)
    return GPU[start:GPU.index(end, start + len(first))]


def _prove(tmp_path, source, *, sequential=False):
    yosys = shutil.which("yosys")
    if not yosys:
        pytest.skip("Yosys required for GPU equivalence checks")
    (tmp_path/"proof.sv").write_text(source)
    flags = "-seq 2 -prove-skip 1" if sequential else ""
    script = ("read_verilog -sv -nosynthesis proof.sv; prep -top verify -flatten; "
              f"memory_map; opt; sat {flags} -verify -prove mismatch 0 -show-inputs -show-outputs")
    result = subprocess.run([str(Path(yosys).resolve()), "-p", script], cwd=tmp_path,
                            capture_output=True, text=True, timeout=45)
    assert result.returncode == 0 and "SUCCESS" in result.stdout, result.stdout[-1400:]+result.stderr[-600:]


@pytest.mark.parametrize("width,height", [(320,180), (37,23)])
def test_clipped_extents_and_circle_factors_match_full_integer_bounds(tmp_path, width, height):
    # Both forms must reject high aliases and empty intersections. Pixel
    # arithmetic only consumes a first/last offset for an accepted box.
    _prove(tmp_path, """
module verify(input signed [31:0] x,y,input [31:0] w,h,input circle,output mismatch);
    localparam integer COORD_LIMIT=4096;
    localparam [7:0] GPU_CIRCLE=23;
    wire [7:0] cur_op=circle ? GPU_CIRCLE : 8;
    wire [31:0] ca[0:4];
    assign ca[0]=x;
    assign ca[1]=y;
    assign ca[2]=w;
    assign ca[3]=h;
    assign ca[4]=0;
    wire signed [13:0] lx=0,ly=0;
    wire circle_first=0;
""" + f"    localparam integer WIDTH={width},HEIGHT={height};\n"
    + _section("    wire signed [13:0] shape_x", "    wire signed [13:0] line_x1")
    + _section("    wire [11:0] rect_right", "    wire rect_horizontal")
    + _section("    wire signed [13:0] radius", "    logic circle_first;")
    + _section("    wire [10:0] abs_y", "    wire [20:0] raster_product")
    + _section("    function automatic logic valid_coord", "    // A visible notice")
    + """
    wire valid_x=x>=-4096 && x<=4096;
    wire valid_y=y>=-4096 && y<=4096;
    wire valid=valid_x && valid_y && (circle ? w<=512 : (w<=4096 && h<=4096));
    wire signed [31:0] r=circle ? w : 0;
    wire signed [31:0] x_end=circle ? x+r : x+w-1;
    wire signed [31:0] y_end=circle ? y+r : y+h-1;
    wire outside=x_end<0 || y_end<0 || x-r>=WIDTH || y-r>=HEIGHT;
    wire zero=!circle && (w==0 || h==0);
    wire signed [31:0] left=x-r<0 ? -x : -r;
    wire signed [31:0] top=y-r<0 ? -y : -r;
    wire signed [31:0] right=(x_end>=WIDTH ? WIDTH-1 : x_end)-x;
    wire signed [31:0] bottom=(y_end>=HEIGHT ? HEIGHT-1 : y_end)-y;
    wire wrong_offsets=left!=first_x || top!=first_y || right!=last_x || bottom!=last_y;
    wire wrong_factors=$signed({1'b0,product_a})!=r-left || $signed({1'b0,product_b})!=r+left;
    assign mismatch=valid_x!=valid_coord(x) || valid_y!=valid_coord(y) ||
        (valid && !zero && (outside!=empty_bounds || (!outside &&
            (wrong_offsets || (circle && wrong_factors)))));
endmodule
""")


@pytest.mark.parametrize("width,height", [(32,1), (96,9), (320,180)])
def test_scroll_thermometer_selects_only_onscreen_lanes(tmp_path, width, height):
    _prove(tmp_path, """
module verify(input signed [10:0] scroll_sx,input signed [9:0] scroll_sy,output mismatch);
    wire [4:0] scroll_shift=scroll_sx[4:0];
""" + f"    localparam integer WIDTH={width},HEIGHT={height};\n"
    + _section("    wire [31:0] scroll_wrap;", "    // Shift the largest")
    + """
    wire signed [31:0] source=scroll_sx;
    wire [31:0] expected;
    for (genvar b=0;b<32;b++) begin : reference
        wire signed [31:0] col=source+b;
        assign expected[b]=col>=0 && col<WIDTH && scroll_sy>=0 && scroll_sy<HEIGHT;
    end
    assign mismatch=expected!=scroll_word_mask;
endmodule
""")


@pytest.mark.parametrize("depth", [1, 7, 33, 256])
def test_prefetched_clip_tag_and_every_written_slot(tmp_path, depth):
    # A launch reserves the single shared address. On the next edge the
    # preceding read_tag must be correct even if a new submission can start.
    gates = (ROOT/"rtl/shama_native_cells.svh").read_text()
    _prove(tmp_path,gates+"""
module verify(input clk,rst,input [7:0] q_head,q_tail,input submit,launch,
              input [128:0] submitted, output mismatch);
""" + f"    localparam integer QUEUE_DEPTH={depth};\n"
    + """
    logic [QUEUE_DEPTH-1:0] queue_tags;
    wire queue_start_read=launch && !rst && q_head<QUEUE_DEPTH;
    wire push_event=submit && q_tail<QUEUE_DEPTH;
    wire mmio_ready=!rst && !queue_start_read;
""" + _section("    localparam integer TAG_GROUPS", "`else")
    + """
    reg [QUEUE_DEPTH-1:0] expected;
    reg valid, saved;
    always @(posedge clk) begin
        valid<=queue_start_read;
        saved<=queue_tags[q_head];
        for (integer i=0;i<QUEUE_DEPTH;i=i+1)
            expected[i]<=(push_event && mmio_ready && q_tail==i) ? submitted[128] : queue_tags[i];
    end
    assign mismatch=(valid && saved!=read_tag) || expected!=queue_tags;
endmodule
""", sequential=True)



@pytest.mark.parametrize("height", [9, 180])
def test_scanout_and_cursor_stamps_preserve_every_pending_row(tmp_path, height):
    # Check arbitrary prior masks, also when reset preempts a stalled
    # presentation. A completed scan can only leave four edge markers.
    gates = (ROOT/"rtl/shama_native_cells.svh").read_text()
    _prove(tmp_path, gates + """
`define SHAMA_PRIVATE_GPU_QUEUE
module verify(input [4:0] state, input rst, vram_ready, disp_ready, last_scan_beat,
              send_row, cursor_enabled, input [7:0] cur_op, input signed [31:0] cursor_y,
              input [10:0] work_word, output mismatch,
""" + f"""    input [{height+3}:0] pending_centers, input [{height-1}:0] buffer_diff_rows,
              input [{height.bit_length()-1}:0] pix_y, push_row);
    localparam integer HEIGHT={height},FRAME_WORDS=1800;
""" + _section("    localparam [7:0]\n        GPU_NOP", "    localparam [1:0] PIX_VALUE")
    + _section("    localparam integer CENTER_BITS", "    // Preserve all 32 bits for MMIO")
    + _section("    wire copy_done =", "    always_ff @(posedge clk)")
    + """
    wire [HEIGHT+3:0] stamps;
    for(genvar j=0;j<HEIGHT+4;j++) begin : reference
        localparam signed [31:0] Y=j-2;
        assign stamps[j]=state==ST_DISPATCH && cur_op==GPU_SET_CURSOR &&
                         cursor_enabled && cursor_y==Y;
    end
    wire [HEIGHT+3:0] shifted=pending_centers>>1;
    wire [HEIGHT+3:0] expected=rst ? {HEIGHT+4{1'b1}} :
        scan_done ? {shifted[HEIGHT+3:4],4'b0} :
        advance_row ? shifted : pending_centers | stamps;
    assign mismatch=pending_next!=expected;
endmodule
""")
