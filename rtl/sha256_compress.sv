`ifdef SYNTHESIS
`include "shama_alu_slices.svh"
`endif

module sha256_compress (
    input  logic         clk,
    input  logic         rst,
    input  logic         start,
    input  logic [255:0] state_in,
    input  logic [511:0] block_in,
    output logic         busy,
    output logic         done,
    output logic [255:0] state_out,
    output logic [5:0]   debug_round,
    output logic [255:0] debug_state
);
    // The standalone interface permits both input buses to change while
    // busy. Only this interface needs a private copy of the initial state.
    logic [255:0] saved_state;
    always_ff @(posedge clk)
        if (!rst && start && !busy)
            saved_state <= state_in;

    sha256_window core(
        .clk(clk), .rst(rst), .start(start), .state_in(state_in), .seed(saved_state),
        .block_in(block_in), .preloaded(1'b0), .take_word(1'b0), .word_in(32'b0),
        .manual(1'b0), .operands(320'b0), .next_a(), .next_e(),
        .compare_word(), .busy(busy), .done(done), .state_out(state_out),
        .debug_round(debug_round), .debug_state(debug_state)
    );
endmodule

// The compressor discards the 33rd bit of every sum. Each local adder
// uses four carry-cancel bytes and leaves its Boolean ports unconnected.
// The independent parallel loader remains the arithmetic reference.
module sha256_lane_sum #(parameter LOCAL_LANES = 0) (
    input wire [31:0] x, y,
    output wire [31:0] result
);
`ifdef SYNTHESIS
    if (LOCAL_LANES) begin : slices
        wire [32:0] z;
        shama_alu_slices #(.SUM_ONLY(1)) add(
            .left(x), .right(y), .cin(1'b0), .sum(z),
            .bit_and(), .bit_or(), .bit_xor());
        assign result = z[31:0];
    end else
`endif
        assign result = x + y;
endmodule

// The CPU can load sixteen words directly into this same shift register.
// The caller holds seed stable until the final addition on round 63.
module sha256_window (
    input  logic         clk, rst, start,
    input  logic [255:0] state_in, seed,
    input  logic [511:0] block_in,
    input  logic         preloaded, take_word,
    input  logic [31:0]  word_in,
    input  logic         manual,
    input  logic [319:0] operands,
    output logic [31:0]  next_a, next_e,
    output logic [31:0]  compare_word,
    output logic         busy, done,
    output logic [255:0] state_out,
    output logic [5:0]   debug_round,
    output logic [255:0] debug_state
);

    sha256_datapath engine (
        .clk(clk), .rst(rst), .start(start), .state_in(state_in), .seed(seed), .block_in(block_in),
        .preloaded(preloaded), .take_word(take_word), .word_in(word_in),
        .manual(manual), .operands(operands), .next_a(next_a), .next_e(next_e),
        .compare_word(compare_word), .busy(busy), .done(done), .state_out(state_out),
        .debug_round(debug_round), .debug_state(debug_state),
        .take_tail(1'b0), .first_block(1'b0), .chained(1'b0), .rehash(1'b0),
        .long_message(1'b0), .read_index(3'b0), .read_word()
    );
endmodule

// The registered state and the manual operands use the same eight
// word selectors. Each select repeater drives only its local word.
module sha256_source_word #(parameter LOCAL_PORTS = 0) (
    input wire manual,
    input wire [31:0] registers, stored,
    output wire [31:0] selected
);
`ifdef SYNTHESIS
    wire take_register;
    BUF source(.A(manual),.Y(take_register));
    if (LOCAL_PORTS) begin : paired
        wire take_stored;
        BUF local_source(.A(!manual),.Y(take_stored));
        for (genvar b=0;b<32;b++) begin : bits
            AO22 join_word(.A(registers[b]),.B(take_register),
                           .C(stored[b]),.D(take_stored),.Y(selected[b]));
        end
    end else assign selected = take_register ? registers : stored;
`else
    assign selected = manual ? registers : stored;
`endif
endmodule

module sha256_datapath #(
    parameter CPU_STREAM = 0,
    parameter [255:0] INITIAL = 0,
    parameter LOCAL_LANES = 0,
    parameter LOCAL_PORTS = 0
) (
    input logic take_tail, first_block, chained, rehash, long_message,
    input logic [2:0] read_index,
    output logic [31:0] read_word,
    input  logic         clk, rst, start,
    input  logic [255:0] state_in, seed,
    input  logic [511:0] block_in,
    input  logic         preloaded, take_word,
    input  logic [31:0]  word_in,
    input  logic         manual,
    input  logic [319:0] operands,
    output logic [31:0]  next_a, next_e,
    output logic [31:0]  compare_word,
    output logic         busy, done,
    output logic [255:0] state_out,
    output logic [5:0]   debug_round,
    output logic [255:0] debug_state
);

    // A moving window presents the same four fixed word lanes each edge.
    // Load it once per block. No round-indexed read or write network.
    logic [511:0] schedule;
    logic [31:0] a,b,c,d,e,f,g,h;
    wire [31:0] h0,h1,h2,h3,h4,h5,h6,h7;
    assign {h0,h1,h2,h3,h4,h5,h6,h7} = seed;
    assign compare_word = schedule[255:224];
    logic [5:0] round;
    assign debug_round = round;
    // The single-round CPU instruction uses the same round logic while
    // the block engine is idle. Its eight operands are also the CPU's
    // idle debug state. Busy rounds always read the private state.
    wire from_registers = manual && !busy;
    if (CPU_STREAM) begin : register_lanes
        wire [255:0] local_state = {a,b,c,d,e,f,g,h};
        for (genvar w=0; w<8; w=w+1) begin : word
            sha256_source_word #(.LOCAL_PORTS(LOCAL_PORTS)) select_word(
                .manual(from_registers), .registers(operands[64+32*w+:32]),
                .stored(local_state[32*w+:32]), .selected(debug_state[32*w+:32]));
        end
    end else assign debug_state = from_registers ? operands[319:64] : {a,b,c,d,e,f,g,h};
    wire [31:0] ra,rb,rc,rd,re,rf,rg,rh;
    assign {ra,rb,rc,rd,re,rf,rg,rh} = debug_state;

    wire [31:0] wt = schedule[511:480];
    wire [31:0] new_w, lookahead, upper_seed;

    function automatic logic [31:0] ch(input logic [31:0] x,y,z);
        ch = (x & y) | ((~x) & z);
    endfunction

    function automatic logic [31:0] maj(input logic [31:0] x,y,z);
        maj = (x & y) | ((x | y) & z);
    endfunction

    // Fixed connections from three source lanes to each parity bit.
    // Rotations wrap at bit 31. Logical shifts tie the high lanes low.
    function automatic logic [31:0] bsig0(input logic [31:0] x);
        bsig0 = {x[1:0],x[31:2]} ^ {x[12:0],x[31:13]} ^ {x[21:0],x[31:22]};
    endfunction

    function automatic logic [31:0] bsig1(input logic [31:0] x);
        bsig1 = {x[5:0],x[31:6]} ^ {x[10:0],x[31:11]} ^ {x[24:0],x[31:25]};
    endfunction

    function automatic logic [31:0] ssig0(input logic [31:0] x);
        ssig0 = {x[6:0],x[31:7]} ^ {x[17:0],x[31:18]} ^ {3'b0,x[31:3]};
    endfunction

    function automatic logic [31:0] ssig1(input logic [31:0] x);
        ssig1 = {x[16:0],x[31:17]} ^ {x[18:0],x[31:19]} ^ {10'b0,x[31:10]};
    endfunction

    function automatic logic [31:0] kval(input logic [5:0] i);
        case (i)
             0:kval=32'h428a2f98;  1:kval=32'h71374491;  2:kval=32'hb5c0fbcf;  3:kval=32'he9b5dba5;
             4:kval=32'h3956c25b;  5:kval=32'h59f111f1;  6:kval=32'h923f82a4;  7:kval=32'hab1c5ed5;
             8:kval=32'hd807aa98;  9:kval=32'h12835b01; 10:kval=32'h243185be; 11:kval=32'h550c7dc3;
            12:kval=32'h72be5d74; 13:kval=32'h80deb1fe; 14:kval=32'h9bdc06a7; 15:kval=32'hc19bf174;
            16:kval=32'he49b69c1; 17:kval=32'hefbe4786; 18:kval=32'h0fc19dc6; 19:kval=32'h240ca1cc;
            20:kval=32'h2de92c6f; 21:kval=32'h4a7484aa; 22:kval=32'h5cb0a9dc; 23:kval=32'h76f988da;
            24:kval=32'h983e5152; 25:kval=32'ha831c66d; 26:kval=32'hb00327c8; 27:kval=32'hbf597fc7;
            28:kval=32'hc6e00bf3; 29:kval=32'hd5a79147; 30:kval=32'h06ca6351; 31:kval=32'h14292967;
            32:kval=32'h27b70a85; 33:kval=32'h2e1b2138; 34:kval=32'h4d2c6dfc; 35:kval=32'h53380d13;
            36:kval=32'h650a7354; 37:kval=32'h766a0abb; 38:kval=32'h81c2c92e; 39:kval=32'h92722c85;
            40:kval=32'ha2bfe8a1; 41:kval=32'ha81a664b; 42:kval=32'hc24b8b70; 43:kval=32'hc76c51a3;
            44:kval=32'hd192e819; 45:kval=32'hd6990624; 46:kval=32'hf40e3585; 47:kval=32'h106aa070;
            48:kval=32'h19a4c116; 49:kval=32'h1e376c08; 50:kval=32'h2748774c; 51:kval=32'h34b0bcb5;
            52:kval=32'h391c0cb3; 53:kval=32'h4ed8aa4a; 54:kval=32'h5b9cca4f; 55:kval=32'h682e6ff3;
            56:kval=32'h748f82ee; 57:kval=32'h78a5636f; 58:kval=32'h84c87814; 59:kval=32'h8cc70208;
            60:kval=32'h90befffa; 61:kval=32'ha4506ceb; 62:kval=32'hbef9a3f7; default:kval=32'hc67178f2;
        endcase
    endfunction

    // The 64 constant words form an 8 by 8 ROM. Decode the two halves
    // once and keep the local selects beside each output lane. The
    // standalone compressor keeps its original case lookup.
    wire [31:0] round_k;
    if (CPU_STREAM) begin : round_constants
        wire [7:0] col, bank;
        wire [255:0] masks;
        for (genvar j=0; j<8; j=j+1) assign col[j] = round[2:0]==j;
        for (genvar i=0; i<8; i=i+1) begin : lines
            assign bank[i] = round[5:3]==i;
            wire [255:0] selected;
            for (genvar j=0; j<8; j=j+1) begin : constants
                localparam [31:0] VALUE = kval(i*8+j);
                for (genvar b=0; b<32; b=b+1)
                    assign selected[b*8+j] = VALUE[b] && col[j];
            end
            for (genvar b=0; b<32; b=b+1)
                assign masks[b*8+i] = |selected[b*8 +: 8];
        end
        for (genvar b=0; b<32; b=b+1) begin : lane
            wire [3:0] terms;
            for (genvar i=0; i<8; i=i+2) begin : select_two
`ifdef SYNTHESIS
                AO22 select_bank(.A(masks[b*8+i]), .B(bank[i]),
                                 .C(masks[b*8+i+1]), .D(bank[i+1]), .Y(terms[i/2]));
`else
                assign terms[i/2] = (masks[b*8+i] & bank[i]) | (masks[b*8+i+1] & bank[i+1]);
`endif
            end
            assign round_k[b] = |terms;
        end
    end else begin : standalone_constants
        assign round_k = kval(round);
    end

    // A 3:2 compressor sends its sum straight ahead and its carry only
    // to the next lane. When x and y agree that bit is the carry. When
    // they differ z is the carry. The word addition wraps modulo 2^32.
    function automatic [63:0] carry_pair(input logic [31:0] x, y, z);
        logic [31:0] parity;
        logic [30:0] carry;
        begin
            parity = x ^ y;
`ifdef SYNTHESIS
            for (integer i=0; i<31; i=i+1)
                carry[i] = parity[i] ? z[i] : x[i];
`else
            // Simulate all 31 selectors together. The last term also
            // preserves a shared high input when the select is unknown.
            carry = (parity[30:0] & z[30:0]) | (~parity[30:0] & x[30:0])
                  | (x[30:0] & z[30:0]);
`endif
            carry_pair = {carry,1'b0,parity ^ z};
        end
    endfunction

    // While consuming W[t], append W[t+16]. The final sixteen rounds
    // only drain the valid prefix. All lanes reload on the next start.
    if (CPU_STREAM) begin : carry_save
        // The schedule and round logic run independently. Each schedule
        // word needs just one final carry-propagating adder.
        wire [31:0] w_sum, w_carry, w_last, w_shift;
        assign {w_carry,w_sum} = carry_pair(wt,schedule[223:192],ssig1(schedule[63:32]));
        assign {w_shift,w_last} = carry_pair(w_sum,w_carry,ssig0(lookahead));
        // W[63] enters the window on round 47. Rounds 48..63 append
        // padding instead, so the last four rounds can reuse this adder
        // for the upper feed-forward words while the lower half runs
        // in parallel. No message word or active round is serialized.
        wire retiring = LOCAL_LANES && (&round[5:2]);
        sha256_lane_sum #(.LOCAL_LANES(LOCAL_LANES)) schedule_sum(
            .x(retiring ? upper_seed : w_shift), .y(retiring ? next_a : w_last),
            .result(new_w));

        // The manual instruction and streaming rounds use the same tree.
        // Keep the common T1 in two words until it branches. Both final
        // additions run simultaneously with no new state or stalls.
        wire use_k, use_w;
`ifdef SYNTHESIS
        if (LOCAL_PORTS) begin : controls
            BUF select_constant(.A(from_registers),.Y(use_k));
            BUF select_message(.A(from_registers),.Y(use_w));
        end else begin : common
`endif
            assign use_k = from_registers;
            assign use_w = from_registers;
`ifdef SYNTHESIS
        end
`endif
        wire [31:0] k_word = use_k ? operands[63:32] : round_k;
        wire [31:0] w_word = use_w ? operands[31:0] : wt;
        wire [31:0] choose = ch(re,rf,rg);
        wire [31:0] upper_sum;
        sha256_lane_sum #(.LOCAL_LANES(LOCAL_LANES)) majority_sum(
            .x(bsig0(ra)), .y(maj(ra,rb,rc)), .result(upper_sum));
        wire [31:0] sigma_e = bsig1(re);
        wire [31:0] s0,c0,s1,c1,s2,c2;
        if (LOCAL_LANES) begin : late_constant
            // Feed the two outputs of each compressor straight to the
            // next one. The fixed taps and ROM run in parallel. The ROM
            // output enters last so it crosses just one compressor.
            assign {c0,s0} = carry_pair(w_word,rh,choose);
            assign {c1,s1} = carry_pair(s0,c0,sigma_e);
            assign {c2,s2} = carry_pair(s1,c1,k_word);
        end else begin : original_order
            assign {c0,s0} = carry_pair(k_word,choose,w_word);
            assign {c1,s1} = carry_pair(s0,rh,sigma_e);
            assign {c2,s2} = carry_pair(s1,c1,c0);
        end

        wire [31:0] sum_a, carry_a, sum_e, carry_e;
        assign {carry_a,sum_a} = carry_pair(s2,c2,upper_sum);
        assign {carry_e,sum_e} = carry_pair(s2,c2,rd);
        sha256_lane_sum #(.LOCAL_LANES(LOCAL_LANES)) add_a(
            .x(sum_a), .y(carry_a), .result(next_a));
        sha256_lane_sum #(.LOCAL_LANES(LOCAL_LANES)) add_e(
            .x(sum_e), .y(carry_e), .result(next_e));
    end else begin : parallel_round
        // Preserve the parallel loader's independent specification.
        wire [31:0] t1 = rh + bsig1(re) + ch(re,rf,rg)
                       + (from_registers ? operands[63:32] : round_k)
                       + (from_registers ? operands[31:0] : wt);
        wire [31:0] t2 = bsig0(ra) + maj(ra,rb,rc);
        assign next_a = t1 + t2;
        assign next_e = rd + t1;
        assign new_w = (ssig1(schedule[63:32]) + schedule[223:192])
                     + (ssig0(lookahead) + wt);
    end

    // The CPU has no consumer of state_out while a request is active.
    // Its high four words first hold the input tail. Later they and
    // the low four words hold the running digest. The standalone window
    // still supports arbitrary blocks and a stable, public prior result.
    if (CPU_STREAM) begin : stream
        wire [2:0] index = rehash ? (start ? 3'd0 : round[2:0]+3'd1) : read_index;
        // Decode once per word and join adjacent lanes locally. The same
        // read path serves the bus and the digest reload.
        wire [7:0] enable_word;
        for (genvar word=0; word<8; word=word+1)
            assign enable_word[word] = index == 7-word;
        for (genvar bit_no=0; bit_no<32; bit_no=bit_no+1) begin : result_bit
            wire [3:0] pair;
            for (genvar row=0; row<8; row=row+2) begin : read_pair
`ifdef SYNTHESIS
                AO22 select_word(.A(state_out[32*row+bit_no]), .B(enable_word[row]),
                                 .C(state_out[32*row+32+bit_no]), .D(enable_word[row+1]),
                                 .Y(pair[row/2]));
`else
                assign pair[row/2] = (state_out[32*row+bit_no] && enable_word[row]) ||
                                     (state_out[32*row+32+bit_no] && enable_word[row+1]);
`endif
            end
            assign read_word[bit_no] = |pair;
        end

        // At t=48 all 64 words for this block have been generated.
        // Supply the next block's padding in the vacated schedule tail.
        // When hashing a digest, only W[8..15] can be prepared in advance.
        // The common read port feeds W[0] at start, then W[t+1] on t=0..6.
        wire drain = round[5:4]==2'b11;
        wire first_tail = first_block && round[5:2]==4'b1100 && long_message;
        wire second_word = rehash && round < 6'd7;
        assign lookahead = second_word ? read_word : schedule[479:448];
        logic [31:0] suffix;
        always_comb begin
            suffix = 0;
            if (first_tail)
                suffix = state_out[159:128];
            else if (round[3:0]==4'd15)
                suffix = first_block ? (long_message ? 32'd640 : 32'd512) : 32'd256;
            else if (round[3:0]==(first_block ? (long_message ? 4'd4 : 4'd0) : 4'd8))
                suffix = 32'h8000_0000;
        end
        // Each bank of 32 registers has a single local enable driver.
        // The top word also accepts the first digest word at start.
        wire advance_schedule = !rst && (busy || (take_word && !start));
        wire [479:0] next_window = {schedule[447:0], busy ? (drain ? suffix : new_w) : word_in};
        for (genvar w=0; w<15; w=w+1) begin : schedule_word
`ifdef SYNTHESIS
            wire advance;
            BUF load_enable(.A(advance_schedule), .Y(advance));
`else
            wire advance = advance_schedule;
`endif
            always_ff @(posedge clk)
                if (advance) schedule[32*w +: 32] <= next_window[32*w +: 32];
        end
        always_ff @(posedge clk)
            if (advance_schedule) schedule[511:480] <= lookahead;
            else if (!rst && start && rehash) schedule[511:480] <= read_word;

        // Each new a becomes b, c and d on the next three edges. The
        // same applies to e and f,g,h. Retire (d,h), (c,g), (b,f), (a,e)
        // in that order on t=60..63, consuming each seed pair just
        // before those two slots are overwritten. No extra cycles.
        logic [31:0] upper_iv, lower_iv;
        always_comb begin
            case (round[1:0])
                0: {upper_iv,lower_iv} = {INITIAL[159:128],INITIAL[31:0]};
                1: {upper_iv,lower_iv} = {INITIAL[191:160],INITIAL[63:32]};
                2: {upper_iv,lower_iv} = {INITIAL[223:192],INITIAL[95:64]};
                3: {upper_iv,lower_iv} = {INITIAL[255:224],INITIAL[127:96]};
            endcase
        end
        wire use_upper, use_lower;
`ifdef SYNTHESIS
        if (LOCAL_PORTS) begin : controls
            BUF select_upper(.A(chained),.Y(use_upper));
            BUF select_lower(.A(chained),.Y(use_lower));
        end else begin : common
`endif
            assign use_upper = chained;
            assign use_lower = chained;
`ifdef SYNTHESIS
        end
`endif
        assign upper_seed = use_upper ? state_out[159:128] : upper_iv;
        wire [31:0] upper = LOCAL_LANES ? new_w : upper_seed + next_a;
        wire [31:0] lower;
        sha256_lane_sum #(.LOCAL_LANES(LOCAL_LANES)) lower_sum(
            .x(use_lower ? state_out[31:0] : lower_iv), .y(next_e), .result(lower));
        wire finish_pair = busy && (&round[5:2]);
        wire advance_upper = finish_pair || (busy && first_tail) || (take_tail && !busy && !start);
        wire [255:0] advance_value = {finish_pair ? upper : word_in, state_out[255:160],
                                     lower, state_out[127:32]};
        wire [255:0] retained;
        for (genvar row=0; row<8; row=row+1) begin : result_word
            wire advance = (row>=4) ? advance_upper : finish_pair;
`ifdef SYNTHESIS
            wire hold_row, new_row;
            BUF hold_enable(.A(!rst && !advance), .Y(hold_row));
            BUF load_enable(.A(!rst && advance), .Y(new_row));
            for (genvar j=32*row; j<32*(row+1); j=j+1) begin : data
                AO22 move_bit(.A(state_out[j]), .B(hold_row), .C(advance_value[j]),
                              .D(new_row), .Y(retained[j]));
            end
`else
            assign retained[32*row +: 32] = rst ? 0 :
                (advance ? advance_value[32*row +: 32] : state_out[32*row +: 32]);
`endif
        end
        always_ff @(posedge clk) state_out <= retained;
    end else begin : general_block
        assign read_word = 0;
        assign lookahead = schedule[479:448];
        always_ff @(posedge clk) begin
            if (!rst) begin
                if (busy || (take_word && !start))
                    schedule <= {schedule[479:0], busy ? new_w : word_in};
                else if (start && !preloaded)
                    schedule <= block_in;
            end
        end
        always_ff @(posedge clk) begin
            if (rst) state_out <= '0;
            else if (busy && round==63)
                state_out <= {h0+next_a, h1+a, h2+b, h3+c, h4+next_e, h5+e, h6+f, h7+g};
        end
    end

    wire [255:0] shifted = {next_a,a,b,c,next_e,e,f,g};
    // Keep the round-state wiring local. Start, hold and run are mutually
    // exclusive. On reset all sources are off, including the IV constants.
    if (CPU_STREAM) begin : state_words
        wire [255:0] current = {a,b,c,d,e,f,g,h};
        wire [255:0] updated;
        for (genvar w=0; w<8; w=w+1) begin : word
`ifdef SYNTHESIS
            wire retain, step_word, use_seed, use_iv;
            BUF keep_enable(.A(!rst && !busy && !start), .Y(retain));
            BUF step_enable(.A(!rst && busy), .Y(step_word));
            BUF seed_enable(.A(!rst && start && !busy && chained), .Y(use_seed));
            BUF iv_enable(.A(!rst && start && !busy && !chained), .Y(use_iv));
            for (genvar j=32*w; j<32*(w+1); j=j+1) begin : data
                // Start, chain, step and hold are one-hot. A zero IV bit
                // needs only two gates. For a one, put the IV on the hold
                // path so the two products reach the join together.
                if (INITIAL[j]) begin : set_bit
                    wire prior, next_bit;
                    AO21 keep_or_set(.A(current[j]), .B(retain), .C(use_iv), .Y(prior));
                    AO22 step_or_seed(.A(shifted[j]), .B(step_word),
                                      .C(state_out[j]), .D(use_seed), .Y(next_bit));
                    assign updated[j] = prior | next_bit;
                end else begin : clear_bit
                    wire moved;
                    AO22 keep_or_step(.A(current[j]), .B(retain),
                                      .C(shifted[j]), .D(step_word), .Y(moved));
                    AO21 apply_seed(.A(state_out[j]), .B(use_seed), .C(moved), .Y(updated[j]));
                end
            end
`else
            assign updated[32*w +: 32] = rst ? 0 :
                busy ? shifted[32*w +: 32] : !start ? current[32*w +: 32] :
                chained ? state_out[32*w +: 32] : INITIAL[32*w +: 32];
`endif
        end
        always_ff @(posedge clk) {a,b,c,d,e,f,g,h} <= updated;
    end else begin : parallel_state
        always_ff @(posedge clk)
            if (rst) {a,b,c,d,e,f,g,h} <= '0;
            else if (busy) {a,b,c,d,e,f,g,h} <= shifted;
            else if (start) {a,b,c,d,e,f,g,h} <= state_in;
    end

    always_ff @(posedge clk) begin
        if (rst) begin
            busy <= 1'b0;
            done <= 1'b0;
            round <= 6'd0;
        end else begin
            done <= 1'b0;
            if (start && !busy) begin
                round <= 0;
                busy <= 1'b1;
            end else if (busy) begin
                if (round == 63) begin
                    busy <= 1'b0;
                    done <= 1'b1;
                end else begin
                    round <= round + 1'b1;
                end
            end
        end
    end
endmodule
