`include "shama_native_cells.svh"
`include "shama_input_cells.svh"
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
    reg [25:0] sampled, write_data;
    (* keep *) reg [25:0] prior;
    // The second stage needs only an indication of change. Reduce each
    // local input group before the register, retaining the full data path.
    wire [25:0] rising, falling;
    WRITE_GUARD rise [25:0](.A(sampled),.B(prior),.Y(rising));
    WRITE_GUARD fall [25:0](.A(prior),.B(sampled),.Y(falling));
    wire [25:0] difference = rising | falling;
    reg [3:0] delta;
    wire [3:0] groups_changed;
    for(genvar bank=0;bank<2;bank++) begin : matrix_change
        wire [7:0] lanes=difference[bank*8+:8];
        OR8 any_line(.A(lanes[0]),.B(lanes[1]),.C(lanes[2]),.D(lanes[3]),
                     .E(lanes[4]),.F(lanes[5]),.G(lanes[6]),.H(lanes[7]),.Y(groups_changed[bank]));
    end
    for(genvar bank=0;bank<2;bank++) begin : button_change
        wire [4:0] lanes=difference[16+bank*5+:5];
        wire first_four;
        OR4 any_button(.A(lanes[0]),.B(lanes[1]),.C(lanes[2]),.D(lanes[3]),.Y(first_four));
        assign groups_changed[2+bank]=first_four || lanes[4];
    end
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
        delta <= (!rst && valid) ? groups_changed : 4'b0;
        write_data <= prior;
        changed <= !rst && (|delta);
    end

    // Thirty-two independent toggle handshakes retain sixteen complete taps
    // even with a stationary reader. After reset, early taps can already be
    // stored while the reader is still acknowledging its reset. Ignore stale
    // acknowledgments from the previous run until that reset is observed.
    (* keep *) reg [25:0] payload [0:31];
    (* keep *) reg [31:0] issued, received;
    reg [7:0] retry;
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

    // Issued toggles change strictly in slot order. The single phase
    // boundary is the next write slot. Invert the wrap neighbor so equal
    // phases (including all-zero reset) select slot zero. Only an advance
    // flips a phase, moving that boundary forward by exactly one slot.
    wire [31:0] head = issued ^ {issued[30:0], !issued[31]};
    wire [31:0] occupied = issued ^ ack_sync;
    wire [31:0] offer, advance;
    // A blocked slot keeps the boundary until the retry succeeds. Four
    // neighbors can therefore share one retry bit and a short local OR.
    for (genvar group=0; group<8; group=group+1) begin : retry_group
        wire [3:0] requests = head[4*group+:4] & {4{changed || retry[group]}};
        assign offer[4*group+:4] = requests;
        always @(posedge clk)
            retry[group] <= !rst && (|(requests & occupied[4*group+:4]));
    end
    for (genvar i=0; i<32; i=i+1) begin : mailbox
        WRITE_GUARD accept(.A(offer[i]),.B(occupied[i]),.Y(advance[i]));
        always @(posedge clk) begin
            if (rst) begin
                issued[i] <= 0;
            end else begin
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

    // Preselect adjacent mailboxes independently of the returning toggles.
    // Only a synchronized, unconsumed token can update the output register.
    wire [7:0] low_miss;
    wire [3:0] select_high;
    wire [31:0] selected;
    wire [31:0] unread = token_sync ^ received;
    wire [15:0] take;
    for (genvar low=0; low<8; low=low+1)
        assign low_miss[low] = read_index[2:0]!=low;
    for (genvar high=0; high<4; high=high+1)
        assign select_high[high] = read_index[4:3]==high;
    for (genvar slot=0; slot<32; slot=slot+1) begin : reader
        WRITE_GUARD address(.A(select_high[slot/8]), .B(low_miss[slot%8]), .Y(selected[slot]));
        always @(posedge queue_clk) begin
            if (queue_reset) received[slot] <= 0;
            else if (selected[slot]) received[slot] <= token_sync[slot];
        end
    end
    for (genvar p=0; p<16; p=p+1) begin : check_pair
        AO22 authorize(.A(unread[2*p]), .B(selected[2*p]),
                       .C(unread[2*p+1]), .D(selected[2*p+1]), .Y(take[p]));
    end
    wire [1:0] take_half;
    for (genvar half=0; half<2; half++) begin : authorize_bank
        wire [7:0] lanes=take[half*8+:8];
        OR8 requested(.A(lanes[0]),.B(lanes[1]),.C(lanes[2]),.D(lanes[3]),
                      .E(lanes[4]),.F(lanes[5]),.G(lanes[6]),.H(lanes[7]),.Y(take_half[half]));
    end
    wire consume, keep_sample, load_sample;
    CLOCK_OR join_halves(.A(take_half[0]),.B(take_half[1]),.Y(consume));
    WRITE_GUARD hold(.A(!queue_reset),.B(consume),.Y(keep_sample));
    WRITE_GUARD load(.A(consume),.B(queue_reset),.Y(load_sample));
    wire [25:0] next_sample;
    for (genvar lane=0; lane<26; lane=lane+1) begin : sample_bit
        // Each pair contributes one wire per bit to the shared read bus.
        wire [15:0] terms;
        for (genvar p=0; p<16; p=p+1) begin : pair
            AO22 mask(.A(payload[2*p][lane]), .B(selected[2*p]),
                      .C(payload[2*p+1][lane]), .D(selected[2*p+1]), .Y(terms[p]));
        end
        // Two groups of sixteen slots each drive one wire to the
        // final data bit. Hold and load both low clears the output.
        wire [1:0] value;
        for(genvar half=0; half<2; half++) begin : data_bank
            wire [7:0] lanes=terms[half*8+:8];
            OR8 combine(.A(lanes[0]),.B(lanes[1]),.C(lanes[2]),.D(lanes[3]),
                        .E(lanes[4]),.F(lanes[5]),.G(lanes[6]),.H(lanes[7]),.Y(value[half]));
        end
        AO22 store(.A(presented[lane]),.B(keep_sample),
                   .C(|value),.D(load_sample),.Y(next_sample[lane]));
    end

    // Prepare the increment in parallel with authorization. The same
    // two controls update the observed sample and its read position.
    wire [4:0] incremented = read_index+1'b1;
    wire [4:0] next_index;
    for (genvar b=0;b<5;b++)
        AO22 index_bit(.A(read_index[b]),.B(keep_sample),
                       .C(incremented[b]),.D(load_sample),.Y(next_index[b]));
    always @(posedge queue_clk) begin
        presented <= next_sample;
        read_index <= next_index;
        if (queue_reset) begin
            token_meta <= 0;
            token_sync <= 0;
        end else begin
            token_meta <= issued;
            token_sync <= token_meta;
        end
    end
endmodule
