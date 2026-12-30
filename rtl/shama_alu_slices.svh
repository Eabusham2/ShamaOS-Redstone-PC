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

module shama_alu_byte(
    input  wire [7:0] a, b,
    input  wire cin,
    output wire [7:0] sum, bit_and, bit_or, bit_xor,
    output wire generated, cancel
);
    // The Boolean outputs are also the adder's generate, non-cancel
    // and parity terms. Derive parity by suppressing the 11 case.
    assign bit_and = a & b;
    assign bit_or = a | b;
    wire [7:0] carry;
    wire [3:0] pair_g, pair_k;
    wire [1:0] quad_g, quad_k;
    assign carry[0] = cin;

    // Start from the even lanes. Odd carries use one positive gate.
    // Pair, quartet and byte summaries do not depend on cin.
    for (genvar n=0;n<8;n++) begin : bits
        WRITE_GUARD exclusive(.A(bit_or[n]),.B(bit_and[n]),.Y(bit_xor[n]));
        assign sum[n] = bit_xor[n] ^ carry[n];
        if ((n&1)==0)
            AO21 odd(.A(carry[n]),.B(bit_or[n]),.C(bit_and[n]),.Y(carry[n+1]));
    end
    for (genvar p=0;p<4;p++) begin : pairs
        AO21 make_pair(.A(bit_and[2*p]),.B(bit_or[2*p+1]),
                       .C(bit_and[2*p+1]),.Y(pair_g[p]));
        assign pair_k[p] = !(&bit_or[2*p+:2]);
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

module shama_alu_slices(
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
        shama_alu_byte section(left[8*n+:8],right[8*n+:8],carry[n],sum[8*n+:8],
            bit_and[8*n+:8],bit_or[8*n+:8],bit_xor[8*n+:8],generated[n],cancelled[n]);
        shama_carry_join link(generated[n],cancelled[n],carry[n],carry[n+1]);
    end
    assign sum[32] = carry[4];
endmodule
`endif
