`ifndef SHAMA_INPUT_CELLS_SVH
`define SHAMA_INPUT_CELLS_SVH

// Keep adjacent input lanes on the native two-tick multi-input OR
// templates. Each terminal is an isolated, positive-logic diode.
`ifdef SYNTHESIS
(* blackbox *)
`endif
module OR8(input wire A,B,C,D,E,F,G,H, output wire Y);
`ifndef SYNTHESIS
    assign Y=|{A,B,C,D,E,F,G,H};
`endif
endmodule

`ifdef SYNTHESIS
(* blackbox *)
`endif
module OR4(input wire A,B,C,D, output wire Y);
`ifndef SYNTHESIS
    assign Y=|{A,B,C,D};
`endif
endmodule

`endif
