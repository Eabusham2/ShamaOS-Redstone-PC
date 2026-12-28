module shama_display_bridge #(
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
`ifdef SHAMA_GUARDED_PANEL
    ,output wire [HEIGHT-1:0]     row_select
`endif
);
    logic waiting_commit,pixels_pending;
    // The upright column torch tower alternates polarity with physical Y.
    // pixel_index addresses the first pixel in the beat, including after a
    // skipped clean row. The least significant bit is the leftmost pixel.
    localparam integer ROW_BEATS = WIDTH / SCAN_BITS;
    wire [(ROW_BEATS > 1 ? $clog2(ROW_BEATS) : 1)-1:0] slot;
    wire [(HEIGHT > 1 ? $clog2(HEIGHT) : 1)-1:0] address_row;
    if (WIDTH == 320 && HEIGHT == 180) begin : native_address
        // Five pairs of 32-bit beats per row. Split the pair index into
        // base-16 digits: 256*h + 16*m + l = 5*(51*h + 3*m) + h + m + l.
        // The digit sum fits 0..33 even for indices beyond the last row.
        // Each crossed multiple of five contributes one row to the quotient.
        wire [9:0] pair = pixel_index[15:6];
        wire [5:0] folded = pair[9:8] + pair[7:4] + pair[3:0];
        // Encode the six ordered thresholds directly, avoiding a chain
        // of additions. Only three low bits of the remainder can be set.
        wire t1 = folded >= 6'd5,  t2 = folded >= 6'd10;
        wire t3 = folded >= 6'd15, t4 = folded >= 6'd20;
        wire t5 = folded >= 6'd25, t6 = folded >= 6'd30;
        wire [2:0] carry = {t4, (t2 && !t4) || t6,
                            (t1 && !t2) || (t3 && !t4) || (t5 && !t6)};
        wire [2:0] pair_slot = folded[2:0] - 3'd5*carry;
        // 51*h = 16*(3*h) + 3*h. Even at h=3 both nibbles fit.
        wire [3:0] high = 4'd3*pair[9:8];
        wire [5:0] middle = 6'd3*pair[7:4];
        assign address_row = {high,high} + middle + carry;
        assign slot = {pair_slot,pixel_index[5]};
    end else begin : general_address
        assign slot = (pixel_index / SCAN_BITS) % ROW_BEATS;
        assign address_row = pixel_index / WIDTH;
    end
    localparam bit INVERT_ON_ODD = (HEIGHT % 2 == 0);
    wire row_inverted = UPRIGHT_PANEL && (address_row[0] == INVERT_ON_ODD);
    wire [SCAN_BITS-1:0] encoded = pixel_data ^ {SCAN_BITS{row_inverted}};

`ifdef SHAMA_GUARDED_PANEL
    // The lamp locks are closed throughout accumulation. Stage each
    // accepted beat directly on the registered column pins. Only the
    // first accepted beat clears untouched slots, including when a
    // sparse row consists of just the last beat.
    assign pixel_ready = !waiting_commit && !row_commit;
    wire accept = !rst && pixel_valid && pixel_ready;
    wire retain = !rst && (!accept || pixels_pending);
    wire write_output = accept && slot == ROW_BEATS-1;
    for (genvar i = 0; i < ROW_BEATS; i++) begin : columns
        wire write_word = accept && slot == i;
        wire keep_word = retain && !write_word;
        logic [SCAN_BITS-1:0] word_data;
        wire [SCAN_BITS-1:0] next_word;
        for (genvar b=0; b<SCAN_BITS; b=b+1) begin : data_lane
            AO22 select_word(.A(word_data[b]), .B(keep_word),
                             .C(encoded[b]), .D(write_word), .Y(next_word[b]));
        end
        always_ff @(posedge clk) word_data <= next_word;
        assign row_data[i*SCAN_BITS +: SCAN_BITS] = word_data;
    end

    // E0 finishes the row. Acknowledgment opens the locks at E1,
    // E2 closes them, and E3 is the earliest new accepted word.
    // Share address decoding among groups of sixteen physical locks.
    localparam integer GROUPS = (HEIGHT + 15)/16;
    wire [GROUPS-1:0] group_strobe;
    wire [3:0] row_offset = row_index;
    wire [15:0] offset_miss;
    if (HEIGHT > 16) begin : grouped_rows
        // Only one group can pass the registered strobe. Each branch
        // drives at most 16 guards, including a partial final group.
        for (genvar i=0; i<GROUPS; i++) begin : group_driver
            wire group_miss = row_index[$clog2(HEIGHT)-1:4] != i;
            WRITE_GUARD enable(.A(row_commit), .B(group_miss), .Y(group_strobe[i]));
        end
    end else begin : short_rows
        assign group_strobe[0] = row_commit;
    end
    for (genvar i=0; i<16; i++)
        assign offset_miss[i] = row_offset != i;
    for (genvar row=0; row<HEIGHT; row++) begin : row_driver
        // Every final diode is unpowered until the commit pulse.
        WRITE_GUARD qualify(.A(group_strobe[row/16]), .B(offset_miss[row%16]), .Y(row_select[row]));
    end
`else
    // The unguarded interface can accept the next word during commit.
    // Its parallel row therefore retains a separate holding register.
    assign pixel_ready = !waiting_commit;
    wire [WIDTH-1:0] completed_row;
    assign completed_row[WIDTH-1 -: SCAN_BITS] = encoded;
    // Share a pair of enables across each word. Storing the complement
    // maps the two masks and merge to small NOR cells. Both enables low
    // clears a word without distributing a separate reset to every bit.
    // The last beat still feeds the output register directly.
    for (genvar i = 0; i < ROW_BEATS-1; i++) begin : buffer_slot
        logic [SCAN_BITS-1:0] stored_n;
        logic keep_word, write_word;
        always_comb begin
            if (rst || (waiting_commit && row_ready)) {keep_word,write_word} = 2'b00;
            else if (pixel_valid && pixel_ready && slot == i) {keep_word,write_word} = 2'b01;
            else {keep_word,write_word} = 2'b10;
        end
        always_ff @(posedge clk)
            stored_n <= (stored_n | {SCAN_BITS{!keep_word}}) &
                        (~encoded | {SCAN_BITS{!write_word}});
        assign completed_row[i*SCAN_BITS +: SCAN_BITS] = ~stored_n;
    end

    logic [WIDTH-1:0] row_n;
    logic keep_output, write_output;
    always_comb begin
        if (rst) {keep_output,write_output} = 2'b00;
        else if (pixel_valid && pixel_ready && slot == ROW_BEATS-1) {keep_output,write_output} = 2'b01;
        else {keep_output,write_output} = 2'b10;
    end
    assign row_data = ~row_n;
    always_ff @(posedge clk)
        row_n <= (row_n | {WIDTH{!keep_output}}) &
                 (~completed_row | {WIDTH{!write_output}});
`endif
    // Partial rows and an active strobe both prevent fence retirement.
    assign pixel_drained = !pixels_pending && !row_commit;
    always_ff @(posedge clk) begin
        if (rst) begin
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
            end else if (write_output) begin
                row_index <= address_row;
                waiting_commit <= 1'b1;
            end
        end
    end
endmodule
