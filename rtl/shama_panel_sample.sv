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

// The physical binding uses tapped pulse lines. The isolated functional
// model uses one testbench time unit per redstone tick.
`ifdef SYNTHESIS
(* blackbox *)
`endif
module shama_input_pulse_bank(
    input wire [25:0] sample,
    input wire rst,
    output wire [25:0] held,
    output wire held_reset
);
`ifndef SYNTHESIS
    parameter integer SAMPLE_PERIOD = 140;
    for (genvar i=0; i<26; i=i+1) begin: pulse
        assign #(2,SAMPLE_PERIOD+96) held[i] = sample[i];
    end
    assign #(2,2*SAMPLE_PERIOD+96) held_reset = rst;
`endif
endmodule
