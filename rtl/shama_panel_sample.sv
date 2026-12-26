`timescale 1ns/1ps
// Sample all 26 physical input lines on every edge of the original raw
// clock. There is no feedback from the slow queue into this first bank.
module shama_panel_sample(
    input wire clk,
    input wire [7:0] kb_rows, kb_cols,
    input wire [9:0] controller,
    output reg [25:0] sample
);
    always @(posedge clk) sample <= {controller, kb_cols, kb_rows};
endmodule

// Each channel is a set-dominant comparator loop in the physical bank.
// This pin model uses one nanosecond per redstone tick.
`ifdef SYNTHESIS
(* blackbox *)
`endif
module shama_input_latch_bank(
    input wire [25:0] sample,
    input wire rst,
    input wire [25:0] feedback,
    input wire feedback_reset,
    output wire [25:0] held,
    output wire held_reset
);
`ifndef SYNTHESIS
    reg [26:0] value=0;
    wire [26:0] incoming={rst,sample}, received={feedback_reset,feedback};
    for (genvar i=0; i<27; i=i+1) begin: latch
        always @* begin
            if (incoming[i]) value[i] <= 1;
            else if (received[i]) value[i] <= 0;
        end
    end
    assign #(2,6) held_reset=value[26];
    for (genvar j=0; j<26; j=j+1) assign #(2,6) held[j]=value[j];
`endif
endmodule
