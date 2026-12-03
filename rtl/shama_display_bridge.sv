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
);
    logic waiting_commit,pixels_pending;
    // The upright column torch tower alternates polarity with physical Y.
    // pixel_index addresses the first pixel in the beat, including after a
    // skipped clean row. The least significant bit is the leftmost pixel.
    localparam integer ROW_BEATS = WIDTH / SCAN_BITS;
    wire [(ROW_BEATS > 1 ? $clog2(ROW_BEATS) : 1)-1:0] slot = (pixel_index / SCAN_BITS) % ROW_BEATS;
    wire row_inverted = UPRIGHT_PANEL && (((HEIGHT-1)-(pixel_index/WIDTH)) % 2 == 0);
    wire [SCAN_BITS-1:0] encoded = pixel_data ^ {SCAN_BITS{row_inverted}};
    wire [WIDTH-1:0] completed_row;
    assign completed_row[WIDTH-1 -: SCAN_BITS] = encoded;
    // Decode one write enable per word. The last beat feeds the output
    // register directly, so it does not need a second storage register.
    for (genvar i = 0; i < ROW_BEATS-1; i++) begin : buffer_slot
        logic [SCAN_BITS-1:0] stored;
        always_ff @(posedge clk) begin
            if (rst || (waiting_commit && row_ready)) stored <= '0;
            else if (pixel_valid && pixel_ready && slot == i) stored <= encoded;
        end
        assign completed_row[i*SCAN_BITS +: SCAN_BITS] = stored;
    end

    assign pixel_ready = !waiting_commit;
    // A ready input can accept more data while an earlier row commit is
    // visible. Drained means every accepted pixel has reached that commit,
    // including any partial row still being assembled.
    assign pixel_drained = !pixels_pending && !row_commit;

    always_ff @(posedge clk) begin
        if (rst) begin
            row_data <= '0;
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
            end else if (pixel_valid && slot == ROW_BEATS-1) begin
                row_data <= completed_row;
                row_index <= pixel_index / WIDTH;
                waiting_commit <= 1'b1;
            end
        end
    end
endmodule
