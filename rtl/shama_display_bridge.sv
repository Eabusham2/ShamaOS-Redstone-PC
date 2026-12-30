module shama_display_bridge #(
    parameter integer WIDTH = 320,
    parameter integer HEIGHT = 180,
    parameter bit UPRIGHT_PANEL = 1'b1,
    localparam integer SCAN_BITS = (WIDTH % 32 == 0) ? 32 : 1
)(
    input  logic                  clk,
    input  logic                  rst,
    input  logic                  pixel_valid,
`ifdef SHAMA_GUARDED_PANEL
    input  wire [((HEIGHT>1)?$clog2(HEIGHT):1)-1:0] pixel_row,
    input  wire [((WIDTH>SCAN_BITS)?$clog2(WIDTH/SCAN_BITS):1)-1:0] pixel_column,
`else
    input  logic [((WIDTH*HEIGHT>1)?$clog2(WIDTH*HEIGHT):1)-1:0] pixel_index,
`endif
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
    // The least significant bit is the leftmost pixel. The address is
    // explicit even after a skipped row or a stalled transfer.
    localparam integer ROW_BEATS = WIDTH / SCAN_BITS;
    wire [(ROW_BEATS > 1 ? $clog2(ROW_BEATS) : 1)-1:0] slot;
    wire [ROW_BEATS-1:0] selected_word;
    wire [(HEIGHT > 1 ? $clog2(HEIGHT) : 1)-1:0] address_row;
`ifdef SHAMA_GUARDED_PANEL
    // Production uses the GPU counters directly, including for parity.
    assign address_row = pixel_row;
    assign slot = pixel_column;
    for (genvar i=0; i<ROW_BEATS; i=i+1) assign selected_word[i] = slot == i;
`else
    // The standalone interface accepts a linear first-pixel address.
    if (WIDTH == 320 && HEIGHT == 180) begin : native_address
        // Divide the ten-bit pair index by five in base four. The leading
        // digit already fits in the remainder. Each subsequent digit d
        // gives 4*r+d = 5*r+(d-r), so the quotient digit is r or r-1.
        wire [4:0] remainder [0:4];
        assign remainder[0] = 5'b1 << pixel_index[15:14];
        for (genvar i=0; i<4; i=i+1) begin : divider
            wire [4:0] last = remainder[i];
            wire [1:0] digit = pixel_index[13-2*i-:2];
            // In one-hot form, negate r modulo five by reversing four
            // wires, then rotate by d to obtain the next remainder.
            wire [4:0] neg = {last[1],last[2],last[3],last[4],last[0]};
            wire [4:0] odd = digit[0] ? {neg[3:0],neg[4]} : neg;
            assign remainder[i+1] = digit[1] ? {odd[2:0],odd[4:3]} : odd;
            assign address_row[7-2*i] = last[4] || last[3] || (last[2] && digit[1]);
            assign address_row[6-2*i] = last[4] || (last[3] && (&digit)) ||
                                       (last[2] && !digit[1]) || (last[1] && (|digit));
        end
        wire [4:0] final_rem = remainder[4];
        assign slot = {final_rem[4],final_rem[3] || final_rem[2],
                       final_rem[3] || final_rem[1],pixel_index[5]};
        // Each remainder directly selects a pair of 32-bit column words.
        for (genvar p=0; p<5; p=p+1) begin : word_pair
            assign selected_word[2*p]   = final_rem[p] && !pixel_index[5];
            assign selected_word[2*p+1] = final_rem[p] &&  pixel_index[5];
        end
    end else begin : general_address
        assign slot = (pixel_index / SCAN_BITS) % ROW_BEATS;
        assign address_row = pixel_index / WIDTH;
        for (genvar i=0; i<ROW_BEATS; i=i+1) assign selected_word[i] = slot == i;
    end
`endif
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
    wire write_output = accept && selected_word[ROW_BEATS-1];
    for (genvar i = 0; i < ROW_BEATS; i++) begin : columns
        wire write_word = accept && selected_word[i];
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
            else if (pixel_valid && pixel_ready && selected_word[i]) {keep_word,write_word} = 2'b01;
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
        else if (pixel_valid && pixel_ready && selected_word[ROW_BEATS-1]) {keep_output,write_output} = 2'b01;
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
