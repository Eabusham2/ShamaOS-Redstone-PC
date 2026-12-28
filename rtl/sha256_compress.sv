`ifdef SYNTHESIS
`include "shama_native_cells.svh"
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

module sha256_datapath #(
    parameter CPU_STREAM = 0,
    parameter [255:0] INITIAL = 0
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
    assign debug_state = from_registers ? operands[319:64] : {a,b,c,d,e,f,g,h};
    wire [31:0] ra,rb,rc,rd,re,rf,rg,rh;
    assign {ra,rb,rc,rd,re,rf,rg,rh} = debug_state;

    wire [31:0] wt = schedule[511:480];
    wire [31:0] new_w, lookahead;
    logic [31:0] t1, t2;

    function automatic logic [31:0] rotr(input logic [31:0] x, input integer n);
        rotr = (x >> n) | (x << (32-n));
    endfunction

    function automatic logic [31:0] ch(input logic [31:0] x,y,z);
        ch = (x & y) | ((~x) & z);
    endfunction

    function automatic logic [31:0] maj(input logic [31:0] x,y,z);
        maj = (x & y) | ((x | y) & z);
    endfunction

    function automatic logic [31:0] bsig0(input logic [31:0] x);
        bsig0 = rotr(x,2) ^ rotr(x,13) ^ rotr(x,22);
    endfunction

    function automatic logic [31:0] bsig1(input logic [31:0] x);
        bsig1 = rotr(x,6) ^ rotr(x,11) ^ rotr(x,25);
    endfunction

    function automatic logic [31:0] ssig0(input logic [31:0] x);
        ssig0 = rotr(x,7) ^ rotr(x,18) ^ (x >> 3);
    endfunction

    function automatic logic [31:0] ssig1(input logic [31:0] x);
        ssig1 = rotr(x,17) ^ rotr(x,19) ^ (x >> 10);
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

    // While consuming W[t], append W[t+16]. The final sixteen rounds
    // only drain the valid prefix. All lanes reload on the next start.
    assign new_w = (ssig1(schedule[63:32]) + schedule[223:192])
                 + (ssig0(lookahead) + wt);

    always_comb begin
        t1 = rh + bsig1(re) + ch(re,rf,rg) +
             (from_registers ? operands[63:32] : round_k) +
             (from_registers ? operands[31:0] : wt);
        t2 = bsig0(ra) + maj(ra,rb,rc);
        next_a = t1 + t2;
        next_e = rd + t1;
    end

    // The CPU has no consumer of state_out while a request is active.
    // Its high four words first hold the input tail. Later they and
    // the low four words hold the running digest. The standalone window
    // still supports arbitrary blocks and a stable, public prior result.
    if (CPU_STREAM) begin : stream
        wire [2:0] index = rehash ? (start ? 3'd0 : round[2:0]+3'd1) : read_index;
        always_comb begin
            case (index)
                0: read_word = state_out[255:224];
                1: read_word = state_out[223:192];
                2: read_word = state_out[191:160];
                3: read_word = state_out[159:128];
                4: read_word = state_out[127:96];
                5: read_word = state_out[95:64];
                6: read_word = state_out[63:32];
                default: read_word = state_out[31:0];
            endcase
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
        always_ff @(posedge clk) begin
            if (!rst) begin
                if (busy || (take_word && !start))
                    schedule <= {lookahead, schedule[447:0], busy ? (drain ? suffix : new_w) : word_in};
                else if (start && rehash)
                    schedule[511:480] <= read_word;
            end
        end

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
        wire [31:0] upper = (chained ? state_out[159:128] : upper_iv) + next_a;
        wire [31:0] lower = (chained ? state_out[31:0] : lower_iv) + next_e;
        wire finish_pair = busy && (&round[5:2]);
        always_ff @(posedge clk) begin
            if (rst)
                state_out <= '0;
            else begin
                if (finish_pair || (busy && first_tail) || (take_tail && !busy && !start))
                    state_out[255:128] <= {finish_pair ? upper : word_in, state_out[255:160]};
                if (finish_pair)
                    state_out[127:0] <= {lower, state_out[127:32]};
            end
        end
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

    wire [255:0] initial_words = CPU_STREAM ? (chained ? state_out : INITIAL) : state_in;

    always_ff @(posedge clk) begin
        if (rst) begin
            busy <= 1'b0;
            done <= 1'b0;
            round <= 6'd0;
            a <= 0; b <= 0; c <= 0; d <= 0;
            e <= 0; f <= 0; g <= 0; h <= 0;
        end else begin
            done <= 1'b0;

            if (start && !busy) begin
                a <= initial_words[255:224];
                b <= initial_words[223:192];
                c <= initial_words[191:160];
                d <= initial_words[159:128];
                e <= initial_words[127:96];
                f <= initial_words[95:64];
                g <= initial_words[63:32];
                h <= initial_words[31:0];

                round <= 0;
                busy <= 1'b1;
            end else if (busy) begin
                h <= g;
                g <= f;
                f <= e;
                e <= next_e;
                d <= c;
                c <= b;
                b <= a;
                a <= next_a;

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
