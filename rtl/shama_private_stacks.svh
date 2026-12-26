// Compact generation unit. The public SoC interface remains unchanged.
// Keep the reference register-array version available for comparison.
`define SHAMA_PRIVATE_STACKS
`include "shama_native_cells.svh"
`include "shama_cpu.sv"
`include "shama_soc.sv"
`undef SHAMA_PRIVATE_STACKS

// Each instance is bound to a private physical 256 x 32 redstone bank.
// It has a continuously enabled read port and a level-sensitive write
// window. The ordinary program-visible RAM and cache never alias these bits.
`ifdef SYNTHESIS
(* blackbox *)
`endif
module shama_stack_bank(
    input wire [7:0] row_address,
    input wire [31:0] write_data,
    input wire write_commit,
    output wire [31:0] selected_word
);
`ifndef SYNTHESIS
    reg [31:0] words [0:255];
    always @* if (write_commit) words[row_address] = write_data;
    assign selected_word = words[row_address];
`endif
endmodule
