module shama_gpu #(
    parameter integer WIDTH = 320,
    parameter integer HEIGHT = 180,
    parameter integer QUEUE_DEPTH = 256,
`ifdef SHAMA_PACKED_GPU
    parameter bit PACKED_RASTER = 1'b1,
`else
    parameter bit PACKED_RASTER = 1'b0,
`endif
    parameter bit WORD_COPY = PACKED_RASTER,
`ifdef SHAMA_GPU_WORD_JOURNAL
    parameter integer JOURNAL_WORDS = 8,
`endif
`ifdef SHAMA_SERIAL_GPU_PRODUCT
    parameter bit SERIAL_PRODUCT = 1'b1,
`else
    parameter bit SERIAL_PRODUCT = 1'b0,
`endif
    localparam integer SCAN_BITS = (WIDTH % 32 == 0) ? 32 : 1
)(
    input  logic        clk,
    input  logic        rst,

    input  logic        mmio_valid,
    input  logic        mmio_we,
    input  logic [11:0] mmio_addr,
    input  logic [31:0] mmio_wdata,
    input  logic [3:0]  mmio_wstrb,
    output logic        mmio_ready,
    output logic [31:0] mmio_rdata,

    output logic        vram_valid,
    output logic        vram_we,
    output logic [14:0] vram_addr,
    output logic [31:0] vram_wdata,
    output logic [3:0]  vram_wstrb,
    input  logic        vram_ready,
    input  logic [31:0] vram_rdata,

    output logic        disp_valid,
`ifdef SHAMA_GUARDED_PANEL
    output wire [((HEIGHT>1)?$clog2(HEIGHT):1)-1:0] disp_row,
    output wire [((WIDTH>SCAN_BITS)?$clog2(WIDTH/SCAN_BITS):1)-1:0] disp_column,
`else
    output logic [15:0] disp_index,
`endif
    output logic [SCAN_BITS-1:0] disp_data,
    input  logic        disp_ready,
    input  logic        disp_drained,
    output logic        busy,
    output logic        capacity_fault,
    input  logic        clear_capacity_fault
`ifdef SHAMA_PRIVATE_GPU_QUEUE
    ,output logic [7:0]   queue_row_address
    ,output wire  [127:0] queue_write_data
    ,output wire          queue_write_commit
    ,input  wire [127:0]  queue_selected_word
`endif
);
    localparam integer PIXELS = WIDTH*HEIGHT;
    localparam integer FRAME_BYTES = (PIXELS+7)/8;
    localparam integer FRAME_WORDS = (FRAME_BYTES+3)/4;
    localparam integer FRAME_BITS = FRAME_WORDS>1 ? $clog2(FRAME_WORDS) : 1;
    localparam integer X_BITS = WIDTH>1 ? $clog2(WIDTH) : 1;
    localparam integer Y_BITS = HEIGHT>1 ? $clog2(HEIGHT) : 1;
    localparam integer ROW_WORDS = WIDTH / 32;
    localparam integer COLUMN_BITS = ROW_WORDS>1 ? $clog2(ROW_WORDS) : 1;
    localparam bit WORD_RUNS = PACKED_RASTER && SCAN_BITS==32;
    localparam bit COLUMN_SPAN = WORD_COPY && SCAN_BITS==32 && ROW_WORDS>1;
`ifdef SHAMA_GPU_SELECTIVE_COPY
    localparam bit SELECTIVE_COPY = COLUMN_SPAN;
`else
    localparam bit SELECTIVE_COPY = 1'b0;
`endif
    localparam bit SERIAL_RASTER = WORD_RUNS && SERIAL_PRODUCT;
`ifdef SHAMA_GUARDED_PANEL
    // Word-mode panel transfers never overlap a draw, copy or scroll.
    // Share both the data register and the sequential address counter.
    localparam bit SHARED_SCAN = SCAN_BITS==32;
`else
    // Keep the indexed reference signals defined even between beats.
    localparam bit SHARED_SCAN = WORD_RUNS;
`endif
    // Raster operands are signed coordinates within +/-4096. Primitives are
    // clipped to the screen; invalid dimensions/resource spans fail atomically.
    // This bounds all work even when an application submits corrupt arguments.
    localparam integer COORD_LIMIT = 4096;
    localparam integer MAX_RADIUS = 512;
    localparam integer QUEUE_PTR_BITS = (QUEUE_DEPTH>1)?$clog2(QUEUE_DEPTH):1;
    localparam integer NOTICE_X=(WIDTH>=320)?24:0;
    localparam integer NOTICE_Y=(HEIGHT>=120)?48:0;

    // Word-aligned packed VRAM: two frames, text, then sprites. Scrolling
    // moves the back buffer in overlap-safe order and needs no third frame.
    localparam [14:0]
        FB0_BASE     = 15'h0000,
        FB1_BASE     = FRAME_WORDS*4,
        TEXT_BASE    = FRAME_WORDS*8,
        SPRITE_BASE  = FRAME_WORDS*8+256;

    localparam [7:0]
        GPU_NOP=8'h00, GPU_CLEAR=8'h01, GPU_SET_PIXEL=8'h02,
        GPU_CLEAR_PIXEL=8'h03, GPU_INVERT_PIXEL=8'h04, GPU_READ_PIXEL=8'h05,
        GPU_LINE=8'h06, GPU_RECT=8'h07, GPU_FILL_RECT=8'h08,
        GPU_BLIT=8'h09, GPU_SPRITE=8'h0a, GPU_DRAW_CHAR=8'h0b,
        GPU_DRAW_TEXT=8'h0c, GPU_SCROLL=8'h0d, GPU_SET_CLIP=8'h0e,
        GPU_RESET_CLIP=8'h0f, GPU_SET_FONT=8'h10, GPU_SET_COLOR=8'h11,
        GPU_SET_CURSOR=8'h12, GPU_COPY_BUFFER=8'h13, GPU_SWAP_BUFFER=8'h14,
        GPU_PUSH_DIRTY=8'h15, GPU_FENCE=8'h16, GPU_CIRCLE=8'h17,
        GPU_NOTICE=8'h18;

    typedef enum logic [4:0] {
        ST_IDLE, ST_DISPATCH,
        ST_CLEAR_WRITE,

        ST_PIXEL_READ, ST_PIXEL_WRITE,
        ST_LINE_PIXEL, ST_LINE_ADV,
        ST_RECT_PIXEL, ST_RECT_ADV,
        ST_CIRCLE_PIXEL, ST_CIRCLE_ADV,

        ST_BLIT_READ, ST_BLIT_PIXEL, ST_BLIT_ADV,
        ST_TEXT_CHAR_READ, ST_TEXT_PIXEL, ST_TEXT_ADV,

        ST_COPY_READ, ST_COPY_WRITE,
        ST_SCROLL_WORD_PREP, ST_SCROLL_WORD_LO, ST_SCROLL_WORD_HI, ST_SCROLL_WORD_WRITE,
        ST_SCROLL_SRC_READ, ST_SCROLL_DST_PIXEL, ST_SCROLL_ADV, ST_SCROLL_STEP,

        ST_PUSH_READ, ST_PUSH_SEND, ST_PUSH_FIND, ST_PUSH_COMPOSE,
        ST_COPY_FIND
    } state_t;

    localparam [1:0] PIX_VALUE=0, PIX_INVERT=2, PIX_READ=3;

    state_t state;
    state_t pixel_return;

    logic front_sel;
    logic draw_color;
    logic font_id;
    integer cursor_x,cursor_y;
    logic cursor_enabled;
    logic cursor_single;
    // A row bit records any difference between front/back since their last
    // copy. It must survive a swap: swapping back also changes the display.
    logic [HEIGHT-1:0] buffer_diff_rows;
    // A center two rows outside the visible panel can still dirty an edge.
    // The packed engine holds centers still and advances a four-bit window.
    logic [HEIGHT+3:0] pending_centers;
    logic pending_cursor;
    logic [$clog2(HEIGHT+1)-1:0] push_row,presented_rows;
    integer clip_x0,clip_y0,clip_x1,clip_y1;
    logic [31:0] fence_count;
    // Only a fence or a single pixel publishes a readback. Every fence
    // advances the same counter, so it already holds the full result.
    logic read_fence, read_pixel;
    wire [31:0] readback = read_fence ? fence_count : {31'd0, read_pixel};
    logic queue_error;
    logic [7:0] notice_code;
    logic notice_glyph;

    logic [7:0] command_reg;
    logic [31:0] arg_reg [0:7];

    logic [QUEUE_PTR_BITS-1:0] q_head,q_tail;
    localparam integer COUNT_BITS = $clog2(QUEUE_DEPTH+1);
    localparam bit WRAPS_NATURALLY = QUEUE_DEPTH==(1<<QUEUE_PTR_BITS);
    logic [COUNT_BITS-1:0] q_count;

    // SET_CLIP exposes four arbitrary 32-bit words via MMIO. Its tag leaves
    // all 128 payload bits intact. In every other command argument 3 is a
    // bounded coordinate or dimension, leaving room for opcode and height.
    // Out-of-range words must stay invalid even if their low bits look valid.
    // The eight MMIO argument registers always retain their original values.
    localparam integer COMMAND_BITS = 129;
    wire [4:0] packed_op = (|command_reg[7:5]) ? 5'h1f : command_reg[4:0];
    wire valid_height = !(|arg_reg[4][31:11]) && (!arg_reg[4][10] || !(|arg_reg[4][9:0]));
    wire [10:0] packed_height = valid_height ? arg_reg[4][10:0] : 11'd1025;
    wire [15:0] packed_arg3 = (&arg_reg[3][31:15] || ~|arg_reg[3][31:15])
                              ? arg_reg[3][15:0] : 16'h7fff;
    wire submit_clip = command_reg==GPU_SET_CLIP;
    wire [31:0] packed_high = submit_clip ? arg_reg[3] : {packed_op,packed_height,packed_arg3};
    // In packed private-queue mode the first three argument registers
    // drive their bank pins directly. Keep the pins motionless throughout
    // reset, then restore zeroes on the first active edge. A read or
    // submit on that edge already sees zero, as if reset was synchronous.
    wire [95:0] first_arguments = {arg_reg[2],arg_reg[1],arg_reg[0]};
`ifdef SHAMA_PRIVATE_GPU_QUEUE
    localparam bit SHARE_ARGS = PACKED_RASTER;
    logic reset_arguments;
    always_ff @(posedge clk) reset_arguments<=rst;
    wire arguments_zero = SHARE_ARGS && reset_arguments;
`else
    localparam bit SHARE_ARGS = 1'b0;
    wire arguments_zero = 1'b0;
`endif
    wire [COMMAND_BITS-1:0] submitted = {submit_clip,packed_high,arguments_zero ? 96'd0 : first_arguments};
    logic [COMMAND_BITS-1:0] current;
    wire [7:0] cur_op = current[128] ? GPU_SET_CLIP : {3'b0,current[127:123]};
    wire [31:0] ca[0:4];
    assign ca[0] = current[31:0];
    assign ca[1] = current[63:32];
    assign ca[2] = current[95:64];
    assign ca[3] = current[128] ? current[127:96] : {{16{current[111]}},current[111:96]};
    assign ca[4] = {21'b0,current[122:112]};

    // Generic pixel RMW engine.
    integer raster_x,raster_y;
    logic [(HEIGHT>1 ? $clog2(HEIGHT) : 1)-1:0] pix_y;
    logic [1:0] pixel_action;
    logic pixel_value;
    logic [FRAME_BITS-1:0] pixel_word_index;
    logic [4:0] pixel_bit_index;
    logic [31:0] pixel_word;
    logic [COLUMN_BITS-1:0] pix_column;
    // A contiguous horizontal run can reuse one read until its last
    // pixel. Open runs never outlive a destination word or a command.
    logic run_open,run_more;

    // Only one stream is active. The word cursor for clear, copy and
    // scroll is also the byte cursor for text and sprite DMA. Keep the
    // carry at byte 1024 even with a one-word framebuffer.
    localparam integer WORK_BITS = FRAME_BITS>11 ? FRAME_BITS : 11;
    logic [WORK_BITS-1:0] work_word;
    logic [31:0] copy_word;
    logic clear_value;

    // The full command is available through dispatch. Valid shape
    // coordinates fit signed 14 bits, including +4096. Keep their low
    // bits in place and reuse the spare high bits as traversal storage.
    // SET_CLIP and SET_CURSOR consume full words directly at dispatch.
    wire signed [13:0] shape_x = ca[0][13:0], shape_y = ca[1][13:0];
    wire signed [13:0] line_x1 = ca[2][13:0], line_y1 = ca[3][13:0];
    wire signed [14:0] delta_x = line_x1 - shape_x;
    wire signed [14:0] delta_y = line_y1 - shape_y;
    wire signed [14:0] dx = delta_x < 0 ? -delta_x : delta_x;
    wire signed [14:0] neg_dy = delta_y > 0 ? -delta_y : delta_y;
    // Each magnitude is at most 8192. A two-axis step starts with error
    // in [-abs(dy)/2,dx/2], so the new error is bounded by +/-12288.
    // A one-axis step only moves the error toward the opposite threshold.
    // Only one primitive is active. Reuse its traversal registers
    // across commands. For lines, these hold the absolute point and
    // signed Bresenham deltas. Rectangles, circles and blits instead
    // store the current offsets and inclusive last offsets. Text uses
    // the X counter and the last column field for the glyph origin.
    logic signed [13:0] lx,ly;
    // Deltas use bits 31:17 of arguments 0 and 1. Line error uses the
    // same slice in argument 2. Circles need only its ten-bit radius
    // and no fourth operand, leaving room for both signed margins.
    localparam integer DX_SLOT=17, DY_SLOT=49, ERR_SLOT=81;
    localparam integer MARGIN_SLOT=76, ROW_SLOT=96;
    wire signed [14:0] ldx = current[DX_SLOT+:15], ldy = current[DY_SLOT+:15];
    wire signed [14:0] lerr = current[ERR_SLOT+:15];
    wire signed [19:0] pixel_margin = current[MARGIN_SLOT+:20];
    wire signed [19:0] row_margin = current[ROW_SLOT+:20];
    wire last_column = lx==ldx;
    wire last_row = ly==ldy;
    wire line_left = delta_x[14], line_up = delta_y[14];
    // All non-line traversals count forward. Select the signed increment
    // before the adders so descending lines share the same two counters.
    wire line_adv = WORD_RUNS ? state==ST_LINE_PIXEL : state==ST_LINE_ADV;
    wire blit_adv = WORD_RUNS ? state==ST_BLIT_PIXEL : state==ST_BLIT_ADV;
    wire signed [13:0] next_x = lx + ((line_adv && line_left) ? -14'sd1 : 14'sd1);
    wire signed [13:0] next_y = ly + ((line_adv && line_up) ? -14'sd1 : 14'sd1);
    wire signed [15:0] line_e2 = {lerr,1'b0};
    wire line_step_x = line_e2 >= ldy;
    wire line_step_y = line_e2 <= ldx;

    // Rectangle.
    // Valid widths and heights are 1..4096. Work in inclusive offsets
    // 0..4095, and get the original outline edges from the latched command.
    wire [11:0] rx = lx[11:0], ry = ly[11:0];
    wire [11:0] rx_last = ldx[11:0];
    wire [11:0] rect_right = ca[2][11:0]-1'b1, rect_bottom = ca[3][11:0]-1'b1;
    wire rect_horizontal = cur_op==GPU_FILL_RECT || ry==0 || ry==rect_bottom;
    wire [12:0] run_last = {1'b0,rx}+13'd31;

    // Offsets in the visible bounding box are in [-512,512]. An initial
    // offset can be positive when the center is off the left/top edge.
    wire signed [13:0] radius = {4'd0,ca[2][9:0]};
    // For a negative origin both shapes start at zero on the screen.
    // Otherwise a rectangle begins at offset zero, and a circle at
    // max(-radius,-origin). Empty ranges are rejected before drawing.
    wire signed [13:0] trim_x = shape_x>=radius ? radius : shape_x;
    wire signed [13:0] trim_y = shape_y>=radius ? radius : shape_y;
    wire signed [13:0] first_x = (cur_op==GPU_CIRCLE || shape_x<0) ? -trim_x : 14'sd0;
    wire signed [13:0] first_y = (cur_op==GPU_CIRCLE || shape_y<0) ? -trim_y : 14'sd0;
    wire signed [10:0] cxo = lx[10:0], cyo = ly[10:0];
    // Both primitives use the same offset to the furthest visible column
    // and row. No valid rectangle can reach x or y beyond 4096+4095.
    wire signed [14:0] right_edge = (WIDTH>8192 ? 8192 : WIDTH)-1-shape_x;
    wire signed [14:0] bottom_edge = (HEIGHT>8192 ? 8192 : HEIGHT)-1-shape_y;
    wire signed [14:0] span_x = cur_op==GPU_CIRCLE ? {1'b0,radius} : {3'b0,rect_right};
    wire signed [14:0] span_y = cur_op==GPU_CIRCLE ? {1'b0,radius} : {3'b0,rect_bottom};
    wire signed [14:0] last_x = span_x<right_edge ? span_x : right_edge;
    wire signed [14:0] last_y = span_y<bottom_edge ? span_y : bottom_edge;
    wire empty_bounds = first_x>last_x || first_y>last_y;
    logic circle_first;

    // Share the BLIT span multiplier. Dispatch computes r²-x0² as
    // (r-x0)(r+x0). The first pixel cycle then subtracts y0². Each factor
    // is at most 1024 and all later pixels use only a signed difference.
    wire [10:0] abs_y = cyo<0 ? -cyo : cyo;
    // Form the two factors in parallel with clipping. On an unclipped
    // left edge x0 is -r and the initial product is already zero.
    wire [10:0] circle_plus  = shape_x>=radius ? {radius[9:0],1'b0} : radius+shape_x;
    wire [10:0] circle_minus = shape_x>=radius ? 11'd0 : radius-shape_x;
    wire [10:0] product_a = circle_first ? abs_y : cur_op==GPU_CIRCLE ? circle_plus : ca[3][10:0];
    wire [10:0] product_b = circle_first ? abs_y : cur_op==GPU_CIRCLE ? circle_minus : ca[4][10:0];
    wire [20:0] raster_product;
    // A circle factor of 1024 occurs only with the other factor zero.
    // For BLIT the 1024-byte cases are checked directly at bad_blit.
    // All remaining products fit two ten-bit operands and twenty bits.
    wire [9:0] factor_a = product_a[9:0], factor_b = product_b[9:0];
    // Separate area experiment. The pixel-word register is dead
    // throughout BLIT validation and circle setup. Its lower 20 bits
    // hold {partial product, remaining multiplier} for ten shifts.
    // Bypass zero, unit and small square products to keep short commands fast.
    logic [3:0] product_step;
    wire tiny_square = !(|factor_a[9:2]) && factor_a==factor_b && factor_a[1];
    wire simple_product = factor_a<=1 || factor_b<=1 || tiny_square;
    wire product_start = (state==ST_DISPATCH &&
                          (cur_op==GPU_BLIT || cur_op==GPU_SPRITE || cur_op==GPU_CIRCLE)) ||
                         (state==ST_CIRCLE_PIXEL && circle_first);
    wire product_wait = SERIAL_RASTER && product_start && !simple_product && product_step!=9;
    wire [10:0] product_sum = {1'b0,pixel_word[19:10]} +
                              (pixel_word[0] ? {1'b0,factor_a} : 11'd0);
    wire [19:0] product_shift = {product_sum,pixel_word[9:1]};
    if(SERIAL_RASTER) begin : serial_product
        assign raster_product = !simple_product ? product_shift :
                                tiny_square ? (factor_a[0] ? 9 : 4) :
                                factor_a==0 || factor_b==0 ? 0 :
                                factor_a==1 ? factor_b : factor_a;
        always_ff @(posedge clk) begin
            if(rst || !product_wait) product_step<=0;
            else product_step<=product_step+1'b1;
        end
    end else begin : parallel_product
        // For a start at -r, the initial X margin is exactly zero.
        // Bypass that product at the row register. This keeps the
        // comparison out of the parallel multiplier's operand paths.
        wire [9:0] a = circle_first ? abs_y : cur_op==GPU_CIRCLE ? radius+shape_x : ca[3][9:0];
        wire [9:0] b = circle_first ? abs_y : cur_op==GPU_CIRCLE ? radius-shape_x : ca[4][9:0];
        assign raster_product = a * b;
    end
    // Margin = r²-x²-y² lies in [-262144,262144]. Crossing a row advances
    // its saved first-column margin. Otherwise advance x. For either axis
    // (n+1)²-n² = 2n+1, including negative n.
    wire signed [11:0] circle_step = {last_column ? cyo : cxo,1'b1};
    wire signed [19:0] next_margin =
        (circle_first || last_column ? row_margin : pixel_margin) -
        (circle_first ? $signed(raster_product[19:0]) : circle_step);
    wire signed [19:0] margin = !WORD_RUNS && circle_first ? next_margin : pixel_margin;
    // Unsigned comparison excludes negative margins. Radius zero includes
    // only the center. Otherwise the inclusive inner edge is (r-1)².
    wire [10:0] ring_width = radius==0 ? 11'd1 : {radius[9:0],1'b0};

    // Text and sprites share one absolute byte counter. A sprite advances
    // once per pixel, even if clipped or transparent. Text advances after
    // the last glyph row and keeps the carry for the 256-byte endpoint.
    wire [10:0] stage_pos = work_word[10:0];
    // BLIT retains its issued dimensions through retirement. They also
    // encode the last offset for 1024 via ten-bit wrap.
    wire [10:0] bw = ca[3][10:0], bh = ca[4][10:0];
    wire [9:0] blit_last_x = bw[9:0]-1'b1;
    wire [9:0] blit_last_y = bh[9:0]-1'b1;
    wire blit_transparent = cur_op==GPU_SPRITE;
    // Each aligned read provides four source pixels, including when
    // only the trailing bytes belong to the first row of a rectangle.
    logic [3:0] sprite_lanes;
    wire sprite_bit = PACKED_RASTER ? sprite_lanes[stage_pos[1:0]] : sprite_lanes[0];

    // Character/text.
    wire [8:0] text_len = ca[1][8:0];
    wire [9:0] text_end = {1'b0,ca[0][8:0]} + {1'b0,text_len};
    wire text_done = stage_pos[8:0]==text_end[8:0];
    wire [7:0] staging_byte;
    for(genvar b=0;b<8;b++)
        assign staging_byte[b] = (stage_pos[1:0]==0 && vram_rdata[b]) ||
                                 (stage_pos[1:0]==1 && vram_rdata[8+b]) ||
                                 (stage_pos[1:0]==2 && vram_rdata[16+b]) ||
                                 (stage_pos[1:0]==3 && vram_rdata[24+b]);
    // A valid glyph origin is in [-4096,4096]. At most 256 characters
    // advance x by six pixels each, so both coordinates fit signed 14 bits.
    // Reuse the last-column register. The baseline never changes within
    // a string and remains in the command until retirement.
    wire signed [13:0] text_x = ldx[13:0];
    wire signed [13:0] text_y = cur_op==GPU_DRAW_CHAR ? line_x1 : line_y1;
    // Retain the font row between commands. Odd-width scanout can
    // expose it on disp_data even outside a valid beat.
    logic [2:0] text_row;
    wire [2:0] text_col = lx[2:0];
    logic [7:0] text_char;

    // Scroll.
    // The current command is stable until retirement. Only validated
    // displacements strictly inside the screen reach the scroll states.
    wire signed [X_BITS:0] scroll_dx = ca[0][X_BITS:0];
    wire signed [Y_BITS:0] scroll_dy = ca[1][Y_BITS:0];
    wire signed [X_BITS+1:0] scroll_sx;
    wire signed [Y_BITS+1:0] scroll_sy;
    logic scroll_source_bit;
    logic signed [Y_BITS+1:0] scroll_row;
    logic signed [X_BITS:0] scroll_column;
    assign scroll_sx = scroll_column - scroll_dx;
    assign scroll_sy = scroll_row - scroll_dy;
    // For whole-word rows, floor(source/32) = destination_word +
    // floor(-dx/32) - dy*(WIDTH/32). The five low bits of dx suffice for
    // the shift. A row or word beyond either edge is represented exactly.
    wire signed [FRAME_BITS+1:0] scroll_first = $signed(-scroll_dx) >>> 5;
    wire signed [FRAME_BITS+1:0] scroll_rows = scroll_dy * (WIDTH/32);
    wire signed [FRAME_BITS+1:0] scroll_offset = scroll_first - scroll_rows;
    wire signed [FRAME_BITS+1:0] scroll_source_word =
        $signed({1'b0,work_word[FRAME_BITS-1:0]}) + scroll_offset;
    wire signed [FRAME_BITS+1:0] scroll_neighbor = scroll_source_word + 1'b1;
    wire [4:0] scroll_shift = -ca[0][4:0];
    // For |dx| < WIDTH, the sign of dy alone fixes direction unless dy=0.
    wire move_backwards = scroll_dy>0 || (scroll_dy==0 && scroll_dx>0);
    wire [WORK_BITS-1:0] next_work_word =
        work_word + (state==ST_SCROLL_WORD_WRITE && move_backwards ? {WORK_BITS{1'b1}} : 1'b1);
    // A shared eight-bit edge pattern and four group controls replace
    // 32 five-bit shift comparisons. The wrapped lanes consume a second
    // source word, so test its edge once, independently of the first.
    wire [31:0] scroll_wrap;
    wire [7:0] low_wrap;
    for(genvar k=0;k<8;k++)
        assign low_wrap[k] = scroll_shift[2:0] > (7-k);
    for(genvar b=0;b<32;b++) begin : wrap_columns
        localparam integer G=(31-b)/8;
        wire match = scroll_shift[4:3] == G;
        wire full = scroll_shift[4:3] > G;
        assign scroll_wrap[b] = full || (match && low_wrap[b%8]);
    end
    wire scroll_valid = $unsigned(scroll_sy)<HEIGHT;
    wire allow_low = scroll_valid && $unsigned(scroll_sx)<WIDTH;
    wire allow_high = scroll_valid && scroll_sx>-32 && scroll_sx<WIDTH-31;
    wire [31:0] scroll_word_mask;
    for(genvar b=0;b<32;b++)
        assign scroll_word_mask[b] = scroll_wrap[b] ? allow_high : allow_low;

    // Shift the largest distance first. Stage k needs only the 32
    // result lanes plus the largest shift still possible below k.
    wire [62:0] scroll_pair = {pixel_word[30:0],copy_word};
    wire [46:0] shift16 = scroll_shift[4] ? scroll_pair[62:16] : scroll_pair[46:0];
    wire [38:0] shift8 = scroll_shift[3] ? shift16[46:8] : shift16[38:0];
    wire [34:0] shift4 = scroll_shift[2] ? shift8[38:4] : shift8[34:0];
    wire [32:0] shift2 = scroll_shift[1] ? shift4[34:2] : shift4[32:0];
    wire [31:0] shifted_scroll = scroll_shift[0] ? shift2[32:1] : shift2[31:0];

    // Display push.
    logic [FRAME_BITS-1:0] scan_word;
    wire [FRAME_BITS-1:0] push_word_index = SHARED_SCAN ? work_word[FRAME_BITS-1:0] : scan_word;
    logic [4:0] push_bit_index;
    logic [31:0] push_word;
    logic [COLUMN_BITS-1:0] push_word_column;
    wire [15:0] scan_index = push_word_index*32 + (SCAN_BITS==32 ? 0 : push_bit_index);
    wire signed [31:0] scan_x = (SCAN_BITS==32) ? {push_word_column,push_bit_index} : scan_index%WIDTH;
    wire signed [31:0] scan_y = $signed({1'b0,push_row});
`ifdef SHAMA_GUARDED_PANEL
    // The physical panel addresses a row and a slot in that row. These
    // counters already hold the address until the beat is accepted.
    assign disp_row = push_row[Y_BITS-1:0];
    assign disp_column = SCAN_BITS==32 ? push_word_column : scan_x;
`endif
    logic visible_pixel, word_has_overlay;

    // Cursor and pixel writes share a decoder. Scanout reads push_row
    // directly so its advance decision never waits on the write address.
    // A center must pass the full signed range check before setting a bit.
    localparam integer CENTER_BITS = $clog2(HEIGHT+4);
    localparam integer LOW_BITS = CENTER_BITS/2;
    localparam integer HIGH_BITS = CENTER_BITS-LOW_BITS;
    // Reset, clear and scroll mark all differences. Only reset also
    // marks every cursor center, including the two beyond either edge.
    wire mark_all = rst || (state==ST_DISPATCH && cur_op==GPU_SCROLL) ||
                    (state==ST_CLEAR_WRITE && vram_ready);
    wire mark_pixel = state==ST_PIXEL_WRITE && vram_ready;
    wire [CENTER_BITS-1:0] row_key = state==ST_DISPATCH ? cursor_y[CENTER_BITS-1:0] : pix_y;
    // Qualify the two write strobes once per group instead of once per
    // bit. A swap reads the same groups by reducing the selected column
    // locally, then choosing just the matching group.
    localparam integer ROW_GROUP_SIZE = 1<<LOW_BITS;
    localparam integer ROW_GROUPS = (HEIGHT+ROW_GROUP_SIZE-1)/ROW_GROUP_SIZE;
    wire cursor_near_y = (&cursor_y[31:1]) ||
                         (!(|cursor_y[31:CENTER_BITS]) && cursor_y[CENTER_BITS-1:0]<=HEIGHT+1);
    wire mark_cursor = state==ST_DISPATCH && cur_op==GPU_SET_CURSOR &&
                       cursor_enabled && cursor_near_y;
    wire [ROW_GROUP_SIZE-1:0] row_low;
    wire [(1<<HIGH_BITS)-1:0] row_high, cursor_high;
    wire [ROW_GROUPS-1:0] dirty_high, dirty_hit;
    localparam integer PAIRS_PER_GROUP = ROW_GROUP_SIZE/2;
    localparam integer CENTER_GROUPS = (HEIGHT+4+ROW_GROUP_SIZE-1)/ROW_GROUP_SIZE;
    wire [ROW_GROUPS*PAIRS_PER_GROUP-1:0] row_pairs;
    wire [ROW_GROUP_SIZE-1:0] dirty_column;
    wire [ROW_GROUPS-1:0] dirty_select;
    for(genvar i=0;i<ROW_GROUPS;i++)
        assign dirty_select[i]=(push_row>>LOW_BITS)==i;
    for(genvar lo=0;lo<ROW_GROUP_SIZE;lo++) begin : decode_row_column
        assign dirty_column[lo] = push_row[LOW_BITS-1:0]==lo;
        assign row_low[lo] = mark_all || row_key[LOW_BITS-1:0]==lo;
    end
    for(genvar hi=0;hi<(1<<HIGH_BITS);hi++) begin : decode_row_group
        assign row_high[hi] = row_key[CENTER_BITS-1:LOW_BITS]==hi;
        assign cursor_high[hi] = rst || (mark_cursor && row_high[hi]);
        if(hi<ROW_GROUPS) begin
            assign dirty_high[hi] = mark_all || (mark_pixel && row_high[hi]);
            assign dirty_hit[hi] = dirty_select[hi] && |row_pairs[hi*PAIRS_PER_GROUP+:PAIRS_PER_GROUP];
        end
    end
    // Two neighboring rows drive a single term in their local read tree.
    // A partial group ends with a single bit or a pair, followed by zeros.
    for(genvar pair=0;pair<ROW_GROUPS*PAIRS_PER_GROUP;pair++) begin : dirty_pairs
        localparam integer R=pair*2, C=R%ROW_GROUP_SIZE;
        if(R+1<HEIGHT) begin
`ifdef SHAMA_PRIVATE_GPU_QUEUE
            AO22 read_two(.A(buffer_diff_rows[R]),.B(dirty_column[C]),
                          .C(buffer_diff_rows[R+1]),.D(dirty_column[C+1]),.Y(row_pairs[pair]));
`else
            assign row_pairs[pair] = (buffer_diff_rows[R] && dirty_column[C]) ||
                                     (buffer_diff_rows[R+1] && dirty_column[C+1]);
`endif
        end else if(R<HEIGHT)
            assign row_pairs[pair] = buffer_diff_rows[R] && dirty_column[C];
        else assign row_pairs[pair]=1'b0;
    end
    // Preserve all 32 bits for MMIO and off-screen rejection. Only an
    // in-range X or a center within two rows of the panel is compared
    // in the overlay path. Both distances include a signed guard bit.
    wire cursor_visible = cursor_enabled && in_screen(cursor_x,cursor_y);
    wire signed [CENTER_BITS:0] cursor_dy =
        $signed({1'b0,push_row}) - $signed(cursor_y[CENTER_BITS:0]);
    wire signed [X_BITS:0] cursor_dx =
        $signed({1'b0,scan_x[X_BITS-1:0]}) - $signed({1'b0,cursor_x[X_BITS-1:0]});
    wire cursor_row = cursor_near_y && cursor_dy>=-2 && cursor_dy<=2;
    wire notice_row = scan_y>=NOTICE_Y && scan_y<NOTICE_Y+72;
    // A moving five-row window needs only the arriving end of the
    // window from storage. Scan through the same row and column selects
    // as SWAP, leaving all 184 pending bits stationary during a push.
`ifdef SHAMA_PACKED_GPU
    wire [ROW_GROUPS*PAIRS_PER_GROUP-1:0] cursor_pairs;
    wire [ROW_GROUPS-1:0] cursor_hit;
    logic [3:0] cursor_window;
    for(genvar pair=0;pair<ROW_GROUPS*PAIRS_PER_GROUP;pair++) begin : center_pairs
        localparam integer R=pair*2, C=R%ROW_GROUP_SIZE;
        if(R+1<HEIGHT) begin
`ifdef SHAMA_PRIVATE_GPU_QUEUE
            AO22 read_two(.A(pending_centers[R+4]),.B(dirty_column[C]),
                          .C(pending_centers[R+5]),.D(dirty_column[C+1]),.Y(cursor_pairs[pair]));
`else
            assign cursor_pairs[pair] = (pending_centers[R+4] && dirty_column[C]) ||
                                        (pending_centers[R+5] && dirty_column[C+1]);
`endif
        end else if(R<HEIGHT) assign cursor_pairs[pair] = pending_centers[R+4] && dirty_column[C];
        else assign cursor_pairs[pair]=1'b0;
    end
    for(genvar hi=0;hi<ROW_GROUPS;hi++)
        assign cursor_hit[hi] = dirty_select[hi] && |cursor_pairs[hi*PAIRS_PER_GROUP+:PAIRS_PER_GROUP];
    wire selected_cursor = |cursor_window || |cursor_hit;
`else
    wire selected_cursor = |pending_centers[4:0];
`endif
    wire send_row = selected_cursor || (pending_cursor && cursor_row) ||
                    (cur_op==GPU_SWAP_BUFFER && |dirty_hit) ||
                    (cur_op==GPU_NOTICE && notice_row);

    wire last_scan_beat = (SCAN_BITS==32) ? (push_word_column==ROW_WORDS-1) :
                          (push_word_index*32+push_bit_index+1>=(push_row+1)*WIDTH);
    // Copy reuses the scanout row selector, column counter and address.
    // A reset, clear or scroll makes a sequential transfer cheaper than
    // checking every row. Odd-width frames can share words between rows.
    logic all_rows;
    wire dense_copy = SCAN_BITS==1 || all_rows;
`ifdef SHAMA_GPU_WORD_JOURNAL
    // Each entry holds one relative address (row * ROW_WORDS + column).
    // A swap changes the bases, never the set of differing addresses.
    localparam integer SLOTS = JOURNAL_WORDS>0 ? JOURNAL_WORDS : 1;
    logic [SLOTS-1:0] journal_valid;
    logic journal_overflow;
    wire journal_mode = COLUMN_SPAN && JOURNAL_WORDS>0 && !dense_copy && !journal_overflow;
    // The in-flight word was removed when its read address was loaded.
    // Its linear value can be the final screen word at any point.
    wire final_copy_word = journal_mode ? !journal_valid[0] : work_word==FRAME_WORDS-1;
`endif
    wire copy_done = (state==ST_COPY_WRITE && vram_ready &&
`ifdef SHAMA_GPU_WORD_JOURNAL
                      final_copy_word) ||
`else
                      work_word==FRAME_WORDS-1) ||
`endif
                     (state==ST_COPY_FIND && push_row>=HEIGHT);
    wire advance_row = (state==ST_PUSH_FIND && !send_row) ||
                       (state==ST_PUSH_SEND && disp_ready && last_scan_beat);
    wire scan_done = state==ST_PUSH_FIND && push_row>=HEIGHT;
`ifdef SHAMA_PACKED_GPU
    wire retain_centers = !scan_done;
`else
    // After HEIGHT shifts only the low four positions can still be
    // nonzero. Clear these on retirement, including a stalled drain.
    wire [HEIGHT+3:0] center_next = pending_centers>>1;
    wire [HEIGHT+3:0] shift_data = {center_next[HEIGHT+3:4],scan_done ? 4'd0 : center_next[3:0]};
    wire retain_centers = !advance_row && !scan_done;
`endif
    wire [HEIGHT+3:0] pending_next;
    wire [HEIGHT-1:0] dirty_next;
    wire [CENTER_GROUPS-1:0] keep_center, shift_center;
    wire [ROW_GROUPS-1:0] keep_dirty;
    // Each control drives one repeater per group. A completed copy
    // clears the differences and preserves pending cursor moves.
    for(genvar group=0;group<CENTER_GROUPS;group++) begin : row_controls
`ifdef SHAMA_PRIVATE_GPU_QUEUE
        BUF hold(.A(retain_centers),.Y(keep_center[group]));
`ifndef SHAMA_PACKED_GPU
        BUF advance(.A(advance_row || scan_done),.Y(shift_center[group]));
`endif
        if(group<ROW_GROUPS) BUF retain(.A(!rst && !copy_done),.Y(keep_dirty[group]));
`else
        assign keep_center[group]=retain_centers;
        assign shift_center[group]=advance_row || scan_done;
        if(group<ROW_GROUPS) assign keep_dirty[group]=!rst && !copy_done;
`endif
    end
    for(genvar row=0;row<HEIGHT;row++) begin : dirty_rows
        localparam integer G=row/ROW_GROUP_SIZE, C=row%ROW_GROUP_SIZE;
`ifdef SHAMA_PRIVATE_GPU_QUEUE
        AO22 mark(.A(buffer_diff_rows[row]),.B(keep_dirty[G]),
                  .C(dirty_high[G]),.D(row_low[C]),.Y(dirty_next[row]));
`else
        assign dirty_next[row]=(buffer_diff_rows[row] && keep_dirty[G]) || (dirty_high[G] && row_low[C]);
`endif
    end
    for(genvar row=0;row<HEIGHT+4;row++) begin : decode_center
        localparam [CENTER_BITS-1:0] KEY = row-2;
        localparam integer G=row/ROW_GROUP_SIZE;
`ifdef SHAMA_PACKED_GPU
`ifdef SHAMA_PRIVATE_GPU_QUEUE
        AO22 stamp(.A(cursor_high[KEY[CENTER_BITS-1:LOW_BITS]]),.B(row_low[KEY[LOW_BITS-1:0]]),
                   .C(pending_centers[row]),.D(keep_center[G]),.Y(pending_next[row]));
`else
        assign pending_next[row]=(pending_centers[row] && keep_center[G]) ||
                                 (cursor_high[KEY[CENTER_BITS-1:LOW_BITS]] && row_low[KEY[LOW_BITS-1:0]]);
`endif
`else
        // Advancing and stamping are mutually exclusive except during
        // reset. Then both parts of the stamp are high on every lane.
        wire retain;
`ifdef SHAMA_PRIVATE_GPU_QUEUE
        AO22 choose(.A(pending_centers[row]),.B(keep_center[G]),
                    .C(shift_data[row]),.D(shift_center[G]),.Y(retain));
        AO21 stamp(.A(cursor_high[KEY[CENTER_BITS-1:LOW_BITS]]),.B(row_low[KEY[LOW_BITS-1:0]]),
                   .C(retain),.Y(pending_next[row]));
`else
        assign retain=(pending_centers[row] && keep_center[G]) || (shift_center[G] && shift_data[row]);
        assign pending_next[row]=retain ||
                             (cursor_high[KEY[CENTER_BITS-1:LOW_BITS]] && row_low[KEY[LOW_BITS-1:0]]);
`endif
`endif
    end
    always_ff @(posedge clk) begin
        buffer_diff_rows<=dirty_next;
        pending_centers<=pending_next;
        if(mark_all) all_rows<=1;
        else if(copy_done) all_rows<=0;
    end

`ifdef SHAMA_PACKED_GPU
    always_ff @(posedge clk)
        if(state==ST_DISPATCH) cursor_window<=pending_centers[3:0];
        else if(advance_row) cursor_window<={|cursor_hit,cursor_window[3:1]};
`endif

    wire [COLUMN_BITS-1:0] copy_start_column;
    wire copy_last_column,empty_copy,skip_page;
    if(SELECTIVE_COPY) begin : changed_words
        wire [Y_BITS-1:0] address_row = state==ST_PIXEL_WRITE ? pix_y : push_row[Y_BITS-1:0];
        wire add_word = mark_pixel && !all_rows;
        logic [ROW_GROUPS-1:0] pages;
        always_ff @(posedge clk)
            if(copy_done) pages<='0;
            else pages<=pages | dirty_high;
        assign skip_page = !(|(pages & dirty_select));
        // A row acquires a private word set at the first successful
        // write. After both tags fill, all other rows contribute to a
        // third set. Swaps preserve ownership until the copy completes.
        localparam integer KEYS=2, SETS=KEYS+1;
        logic [KEYS*Y_BITS-1:0] tag;
        logic [KEYS-1:0] used;
        wire [KEYS-1:0] hit;
        wire [KEYS-1:0] allocate = ~used & ((used<<1)|1'b1);
        wire [SETS-1:0] selected = |hit ? {1'b0,hit} : {&used,allocate};
        for(genvar t=0;t<KEYS;t++) begin : row_keyed
            assign hit[t] = used[t] && tag[t*Y_BITS+:Y_BITS]==address_row;
            always_ff @(posedge clk) begin
                if(rst || copy_done) used[t]<=0;
                else if(add_word && selected[t]) begin
                    used[t]<=1;
                    tag[t*Y_BITS+:Y_BITS]<=address_row;
                end
            end
        end
        assign empty_copy = !used[0];
        // The current row determines both the marking and reading
        // plane. A gap between word columns incurs no bus transaction.
        wire [ROW_WORDS-1:0] candidates, first;
        wire [SETS-1:0] enable_mark = selected & {SETS{add_word}};
        for(genvar c=0;c<ROW_WORDS;c++) begin : slots
            wire mark_column = pix_column==c;
            logic [SETS-1:0] touched;
            wire [SETS-1:0] updated;
            for(genvar s=0;s<SETS;s++) begin : plane
`ifdef SHAMA_PRIVATE_GPU_QUEUE
                AO22 mark(.A(touched[s]),.B(!rst && !copy_done),
                          .C(enable_mark[s]),.D(mark_column),.Y(updated[s]));
`else
                assign updated[s] = (touched[s] && !rst && !copy_done) ||
                                    (enable_mark[s] && mark_column);
`endif
            end
            always_ff @(posedge clk) touched<=updated;
            assign candidates[c] = |(selected & touched) &&
                                   (state==ST_COPY_FIND || push_word_column<c);
            if(c==0) assign first[c]=candidates[c];
            else assign first[c]=candidates[c] && !(|candidates[c-1:0]);
        end
        for(genvar b=0;b<COLUMN_BITS;b++) begin : encode
            wire [ROW_WORDS-1:0] terms;
            for(genvar c=0;c<ROW_WORDS;c++)
                assign terms[c] = first[c] && ((c>>b)&1);
            assign copy_start_column[b]=|terms;
        end
        assign copy_last_column=!(|candidates);
    end else begin : bounded_words
        assign skip_page = 0;
        // The row bitmap and the union of horizontal extents describe a
        // conservative rectangle on each changed row. At 320 pixels this
        // needs eight bounds bits instead of a second 1,800-bit bitmap.
        // A swap leaves both bounds intact. Only COPY consumes differences.
        logic [COLUMN_BITS-1:0] first_dirty_word,last_dirty_word;
        always_ff @(posedge clk) if(COLUMN_SPAN) begin
            if(rst || copy_done) begin
                first_dirty_word<=ROW_WORDS-1;
                last_dirty_word<=0;
            end else if(mark_pixel) begin
                if(pix_column<first_dirty_word) first_dirty_word<=pix_column;
                if(pix_column>last_dirty_word) last_dirty_word<=pix_column;
            end
        end
        assign copy_start_column = COLUMN_SPAN ? first_dirty_word : 0;
        assign copy_last_column = push_word_column==(COLUMN_SPAN ? last_dirty_word : ROW_WORDS-1);
        assign empty_copy = COLUMN_SPAN && first_dirty_word>last_dirty_word;
    end

`ifdef SHAMA_GPU_WORD_JOURNAL
    // Keep the ordinary row bitmap and bounds current even on overflow.
    // Distinct writes push into a short stack. Copy pops one address per
    // completed pair, newest first. No extra memory port or VRAM bytes.
    logic [SLOTS*FRAME_BITS-1:0] journal;
    wire [SLOTS-1:0] journal_hit;
    for(genvar i=0;i<SLOTS;i++)
        assign journal_hit[i]=journal_valid[i] && journal[i*FRAME_BITS+:FRAME_BITS]==pixel_word_index;
    wire journal_add = journal_mode && mark_pixel && !(|journal_hit);
    wire journal_take = journal_mode && journal_valid[0] &&
                        ((state==ST_DISPATCH && cur_op==GPU_COPY_BUFFER) ||
                         (state==ST_COPY_WRITE && vram_ready));
    // Keep addresses stationary and shift only the occupancy vector.
    // Its leading edge selects the newest entry and the next empty slot.
    wire [SLOTS-1:0] next_slot = ~journal_valid & ((journal_valid<<1) | 1'b1);
    wire [SLOTS-1:0] latest = journal_valid & ~(journal_valid>>1);
    wire [FRAME_BITS-1:0] journal_head;
    for(genvar i=0;i<SLOTS;i++)
        always_ff @(posedge clk)
            if(journal_add && next_slot[i]) journal[i*FRAME_BITS+:FRAME_BITS]<=pixel_word_index;
    for(genvar b=0;b<FRAME_BITS;b++) begin : address_lane
        wire [(SLOTS+1)/2-1:0] terms;
        for(genvar p=0;p<SLOTS;p=p+2) begin : read_pair
            if(p+1<SLOTS) begin
`ifdef SHAMA_PRIVATE_GPU_QUEUE
                AO22 read(.A(journal[p*FRAME_BITS+b]),.B(latest[p]),
                          .C(journal[(p+1)*FRAME_BITS+b]),.D(latest[p+1]),.Y(terms[p/2]));
`else
                assign terms[p/2]=(journal[p*FRAME_BITS+b] && latest[p]) ||
                                  (journal[(p+1)*FRAME_BITS+b] && latest[p+1]);
`endif
            end else assign terms[p/2]=journal[p*FRAME_BITS+b] && latest[p];
        end
        assign journal_head[b]=|terms;
    end
    always_ff @(posedge clk) begin
        if(mark_all || copy_done) begin
            journal_valid<='0;
            journal_overflow<=0;
        end else if(journal_add) begin
            if(journal_valid[SLOTS-1]) journal_overflow<=1;
            else journal_valid<=(journal_valid<<1) | 1'b1;
        end else if(journal_take) journal_valid<=journal_valid>>1;
    end
`endif

    // At native width the notice completely masks words 1..8.
    // Its six words of text start at x=32. The display can synthesize
    // these words from black and the regular font, without a VRAM read.
    // A two-phase step captures a mask then applies it, keeping the ROM
    // and the word shifter on opposite sides of the mask register.
    wire notice_band = notice_code!=0 && notice_row;
    wire covered_word = WORD_RUNS && WIDTH>=320 && notice_band &&
                        push_word_column>=1 && push_word_column<=8;
    wire covered_read = state==ST_PUSH_READ && covered_word;
    wire paint_notice = state==ST_PUSH_COMPOSE && covered_word;
    // Share one bit select and replacement path between pixel RMW and
    // overlay composition. The latter operates only on the scanout copy.
    wire edit_pixel = state==ST_PIXEL_READ;
    wire reuse_word;
    wire [4:0] inline_index;
    wire [4:0] edit_index = reuse_word ? inline_index : edit_pixel ? pixel_bit_index : push_bit_index;
    // An inactive lane decoder lets unedited VRAM data pass straight
    // through to the word registers. Each group shares a local enable.
    wire compose_word = state==ST_PUSH_COMPOSE;
    wire [31:0] edit_source = SHARED_SCAN ?
                              ((compose_word || reuse_word) ? pixel_word : vram_rdata) :
                              (compose_word ? push_word : vram_rdata);
    wire [3:0] edit_group;
    wire [11:0] edit_lane;
    logic [4:0] glyph_mask;
    wire use_glyph = paint_notice || (WORD_RUNS && edit_pixel && pixel_return==ST_TEXT_ADV);
    wire [4:0] edit_pattern = use_glyph ? glyph_mask : 5'b00001;
    for(genvar group=0;group<4;group++)
        assign edit_group[group] = (edit_pixel || compose_word || reuse_word) && edit_index[4:3]==group;
    assign edit_lane = {7'd0,edit_pattern} << edit_index[2:0];
    wire [31:0] edit_mask;
    for(genvar lane=0;lane<32;lane=lane+1) begin : mask_lanes
        // A five-bit mask can extend at most four lanes into the next
        // byte. Overflow past bit 31 is handled by the next text step.
        wire local_bit = edit_group[lane/8] && edit_lane[lane%8];
        if(lane>=8 && lane%8<4) assign edit_mask[lane] =
            local_bit || (edit_group[lane/8-1] && edit_lane[8+lane%8]);
        else assign edit_mask[lane] = local_bit;
    end
    wire [15:0] edit_terms;
    for(genvar p=0;p<16;p++) begin : edit_pairs
`ifdef SHAMA_PRIVATE_GPU_QUEUE
        AO22 pair(.A(edit_source[2*p]),.B(edit_mask[2*p]),
                  .C(edit_source[2*p+1]),.D(edit_mask[2*p+1]),.Y(edit_terms[p]));
`else
        assign edit_terms[p]=|(edit_source[2*p+:2]&edit_mask[2*p+:2]);
`endif
    end
    wire selected_bit = |edit_terms;
    // SET and CLEAR supply explicit 1 and 0 at dispatch.
    wire draw_bit = pixel_action==PIX_INVERT ? ~selected_bit : pixel_value;
    wire inline_bit = state==ST_BLIT_PIXEL && !sprite_bit ? !draw_color : draw_color;
    wire edit_value = paint_notice || (reuse_word ? inline_bit : edit_pixel ? draw_bit : visible_pixel);
    wire [31:0] next_word = (edit_source & ~edit_mask) | ({32{edit_value}} & edit_mask);

    // Scanout holds each word until the next completed read or overlay step.
    // A stalled transfer cannot change the presented word.
    wire load_pixel_word = (state==ST_PUSH_READ && !covered_word && vram_ready) || compose_word;
    wire [31:0] push_next;
    for(genvar b=0;b<32;b++) begin : scanout_word
`ifdef SHAMA_PRIVATE_GPU_QUEUE
        AO22 update(.A(push_word[b]),.B(!rst && !load_pixel_word),
                    .C(next_word[b]),.D(!rst && load_pixel_word),.Y(push_next[b]));
`else
        assign push_next[b] = !rst && (load_pixel_word ? next_word[b] : push_word[b]);
`endif
    end
    if(SHARED_SCAN) assign push_word=pixel_word;
    else always_ff @(posedge clk) push_word<=push_next;

    logic [7:0] font_char;
    logic [2:0] font_row;
    logic [4:0] font_bits;
    // Font 1 thickens a stroke to the right unless that would fill
    // a one-pixel gap. System notices always read the original ROM row.
    wire [4:0] text_bits = font_bits | ({5{font_id}} & (font_bits>>1) & ~(font_bits<<1));

    shama_font5x7 u_font(
        .ch_in(font_char),
        .row(font_row),
        .bits(font_bits)
    );

    function automatic logic in_screen(input integer x,input integer y);
        in_screen=!(|x[31:X_BITS]) && x[X_BITS-1:0]<WIDTH &&
                  !(|y[31:Y_BITS]) && y[Y_BITS-1:0]<HEIGHT;
    endfunction

    function automatic logic valid_coord(input logic [31:0] value);
        // All twelve-bit magnitudes with a replicated sign, plus +4096.
        valid_coord=(&value[31:12]) || (!(|value[31:13]) && (!value[12] || !(|value[11:0])));
    endfunction

    // A visible notice holds 32 six-pixel characters. Every three
    // eight-pixel groups cover four characters. Decode the group once
    // and combine its phase with the two low pair bits. The resulting
    // twelve selects also supply the within-character column.
    wire [7:0] notice_text_x = scan_x-(NOTICE_X+8);
    wire [7:0] notice_text_y = scan_y-(NOTICE_Y+8);
    wire [23:0] notice_octet;
    wire [11:0] notice_pair;
    wire [31:0] notice_select;
    for(genvar n=0;n<24;n++)
        assign notice_octet[n] = notice_text_x[7:3]==n;
    for(genvar pair=0;pair<12;pair++) begin : character_pair
        localparam [2:0] PHASE=3'b001<<(pair/4);
        assign notice_pair[pair] = |(notice_octet & {8{PHASE}}) && notice_text_x[2:1]==pair%4;
    end
    for(genvar n=0;n<32;n++)
        assign notice_select[n] = |notice_octet[3*(n/4)+:3] && |notice_pair[3*(n%4)+:3];
    wire [2:0] notice_column = {|(notice_pair & {4{3'b100}}),
                                |(notice_pair & {4{3'b010}}),notice_text_x[0]};
    // Export the decoded ordinal to the arithmetic probe.
    wire [4:0] notice_character;
    for(genvar b=0;b<5;b++) begin : ordinal_lane
        wire [31:0] terms;
        for(genvar n=0;n<32;n++) assign terms[n]=notice_select[n] && ((n>>b)&1);
        assign notice_character[b]=|terms;
    end
    function automatic [255:0] notice_message(input [7:0] code,input [1:0] line_number);
        begin
            case(line_number)
                0:case(code[6:0])
                    1:notice_message="FLASH WRITES PAUSED AT 95%      ";
                    2:notice_message="RAM LIMIT - OS RESTARTED        ";
                    3:notice_message="CODE LIMIT - OS RESTARTED       ";
                    4:notice_message="VRAM LIMIT - OS RESTARTED       ";
                    6,7:notice_message="SAVE FAILED - CHANGES UNSAVED   ";
                    default:notice_message="APP FAULT - OS RESTARTED        ";
                endcase
                1:begin
                    if(code[6:0]==1) notice_message="DELETE FILES TO RESTORE WRITING ";
                    else if(code[6:0]==6) notice_message="> KEEP APP   DISCARD AND LEAVE  ";
                    else if(code[6:0]==7) notice_message="  KEEP APP > DISCARD AND LEAVE  ";
                    else if(code[7]) notice_message="UNSAVED EDITS COULD NOT BE SAVED";
                    else notice_message="PREVIOUS SAVED FILES PRESERVED  ";
                end
                default:begin
                    if(code[6:0]==6 || code[6:0]==7) notice_message="ARROWS SELECT  A APPLY  B CANCEL";
                    else notice_message="PRESS A / ENTER TO CONTINUE     ";
                end
            endcase
        end
    endfunction

    // Decode only distinct notice lines. Characters all lie in ASCII
    // 0x20..0x5a, so bit 7 is zero and bits 5 and 6 are complementary.
    wire [6:0] reason = notice_code[6:0];
    wire line0 = notice_text_y[5:4]==0;
    wire line1 = notice_text_y[5:4]==1;
    wire last_line = notice_text_y[5];
    wire save_failed = reason==6 || reason==7;
    wire write_warning = reason==1;
    wire recovery = !save_failed && !write_warning;
    wire [12:0] notice_choice = {
        last_line && !save_failed, last_line && save_failed,
        line1 && recovery && !notice_code[7], line1 && recovery && notice_code[7],
        line1 && reason==7, line1 && reason==6, line1 && write_warning,
        line0 && recovery && reason!=2 && reason!=3 && reason!=4,
        line0 && save_failed, line0 && reason==4, line0 && reason==3,
        line0 && reason==2, line0 && write_warning};
    localparam [13*256-1:0] NOTICE_LINES = {
        notice_message(0,2), notice_message(6,2),
        notice_message(0,1), notice_message(8'h80,1), notice_message(7,1),
        notice_message(6,1), notice_message(1,1),
        notice_message(0,0), notice_message(6,0), notice_message(4,0),
        notice_message(3,0), notice_message(2,0), notice_message(1,0)};
    wire [7:0] notice_byte;
    assign notice_byte[7:6]={1'b0,~notice_byte[5]};
    for(genvar lane=0;lane<6;lane++) begin : notice_read
        wire [12:0] lines;
        for(genvar msg=0;msg<13;msg++) begin : notice_plane
            wire [31:0] columns;
            for(genvar col=0;col<32;col++)
                assign columns[col] = NOTICE_LINES[msg*256+(31-col)*8+lane] ? notice_select[col] : 1'b0;
            assign lines[msg] = |columns;
        end
        assign notice_byte[lane] = |(notice_choice & lines);
    end

    // Only in-screen coordinates reach a VRAM transaction. The full
    // signed clip registers remain available to MMIO. Above the visible
    // coordinate width, a nonzero high field decides the comparison.
    wire [X_BITS-1:0] local_x = raster_x[X_BITS-1:0];
    wire [Y_BITS-1:0] local_y = raster_y[Y_BITS-1:0];
    wire past_left = clip_x0[31] || (!(|clip_x0[30:X_BITS]) && local_x>=clip_x0[X_BITS-1:0]);
    wire past_top = clip_y0[31] || (!(|clip_y0[30:Y_BITS]) && local_y>=clip_y0[Y_BITS-1:0]);
    wire before_right = !clip_x1[31] && ((|clip_x1[30:X_BITS]) || local_x<=clip_x1[X_BITS-1:0]);
    wire before_bottom = !clip_y1[31] && ((|clip_y1[30:Y_BITS]) || local_y<=clip_y1[Y_BITS-1:0]);
    wire word_inside = (|clip_x1[30:X_BITS]) || (local_x|5'd31)<=clip_x1[X_BITS-1:0];
    function automatic [17:0] linear_index(input integer x,input integer y);
        logic [12:0] row_words;
        logic [17:0] within_row;
        begin
            within_row=x[X_BITS-1:0];
            row_words=y[Y_BITS-1:0]*ROW_WORDS;
            if(SCAN_BITS==32) linear_index={row_words+within_row[17:5],within_row[4:0]};
            else linear_index=y[Y_BITS-1:0]*WIDTH+within_row;
        end
    endfunction
    wire [17:0] scroll_source_index = linear_index(scroll_sx,scroll_sy);

    // Only one primitive can issue a pixel in any cycle. Select coordinates
    // before clipping and computing the packed address, sharing both paths.
    wire raster_visible = in_screen(raster_x,raster_y) && past_left && past_top &&
                          before_right && before_bottom;
    wire [17:0] raster_index = linear_index(raster_x,raster_y);
    wire [4:0] raster_bit = raster_index[4:0];
    // A glyph row is MSB first in the ROM and LSB first in VRAM. Left
    // clipping advances the column until raster_visible. Right clipping
    // and the word boundary mask each remaining lane independently.
    wire [4:0] glyph_row_bits = covered_read ? font_bits : text_bits;
    wire [2:0] start_lane = covered_read ? notice_column : text_col;
    wire [4:0] glyph_lanes = {glyph_row_bits[0],glyph_row_bits[1],glyph_row_bits[2],
                              glyph_row_bits[3],glyph_row_bits[4]} >> start_lane;
    wire [5:0] notice_next_lane = {1'b0,push_bit_index} + (3'd6-notice_column);
    wire [4:0] glyph_fragment;
    wire [4:0] clip_remaining = clip_x1[4:0]-raster_bit;
    for(genvar lane=0;lane<5;lane++) begin : glyph_clip
        assign glyph_fragment[lane] = glyph_lanes[lane] && raster_bit<=31-lane &&
                                      (word_inside || clip_remaining>=lane);
    end
    wire split_glyph = raster_bit>=28 && text_col<=raster_bit[1:0];
    wire [1:0] fragment_end = text_col[1:0]+~raster_bit[1:0];
    wire in_run = state==ST_BLIT_PIXEL || (state==ST_RECT_PIXEL && rect_horizontal);
    // A shallow line may visit several successive pixels in one word.
    // End its run before a Y step or either horizontal word boundary.
    wire line_end = lx==line_x1 && ly==line_y1;
    wire line_run = state==ST_LINE_PIXEL && !line_end && !line_step_y &&
                    (line_left ? raster_bit!=0 : raster_bit!=31);
    wire continue_run = WORD_RUNS && (line_run || (in_run && !last_column && raster_bit!=31));
    wire rect_hit = raster_visible && (rect_horizontal || rx==0 || rx==rect_right);
    wire blit_hit = raster_visible && (!blit_transparent || sprite_bit);
    // The first visible point opens a read/modify/write transaction.
    // Fold later points directly into the held word on the test edge.
    // Transparent or clipped points can close a run without editing it.
    assign inline_index = raster_bit;
    assign reuse_word = WORD_RUNS && run_open &&
                        ((state==ST_LINE_PIXEL && raster_visible) ||
                         (state==ST_RECT_PIXEL && rect_hit) ||
                         (state==ST_BLIT_PIXEL && blit_hit));
    // An aligned word bypasses the read. The offset sum needs its carry
    // when a clipped rectangle starts near the 4096-pixel limit.
    wire full_rect = SCAN_BITS==32 && rect_hit && rect_horizontal &&
                     raster_bit==0 && run_last<={1'b0,rx_last} && word_inside;
    wire word_jump = state==ST_RECT_PIXEL && full_rect;
    wire end_column = last_column || (WORD_RUNS && word_jump && run_last=={1'b0,rx_last});
    wire end_box = end_column && last_row;
    state_t following;
    always_comb begin
        case(state)
            ST_LINE_PIXEL: if(line_end) following=ST_IDLE; else following=ST_LINE_PIXEL;
            ST_CIRCLE_PIXEL: if(end_box) following=ST_IDLE; else following=ST_CIRCLE_PIXEL;
            ST_RECT_PIXEL: if(end_box) following=ST_IDLE; else following=ST_RECT_PIXEL;
            default: if(end_box) following=ST_IDLE;
                     else if(stage_pos[1:0]==3) following=ST_BLIT_READ;
                     else following=ST_BLIT_PIXEL;
        endcase
    end
    // Capture the destination before issuing the transaction. The
    // final lane can flush earlier edits even if clipped or transparent.
    // A stall in either bus state leaves every captured pin alone.
    always_ff @(posedge clk) begin
        if(state==ST_DISPATCH || state==ST_LINE_PIXEL || state==ST_RECT_PIXEL ||
           state==ST_CIRCLE_PIXEL || state==ST_BLIT_PIXEL || state==ST_TEXT_PIXEL ||
           (SCAN_BITS==1 && (state==ST_SCROLL_ADV || state==ST_SCROLL_DST_PIXEL))) begin
            pix_y<=local_y;
            pix_column<=local_x>>5;
            pixel_word_index<=raster_index[17:5];
            pixel_bit_index<=raster_bit;
            run_more<=continue_run;
        end
        if(covered_read) glyph_mask<=glyph_lanes;
        else if(state==ST_TEXT_PIXEL) glyph_mask<=glyph_fragment;
        if(rst || state==ST_PIXEL_WRITE) run_open<=0;
        else if(edit_pixel && vram_ready) run_open<=run_more;
        if(vram_ready && (state==ST_COPY_READ || (SCAN_BITS==32 && state==ST_SCROLL_WORD_LO)))
            copy_word<=vram_rdata;
        if(covered_read && push_bit_index==0) pixel_word<=0;
        else if(reuse_word || (SHARED_SCAN && load_pixel_word) ||
           (vram_ready && (edit_pixel || (SCAN_BITS==32 && state==ST_SCROLL_WORD_HI))))
            pixel_word<=next_word;
        else if(SCAN_BITS==32 && state==ST_RECT_PIXEL && !(WORD_RUNS && run_open))
            pixel_word<={32{draw_color}};
        else if(product_wait)
            pixel_word[19:0]<=product_step==0 ?
                {1'b0,factor_b[0] ? factor_a : 10'b0,factor_b[9:1]} : product_shift;
    end
    // A single pair of signed 14-bit adders handles every translated
    // shape. All dispatch checks use the original argument widths.
    logic signed [13:0] origin_x,origin_y;
    always_comb begin
        origin_x=shape_x;origin_y=shape_y;
        case(state)
            ST_LINE_PIXEL:begin origin_x=0;origin_y=0;end
            ST_BLIT_PIXEL:begin
                origin_x=shape_y;origin_y=line_x1;
            end
            ST_TEXT_PIXEL:begin
                origin_x=text_x;origin_y=text_y;
            end
            default:begin end
        endcase
    end
    wire signed [13:0] translated_x = origin_x+lx;
    wire signed [13:0] translated_y = origin_y +
        (state==ST_TEXT_PIXEL ? $signed({11'd0,text_row}) : ly);
    // Isolate the two full-width signed operands from the same dispatch
    // decoder that controls the command and traversal registers.
    wire direct_coordinates;
`ifdef SHAMA_PRIVATE_GPU_QUEUE
    BUF select_position(.A(state==ST_DISPATCH),.Y(direct_coordinates));
`else
    assign direct_coordinates=state==ST_DISPATCH;
`endif
    always_comb begin
        if(direct_coordinates) begin raster_x=ca[0];raster_y=ca[1];end
        else if(SCAN_BITS==1 && (state==ST_SCROLL_ADV || state==ST_SCROLL_DST_PIXEL)) begin
            raster_x=scroll_column;raster_y=scroll_row;
        end else begin raster_x=translated_x;raster_y=translated_y;end
    end

    assign busy = (state != ST_IDLE) || (q_count != 0);

    // Register addresses are word aligned in the first 128 bytes.
    // Other non-VRAM offsets still acknowledge and read as zero.
    wire reg_addr = !(|mmio_addr[11:7]) && !(|mmio_addr[1:0]);
    wire [4:0] reg_index = mmio_addr[6:2];
    wire submit_addr = reg_addr && reg_index==10;
    // Page zero keeps the original direct window and sprite addresses.
    // Pages 16..31 select 1 KiB boundaries in the upper 16 KiB of VRAM.
    logic [4:0] sprite_page;
    wire set_page = mmio_valid && mmio_we && mmio_wstrb[0] && reg_addr && reg_index==24;
    // Change the bank only between completed commands. The selected
    // page therefore needs no per-command bits in the physical FIFO.
    always_ff @(posedge clk) begin
        if (rst) sprite_page <= 0;
        else if (set_page && !busy)
            sprite_page <= mmio_wdata[4] ? mmio_wdata[4:0] : 5'b0;
    end
    wire push_event=mmio_valid && mmio_we && submit_addr && q_count<QUEUE_DEPTH;
    wire push_accept = push_event && mmio_ready;
    // A direct text/sprite write waits for queued drawing to finish. It must
    // not prevent that queue from draining, or the two sides deadlock.
`ifdef SHAMA_PRIVATE_GPU_QUEUE
    // Four parallel 256 x 32 banks share one row address. Only the SET_CLIP
    // discriminator stays in flip-flops. Count an accepted submission right
    // away, but keep the port reserved until its write and hold finish.
    logic [QUEUE_DEPTH-1:0] queue_tags;
    logic queue_setup,queue_read_pending;
    logic queue_pulse=1'b0;
    WRITE_GUARD queue_gate(.A(queue_pulse),.B(rst),.Y(queue_write_commit));
    wire queue_available=!rst && !queue_setup && !queue_pulse;
    wire arguments_busy = SHARE_ARGS && (queue_setup || queue_pulse);
    // Give a waiting reader priority. After one full cycle of settling, the
    // edge sampling its row can also launch setup for a new submission.
    wire queue_start_read=queue_available && !queue_read_pending &&
                          state==ST_IDLE && q_count!=0;
    wire pop_event=queue_read_pending && state==ST_IDLE && q_count!=0;
    // The bank address is stable for the entire read. Latch its tag
    // at launch, before a simultaneous pop/submit can replace it.
    localparam integer TAG_GROUPS = (QUEUE_DEPTH+15)/16;
    // The low address decoders distribute each column to sixteen taps.
    wire [7:0] queue_next_addr = queue_start_read ? q_head : q_tail;
    wire [7:0] tag_read=q_head, tag_write=q_tail;
    wire [15:0] read_column,write_column;
    wire [TAG_GROUPS-1:0] tag_enable, tag_value, tag_hit;
    wire [TAG_GROUPS*8-1:0] tag_matches;
    logic read_tag;
    for (genvar slot=0; slot<16; slot++) begin : tag_columns
        assign read_column[slot] = tag_read[3:0] == slot;
        assign write_column[slot] = tag_write[3:0] == slot;
    end
`ifdef SHAMA_PACKED_GPU
    // Interleave the FIFO over 16 independent columns. Every sixteenth
    // accepted word shifts this column once. No move is needed on pop.
    // For a live entry, (newer entries)/16 is its position from the
    // newest end of its column. This works across pointer wrap because
    // the selected depth is a whole number of sixteen-entry groups.
    if (QUEUE_DEPTH%16==0) begin : striped_tags
        wire [7:0] newer = q_count-1'b1;
        for (genvar level=0; level<TAG_GROUPS; level++)
            assign tag_hit[level] = newer[7:4]==level && |tag_matches[level*8+:8];
        for (genvar slot=0; slot<16; slot++) begin : stripe
            wire push_tag = push_accept && write_column[slot];
            wire hold_tag = !push_tag;
            for (genvar level=0; level<TAG_GROUPS; level++) begin : shift
                localparam integer ENTRY=16*level+slot;
                wire incoming, next_tag;
                if (level==0) assign incoming=submitted[128];
                else assign incoming=queue_tags[ENTRY-16];
                AO22 choose(.A(hold_tag),.B(queue_tags[ENTRY]),
                            .C(push_tag),.D(incoming),.Y(next_tag));
                always_ff @(posedge clk) queue_tags[ENTRY]<=next_tag;
            end
        end
    end else begin : unaligned_tags
`endif
    for (genvar group=0; group<TAG_GROUPS; group++) begin : tag_rows
        wire selected = queue_next_addr[7:4] == group;
        assign tag_enable[group] = !rst && push_event && mmio_ready && selected;
        assign tag_value[group] = selected && submitted[128];
        assign tag_hit[group] = selected && |tag_matches[group*8+:8];
    end
    for (genvar entry=0; entry<QUEUE_DEPTH; entry++) begin : clip_tag
        always_ff @(posedge clk)
            if (tag_enable[entry/16] && write_column[entry%16])
                queue_tags[entry] <= tag_value[entry/16];
    end
`ifdef SHAMA_PACKED_GPU
    end
`endif
    // Two adjacent tags feed one gate before the local row reduction.
    for (genvar pair=0; pair<TAG_GROUPS*8; pair++) begin : tag_pairs
        localparam integer LO=2*pair, HI=LO+1;
        if (HI<QUEUE_DEPTH)
            AO22 select_bit(.A(queue_tags[LO]),.B(read_column[LO%16]),
                            .C(queue_tags[HI]),.D(read_column[HI%16]),.Y(tag_matches[pair]));
        else if (LO<QUEUE_DEPTH)
            assign tag_matches[pair] = queue_tags[LO] && read_column[LO%16];
        else assign tag_matches[pair] = 1'b0;
    end
    // Only the edge following queue_start_read can pop. Capture
    // unconditionally so the read tree needs no tag feedback selector.
    always_ff @(posedge clk)
        read_tag <= |tag_hit;
`else
    wire arguments_busy = 1'b0;
    wire pop_event=(state==ST_IDLE) && (q_count!=0);

    // Decode the read row once for all 129 lanes. A balanced OR tree of
    // masked rows avoids replicating a binary mux tree per bit. Numbering
    // leaves from QUEUE_DEPTH also covers one and non-power-of-two depths.
    wire [COMMAND_BITS-1:0] q_tree [1:2*QUEUE_DEPTH-1];
    for(genvar row=0;row<QUEUE_DEPTH;row=row+1) begin: queue_row
        logic [COMMAND_BITS-1:0] entry;
        always_ff @(posedge clk)
            if(!rst && push_accept && q_tail==row) entry<=submitted;
        assign q_tree[QUEUE_DEPTH+row] = entry & {COMMAND_BITS{q_head==row}};
    end
    for(genvar node=1;node<QUEUE_DEPTH;node=node+1) begin: queue_merge
        assign q_tree[node] = q_tree[2*node] | q_tree[2*node+1];
    end
`endif

    // Direct text/sprite RAM writes are serviced through the physical VRAM
    // interface only while the raster engine is idle and the queue is empty.
    logic direct_vram_access;
    wire direct_vram_window=(mmio_addr>=12'h400 && mmio_addr<12'h500)
                          || (mmio_addr>=12'h800 && mmio_addr<12'hc00);
    assign direct_vram_access =
        mmio_valid && direct_vram_window
        && state==ST_IDLE && q_count==0;
    // Only an idle GPU grants a direct window. Read/modify/write holds
    // the relative word number, with front_sel stable until retirement.
    // The single VRAM port can therefore share one base adder across
    // both frames, both resources and both direct windows.
    wire stage_access = state==ST_IDLE || state==ST_BLIT_READ || state==ST_TEXT_CHAR_READ;
    wire sprite_access = state==ST_BLIT_READ || (state==ST_IDLE && mmio_addr[11]);
    wire read_front = state==ST_COPY_READ || state==ST_PUSH_READ;
    wire [14:0] sprite_base = sprite_page[4] ? {sprite_page, 10'b0} : SPRITE_BASE;
    wire [14:0] transfer_base = stage_access ? (sprite_access ? sprite_base : TEXT_BASE) :
                                (read_front==front_sel ? FB1_BASE : FB0_BASE);
    logic [12:0] transfer_word;
    always_comb begin
        case(state)
            ST_PIXEL_READ,ST_PIXEL_WRITE: transfer_word=pixel_word_index;
            ST_PUSH_READ: transfer_word=push_word_index;
            ST_SCROLL_WORD_LO: transfer_word=SCAN_BITS==32 ? scroll_source_word : work_word;
            ST_SCROLL_WORD_HI: transfer_word=SCAN_BITS==32 ? scroll_neighbor : work_word;
            ST_SCROLL_SRC_READ: transfer_word=SCAN_BITS==1 ? scroll_source_index[17:5] : work_word;
            ST_BLIT_READ,ST_TEXT_CHAR_READ: transfer_word=stage_pos[10:2];
            ST_IDLE: transfer_word=mmio_addr[9:2];
            default: transfer_word=work_word;
        endcase
    end
    wire [14:0] transfer_addr = {transfer_base[14:2]+transfer_word,2'b00};

    // The sixteen 32-bit sources share eight local read pairs. Clip
    // bounds, cursor words, all eight arguments and the last fence
    // retain every bit. The narrow status fields join the bus once.
    wire [7:0] response_index = {direct_vram_access, !(mmio_valid && reg_addr),
                                 reg_index, read_fence};
    wire [511:0] response_data = {vram_rdata,fence_count,cursor_y,cursor_x,
                                  clip_y1,clip_x1,clip_y0,clip_x0,
                                  arg_reg[7],arg_reg[6],arg_reg[5],arg_reg[4],
                                  arg_reg[3],arg_reg[2],arg_reg[1],arg_reg[0]};
    wire [15:0] response_select;
    wire reg_selected=mmio_valid && reg_addr && !direct_vram_access;
    for(genvar n=0;n<8;n++)
        assign response_select[n]=reg_selected && reg_index==n+2 && (n>=3 || !arguments_zero);
    for(genvar n=0;n<4;n++)
        assign response_select[n+8]=reg_selected && reg_index==n+17;
    assign response_select[12]=reg_selected && reg_index==13;
    assign response_select[13]=reg_selected && reg_index==14;
    assign response_select[14]=reg_selected && (reg_index==12 || (reg_index==11 && read_fence));
`ifdef SHAMA_PRIVATE_GPU_QUEUE
    BUF direct_read(.A(direct_vram_access),.Y(response_select[15]));
`else
    assign response_select[15]=direct_vram_access;
`endif
    wire [31:0] wide_result;
    for(genvar b=0;b<32;b++) begin : response_bit
        wire [7:0] terms;
        for(genvar p=0;p<8;p++) begin : sources
            localparam integer LO=2*p, HI=LO+1;
`ifdef SHAMA_PRIVATE_GPU_QUEUE
            AO22 select_data(.A(response_data[32*LO+b]),.B(response_select[LO]),
                             .C(response_data[32*HI+b]),.D(response_select[HI]),.Y(terms[p]));
`else
            assign terms[p]=(response_data[32*LO+b] && response_select[LO]) ||
                            (response_data[32*HI+b] && response_select[HI]);
`endif
        end
        assign wide_result[b]=|terms;
    end
    logic [31:0] narrow_result;
    always_comb begin
        casez(response_index)
            {2'b00,5'd0,1'b?}:narrow_result=(capacity_fault<<18)|(queue_error<<17)|
                                             (front_sel<<16)|(q_count<<4)|(state!=ST_IDLE);
            {2'b00,5'd1,1'b?}:narrow_result={24'd0,command_reg};
            {2'b00,5'd11,1'b0}:narrow_result={31'd0,read_pixel};
            {2'b00,5'd15,1'b?}:narrow_result=presented_rows;
            {2'b00,5'd16,1'b?}:narrow_result={30'd0,cursor_single,cursor_enabled};
            {2'b00,5'd21,1'b?}:narrow_result={31'd0,font_id};
            {2'b00,5'd22,1'b?}:narrow_result={31'd0,draw_color};
            {2'b00,5'd23,1'b?}:narrow_result={24'd0,notice_code};
            {2'b00,5'd24,1'b?}:narrow_result={27'd0,sprite_page};
            default:narrow_result=0;
        endcase
    end
    assign mmio_rdata=wide_result | narrow_result;

    // Independent sources drive the write bus in mutually exclusive
    // states. Preserve the direct data on reads as well as writes.
    wire copy_write = state==ST_COPY_WRITE;
    wire pixel_write = state==ST_PIXEL_WRITE;
    wire clear_white = state==ST_CLEAR_WRITE && clear_value;
    wire [31:0] scroll_write = {32{state==ST_SCROLL_WORD_WRITE}} & scroll_word_mask;
    for (genvar b=0;b<32;b++) begin : vram_bus
        wire framebuffer, sources;
`ifdef SHAMA_PRIVATE_GPU_QUEUE
        AO22 pixels(.A(copy_word[b]),.B(copy_write),
                    .C(pixel_word[b]),.D(pixel_write),.Y(framebuffer));
        AO22 inputs(.A(mmio_wdata[b]),.B(direct_vram_access),
                    .C(shifted_scroll[b]),.D(scroll_write[b]),.Y(sources));
`else
        assign framebuffer=(copy_write && copy_word[b]) || (pixel_write && pixel_word[b]);
        assign sources=(direct_vram_access && mmio_wdata[b]) || (scroll_write[b] && shifted_scroll[b]);
`endif
        assign vram_wdata[b]=framebuffer || sources || clear_white;
    end

    wire port_write = state==ST_CLEAR_WRITE || state==ST_COPY_WRITE ||
                      state==ST_SCROLL_WORD_WRITE || state==ST_PIXEL_WRITE;
    wire port_read = state==ST_PIXEL_READ || state==ST_COPY_READ ||
                     state==ST_SCROLL_WORD_LO || state==ST_SCROLL_WORD_HI ||
                     state==ST_SCROLL_SRC_READ || (state==ST_PUSH_READ && !covered_word);
    wire port_addressed = port_write || port_read || state==ST_BLIT_READ || state==ST_TEXT_CHAR_READ;
    wire port_request = port_write || port_read ||
                       (state==ST_BLIT_READ && bw>0 && bh>0 && !stage_pos[10]) ||
                       (state==ST_TEXT_CHAR_READ && !text_done && !stage_pos[8]);

    always_comb begin
        mmio_ready=1'b0;

        vram_valid=1'b0;
        vram_we=1'b0;
        vram_addr=(direct_vram_access || port_addressed) ? transfer_addr : 15'd0;
        vram_wstrb=4'b1111;

        disp_valid=(state==ST_PUSH_SEND);
`ifndef SHAMA_GUARDED_PANEL
        disp_index=scan_index;
`endif
        // During a word read push_bit_index is zero. Only words intersecting
        // a visible overlay need to visit the existing pixel/font compositor.
        word_has_overlay=(cursor_visible && cursor_row && cursor_dx>=-33 && cursor_dx<=2) ||
                         (notice_code!=0 && notice_row &&
                          scan_x+31>=NOTICE_X && scan_x<NOTICE_X+272);

        font_char=text_char;
        font_row=text_row;
        // The system notice is a scanout overlay, like the cursor. It cannot
        // overwrite an app's unpresented frame, text/sprites or drawing state.
        notice_glyph=notice_code!=0 && scan_x>=NOTICE_X+8 && scan_x<NOTICE_X+8+192 &&
                     scan_y>=NOTICE_Y+8 && scan_y<NOTICE_Y+8+48 &&
                     notice_text_y[3:0]<7 && notice_column<5;
        if((covered_read || state==ST_PUSH_COMPOSE || (SCAN_BITS==1 && state==ST_PUSH_SEND)) && notice_glyph) begin
            font_char=notice_byte;
            font_row=notice_text_y[2:0];
        end

        // A page change waits for earlier sprite work and all queued commands.
        if(mmio_valid && !direct_vram_window) begin
            mmio_ready=1'b1;
            // A full queue applies backpressure; a successfully acknowledged
            // submit is never silently discarded.
            if((set_page && busy) || (mmio_we && submit_addr && q_count>=QUEUE_DEPTH))
                mmio_ready=1'b0;
`ifdef SHAMA_PRIVATE_GPU_QUEUE
            // A write to a shared parameter may proceed one full cycle
            // after the bank pulse falls. Reads, repeated submits and
            // all other registers retain their original ready conditions.
            if(mmio_we && reg_addr && reg_index>=2 && reg_index<=4 && arguments_busy)
                mmio_ready=1'b0;
            if(mmio_we && submit_addr && (!queue_available || queue_start_read))
                mmio_ready=1'b0;
`endif
        end

        // All transfers share one byte-address path, including reads
        // stalled by VRAM. Preserve the zero on unselected addresses.
        if(direct_vram_access) begin
            vram_valid=1'b1;
            vram_we=mmio_we;
            vram_wstrb=mmio_wstrb;
            mmio_ready=vram_ready;
        end else begin
            vram_valid=port_request;
            vram_we=port_write;
        end

        visible_pixel=(SCAN_BITS==32) ? selected_bit : push_word[push_bit_index];
        if(cursor_visible && ((cursor_single && cursor_dy==0 && cursor_dx==0) ||
           (!cursor_single && ((cursor_dy==0 && cursor_dx>=-2 && cursor_dx<=2) ||
                               (cursor_dx==0 && cursor_row)))))
            visible_pixel=~visible_pixel;
        if(notice_code!=0 && scan_x>=NOTICE_X && scan_x<NOTICE_X+272 && notice_row)
            visible_pixel=notice_glyph?font_bits[4-notice_column]:1'b0;
        disp_data=(SCAN_BITS==32) ? push_word : visible_pixel;
    end

    // Pixel action and scalar continuation are invariants of the active
    // command. Packed shapes capture their next state with each point.
    always_ff @(posedge clk) if(state==ST_DISPATCH) begin
        pixel_action <= cur_op==GPU_READ_PIXEL ? PIX_READ :
                        cur_op==GPU_INVERT_PIXEL ? PIX_INVERT : PIX_VALUE;
        case(cur_op)
            GPU_LINE:pixel_return<=ST_LINE_ADV;
            GPU_RECT,GPU_FILL_RECT:pixel_return<=ST_RECT_ADV;
            GPU_CIRCLE:pixel_return<=ST_CIRCLE_ADV;
            GPU_BLIT,GPU_SPRITE:pixel_return<=ST_BLIT_ADV;
            GPU_DRAW_CHAR,GPU_DRAW_TEXT:pixel_return<=ST_TEXT_ADV;
            GPU_SCROLL:pixel_return<=ST_SCROLL_STEP;
            default:pixel_return<=ST_IDLE;
        endcase
    end else if (WORD_RUNS && (state==ST_LINE_PIXEL || state==ST_CIRCLE_PIXEL ||
                                  state==ST_RECT_PIXEL || state==ST_BLIT_PIXEL)) begin
        // A stalled pixel uses its captured address and return state.
        // The traversal counters already hold the next point.
        pixel_return <= following;
    end

    // Only sprite data and odd-width scroll vary by pixel. Dispatch
    // supplies all other values before the first read.
    always_ff @(posedge clk) begin
        if(state==ST_DISPATCH)
            pixel_value <= (cur_op==GPU_SET_PIXEL || (cur_op!=GPU_CLEAR_PIXEL && draw_color));
        else if(state==ST_BLIT_PIXEL)
            pixel_value <= sprite_bit ? draw_color : !draw_color;
        else if(SCAN_BITS==1 && (state==ST_SCROLL_ADV || state==ST_SCROLL_DST_PIXEL))
            pixel_value <= state==ST_SCROLL_DST_PIXEL && scroll_source_bit;
    end

    // Reject invalid DMA before the first read. Check every high bit,
    // including carry, while allowing zero bytes at the end of a buffer.
    // These predicates also cancel any younger, uncommitted submission.
    // A nonempty span with either dimension 1024 must occupy exactly
    // the whole page. A zero-area span is legal even at offset 1024.
    wire bad_full_page = (bw[10] || bh[10]) && bw!=0 && bh!=0 &&
                         (ca[0]!=0 || (bw!=1 && bh!=1));
    wire bad_blit = bad_full_page || (|ca[0][31:11]) || (|ca[3][31:11]) ||
                    bw>11'd1024 || bh>11'd1024 || (|raster_product[20:11]) ||
                    {1'b0,raster_product[10:0]} + {1'b0,ca[0][10:0]} > 12'd1024;
    wire bad_text = (|ca[0][31:9]) || (|ca[1][31:9]) || text_end>10'd256;
    wire failed_blit = bw==0 || bh==0 || stage_pos[10];
    wire cancel_queue = (state==ST_DISPATCH && !product_wait &&
                        (((cur_op==GPU_BLIT || cur_op==GPU_SPRITE) && bad_blit) ||
                          (cur_op==GPU_DRAW_TEXT && bad_text))) ||
                        (state==ST_BLIT_READ && failed_blit) ||
                        (state==ST_TEXT_CHAR_READ && !text_done && stage_pos[8]);

    always_ff @(posedge clk) begin
        if(rst || cancel_queue) begin
            q_head<=0;q_tail<=0;q_count<=0;
`ifdef SHAMA_PRIVATE_GPU_QUEUE
            // Cancel a younger reservation before any write pulse.
            queue_setup<=0;queue_pulse<=0;queue_read_pending<=0;
`endif
        end else begin
`ifdef SHAMA_PRIVATE_GPU_QUEUE
            queue_setup<=push_accept;
            queue_pulse<=queue_setup;
            queue_read_pending<=queue_start_read;
`endif
            if(push_accept) q_tail<=(!WRAPS_NATURALLY && q_tail==QUEUE_DEPTH-1) ? 0 : q_tail+1'b1;
            if(pop_event) q_head<=(!WRAPS_NATURALLY && q_head==QUEUE_DEPTH-1) ? 0 : q_head+1'b1;
            if(push_accept!=pop_event)
                q_count<=q_count+(pop_event ? {COUNT_BITS{1'b1}} : 1'b1);
        end
    end

    // Edge N captures pins, N+1 asserts the registered write, N+2 drops
    // it. The next address change is permitted only at N+3. Preserve
    // these pins even if a simultaneous fault suppresses the write.
`ifdef SHAMA_PRIVATE_GPU_QUEUE
    logic [31:0] write_header;
    always_ff @(posedge clk) begin
        if(queue_start_read || push_accept) queue_row_address<=queue_next_addr;
        if(push_accept) write_header<=packed_high;
    end
    assign queue_write_data[127:96]=write_header;
    if(SHARE_ARGS) assign queue_write_data[95:0]=first_arguments;
    else begin : staged_fields
        logic [95:0] fields;
        always_ff @(posedge clk) if(push_accept) fields<=first_arguments;
        assign queue_write_data[95:0]=fields;
    end
`endif

    wire in_range_scroll = ((&ca[0][31:X_BITS]) || !(|ca[0][31:X_BITS])) &&
                           ((&ca[1][31:Y_BITS]) || !(|ca[1][31:Y_BITS])) &&
                           scroll_dx<WIDTH && scroll_dx>-WIDTH &&
                           scroll_dy<HEIGHT && scroll_dy>-HEIGHT;
    // The same word counter feeds clears, DMA, scrolling and framebuffer
    // copies. Every command that consumes it initializes the counter before
    // the first request, so waiting states need only share a single enable.
    wire [FRAME_BITS-1:0] selected_row_base = (push_row*WIDTH)/32;
    wire payload_start = cur_op==GPU_DRAW_TEXT || cur_op==GPU_BLIT || cur_op==GPU_SPRITE;
    wire advance_stream = blit_adv || (SHARED_SCAN && state==ST_PUSH_SEND && disp_ready) ||
        (state==ST_TEXT_ADV && text_col==4 && text_row==6) ||
        (vram_ready && (state==ST_COPY_WRITE || state==ST_CLEAR_WRITE || state==ST_SCROLL_WORD_WRITE));
    always_ff @(posedge clk) begin
`ifdef SHAMA_GPU_WORD_JOURNAL
        if(journal_take) work_word<=journal_head;
        else
`endif
        if(state==ST_DISPATCH && (payload_start || cur_op==GPU_CLEAR ||
                                  cur_op==GPU_SCROLL || cur_op==GPU_COPY_BUFFER))
            work_word<=payload_start ? ca[0][WORK_BITS-1:0] :
                       (cur_op==GPU_SCROLL && move_backwards && in_range_scroll ? FRAME_WORDS-1 : 0);
        else if(state==ST_COPY_FIND || (SHARED_SCAN && state==ST_PUSH_FIND) ||
                (SELECTIVE_COPY && !dense_copy && state==ST_COPY_WRITE && vram_ready))
            work_word<=selected_row_base + (state==ST_PUSH_FIND ? {COLUMN_BITS{1'b0}} : copy_start_column);
        else if(advance_stream) work_word<=next_work_word;
    end

    // Cursor and clip fields are independent of the issue register after
    // dispatch. Each 32-bit word has local hold and write lines. The clip
    // reset defaults are nonzero only for the two far edges.
    wire set_cursor=state==ST_DISPATCH && cur_op==GPU_SET_CURSOR;
    wire set_clip=state==ST_DISPATCH && cur_op==GPU_SET_CLIP;
    wire clear_clip=rst || (state==ST_DISPATCH && cur_op==GPU_RESET_CLIP);
    wire [191:0] positions={clip_y1,clip_x1,clip_y0,clip_x0,cursor_y,cursor_x};
    wire [191:0] new_positions={ca[3],ca[2],ca[1],ca[0],ca[1],ca[0]};
    wire [191:0] position_next;
    for(genvar n=0;n<6;n++) begin : position_word
        wire update=n<2 ? set_cursor : set_clip;
        wire clear=n<2 ? rst : clear_clip;
        wire hold,load;
`ifdef SHAMA_PRIVATE_GPU_QUEUE
        BUF hold_driver(.A(!clear && !update),.Y(hold));
        BUF load_driver(.A(!clear && update),.Y(load));
`else
        assign hold=!clear && !update, load=!clear && update;
`endif
        for(genvar lane=0;lane<32;lane++) begin : store
            localparam integer BIT=n*32+lane;
`ifdef SHAMA_PRIVATE_GPU_QUEUE
            AO22 choose(.A(positions[BIT]),.B(hold),.C(new_positions[BIT]),
                        .D(load),.Y(position_next[BIT]));
`else
            assign position_next[BIT]=(positions[BIT] && hold) || (new_positions[BIT] && load);
`endif
        end
    end
    always_ff @(posedge clk) begin
        {clip_y0,clip_x0,cursor_y,cursor_x}<=position_next[127:0];
        clip_x1<=position_next[159:128] | (clear_clip ? WIDTH-1 : 0);
        clip_y1<=position_next[191:160] | (clear_clip ? HEIGHT-1 : 0);
    end

    // Suppress both products on reset. Each argument gets its own
    // controls, so reset and MMIO selection stop at word boundaries.
    for(genvar n=0;n<8;n++) begin : mmio_argument
        wire selected=!rst && mmio_valid && mmio_we && reg_addr && reg_index==n+2 &&
                      (n>=3 || !arguments_busy);
        wire clear_word=(SHARE_ARGS && n<3) ? (!rst && arguments_zero) : rst;
        wire keep_word=!clear_word && !selected;
        wire write_word=selected;
        wire [31:0] next_arg;
        for(genvar lane=0;lane<32;lane++) begin : store
`ifdef SHAMA_PRIVATE_GPU_QUEUE
            AO22 choose(.A(arg_reg[n][lane]),.B(keep_word),
                        .C(mmio_wdata[lane]),.D(write_word),.Y(next_arg[lane]));
`else
            assign next_arg[lane]=(arg_reg[n][lane] && keep_word) || (mmio_wdata[lane] && write_word);
`endif
        end
        always_ff @(posedge clk) arg_reg[n]<=next_arg;
    end

    // Initialize the first row before testing the first point. The clock
    // now ends at the margin register, clear of the write/advance tests.
    // Every subsequent point advances the recurrence on its test edge.
    wire circle_write = !(|margin[19:11]) && margin[10:0]<ring_width && raster_visible;
    wire start_circle = state==ST_CIRCLE_PIXEL && (!WORD_RUNS || circle_first);
    wire load_fields;
`ifdef SHAMA_PRIVATE_GPU_QUEUE
    BUF traversal_load(.A(state==ST_DISPATCH && !product_wait),.Y(load_fields));
`else
    assign load_fields=state==ST_DISPATCH && !product_wait;
`endif

    // Dispatch consumes the raw payload before reusing its upper bits
    // as traversal fields. Enable that reuse locally,
    // independent of validity and clipping. A rejected command retires
    // immediately without issuing a read or using any of these fields.
    always_ff @(posedge clk) begin
        if(rst) begin
            // Reset the command header and both scroll displacements so
            // the idle decoder has a defined NOP and no shift. The next
            // pop replaces all 129 bits before any other payload is used.
            current[128:123]<=0;
            current[0+:X_BITS+1]<=0;
            current[32+:Y_BITS+1]<=0;
        end else if(pop_event) begin
`ifdef SHAMA_PRIVATE_GPU_QUEUE
            current<={read_tag,queue_selected_word};
`else
            current<=q_tree[1];
`endif
        end else if(load_fields) begin
            case(cur_op)
                GPU_LINE:begin
                    current[DX_SLOT+:15]<=dx;
                    current[DY_SLOT+:15]<=neg_dy;
                    current[ERR_SLOT+:15]<=dx+neg_dy;
                end
                GPU_RECT,GPU_FILL_RECT,GPU_CIRCLE:begin
                    current[DX_SLOT+:15]<=last_x;
                    current[DY_SLOT+:15]<=last_y;
                    if(cur_op==GPU_CIRCLE)
                        current[ROW_SLOT+:20]<=!SERIAL_RASTER && shape_x>=radius ? 0 : raster_product[19:0];
                end
                GPU_BLIT,GPU_SPRITE:begin
                    current[DX_SLOT+:15]<=blit_last_x;
                    current[DY_SLOT+:15]<=blit_last_y;
                end
                GPU_DRAW_CHAR:current[DX_SLOT+:15]<=shape_y;
                GPU_DRAW_TEXT:current[DX_SLOT+:15]<=line_x1;
                default:begin end
            endcase
        end else if(line_adv && !line_end) begin
            current[ERR_SLOT+:15]<=lerr+(line_step_x ? ldy : 15'sd0)+(line_step_y ? ldx : 15'sd0);
        end else if((state==ST_CIRCLE_PIXEL && (WORD_RUNS || circle_first) && !product_wait) ||
                    state==ST_CIRCLE_ADV) begin
            current[MARGIN_SLOT+:20]<=next_margin;
            if(circle_first || (last_column && !last_row)) current[ROW_SLOT+:20]<=next_margin;
        end else if(state==ST_TEXT_ADV && text_col==4 && text_row==6 && cur_op==GPU_DRAW_TEXT)
            current[DX_SLOT+:15]<=ldx+15'sd6;
    end

    always_ff @(posedge clk) begin
        if(rst) begin
            state<=ST_IDLE;
            front_sel<=0;
            draw_color<=1;
            font_id<=0;
            cursor_enabled<=0;cursor_single<=0;
            pending_cursor<=0;
            push_row<=0;presented_rows<=0;
            read_fence<=0;read_pixel<=0;fence_count<=0;queue_error<=0;capacity_fault<=0;notice_code<=0;
            command_reg<=0;
            // These flags participate in dispatch or in the idle
            // scanout data. All other temporary operands are filled
            // before their first use by the selected command.
            circle_first<=0;
            text_row<=0;text_char<=0;
            scan_word<=0;push_bit_index<=0;push_word_column<=0;
        end else begin
            if(cancel_queue) begin capacity_fault<=1;queue_error<=1;end
            else if(clear_capacity_fault) capacity_fault<=0;
            if(mmio_valid && mmio_we && reg_addr && reg_index==1)
                command_reg<=mmio_wdata[7:0];

            case(state)
                ST_IDLE: if(pop_event) begin
                    state<=ST_DISPATCH;
                end

                ST_DISPATCH: begin
                    case(cur_op)
                        GPU_NOP:state<=ST_IDLE;
                        GPU_CLEAR:begin clear_value<=ca[0][0];state<=ST_CLEAR_WRITE;end

                        GPU_SET_PIXEL,GPU_CLEAR_PIXEL,GPU_INVERT_PIXEL:begin
                            if(raster_visible)
                                state<=ST_PIXEL_READ;
                            else state<=ST_IDLE;
                        end
                        GPU_READ_PIXEL:begin
                            if(in_screen(raster_x,raster_y)) state<=ST_PIXEL_READ;
                            else begin read_fence<=0;read_pixel<=0;state<=ST_IDLE;end
                        end

                        GPU_LINE:begin
                            if(!valid_coord(ca[0]) || !valid_coord(ca[1]) ||
                               !valid_coord(ca[2]) || !valid_coord(ca[3])) begin
                                queue_error<=1;state<=ST_IDLE;
                            end else begin
                                lx<=shape_x;ly<=shape_y;
                                state<=ST_LINE_PIXEL;
                            end
                        end

                        GPU_RECT,GPU_FILL_RECT:begin
                            if(!valid_coord(ca[0]) || !valid_coord(ca[1]) ||
                               ca[2]>COORD_LIMIT || ca[3]>COORD_LIMIT) begin
                                queue_error<=1;state<=ST_IDLE;
                            end else if(empty_bounds || ca[2]==0 || ca[3]==0) begin
                                state<=ST_IDLE;
                            end else begin
                                // Iterate only the visible bounding box. Keep the
                                // original dimensions so clipped outlines remain outlines.
                                lx<=first_x;
                                ly<=first_y;
                                state<=ST_RECT_PIXEL;
                            end
                        end

                        GPU_CIRCLE:begin
                            if(!valid_coord(ca[0]) || !valid_coord(ca[1]) || ca[2]>MAX_RADIUS) begin
                                queue_error<=1;state<=ST_IDLE;
                            end else if(empty_bounds) begin
                                state<=ST_IDLE;
                            end else if(!product_wait) begin
                                lx<=first_x;ly<=first_y;
                                circle_first<=1;
                                state<=ST_CIRCLE_PIXEL;
                            end
                        end

                        GPU_BLIT,GPU_SPRITE:if(!product_wait) begin
                            if(bad_blit) begin
                                state<=ST_IDLE;
                            end else if(!valid_coord(ca[1]) || !valid_coord(ca[2])) begin
                                queue_error<=1;state<=ST_IDLE;
                            end else if(bw==0 || bh==0) state<=ST_IDLE;
                            else begin
                                lx<=0;ly<=0;
                                state<=ST_BLIT_READ;
                            end
                        end

                        GPU_DRAW_CHAR:begin
                            if(!valid_coord(ca[1]) || !valid_coord(ca[2])) begin queue_error<=1;state<=ST_IDLE;end
                            else begin
                                text_char<=ca[0][7:0];
                                text_row<=0;lx<=0;state<=ST_TEXT_PIXEL;
                            end
                        end

                        GPU_DRAW_TEXT:begin
                            if(bad_text) begin
                                state<=ST_IDLE;
                            end else if(!valid_coord(ca[2]) || !valid_coord(ca[3])) begin
                                queue_error<=1;state<=ST_IDLE;
                            end else if(text_len==0) state<=ST_IDLE;
                            else begin
                                state<=ST_TEXT_CHAR_READ;
                            end
                        end

                        GPU_SCROLL:begin
                            if(ca[0]==0 && ca[1]==0) state<=ST_IDLE;
                            else if(!in_range_scroll) begin
                                clear_value<=0;state<=ST_CLEAR_WRITE;
                            end else begin
                                scroll_row<=move_backwards ? HEIGHT-1 : 0;
                                scroll_column<=move_backwards ? WIDTH-SCAN_BITS : 0;
                                // The shipped 320-pixel rows use whole-word moves.
                                // Odd-width fixtures retain a bounded pixel fallback.
                                state<=(WIDTH%32==0)?ST_SCROLL_WORD_PREP:ST_SCROLL_ADV;
                            end
                        end

                        GPU_SET_CLIP,GPU_RESET_CLIP:state<=ST_IDLE;
                        GPU_SET_FONT:begin
                            if(|ca[0][31:1]) queue_error<=1;
                            else font_id<=ca[0][0];
                            state<=ST_IDLE;
                        end
                        GPU_SET_COLOR:begin draw_color<=ca[0][0];state<=ST_IDLE;end
                        GPU_SET_CURSOR:begin
                            pending_cursor<=ca[2][0];
                            cursor_enabled<=ca[2][0];
                            cursor_single<=ca[2][1];
                            state<=ST_IDLE;
                        end

                        GPU_COPY_BUFFER:begin
                            if(dense_copy) state<=ST_COPY_READ;
                            else if(empty_copy) state<=ST_IDLE;
`ifdef SHAMA_GPU_WORD_JOURNAL
                            else if(journal_mode) state<=ST_COPY_READ;
`endif
                            else begin push_row<=0;state<=ST_COPY_FIND;end
                        end
                        GPU_SWAP_BUFFER:begin
                            front_sel<=~front_sel;
                            push_row<=0;presented_rows<=0;state<=ST_PUSH_FIND;
                        end
                        GPU_PUSH_DIRTY:begin push_row<=0;presented_rows<=0;state<=ST_PUSH_FIND;end
                        GPU_NOTICE:begin
                            notice_code<=ca[0][7:0];
                            // send_row adds the overlay band to cursor changes.
                            push_row<=0;presented_rows<=0;state<=ST_PUSH_FIND;
                        end
                        GPU_FENCE:begin fence_count<=fence_count+1'b1;read_fence<=1;state<=ST_IDLE;end
                        default:begin queue_error<=1;state<=ST_IDLE;end
                    endcase
                end

                ST_CLEAR_WRITE:if(vram_ready && work_word==FRAME_WORDS-1) state<=ST_IDLE;

                ST_PIXEL_READ:if(vram_ready) begin
                    if(pixel_action==PIX_READ) begin
                        read_fence<=0;read_pixel<=selected_bit;
                        state<=pixel_return;
                    end else if(WORD_RUNS && run_more) begin
                        state<=pixel_return;
                    end else begin
                        state<=ST_PIXEL_WRITE;
                    end
                end
                ST_PIXEL_WRITE:if(vram_ready) begin
                    state<=pixel_return;
                end

                ST_LINE_PIXEL,ST_LINE_ADV:begin
                    if(line_adv && !line_end) begin
                        if(line_step_x) lx<=next_x;
                        if(line_step_y) ly<=next_y;
                    end
                    if(state==ST_LINE_ADV) begin
                        if(line_end) state<=ST_IDLE;
                        else state<=ST_LINE_PIXEL;
                    end else if(WORD_RUNS && run_open) begin
                        if(continue_run) state<=following;
                        else state<=ST_PIXEL_WRITE;
                    end else if(raster_visible) state<=ST_PIXEL_READ;
                    else if(WORD_RUNS) state<=following;
                    else state<=ST_LINE_ADV;
                end
                ST_BLIT_READ:begin
                    if(failed_blit) begin
                        state<=ST_IDLE;
                    end
                    else if(vram_ready) begin
                        sprite_lanes<=PACKED_RASTER ?
                            {vram_rdata[24],vram_rdata[16],vram_rdata[8],vram_rdata[0]} :
                            {3'b0,staging_byte[0]};
                        state<=ST_BLIT_PIXEL;
                    end
                end
                // Clipped boxes, circular rings and sprites traverse the
                // same inclusive grid. Word mode can advance as the pixel
                // is captured. The reference mode keeps its separate edge.
                ST_CIRCLE_PIXEL,ST_RECT_PIXEL,ST_BLIT_PIXEL,
                ST_RECT_ADV,ST_CIRCLE_ADV,ST_BLIT_ADV:
                if(start_circle) begin
                    if(!product_wait) begin
                        if(circle_first) begin
                            circle_first<=0;
                        end
                        if(!WORD_RUNS) begin
                            if(circle_write) state<=ST_PIXEL_READ;
                            else state<=ST_CIRCLE_ADV;
                        end
                    end
                end else if(!WORD_RUNS && state==ST_RECT_PIXEL) begin
                    if(full_rect) begin lx<=run_last[11:0];state<=ST_PIXEL_WRITE;end
                    else if(rect_hit) state<=ST_PIXEL_READ;
                    else state<=ST_RECT_ADV;
                end else if(!WORD_RUNS && state==ST_BLIT_PIXEL) begin
                    if(blit_hit) state<=ST_PIXEL_READ;
                    else state<=ST_BLIT_ADV;
                end else begin
                    if(end_column) begin
                        lx<=blit_adv ? 0 : first_x;
                        if(!last_row) ly<=next_y;
                    end else if(WORD_RUNS && word_jump) lx<=lx+14'sd32;
                    else lx<=next_x;
                    if(WORD_RUNS) begin
                        if(word_jump || (run_open && !continue_run)) state<=ST_PIXEL_WRITE;
                        else if(run_open) state<=following;
                        else if((state==ST_CIRCLE_PIXEL && circle_write) ||
                                (state==ST_RECT_PIXEL && rect_hit) ||
                                (state==ST_BLIT_PIXEL && blit_hit)) state<=ST_PIXEL_READ;
                        else state<=following;
                    end else if(end_box) state<=ST_IDLE;
                    else case(state)
                        ST_RECT_ADV: state<=ST_RECT_PIXEL;
                        ST_CIRCLE_ADV: state<=ST_CIRCLE_PIXEL;
                        default: if(PACKED_RASTER && stage_pos[1:0]!=3) state<=ST_BLIT_PIXEL;
                                 else state<=ST_BLIT_READ;
                    endcase
                end

                ST_TEXT_CHAR_READ:begin
                    if(text_done) state<=ST_IDLE;
                    else if(stage_pos[8]) begin
                        state<=ST_IDLE;
                    end
                    else if(vram_ready) begin
                        text_char<=staging_byte;
                        text_row<=0;lx<=0;state<=ST_TEXT_PIXEL;
                    end
                end
                ST_TEXT_PIXEL:begin
                    if(WORD_RUNS) begin
                        // Consume a complete row or the portion through
                        // lane 31. ST_TEXT_ADV resumes at the next lane.
                        if(!(|glyph_lanes)) lx<=4;
                        else if(raster_visible) lx<=split_glyph ? fragment_end : 4;
                        if(raster_visible && |glyph_fragment) state<=ST_PIXEL_READ;
                        else state<=ST_TEXT_ADV;
                    end else if(text_bits[4-text_col] && raster_visible)
                        state<=ST_PIXEL_READ;
                    else state<=ST_TEXT_ADV;
                end
                ST_TEXT_ADV:begin
                    if(text_col==4) begin
                        lx<=0;
                        if(text_row==6) begin
                            if(cur_op==GPU_DRAW_CHAR) state<=ST_IDLE;
                            else begin
                                text_row<=0;
                                state<=ST_TEXT_CHAR_READ;
                            end
                        end else begin text_row<=text_row+1'b1;state<=ST_TEXT_PIXEL;end
                    end else begin lx<=next_x;state<=ST_TEXT_PIXEL;end
                end

                // COPY never consumes pending cursor/notice work or changes
                // the presented row count. No memory request during lookup.
                ST_COPY_FIND:begin
                    if(push_row>=HEIGHT) state<=ST_IDLE;
                    else if(|dirty_hit) begin
                        push_word_column<=copy_start_column;
                        state<=ST_COPY_READ;
                    end else if(skip_page) begin
                        if(push_row>=((HEIGHT-1)/ROW_GROUP_SIZE)*ROW_GROUP_SIZE)
                            push_row<=HEIGHT;
                        else push_row<=((push_row>>LOW_BITS)+1'b1)<<LOW_BITS;
                    end else push_row<=push_row+1'b1;
                end
                ST_COPY_READ:if(vram_ready) state<=ST_COPY_WRITE;
                ST_COPY_WRITE:if(vram_ready) begin
`ifdef SHAMA_GPU_WORD_JOURNAL
                    if(final_copy_word) state<=ST_IDLE;
                    else if(journal_mode) state<=ST_COPY_READ;
`else
                    if(work_word==FRAME_WORDS-1) state<=ST_IDLE;
`endif
                    else if(!dense_copy && copy_last_column) begin
                        push_row<=push_row+1'b1;state<=ST_COPY_FIND;
                    end else begin
                        push_word_column<=SELECTIVE_COPY ? copy_start_column : push_word_column+1'b1;
                        state<=ST_COPY_READ;
                    end
                end

                ST_SCROLL_WORD_PREP:if(SCAN_BITS==32) begin
                    // A skipped source word contributes no valid bits.
                    // Offscreen lanes are masked at WRITE and a zero shift
                    // uses only the low word. Leave both registers alone.
                    if(scroll_word_mask==0) state<=ST_SCROLL_WORD_WRITE;
                    else if(scroll_source_word>=0 && scroll_source_word<FRAME_WORDS)
                        state<=ST_SCROLL_WORD_LO;
                    else if(scroll_shift!=0 && scroll_neighbor>=0 && scroll_neighbor<FRAME_WORDS)
                        state<=ST_SCROLL_WORD_HI;
                    else state<=ST_SCROLL_WORD_WRITE;
                end
                ST_SCROLL_WORD_LO:if(SCAN_BITS==32 && vram_ready) begin
                    if(scroll_shift!=0 && scroll_neighbor<FRAME_WORDS)
                        state<=ST_SCROLL_WORD_HI;
                    else state<=ST_SCROLL_WORD_WRITE;
                end
                ST_SCROLL_WORD_HI:if(SCAN_BITS==32 && vram_ready) state<=ST_SCROLL_WORD_WRITE;
                ST_SCROLL_WORD_WRITE:if(SCAN_BITS==32 && vram_ready) begin
                    if((move_backwards && work_word==0) ||
                       (!move_backwards && work_word==FRAME_WORDS-1)) state<=ST_IDLE;
                    else begin
                        if(move_backwards) begin
                            if(scroll_column==0) begin scroll_column<=WIDTH-32;scroll_row<=scroll_row-1;end
                            else scroll_column<=scroll_column-32;
                        end else begin
                            if(scroll_column==WIDTH-32) begin scroll_column<=0;scroll_row<=scroll_row+1;end
                            else scroll_column<=scroll_column+32;
                        end
                        state<=ST_SCROLL_WORD_PREP;
                    end
                end
                ST_SCROLL_ADV:if(SCAN_BITS==1) begin
                    if(scroll_row<0 || scroll_row>=HEIGHT) state<=ST_IDLE;
                    else begin
                        if(in_screen(scroll_sx,scroll_sy)) state<=ST_SCROLL_SRC_READ;
                        else state<=ST_PIXEL_READ;
                    end
                end
                ST_SCROLL_SRC_READ:if(SCAN_BITS==1 && vram_ready) begin
                    scroll_source_bit<=vram_rdata[scroll_source_index[4:0]];
                    state<=ST_SCROLL_DST_PIXEL;
                end
                ST_SCROLL_DST_PIXEL:if(SCAN_BITS==1) begin
                    state<=ST_PIXEL_READ;
                end
                ST_SCROLL_STEP:if(SCAN_BITS==1) begin
                    if(move_backwards) begin
                        if(scroll_column==0) begin scroll_column<=WIDTH-1;scroll_row<=scroll_row-1;end
                        else scroll_column<=scroll_column-1;
                    end else begin
                        if(scroll_column==WIDTH-1) begin scroll_column<=0;scroll_row<=scroll_row+1;end
                        else scroll_column<=scroll_column+1;
                    end
                    state<=ST_SCROLL_ADV;
                end

                ST_PUSH_FIND:begin
                    // Accepting the last beat can leave a completed row in
                    // the consumer. Keep busy (and queued fences) behind its
                    // explicit retirement indication, independently of ready.
                    if(push_row>=HEIGHT) begin
                        pending_cursor<=0;
                        if(disp_drained) state<=ST_IDLE;
                    end
                    else if(!send_row) begin
                        push_row<=push_row+1'b1;
                    end
                    else begin
                        scan_word<=selected_row_base;
                        push_bit_index<=(push_row*WIDTH)%32;
                        push_word_column<=0;
                        presented_rows<=presented_rows+1'b1;
                        state<=ST_PUSH_READ;
                    end
                end
                ST_PUSH_READ:if(covered_word) begin
                    if(notice_glyph) state<=ST_PUSH_COMPOSE;
                    else state<=ST_PUSH_SEND;
                end else if(vram_ready) begin
                    if(SCAN_BITS==32 && word_has_overlay) begin
                        state<=ST_PUSH_COMPOSE;
                        // A cursor-only word can skip lanes before its
                        // first possible pixel. Clamp at the word edge.
                        if(WORD_RUNS && !notice_band && cursor_dx< -2)
                            push_bit_index<=cursor_x[4:0]-5'd2;
                    end else state<=ST_PUSH_SEND;
                end
                ST_PUSH_COMPOSE:if(covered_word) begin
                    // Word and character origins are even. A fragment
                    // starts at column 0, 2 or 4, never at the spacer.
                    if(notice_next_lane>=32) state<=ST_PUSH_SEND;
                    else begin
                        push_bit_index<=notice_next_lane[4:0];
                        state<=ST_PUSH_READ;
                    end
                end else begin
                    // The front buffer stays immutable. Each bit reads its
                    // original value before the overlay updates this copy.
                    push_bit_index<=push_bit_index+1'b1;
                    if(push_bit_index==31 || (WORD_RUNS && !notice_band && cursor_dx>=2))
                        state<=ST_PUSH_SEND;
                end
                ST_PUSH_SEND:if(disp_ready) begin
                    if(last_scan_beat) begin
                        push_row<=push_row+1'b1;state<=ST_PUSH_FIND;
                    end else if(SCAN_BITS==32 || push_bit_index==31) begin
                        scan_word<=push_word_index+1;
                        push_word_column<=push_word_column+1'b1;
                        push_bit_index<=0;
                        state<=ST_PUSH_READ;
                    end else push_bit_index<=push_bit_index+1'b1;
                end

                default:state<=ST_IDLE;
            endcase
        end
    end
endmodule
