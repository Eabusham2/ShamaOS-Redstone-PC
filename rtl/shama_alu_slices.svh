`ifndef SHAMA_ALU_SLICES_SVH
`define SHAMA_ALU_SLICES_SVH
`include "shama_native_cells.svh"

// A group passes its incoming carry unless a lane cancels it. Generation
// within the group is independent. A zero pair below a later generator
// must stop the incoming carry without clearing that later generator.
module shama_carry_join(
    input  wire generated, cancel, incoming,
    output wire outgoing
);
    CARRY_JOIN merge(.A(incoming),.B(cancel),.C(generated),.Y(outgoing));
endmodule

module shama_alu_byte #(parameter SUM_ONLY = 0) (
    input  wire [7:0] a, b,
    input  wire cin,
    output wire [7:0] sum, bit_and, bit_or, bit_xor,
    output wire generated, cancel
);
    // The integer ALU already needs the Boolean products. A dedicated
    // sum lane needs only a parity tap and its even lane's generate bit.
    assign bit_and = a & b;
    assign bit_or = a | b;
    wire [7:0] carry;
    wire [3:0] pair_g, pair_k;
    wire [1:0] quad_g, quad_k;
    assign carry[0] = cin;

    // If both inputs agree, that bit replaces the incoming carry.
    // A differing pair of inputs passes the carry unchanged.
    for (genvar n=0;n<8;n++) begin : bits
        if (SUM_ONLY) begin : parity
            assign bit_xor[n] = a[n] ^ b[n];
            if ((n&1)==0)
                assign carry[n+1] = bit_xor[n] ? carry[n] : a[n];
        end else begin : boolean
            WRITE_GUARD exclusive(.A(bit_or[n]),.B(bit_and[n]),.Y(bit_xor[n]));
            if ((n&1)==0)
                AO21 odd(.A(carry[n]),.B(bit_or[n]),.C(bit_and[n]),.Y(carry[n+1]));
        end
        assign sum[n] = bit_xor[n] ^ carry[n];
    end
    for (genvar p=0;p<4;p++) begin : pairs
        if (SUM_ONLY)
            assign pair_g[p] = bit_xor[2*p+1] ? bit_and[2*p] : a[2*p+1];
        else
            AO21 make_pair(.A(bit_and[2*p]),.B(bit_or[2*p+1]),
                           .C(bit_and[2*p+1]),.Y(pair_g[p]));
        // A generated carry wins even when this group cancels its input.
        assign pair_k[p] = !(&bit_xor[2*p+:2]);
        if ((p&1)==0)
            shama_carry_join even(pair_g[p],pair_k[p],carry[2*p],carry[2*p+2]);
    end
    for (genvar q=0;q<2;q++) begin : quads
        shama_carry_join make_quad(pair_g[2*q+1],pair_k[2*q+1],pair_g[2*q],quad_g[q]);
        assign quad_k[q] = |pair_k[2*q+:2];
    end
    shama_carry_join middle(quad_g[0],quad_k[0],cin,carry[4]);
    shama_carry_join make_byte(quad_g[1],quad_k[1],quad_g[0],generated);
    assign cancel = |quad_k;
endmodule

module shama_alu_slices #(parameter SUM_ONLY = 0) (
    input  wire [31:0] left, right,
    input  wire cin,
    output wire [32:0] sum,
    output wire [31:0] bit_and, bit_or, bit_xor
);
    // The only carry crossing a byte boundary feeds its next neighbor.
    // Byte summaries settle concurrently with the first local sum.
    wire [3:0] generated, cancelled;
    wire [4:0] carry;
    assign carry[0] = cin;
    for (genvar n=0;n<4;n++) begin : bytes
        shama_alu_byte #(.SUM_ONLY(SUM_ONLY)) section(left[8*n+:8],right[8*n+:8],carry[n],sum[8*n+:8],
            bit_and[8*n+:8],bit_or[8*n+:8],bit_xor[8*n+:8],generated[n],cancelled[n]);
        shama_carry_join link(generated[n],cancelled[n],carry[n],carry[n+1]);
    end
    assign sum[32] = carry[4];
endmodule
`endif
