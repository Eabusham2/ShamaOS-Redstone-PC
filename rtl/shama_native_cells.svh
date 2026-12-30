`ifndef SHAMA_NATIVE_CELLS_SVH
`define SHAMA_NATIVE_CELLS_SVH

// A real local repeater isolates a word-wide control from the next bank.
`ifdef SYNTHESIS
(* blackbox *)
`endif
module BUF(input wire A, output wire Y);
`ifndef SYNTHESIS
    assign Y = A;
`endif
endmodule

// Yosys retains this cell so the generator can use a passive subtract
// comparator for the final write gate. RTL simulation uses the same truth table.
`ifdef SYNTHESIS
(* blackbox *)
`endif
module WRITE_GUARD(input wire A, B, output wire Y);
`ifndef SYNTHESIS
    assign Y = A && !B;
`endif
endmodule

// A subtract comparator masks the incoming carry. Its two-tick
// path meets the independent generator before the output repeater.
`ifdef SYNTHESIS
(* blackbox *)
`endif
module CARRY_JOIN(input wire A, B, C, output wire Y);
`ifndef SYNTHESIS
    assign Y = (A & ~B) | C;
`endif
endmodule

// Combine a locally enabled bit with an existing product. The C path
// reaches the output bus on the same tick as A and B.
`ifdef SYNTHESIS
(* blackbox *)
`endif
module AO21(input wire A, B, C, output wire Y);
`ifndef SYNTHESIS
    assign Y = (A & B) | C;
`endif
endmodule

// A positive sum of two independent products. Both enables low gives
// zero, so the same gate handles a cleared lane without an extra mux.
`ifdef SYNTHESIS
(* blackbox *)
`endif
module AO22(input wire A, B, C, D, output wire Y);
`ifndef SYNTHESIS
    assign Y = (A & B) | (C & D);
`endif
endmodule

// Preserve the directional, unpowered join when ABC maps the surrounding logic.
`ifdef SYNTHESIS
(* blackbox *)
`endif
module CLOCK_OR(input wire A, B, output wire Y);
`ifndef SYNTHESIS
    assign Y = A | B;
`endif
endmodule

// The selector is transparent while its own physical pulse source is low.
// Once the high phase begins, changes arriving on the inhibit route must wait.
`ifdef SYNTHESIS
(* blackbox *)
`endif
module CLOCK_GUARD(input wire A, B, output wire Y);
`ifndef SYNTHESIS
    CLOCK_GUARD_ACK gate(.A(A), .B(B), .Y(Y), .Q());
`endif
endmodule

// Q is an isolated tap of the actual phase-held inhibit at the raw-clock
// selector. Reset stays high until that hardware has disabled raw pulses.
`ifdef SYNTHESIS
(* blackbox *)
`endif
module CLOCK_GUARD_ACK(input wire A, B, output wire Y, Q);
`ifndef SYNTHESIS
    reg inhibit = 1'b0;
    always @* if (!A) inhibit = B;
    assign Y = A && !inhibit;
    assign Q = inhibit;
`endif
endmodule

// A real bus-arbitration register returns the edge that reached its C pin.
// The physical Y contact is isolated by a repeater driven by that same dust.
`ifdef SYNTHESIS
(* blackbox *)
`endif
module DFF_CLOCK_RECEIPT(input wire C, D, output reg Q, output wire Y);
`ifndef SYNTHESIS
    always @(posedge C) Q <= D;
    assign Y = C;
`endif
endmodule

`endif
