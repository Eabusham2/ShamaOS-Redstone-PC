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
        wire [2:0] carry = (folded>=5) + (folded>=10) + (folded>=15) +
                           (folded>=20) + (folded>=25) + (folded>=30);
        wire [2:0] pair_slot = folded - 5*carry;
        assign address_row = 51*pair[9:8] + 3*pair[7:4] + carry;
        assign slot = {pair_slot,pixel_index[5]};
    end else begin : general_address
        assign slot = (pixel_index / SCAN_BITS) % ROW_BEATS;
        assign address_row = pixel_index / WIDTH;
    end
    localparam bit INVERT_ON_ODD = (HEIGHT % 2 == 0);
    wire row_inverted = UPRIGHT_PANEL && (address_row[0] == INVERT_ON_ODD);
    wire [SCAN_BITS-1:0] encoded = pixel_data ^ {SCAN_BITS{row_inverted}};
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

`ifdef SHAMA_GUARDED_PANEL
    // E0 captures the word and row number. Acknowledgment opens that
    // row on E1 and closes it on E2. Do not replace the output on the
    // closing edge, even for consecutive single-beat or partial rows.
    assign pixel_ready = !waiting_commit && !row_commit;
    for (genvar row=0; row<HEIGHT; row++) begin : row_driver
        // Each final diode starts unpowered, even while the address
        // decoder is settling. No other output can bypass the strobe.
        wire mismatch=(row_index!=row);
        wire selected;
        WRITE_GUARD qualify(.A(row_commit), .B(mismatch), .Y(selected));
        assign row_select[row]=selected;
    end
`else
    assign pixel_ready = !waiting_commit;
`endif
    // A ready input can accept more data while an earlier row commit is
    // visible. Drained means every accepted pixel has reached that commit,
    // including any partial row still being assembled.
    assign pixel_drained = !pixels_pending && !row_commit;

    logic [WIDTH-1:0] row_n;
    logic keep_output, write_output;
    always_comb begin
        if (rst) {keep_output,write_output} = 2'b00;
        else if (pixel_valid && pixel_ready && slot == ROW_BEATS-1) {keep_output,write_output} = 2'b01;
        else {keep_output,write_output} = 2'b10;
    end
    assign row_data = ~row_n;
    always_ff @(posedge clk) begin
        row_n <= (row_n | {WIDTH{!keep_output}}) &
                 (~completed_row | {WIDTH{!write_output}});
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
