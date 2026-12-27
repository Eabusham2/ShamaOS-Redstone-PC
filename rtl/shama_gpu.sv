module shama_gpu #(
    parameter integer WIDTH = 320,
    parameter integer HEIGHT = 180,
    parameter integer QUEUE_DEPTH = 256,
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
    output logic [15:0] disp_index,
    output logic [SCAN_BITS-1:0] disp_data,
    input  logic        disp_ready,
    input  logic        disp_drained,
    output logic        busy,
    output logic        capacity_fault,
    input  logic        clear_capacity_fault
`ifdef SHAMA_PRIVATE_GPU_QUEUE
    ,output logic [7:0]   queue_row_address
    ,output logic [127:0] queue_write_data
    ,output wire          queue_write_commit
    ,input  wire [127:0]  queue_selected_word
`endif
);
    localparam integer PIXELS = WIDTH*HEIGHT;
    localparam integer FRAME_BYTES = (PIXELS+7)/8;
    localparam integer FRAME_WORDS = (FRAME_BYTES+3)/4;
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

    typedef enum logic [5:0] {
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

        ST_PUSH_READ, ST_PUSH_SEND, ST_PUSH_FIND, ST_PUSH_COMPOSE
    } state_t;

    localparam [2:0]
        PIX_SET=0, PIX_CLEAR=1, PIX_INVERT=2, PIX_READ=3, PIX_VALUE=4;

    state_t state;
    state_t pixel_return;

    logic front_sel;
    logic draw_color;
    logic [7:0] font_id;
    integer cursor_x,cursor_y;
    logic cursor_enabled;
    logic cursor_single;
    // A row bit records any difference between front/back since their last
    // copy. It must survive a swap: swapping back also changes the display.
    logic [HEIGHT-1:0] buffer_diff_rows;
    // A center two rows outside the visible panel can still dirty an edge.
    // The low five bits cover the current row while the mask advances.
    logic [HEIGHT+3:0] pending_centers;
    logic pending_cursor;
    logic [$clog2(HEIGHT+1)-1:0] push_row,presented_rows;
    integer clip_x0,clip_y0,clip_x1,clip_y1;
    logic [31:0] readback;
    logic [31:0] fence_count;
    logic queue_error;
    logic [7:0] notice_code;
    logic [8:0] notice_text_x;
    logic [7:0] notice_text_y;
    logic [4:0] notice_character;
    logic [2:0] notice_column;
    logic notice_glyph;
    logic [255:0] notice_line;

    logic [7:0] command_reg;
    logic [31:0] arg_reg [0:7];

    logic [QUEUE_PTR_BITS-1:0] q_head,q_tail;
    logic [$clog2(QUEUE_DEPTH+1)-1:0] q_count;

    // SET_CLIP exposes four arbitrary 32-bit words via MMIO. Its tag leaves
    // all 128 payload bits intact. In every other command argument 3 is a
    // bounded coordinate or dimension, leaving room for opcode and height.
    // Out-of-range words must stay invalid even if their low bits look valid.
    // The eight MMIO argument registers always retain their original values.
    localparam integer COMMAND_BITS = 129;
    wire [4:0] packed_op = (|command_reg[7:5]) ? 5'h1f : command_reg[4:0];
    wire [10:0] packed_height = (arg_reg[4]<=1024) ? arg_reg[4][10:0] : 11'd1025;
    wire [15:0] packed_arg3 = (&arg_reg[3][31:15] || ~|arg_reg[3][31:15])
                              ? arg_reg[3][15:0] : 16'h7fff;
    wire submit_clip = command_reg==GPU_SET_CLIP;
    wire [31:0] packed_high = submit_clip ? arg_reg[3] : {packed_op,packed_height,packed_arg3};
    wire [COMMAND_BITS-1:0] submitted = {submit_clip,packed_high,arg_reg[2],arg_reg[1],arg_reg[0]};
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
    logic [2:0] pixel_action;
    logic pixel_value;
    logic [14:0] pixel_word_addr;
    logic [4:0] pixel_bit_index;
    logic [31:0] pixel_word;

    // Clear/copy.
    integer work_word;
    logic [31:0] copy_word;
    logic clear_value;

    // Full-width validity checks precede dispatch. Valid shape coordinates
    // fit signed 14 bits, including +4096. The command stays latched until
    // completion, so endpoints and the circle's first column need no copies.
    wire signed [13:0] shape_x = ca[0][13:0], shape_y = ca[1][13:0];
    wire signed [13:0] line_x1 = ca[2][13:0], line_y1 = ca[3][13:0];
    wire signed [14:0] delta_x = line_x1 - shape_x;
    wire signed [14:0] delta_y = line_y1 - shape_y;
    wire signed [14:0] dx = delta_x < 0 ? -delta_x : delta_x;
    wire signed [14:0] neg_dy = delta_y > 0 ? -delta_y : delta_y;
    // Each magnitude is at most 8192. A two-axis step starts with error
    // in [-abs(dy)/2,dx/2], so the new error is bounded by +/-12288.
    // A one-axis step only moves the error toward the opposite threshold.
    logic signed [13:0] lx,ly;
    logic signed [14:0] ldx,ldy,lerr;
    logic line_left,line_up;
    wire signed [15:0] line_e2 = {lerr,1'b0};
    wire line_step_x = line_e2 >= ldy;
    wire line_step_y = line_e2 <= ldx;

    // Rectangle.
    // Valid widths and heights are 1..4096. Work in inclusive offsets
    // 0..4095, and get the original outline edges from the latched command.
    logic [11:0] rx,ry,rx_start,rx_last,ry_last;
    wire [11:0] rect_right = ca[2][11:0]-1'b1, rect_bottom = ca[3][11:0]-1'b1;
    wire rect_horizontal = cur_op==GPU_FILL_RECT || ry==0 || ry==rect_bottom;
    wire [12:0] run_last = {1'b0,rx}+13'd31;

    // Offsets in the visible bounding box are in [-512,512]. An initial
    // offset can be positive when the center is off the left/top edge.
    wire signed [13:0] radius = {4'd0,ca[2][9:0]};
    wire signed [10:0] cx_start = shape_x>=radius ? -radius : -shape_x;
    wire signed [10:0] cy_start = shape_y>=radius ? -radius : -shape_y;
    logic signed [10:0] cxo,cyo,cx_last,cy_last;
    wire signed [13:0] circle_x = shape_x+cxo, circle_y = shape_y+cyo;
    logic circle_first;

    // Share the BLIT span multiplier. Dispatch computes r²-x0² as
    // (r-x0)(r+x0). The first pixel cycle then subtracts y0². Each factor
    // is at most 1024 and all later pixels use only a signed difference.
    wire [10:0] abs_y = cyo<0 ? -cyo : cyo;
    wire [10:0] product_a = circle_first ? abs_y :
                            cur_op==GPU_CIRCLE ? radius-cx_start : ca[3][10:0];
    wire [10:0] product_b = circle_first ? abs_y :
                            cur_op==GPU_CIRCLE ? radius+cx_start : ca[4][10:0];
    wire [20:0] raster_product = product_a * product_b;
    // Margin = r²-x²-y² lies in [-262144,262144]. Crossing a row advances
    // its saved first-column margin. Otherwise advance x. For either axis
    // (n+1)²-n² = 2n+1, including negative n.
    logic signed [19:0] row_margin, pixel_margin;
    wire last_column = cxo==cx_last;
    wire signed [11:0] circle_step = {last_column ? cyo : cxo,1'b1};
    wire signed [19:0] next_margin =
        (circle_first || last_column ? row_margin : pixel_margin) -
        (circle_first ? $signed(raster_product[19:0]) : circle_step);
    wire signed [19:0] margin = circle_first ? next_margin : pixel_margin;
    // Unsigned comparison excludes negative margins. Radius zero includes
    // only the center. Otherwise the inclusive inner edge is (r-1)².
    wire [10:0] ring_width = radius==0 ? 11'd1 : {radius[9:0],1'b0};

    // The 1024-byte staging span is validated before starting any DMA.
    // bsrc advances once per pixel, even when clipped or transparent.
    logic [10:0] bsrc,bw,bh;
    logic [9:0] bx,by;
    logic blit_transparent;
    logic sprite_bit;

    // Character/text.
    logic [7:0] text_start;
    logic [8:0] text_len,text_index;
    integer text_x,text_y;
    logic [2:0] text_row,text_col;
    logic [7:0] text_char;

    // Scroll.
    integer scroll_dx,scroll_dy;
    integer scroll_sx,scroll_sy;
    logic scroll_source_bit;
    integer scroll_delta,scroll_row,scroll_column,scroll_source_word;
    logic scroll_descending;
    logic [4:0] scroll_shift;
    logic [31:0] scroll_high_word,scroll_word_mask;
    integer next_scroll_source;
    logic [31:0] next_scroll_mask;

    // Display push.
    logic [(FRAME_WORDS>1 ? $clog2(FRAME_WORDS) : 1)-1:0] push_word_index;
    logic [4:0] push_bit_index;
    logic [31:0] push_word;
    localparam integer ROW_WORDS = WIDTH / 32;
    logic [(ROW_WORDS > 1 ? $clog2(ROW_WORDS) : 1)-1:0] push_word_column;
    integer scan_x;
    wire signed [31:0] scan_y = $signed({1'b0,push_row});
    logic visible_pixel, word_has_overlay;

    // SET_CURSOR, framebuffer writes and scanout never use the decoder
    // together. Split it into short shared prefixes and suffixes. The range
    // gate checks all 32 bits before the signed cursor can set a mask bit.
    localparam integer CENTER_BITS = $clog2(HEIGHT+4);
    localparam integer LOW_BITS = CENTER_BITS/2;
    localparam integer HIGH_BITS = CENTER_BITS-LOW_BITS;
    wire [CENTER_BITS-1:0] row_key = state==ST_DISPATCH ? cursor_y[CENTER_BITS-1:0] :
                                     state==ST_PIXEL_WRITE ? pix_y : push_row;
    wire [(1<<LOW_BITS)-1:0] row_low;
    wire [(1<<HIGH_BITS)-1:0] row_high;
    for(genvar lo=0;lo<(1<<LOW_BITS);lo=lo+1)
        assign row_low[lo] = row_key[LOW_BITS-1:0]==lo;
    for(genvar hi=0;hi<(1<<HIGH_BITS);hi=hi+1)
        assign row_high[hi] = row_key[CENTER_BITS-1:LOW_BITS]==hi;
    wire [HEIGHT+3:0] center_mask;
    for(genvar row=0;row<HEIGHT+4;row=row+1) begin: decode_center
        localparam [CENTER_BITS-1:0] KEY = row-2;
        assign center_mask[row] = row_high[KEY[CENTER_BITS-1:LOW_BITS]] && row_low[KEY[LOW_BITS-1:0]];
    end
    wire [HEIGHT-1:0] row_mask = center_mask[HEIGHT+1:2];
    wire cursor_row = scan_y>=cursor_y-2 && scan_y<=cursor_y+2;
    wire notice_row = scan_y>=NOTICE_Y && scan_y<NOTICE_Y+72;
    wire send_row = (|pending_centers[4:0]) || (pending_cursor && cursor_row) ||
                    (cur_op==GPU_SWAP_BUFFER && |(buffer_diff_rows & row_mask)) ||
                    (cur_op==GPU_NOTICE && notice_row);

    // Share one bit select and replacement path between pixel RMW and
    // overlay composition. The latter operates only on the scanout copy.
    wire edit_pixel = state==ST_PIXEL_READ;
    wire [4:0] edit_index = edit_pixel ? pixel_bit_index : push_bit_index;
    wire [31:0] edit_source = edit_pixel ? vram_rdata : push_word;
    wire [31:0] edit_mask;
    for(genvar lane=0;lane<32;lane=lane+1)
        assign edit_mask[lane] = edit_index==lane;
    wire selected_bit = |(edit_source & edit_mask);
    // SET and CLEAR supply explicit 1 and 0 in start_pixel.
    wire draw_bit = pixel_action==PIX_INVERT ? ~selected_bit : pixel_value;
    wire edit_value = edit_pixel ? draw_bit : visible_pixel;
    wire [31:0] edited_word = (edit_source & ~edit_mask) | ({32{edit_value}} & edit_mask);

    logic [7:0] font_char;
    logic [2:0] font_row;
    logic [4:0] font_bits;

    shama_font5x7 u_font(
        .ch_in(font_char),
        .row(font_row),
        .bits(font_bits)
    );

    function automatic [14:0] front_base;
        front_base = front_sel ? FB1_BASE : FB0_BASE;
    endfunction

    function automatic [14:0] back_base;
        back_base = front_sel ? FB0_BASE : FB1_BASE;
    endfunction

    function automatic logic in_screen(input integer x,input integer y);
        in_screen=(x>=0 && x<WIDTH && y>=0 && y<HEIGHT);
    endfunction

    function automatic logic valid_coord(input logic [31:0] value);
        valid_coord=($signed(value)>=-COORD_LIMIT && $signed(value)<=COORD_LIMIT);
    endfunction

    function automatic integer min_int(input integer a,input integer b);
        min_int=(a<b)?a:b;
    endfunction

    function automatic integer max_int(input integer a,input integer b);
        max_int=(a>b)?a:b;
    endfunction

    function automatic [31:0] scroll_mask(input integer row,input integer column);
        integer left_clear,right_clear;
        begin
            left_clear=max_int(scroll_dx-column,0);
            right_clear=max_int(column+32-(WIDTH+scroll_dx),0);
            if(row-scroll_dy<0 || row-scroll_dy>=HEIGHT || left_clear>=32 || right_clear>=32)
                scroll_mask=0;
            else scroll_mask=(32'hffffffff<<left_clear)&(32'hffffffff>>right_clear);
        end
    endfunction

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

    function automatic logic in_clip(input integer x,input integer y);
        in_clip=in_screen(x,y) && x>=clip_x0 && x<=clip_x1 && y>=clip_y0 && y<=clip_y1;
    endfunction

    // Only in-screen coordinates reach a VRAM transaction. Keep full signed
    // coordinates for clipping, and use just the physical address bits here.
    localparam integer X_BITS = WIDTH>1 ? $clog2(WIDTH) : 1;
    localparam integer Y_BITS = HEIGHT>1 ? $clog2(HEIGHT) : 1;
    function automatic [17:0] linear_index(input integer x,input integer y);
        linear_index=y[Y_BITS-1:0]*WIDTH+x[X_BITS-1:0];
    endfunction
    wire [17:0] scroll_source_index = linear_index(scroll_sx,scroll_sy);

    // Only one primitive can issue a pixel in any cycle. Select coordinates
    // before clipping and computing the packed address, sharing both paths.
    logic raster_visible;
    logic [17:0] raster_index;
    logic [14:0] raster_addr;
    logic [4:0] raster_bit;
    always_comb begin
        case(state)
            ST_LINE_PIXEL:begin raster_x=lx;raster_y=ly;end
            ST_RECT_PIXEL:begin raster_x=ca[0]+rx;raster_y=ca[1]+ry;end
            ST_CIRCLE_PIXEL:begin raster_x=circle_x;raster_y=circle_y;end
            ST_BLIT_PIXEL:begin raster_x=ca[1]+bx;raster_y=ca[2]+by;end
            ST_TEXT_PIXEL:begin raster_x=text_x+text_col;raster_y=text_y+text_row;end
            ST_SCROLL_ADV,ST_SCROLL_DST_PIXEL:begin
                raster_x=scroll_column;raster_y=scroll_row;
            end
            default:begin raster_x=ca[0];raster_y=ca[1];end
        endcase
        raster_visible=in_clip(raster_x,raster_y);
        raster_index=linear_index(raster_x,raster_y);
        raster_addr=back_base()+{raster_index[17:5],2'b00};
        raster_bit=raster_index[4:0];
    end

    assign busy = (state != ST_IDLE) || (q_count != 0);

    wire push_event=mmio_valid && mmio_we && mmio_addr==12'h028 && q_count<QUEUE_DEPTH;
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
    // Give a waiting reader priority. After one full cycle of settling, the
    // edge sampling its row can also launch setup for a new submission.
    wire queue_start_read=queue_available && !queue_read_pending &&
                          state==ST_IDLE && q_count!=0;
    wire pop_event=queue_read_pending && state==ST_IDLE && q_count!=0;
`else
    wire pop_event=(state==ST_IDLE) && (q_count!=0);

    // Decode the read row once for all 129 lanes. A balanced OR tree of
    // masked rows avoids replicating a binary mux tree per bit. Numbering
    // leaves from QUEUE_DEPTH also covers one and non-power-of-two depths.
    wire [COMMAND_BITS-1:0] q_tree [1:2*QUEUE_DEPTH-1];
    for(genvar row=0;row<QUEUE_DEPTH;row=row+1) begin: queue_row
        logic [COMMAND_BITS-1:0] entry;
        always_ff @(posedge clk)
            if(!rst && push_event && mmio_ready && q_tail==row) entry<=submitted;
        assign q_tree[QUEUE_DEPTH+row] = entry & {COMMAND_BITS{q_head==row}};
    end
    for(genvar node=1;node<QUEUE_DEPTH;node=node+1) begin: queue_merge
        assign q_tree[node] = q_tree[2*node] | q_tree[2*node+1];
    end
`endif

    // Direct text/sprite RAM writes are serviced through the physical VRAM
    // interface only while the raster engine is idle and the queue is empty.
    logic direct_vram_access;
    logic [14:0] direct_vram_addr;
    wire direct_vram_window=(mmio_addr>=12'h400 && mmio_addr<12'h500)
                          || (mmio_addr>=12'h800 && mmio_addr<12'hc00);
    assign direct_vram_access =
        mmio_valid && direct_vram_window
        && state==ST_IDLE && q_count==0;
    assign direct_vram_addr =
        (mmio_addr<12'h500)
        ? TEXT_BASE + (mmio_addr-12'h400)
        : SPRITE_BASE + (mmio_addr-12'h800);

    always_comb begin
        mmio_ready=1'b0;
        mmio_rdata=32'd0;

        vram_valid=1'b0;
        vram_we=1'b0;
        vram_addr=15'd0;
        vram_wdata=32'd0;
        vram_wstrb=4'b1111;

        disp_valid=(state==ST_PUSH_SEND);
        disp_index=push_word_index*32 + (SCAN_BITS==32 ? 0 : push_bit_index);
        scan_x=(SCAN_BITS==32) ? push_word_column*32+push_bit_index : disp_index%WIDTH;
        // During a word read push_bit_index is zero. Only words intersecting
        // a visible overlay need to visit the existing pixel/font compositor.
        word_has_overlay=(cursor_enabled && in_screen(cursor_x,cursor_y) &&
                          cursor_row &&
                          scan_x+31>=cursor_x-2 && scan_x<=cursor_x+2) ||
                         (notice_code!=0 && notice_row &&
                          scan_x+31>=NOTICE_X && scan_x<NOTICE_X+272);

        font_char=text_char;
        font_row=text_row;
        // The system notice is a scanout overlay, like the cursor. It cannot
        // overwrite an app's unpresented frame, text/sprites or drawing state.
        notice_text_x=scan_x-(NOTICE_X+8);
        notice_text_y=scan_y-(NOTICE_Y+8);
        notice_character=notice_text_x/9'd6;
        notice_column=notice_text_x%9'd6;
        notice_glyph=notice_code!=0 && scan_x>=NOTICE_X+8 && scan_x<NOTICE_X+8+192 &&
                     scan_y>=NOTICE_Y+8 && scan_y<NOTICE_Y+8+48 &&
                     notice_text_y[3:0]<7 && notice_column<5;
        notice_line=notice_message(notice_code,notice_text_y[5:4]);
        if((state==ST_PUSH_COMPOSE || (SCAN_BITS==1 && state==ST_PUSH_SEND)) && notice_glyph) begin
            font_char=notice_line[(31-notice_character)*8 +:8];
            font_row=notice_text_y[2:0];
        end

        // Register MMIO.
        if(mmio_valid && !direct_vram_window) begin
            mmio_ready=1'b1;
            case(mmio_addr)
                12'h000:mmio_rdata=(capacity_fault<<18)|(queue_error<<17)|(front_sel<<16)|(q_count<<4)|(state!=ST_IDLE);
                12'h004:mmio_rdata={24'd0,command_reg};
                12'h008:mmio_rdata=arg_reg[0];
                12'h00c:mmio_rdata=arg_reg[1];
                12'h010:mmio_rdata=arg_reg[2];
                12'h014:mmio_rdata=arg_reg[3];
                12'h018:mmio_rdata=arg_reg[4];
                12'h01c:mmio_rdata=arg_reg[5];
                12'h020:mmio_rdata=arg_reg[6];
                12'h024:mmio_rdata=arg_reg[7];
                12'h02c:mmio_rdata=readback;
                12'h030:mmio_rdata=fence_count;
                12'h034:mmio_rdata=cursor_x;
                12'h038:mmio_rdata=cursor_y;
                12'h03c:mmio_rdata=presented_rows;
                12'h040:mmio_rdata={30'd0,cursor_single,cursor_enabled};
                12'h044:mmio_rdata=clip_x0;
                12'h048:mmio_rdata=clip_y0;
                12'h04c:mmio_rdata=clip_x1;
                12'h050:mmio_rdata=clip_y1;
                12'h054:mmio_rdata={24'd0,font_id};
                12'h058:mmio_rdata={31'd0,draw_color};
                12'h05c:mmio_rdata={24'd0,notice_code};
                default:mmio_rdata=0;
            endcase
            // A full queue applies backpressure; a successfully acknowledged
            // submit is never silently discarded.
            if(mmio_we && mmio_addr==12'h028 && q_count>=QUEUE_DEPTH)
                mmio_ready=1'b0;
`ifdef SHAMA_PRIVATE_GPU_QUEUE
            if(mmio_we && mmio_addr==12'h028 && (!queue_available || queue_start_read))
                mmio_ready=1'b0;
`endif
        end

        // Direct VRAM MMIO.
        if(direct_vram_access) begin
            vram_valid=1'b1;
            vram_we=mmio_we;
            vram_addr={direct_vram_addr[14:2],2'b00};
            vram_wdata=mmio_wdata;
            vram_wstrb=mmio_wstrb;
            mmio_ready=vram_ready;
            mmio_rdata=vram_rdata;
        end else begin
            // Raster engine VRAM transactions.
            case(state)
                ST_CLEAR_WRITE: begin
                    vram_valid=1;vram_we=1;
                    vram_addr=back_base()+(work_word<<2);
                    vram_wdata=clear_value?32'hffffffff:32'd0;
                end

                ST_PIXEL_READ: begin
                    vram_valid=1;vram_we=0;
                    vram_addr=pixel_word_addr;
                end

                ST_PIXEL_WRITE: begin
                    vram_valid=1;vram_we=1;
                    vram_addr=pixel_word_addr;
                    vram_wdata=pixel_word;
                end

                ST_BLIT_READ: begin
                    vram_valid=(bw>0 && bh>0 && bsrc<1024);vram_we=0;
                    vram_addr=(SPRITE_BASE+bsrc)&15'h7ffc;
                end

                ST_TEXT_CHAR_READ: begin
                    vram_valid=(text_index<text_len && text_start>=0 && text_start+text_index<256);vram_we=0;
                    vram_addr={((TEXT_BASE+text_start+text_index)>>2),2'b00};
                end

                ST_COPY_READ: begin
                    vram_valid=1;vram_we=0;
                    vram_addr=front_base()+(work_word<<2);
                end
                ST_COPY_WRITE: begin
                    vram_valid=1;vram_we=1;
                    vram_addr=back_base()+(work_word<<2);
                    vram_wdata=copy_word;
                end

                ST_SCROLL_WORD_LO: begin
                    vram_valid=1;vram_we=0;
                    vram_addr=back_base()+(scroll_source_word<<2);
                end
                ST_SCROLL_WORD_HI: begin
                    vram_valid=1;vram_we=0;
                    vram_addr=back_base()+((scroll_source_word+1)<<2);
                end
                ST_SCROLL_WORD_WRITE: begin
                    vram_valid=1;vram_we=1;
                    vram_addr=back_base()+(work_word<<2);
                    vram_wdata=({scroll_high_word,copy_word}>>scroll_shift)&scroll_word_mask;
                end
                ST_SCROLL_SRC_READ: begin
                    vram_valid=1;vram_we=0;
                    vram_addr=back_base()+{scroll_source_index[17:5],2'b00};
                end

                ST_PUSH_READ: begin
                    vram_valid=1;vram_we=0;
                    vram_addr=front_base()+(push_word_index<<2);
                end

                default: begin end
            endcase
        end

        visible_pixel=(SCAN_BITS==32) ? selected_bit : push_word[push_bit_index];
        if(cursor_enabled && in_screen(cursor_x,cursor_y) &&
           ((cursor_single && scan_y==cursor_y && scan_x==cursor_x) ||
            (!cursor_single && ((scan_y==cursor_y && scan_x>=cursor_x-2 && scan_x<=cursor_x+2) ||
                                (scan_x==cursor_x && cursor_row)))))
            visible_pixel=~visible_pixel;
        if(notice_code!=0 && scan_x>=NOTICE_X && scan_x<NOTICE_X+272 && notice_row)
            visible_pixel=notice_glyph?font_bits[4-notice_column]:1'b0;
        disp_data=(SCAN_BITS==32) ? push_word : visible_pixel;
    end

    task automatic start_pixel(
        input logic [2:0] action,input logic value,input state_t ret
    );
        begin
            pix_y<=raster_y;
            pixel_action<=action;pixel_value<=value;
            pixel_word_addr<=raster_addr;
            pixel_bit_index<=raster_bit;
            pixel_return<=ret;
            state<=ST_PIXEL_READ;
        end
    endtask

    // Resource rejection happens before a DMA request. Any already queued app
    // drawing is discarded at this safe boundary; the OS can acknowledge the
    // sticky cause and submit its recovery screen without resetting VRAM.
    task automatic reject_capacity;
        begin
            capacity_fault<=1;queue_error<=1;state<=ST_IDLE;
            q_head<=0;q_tail<=0;q_count<=0;
`ifdef SHAMA_PRIVATE_GPU_QUEUE
            // A younger submit may have coincided with the failed dequeue.
            // Discard its reservation before the staged write can fire.
            queue_setup<=0;queue_pulse<=0;queue_read_pending<=0;
`endif
        end
    endtask

    integer i;
    always_ff @(posedge clk) begin
        if(rst) begin
            state<=ST_IDLE;
            front_sel<=0;
            draw_color<=1;
            font_id<=0;
            cursor_x<=0;cursor_y<=0;
            cursor_enabled<=0;cursor_single<=0;buffer_diff_rows<='1;
            pending_centers<='1;pending_cursor<=0;
            push_row<=0;presented_rows<=0;
            clip_x0<=0;clip_y0<=0;clip_x1<=WIDTH-1;clip_y1<=HEIGHT-1;
            readback<=0;fence_count<=0;queue_error<=0;capacity_fault<=0;notice_code<=0;
            command_reg<=0;
            for(i=0;i<8;i=i+1) arg_reg[i]<=0;
            q_head<=0;q_tail<=0;q_count<=0;current<=0;
`ifdef SHAMA_PRIVATE_GPU_QUEUE
            // Empty pointers hide stale rows and tags. Preserve address and
            // data through reset, including when it inhibits an active pulse.
            queue_setup<=0;queue_pulse<=0;queue_read_pending<=0;
`endif

            pix_y<=0;pixel_action<=0;pixel_value<=0;
            pixel_word_addr<=0;pixel_bit_index<=0;pixel_word<=0;
            pixel_return<=ST_IDLE;

            work_word<=0;copy_word<=0;clear_value<=0;
            lx<=0;ly<=0;ldx<=0;ldy<=0;line_left<=0;line_up<=0;lerr<=0;
            rx<=0;ry<=0;rx_start<=0;rx_last<=0;ry_last<=0;
            cxo<=0;cyo<=0;cx_last<=0;cy_last<=0;
            circle_first<=0;row_margin<=0;pixel_margin<=0;
            bsrc<=0;bx<=0;by<=0;bw<=0;bh<=0;blit_transparent<=0;sprite_bit<=0;
            text_start<=0;text_len<=0;text_index<=0;text_x<=0;text_y<=0;text_row<=0;text_col<=0;text_char<=0;
            scroll_dx<=0;scroll_dy<=0;scroll_sx<=0;scroll_sy<=0;scroll_source_bit<=0;
            scroll_delta<=0;scroll_row<=0;scroll_column<=0;scroll_source_word<=0;scroll_descending<=0;
            scroll_shift<=0;scroll_high_word<=0;scroll_word_mask<=0;
            push_word_index<=0;push_bit_index<=0;push_word<=0;push_word_column<=0;
        end else begin
            if(clear_capacity_fault) capacity_fault<=0;
            // Register MMIO writes.
            if(mmio_valid && mmio_we && mmio_ready && !direct_vram_window) begin
                case(mmio_addr)
                    12'h004:command_reg<=mmio_wdata[7:0];
                    12'h008:arg_reg[0]<=mmio_wdata;
                    12'h00c:arg_reg[1]<=mmio_wdata;
                    12'h010:arg_reg[2]<=mmio_wdata;
                    12'h014:arg_reg[3]<=mmio_wdata;
                    12'h018:arg_reg[4]<=mmio_wdata;
                    12'h01c:arg_reg[5]<=mmio_wdata;
                    12'h020:arg_reg[6]<=mmio_wdata;
                    12'h024:arg_reg[7]<=mmio_wdata;
                    default:begin end
                endcase
                if(mmio_addr==12'h028 && q_count>=QUEUE_DEPTH)
                    queue_error<=1;
            end

`ifdef SHAMA_PRIVATE_GPU_QUEUE
            // Edge N captures pins, N+1 asserts the registered write, N+2
            // drops it. The next address change is permitted only at N+3.
            queue_setup<=push_event && mmio_ready;
            queue_pulse<=queue_setup;
            queue_read_pending<=queue_start_read;
            if(queue_start_read) queue_row_address<=q_head;
`endif
            if(push_event && mmio_ready) begin
`ifdef SHAMA_PRIVATE_GPU_QUEUE
                queue_row_address<=q_tail;
                queue_write_data<=submitted[127:0];
                queue_tags[q_tail]<=submitted[128];
`endif
                q_tail<=(q_tail==QUEUE_DEPTH-1)?0:q_tail+1'b1;
            end

            if(pop_event) begin
`ifdef SHAMA_PRIVATE_GPU_QUEUE
                current<={queue_tags[q_head],queue_selected_word};
`else
                current<=q_tree[1];
`endif
                q_head<=(q_head==QUEUE_DEPTH-1)?0:q_head+1'b1;
                state<=ST_DISPATCH;
            end

            case({push_event&&mmio_ready,pop_event})
                2'b10:q_count<=q_count+1'b1;
                2'b01:q_count<=q_count-1'b1;
                default:q_count<=q_count;
            endcase

            case(state)
                ST_IDLE: begin end

                ST_DISPATCH: begin
                    case(cur_op)
                        GPU_NOP:state<=ST_IDLE;
                        GPU_CLEAR:begin clear_value<=ca[0][0];work_word<=0;state<=ST_CLEAR_WRITE;end

                        GPU_SET_PIXEL:begin
                            if(raster_visible) start_pixel(PIX_SET,1,ST_IDLE);
                            else state<=ST_IDLE;
                        end
                        GPU_CLEAR_PIXEL:begin
                            if(raster_visible) start_pixel(PIX_CLEAR,0,ST_IDLE);
                            else state<=ST_IDLE;
                        end
                        GPU_INVERT_PIXEL:begin
                            if(raster_visible) start_pixel(PIX_INVERT,0,ST_IDLE);
                            else state<=ST_IDLE;
                        end
                        GPU_READ_PIXEL:begin
                            if(in_screen(raster_x,raster_y)) start_pixel(PIX_READ,0,ST_IDLE);
                            else begin readback<=0;state<=ST_IDLE;end
                        end

                        GPU_LINE:begin
                            if(!valid_coord(ca[0]) || !valid_coord(ca[1]) ||
                               !valid_coord(ca[2]) || !valid_coord(ca[3])) begin
                                queue_error<=1;state<=ST_IDLE;
                            end else begin
                                lx<=shape_x;ly<=shape_y;
                                ldx<=dx;ldy<=neg_dy;lerr<=dx+neg_dy;
                                line_left<=delta_x[14];line_up<=delta_y[14];
                                state<=ST_LINE_PIXEL;
                            end
                        end

                        GPU_RECT,GPU_FILL_RECT:begin
                            if(!valid_coord(ca[0]) || !valid_coord(ca[1]) ||
                               ca[2]>COORD_LIMIT || ca[3]>COORD_LIMIT) begin
                                queue_error<=1;state<=ST_IDLE;
                            end else if(ca[2]==0 || ca[3]==0 || $signed(ca[0])>=WIDTH || $signed(ca[1])>=HEIGHT ||
                                        $signed(ca[0])+$signed(ca[2])<=0 || $signed(ca[1])+$signed(ca[3])<=0) begin
                                state<=ST_IDLE;
                            end else begin
                                // Iterate only the visible bounding box. Keep the
                                // original dimensions so clipped outlines remain outlines.
                                rx<=max_int(0,-$signed(ca[0]));ry<=max_int(0,-$signed(ca[1]));
                                rx_start<=max_int(0,-$signed(ca[0]));
                                rx_last<=min_int($signed(ca[2])-1,WIDTH-1-$signed(ca[0]));
                                ry_last<=min_int($signed(ca[3])-1,HEIGHT-1-$signed(ca[1]));
                                state<=ST_RECT_PIXEL;
                            end
                        end

                        GPU_CIRCLE:begin
                            if(!valid_coord(ca[0]) || !valid_coord(ca[1]) || ca[2]>MAX_RADIUS) begin
                                queue_error<=1;state<=ST_IDLE;
                            end else if($signed(ca[0])-$signed(ca[2])>=WIDTH || $signed(ca[1])-$signed(ca[2])>=HEIGHT ||
                                        $signed(ca[0])+$signed(ca[2])<0 || $signed(ca[1])+$signed(ca[2])<0) begin
                                state<=ST_IDLE;
                            end else begin
                                cxo<=cx_start;cyo<=cy_start;
                                cx_last<=min_int($signed(ca[2]),WIDTH-1-$signed(ca[0]));
                                cy_last<=min_int($signed(ca[2]),HEIGHT-1-$signed(ca[1]));
                                row_margin<=raster_product[19:0];circle_first<=1;
                                state<=ST_CIRCLE_PIXEL;
                            end
                        end

                        GPU_BLIT,GPU_SPRITE:begin
                            if(ca[0]>1024 || ca[3]>1024 || ca[4]>1024 ||
                               raster_product>1024-ca[0]) begin
                                reject_capacity();
                            end else if(!valid_coord(ca[1]) || !valid_coord(ca[2])) begin
                                queue_error<=1;state<=ST_IDLE;
                            end else if(ca[3]==0 || ca[4]==0) state<=ST_IDLE;
                            else begin
                                bsrc<=ca[0];bw<=ca[3];bh<=ca[4];
                                bx<=0;by<=0;blit_transparent<=(cur_op==GPU_SPRITE);
                                state<=ST_BLIT_READ;
                            end
                        end

                        GPU_DRAW_CHAR:begin
                            if(!valid_coord(ca[1]) || !valid_coord(ca[2])) begin queue_error<=1;state<=ST_IDLE;end
                            else begin
                                text_char<=ca[0][7:0];text_x<=ca[1];text_y<=ca[2];
                                text_row<=0;text_col<=0;state<=ST_TEXT_PIXEL;
                            end
                        end

                        GPU_DRAW_TEXT:begin
                            if(ca[0]>256 || ca[1]>256-ca[0]) begin
                                reject_capacity();
                            end else if(!valid_coord(ca[2]) || !valid_coord(ca[3])) begin
                                queue_error<=1;state<=ST_IDLE;
                            end else if(ca[1]==0) state<=ST_IDLE;
                            else begin
                                text_start<=ca[0];text_len<=ca[1];text_x<=ca[2];text_y<=ca[3];
                                text_index<=0;text_row<=0;text_col<=0;
                                state<=ST_TEXT_CHAR_READ;
                            end
                        end

                        GPU_SCROLL:begin
                            scroll_dx<=ca[0];scroll_dy<=ca[1];
                            buffer_diff_rows<='1;
                            if(ca[0]==0 && ca[1]==0) state<=ST_IDLE;
                            else if($signed(ca[0])>=WIDTH || $signed(ca[0])<=-WIDTH ||
                                    $signed(ca[1])>=HEIGHT || $signed(ca[1])<=-HEIGHT) begin
                                clear_value<=0;work_word<=0;state<=ST_CLEAR_WRITE;
                            end else begin
                                scroll_delta<=$signed(ca[1])*WIDTH+$signed(ca[0]);
                                scroll_descending<=($signed(ca[1])*WIDTH+$signed(ca[0])>0);
                                work_word<=($signed(ca[1])*WIDTH+$signed(ca[0])>0)?FRAME_WORDS-1:0;
                                scroll_row<=($signed(ca[1])*WIDTH+$signed(ca[0])>0)?HEIGHT-1:0;
                                scroll_column<=($signed(ca[1])*WIDTH+$signed(ca[0])>0)?WIDTH-SCAN_BITS:0;
                                // The shipped 320-pixel rows use whole-word moves.
                                // Odd-width fixtures retain a bounded pixel fallback.
                                state<=(WIDTH%32==0)?ST_SCROLL_WORD_PREP:ST_SCROLL_ADV;
                            end
                        end

                        GPU_SET_CLIP:begin
                            clip_x0<=ca[0];clip_y0<=ca[1];clip_x1<=ca[2];clip_y1<=ca[3];state<=ST_IDLE;
                        end
                        GPU_RESET_CLIP:begin
                            clip_x0<=0;clip_y0<=0;clip_x1<=WIDTH-1;clip_y1<=HEIGHT-1;state<=ST_IDLE;
                        end
                        GPU_SET_FONT:begin
                            // Only the resident 5x7 font is installed. Reject
                            // unsupported IDs instead of pretending to select one.
                            if(ca[0]!=0) queue_error<=1;
                            else font_id<=0;
                            state<=ST_IDLE;
                        end
                        GPU_SET_COLOR:begin draw_color<=ca[0][0];state<=ST_IDLE;end
                        GPU_SET_CURSOR:begin
                            // Each new center either becomes the old center
                            // of the next move or stays in cursor_y through
                            // presentation. Mark old positions just once.
                            if(cursor_enabled && cursor_y>=-2 && cursor_y<=HEIGHT+1)
                                pending_centers<=pending_centers | center_mask;
                            pending_cursor<=ca[2][0];
                            cursor_x<=ca[0];cursor_y<=ca[1];cursor_enabled<=ca[2][0];
                            cursor_single<=ca[2][1];
                            state<=ST_IDLE;
                        end

                        GPU_COPY_BUFFER:begin work_word<=0;state<=ST_COPY_READ;end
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
                        GPU_FENCE:begin fence_count<=fence_count+1'b1;readback<=fence_count+1'b1;state<=ST_IDLE;end
                        default:begin queue_error<=1;state<=ST_IDLE;end
                    endcase
                end

                ST_CLEAR_WRITE:if(vram_ready) begin
                    buffer_diff_rows<='1;
                    if(work_word==FRAME_WORDS-1) state<=ST_IDLE;
                    else work_word<=work_word+1;
                end

                ST_PIXEL_READ:if(vram_ready) begin
                    if(pixel_action==PIX_READ) begin
                        readback<={31'd0,selected_bit};
                        state<=pixel_return;
                    end else begin
                        pixel_word<=edited_word;
                        state<=ST_PIXEL_WRITE;
                    end
                end
                ST_PIXEL_WRITE:if(vram_ready) begin
                    buffer_diff_rows<=buffer_diff_rows | row_mask;
                    state<=pixel_return;
                end

                ST_LINE_PIXEL:begin
                    if(raster_visible) start_pixel(PIX_VALUE,draw_color,ST_LINE_ADV);
                    else state<=ST_LINE_ADV;
                end
                ST_LINE_ADV:begin
                    if(lx==line_x1 && ly==line_y1) state<=ST_IDLE;
                    else begin
                        if(line_step_x) lx<=line_left ? lx-1'b1 : lx+1'b1;
                        if(line_step_y) ly<=line_up ? ly-1'b1 : ly+1'b1;
                        lerr<=lerr+(line_step_x ? ldy : 15'sd0)+(line_step_y ? ldx : 15'sd0);
                        state<=ST_LINE_PIXEL;
                    end
                end

                ST_RECT_PIXEL:begin
                    if(raster_visible && (rect_horizontal || rx==0 || rx==rect_right)) begin
                        // For a whole aligned word, the first pixel passed
                        // the left clip. Check the last against both right
                        // edges. The inclusive offset sum must keep its carry.
                        if(SCAN_BITS==32 && rect_horizontal && raster_bit==0 &&
                           run_last<={1'b0,rx_last} && (raster_x | 32'sd31)<=clip_x1) begin
                            pix_y<=raster_y;
                            pixel_word_addr<=raster_addr;
                            pixel_word<={32{draw_color}};
                            pixel_return<=ST_RECT_ADV;
                            rx<=run_last[11:0];
                            state<=ST_PIXEL_WRITE;
                        end else start_pixel(PIX_VALUE,draw_color,ST_RECT_ADV);
                    end else state<=ST_RECT_ADV;
                end
                ST_RECT_ADV:begin
                    if(rx==rx_last) begin
                        rx<=rx_start;
                        if(ry==ry_last) state<=ST_IDLE;
                        else begin ry<=ry+1;state<=ST_RECT_PIXEL;end
                    end else begin rx<=rx+1;state<=ST_RECT_PIXEL;end
                end

                ST_CIRCLE_PIXEL:begin
                    if(circle_first) begin
                        circle_first<=0;row_margin<=next_margin;pixel_margin<=next_margin;
                    end
                    if($unsigned(margin)<ring_width && raster_visible)
                        start_pixel(PIX_VALUE,draw_color,ST_CIRCLE_ADV);
                    else state<=ST_CIRCLE_ADV;
                end
                ST_CIRCLE_ADV:begin
                    pixel_margin<=next_margin;
                    if(last_column) begin
                        cxo<=cx_start;
                        if(cyo==cy_last) state<=ST_IDLE;
                        else begin row_margin<=next_margin;cyo<=cyo+1;state<=ST_CIRCLE_PIXEL;end
                    end else begin cxo<=cxo+1;state<=ST_CIRCLE_PIXEL;end
                end

                ST_BLIT_READ:begin
                    if(bw==0 || bh==0 || bsrc>=1024) begin
                        reject_capacity();
                    end
                    else if(vram_ready) begin
                        sprite_bit<=vram_rdata[{bsrc[1:0],3'b0}];
                        state<=ST_BLIT_PIXEL;
                    end
                end
                ST_BLIT_PIXEL:begin
                    if(raster_visible && (!blit_transparent || sprite_bit))
                        start_pixel(PIX_VALUE,sprite_bit?draw_color:~draw_color,ST_BLIT_ADV);
                    else state<=ST_BLIT_ADV;
                end
                ST_BLIT_ADV:begin
                    bsrc<=bsrc+1'b1;
                    if(bx==bw-1) begin
                        bx<=0;
                        if(by==bh-1) state<=ST_IDLE;
                        else begin by<=by+1;state<=ST_BLIT_READ;end
                    end else begin bx<=bx+1;state<=ST_BLIT_READ;end
                end

                ST_TEXT_CHAR_READ:begin
                    if(text_index>=text_len) state<=ST_IDLE;
                    else if(text_start<0 || text_start+text_index>=256) begin
                        reject_capacity();
                    end
                    else if(vram_ready) begin
                        text_char<=vram_rdata[((TEXT_BASE+text_start+text_index)&3)*8 +: 8];
                        text_row<=0;text_col<=0;state<=ST_TEXT_PIXEL;
                    end
                end
                ST_TEXT_PIXEL:begin
                    if(font_bits[4-text_col] && raster_visible)
                        start_pixel(PIX_VALUE,draw_color,ST_TEXT_ADV);
                    else state<=ST_TEXT_ADV;
                end
                ST_TEXT_ADV:begin
                    if(text_col==4) begin
                        text_col<=0;
                        if(text_row==6) begin
                            if(cur_op==GPU_DRAW_CHAR) state<=ST_IDLE;
                            else begin
                                text_row<=0;text_index<=text_index+1;
                                text_x<=text_x+6;state<=ST_TEXT_CHAR_READ;
                            end
                        end else begin text_row<=text_row+1;state<=ST_TEXT_PIXEL;end
                    end else begin text_col<=text_col+1;state<=ST_TEXT_PIXEL;end
                end

                ST_COPY_READ:if(vram_ready) begin copy_word<=vram_rdata;state<=ST_COPY_WRITE;end
                ST_COPY_WRITE:if(vram_ready) begin
                    if(work_word==FRAME_WORDS-1) begin buffer_diff_rows<='0;state<=ST_IDLE;end
                    else begin work_word<=work_word+1;state<=ST_COPY_READ;end
                end

                ST_SCROLL_WORD_PREP:begin
                    next_scroll_source=(work_word*32-scroll_delta)>>>5;
                    next_scroll_mask=scroll_mask(scroll_row,scroll_column);
                    scroll_source_word<=next_scroll_source;
                    scroll_shift<=(work_word*32-scroll_delta)&31;
                    scroll_word_mask<=next_scroll_mask;
                    copy_word<=0;scroll_high_word<=0;
                    if(next_scroll_mask==0) state<=ST_SCROLL_WORD_WRITE;
                    else if(next_scroll_source>=0 && next_scroll_source<FRAME_WORDS)
                        state<=ST_SCROLL_WORD_LO;
                    else if(((work_word*32-scroll_delta)&31)!=0 &&
                            next_scroll_source+1>=0 && next_scroll_source+1<FRAME_WORDS)
                        state<=ST_SCROLL_WORD_HI;
                    else state<=ST_SCROLL_WORD_WRITE;
                end
                ST_SCROLL_WORD_LO:if(vram_ready) begin
                    copy_word<=vram_rdata;
                    if(scroll_shift!=0 && scroll_source_word+1<FRAME_WORDS)
                        state<=ST_SCROLL_WORD_HI;
                    else state<=ST_SCROLL_WORD_WRITE;
                end
                ST_SCROLL_WORD_HI:if(vram_ready) begin
                    scroll_high_word<=vram_rdata;state<=ST_SCROLL_WORD_WRITE;
                end
                ST_SCROLL_WORD_WRITE:if(vram_ready) begin
                    if((scroll_descending && work_word==0) ||
                       (!scroll_descending && work_word==FRAME_WORDS-1)) state<=ST_IDLE;
                    else begin
                        work_word<=work_word+(scroll_descending?-1:1);
                        if(scroll_descending) begin
                            if(scroll_column==0) begin scroll_column<=WIDTH-32;scroll_row<=scroll_row-1;end
                            else scroll_column<=scroll_column-32;
                        end else begin
                            if(scroll_column==WIDTH-32) begin scroll_column<=0;scroll_row<=scroll_row+1;end
                            else scroll_column<=scroll_column+32;
                        end
                        state<=ST_SCROLL_WORD_PREP;
                    end
                end
                ST_SCROLL_ADV:begin
                    if(scroll_row<0 || scroll_row>=HEIGHT) state<=ST_IDLE;
                    else begin
                        scroll_sx=scroll_column-scroll_dx;
                        scroll_sy=scroll_row-scroll_dy;
                        if(in_screen(scroll_sx,scroll_sy)) state<=ST_SCROLL_SRC_READ;
                        else start_pixel(PIX_VALUE,0,ST_SCROLL_STEP);
                    end
                end
                ST_SCROLL_SRC_READ:if(vram_ready) begin
                    scroll_source_bit<=vram_rdata[scroll_source_index[4:0]];
                    state<=ST_SCROLL_DST_PIXEL;
                end
                ST_SCROLL_DST_PIXEL:begin
                    start_pixel(PIX_VALUE,scroll_source_bit,ST_SCROLL_STEP);
                end
                ST_SCROLL_STEP:begin
                    if(scroll_descending) begin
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
                        pending_centers<='0;pending_cursor<=0;
                        if(disp_drained) state<=ST_IDLE;
                    end
                    else if(!send_row) begin
                        pending_centers<=pending_centers>>1;
                        push_row<=push_row+1'b1;
                    end
                    else begin
                        push_word_index<=(push_row*WIDTH)/32;
                        push_bit_index<=(push_row*WIDTH)%32;
                        push_word_column<=0;
                        presented_rows<=presented_rows+1'b1;
                        state<=ST_PUSH_READ;
                    end
                end
                ST_PUSH_READ:if(vram_ready) begin
                    push_word<=vram_rdata;
                    if(SCAN_BITS==32 && word_has_overlay) state<=ST_PUSH_COMPOSE;
                    else state<=ST_PUSH_SEND;
                end
                ST_PUSH_COMPOSE:begin
                    // The front buffer stays immutable. Each bit reads its
                    // original value before the overlay updates this copy.
                    push_word<=edited_word;
                    push_bit_index<=push_bit_index+1'b1;
                    if(push_bit_index==31) state<=ST_PUSH_SEND;
                end
                ST_PUSH_SEND:if(disp_ready) begin
                    if((SCAN_BITS==32) ? (push_word_column==ROW_WORDS-1) :
                            (push_word_index*32+push_bit_index+1>=(push_row+1)*WIDTH)) begin
                        pending_centers<=pending_centers>>1;
                        push_row<=push_row+1'b1;state<=ST_PUSH_FIND;
                    end else if(SCAN_BITS==32 || push_bit_index==31) begin
                        push_word_index<=push_word_index+1;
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
