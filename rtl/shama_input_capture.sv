`include "shama_native_cells.svh"
// Cross complete input levels, including releases, into the slower shama_input.
// A token represents one changed 26-bit sample. Holding a key generates no new
// token. Replaying the original levels keeps Shift, chord validation, simultaneous
// controls and event priority in the existing 16-record FIFO.
module shama_input_capture(
    input wire clk, queue_clk, rst,
    input wire [7:0] kb_rows, kb_cols,
    input wire [9:0] controller,
    output wire [7:0] rows_out, cols_out,
    output wire [9:0] controller_out,
    output wire queue_reset, input_busy,
    output wire [25:0] feedback,
    output wire feedback_reset,
    // The divider can be stationary throughout the system reset. Match
    // the unpowered physical storage bit before its first producer edge.
    output reg capture_overflow = 1'b0
);
    // The divider can stop during reset. Hold the request until it has passed
    // two queue edges and returned to the raw domain. The queue remains reset
    // for two more edges after the request drops. No asynchronous DFF resets.
    (* keep *) reg reset_pending;
    (* async_reg = "true", keep *) reg clear_meta, clear_seen, reply_meta, reply_seen;
    always @(posedge queue_clk) begin
        clear_meta <= reset_pending;
        clear_seen <= clear_meta;
    end
    always @(posedge clk) begin
        if (rst) begin
            reset_pending <= 1;
            reply_meta <= 0;
            reply_seen <= 0;
        end else begin
            reply_meta <= clear_seen;
            reply_seen <= reply_meta;
            if (reply_seen) reset_pending <= 0;
        end
    end
    assign queue_reset = rst || reset_pending || clear_seen;

    // Always sample every raw pin. Keep the reduction off the storage and
    // pointer feedback paths and align its decision with the entire sample.
    reg [25:0] sampled, delta, write_data;
    (* keep *) reg [25:0] prior;
    // The physical input latches are released only after two acquisition
    // edges. A reset clears their data before releasing its own latch.
    (* keep *) reg [2:0] reset_history = 0;
    assign feedback = prior;
    assign feedback_reset = reset_history[2];
    reg valid, changed;
    always @(posedge clk) begin
        sampled <= {controller, kb_cols, kb_rows};
        valid <= !rst;
        reset_history <= {reset_history[1:0],rst};
        prior <= rst ? {26{1'b1}} : valid ? sampled : 26'b0;
        delta <= (!rst && valid) ? sampled ^ prior : 26'b0;
        write_data <= prior;
        changed <= !rst && (|delta);
    end

    // Thirty-two independent toggle handshakes retain sixteen complete taps
    // even with a stationary reader. After reset, early taps can already be
    // stored while the reader is still acknowledging its reset. Ignore stale
    // acknowledgments from the previous run until that reset is observed.
    (* keep *) reg [25:0] payload [0:31];
    (* keep *) reg [31:0] issued, received;
    reg [31:0] head, retry;
    (* async_reg = "true", keep *) reg [31:0] ack_meta, ack_sync;
    (* async_reg = "true", keep *) reg [31:0] token_meta, token_sync;
    always @(posedge clk) begin
        if (rst || reset_pending) begin
            ack_meta <= 0;
            ack_sync <= 0;
        end else begin
            ack_meta <= received;
            ack_sync <= ack_meta;
        end
    end

    // Only the producer's current slot can advance. Its neighboring slot
    // receives that pulse directly. No payload mux, pointer arithmetic or
    // global full test lies on a raw write recurrence.
    wire [31:0] occupied = issued ^ ack_sync;
    wire [31:0] offer = head & ({32{changed}} | retry);
    wire [31:0] advance = offer & ~occupied;
    for (genvar i=0; i<32; i=i+1) begin : mailbox
        localparam integer PREV = (i+31)%32;
        always @(posedge clk) begin
            if (rst) begin
                head[i] <= (i==0);
                issued[i] <= 0;
                retry[i] <= 0;
            end else begin
                head[i] <= (head[i] && !advance[i]) || advance[PREV];
                retry[i] <= offer[i] && occupied[i];
                // If still occupied, !ack_sync is already the issued phase.
                if (offer[i]) issued[i] <= !ack_sync[i];
                if (advance[i]) payload[i] <= write_data;
            end
        end
    end

    // A saturated ring preserves its oldest samples. Coalesce excess changes
    // into the latest levels until space returns, so a lost release cannot
    // leave the FIFO permanently seeing an asserted button.
    always @(posedge clk) begin
        if (rst) capture_overflow <= 0;
        else if (|retry) capture_overflow <= 1;
    end
    assign input_busy = queue_reset || (|sampled) || (|prior) || (|delta) ||
                        changed || (|retry) || (|occupied);

    // Only a synchronized toggle authorizes the slow read. The producer
    // holds the whole payload until the two-stage receipt returns. The
    // physical data route must settle before that authorized sampling edge.
    reg [4:0] read_index;
    (* keep *) reg [25:0] presented;
    assign {controller_out, cols_out, rows_out} = presented;

    // Preselect the address independently of the returning toggles. One
    // shared active-low line per slot gates its data through native guards.
    // Only a synchronized, unconsumed token can update the output register.
    wire [7:0] select_low;
    wire [3:0] select_high;
    wire [31:0] take, inhibit;
    for (genvar low=0; low<8; low=low+1)
        assign select_low[low] = read_index[2:0]==low;
    for (genvar high=0; high<4; high=high+1)
        assign select_high[high] = read_index[4:3]==high;
    for (genvar slot=0; slot<32; slot=slot+1) begin : reader
        wire selected = select_low[slot%8] && select_high[slot/8];
        assign inhibit[slot] = !selected;
        assign take[slot] = selected && (token_sync[slot] != received[slot]);
        always @(posedge queue_clk) begin
            if (queue_reset) received[slot] <= 0;
            else if (selected) received[slot] <= token_sync[slot];
        end
    end
    wire [25:0] next_sample;
    for (genvar lane=0; lane<26; lane=lane+1) begin : sample_bit
        wire [31:0] terms;
        for (genvar slot=0; slot<32; slot=slot+1)
            WRITE_GUARD mask(.A(payload[slot][lane]),.B(inhibit[slot]),.Y(terms[slot]));
        assign next_sample[lane] = |terms;
    end

    always @(posedge queue_clk) begin
        if (queue_reset) begin
            token_meta <= 0;
            token_sync <= 0;
            read_index <= 0;
            presented <= 0;
        end else begin
            token_meta <= issued;
            token_sync <= token_meta;
            if (|take) begin
                presented <= next_sample;
                read_index <= read_index + 1'b1;
            end
        end
    end
endmodule
