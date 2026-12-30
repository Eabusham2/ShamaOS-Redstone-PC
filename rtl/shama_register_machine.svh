// Alternate physical implementation of the balanced schedule. Keep the
// register tap, three masked readers and local shift network as one unit.
`define SHAMA_CPU_REGISTER_LINKS
`include "shama_balanced_machine.svh"
`undef SHAMA_CPU_REGISTER_LINKS

// Yosys keeps the interface. The block emitter provides all 480 storage
// circuits, six fixed shifts, three read buses and the separate R0 contacts.
`ifdef SYNTHESIS
(* blackbox *)
`endif
module shama_register_bank(
    input wire clk,
    input wire [31:0] bypass_data, write_data, round_a, round_e, trap_data,
    input wire round_write, trap_write, bypass_a, bypass_b, bypass_d,
    input wire [15:1] keep, from_bus, select_a, select_b, select_d,
    output wire [31:0] read_a, read_b, read_d,
    output wire [511:0] debug_registers
);
`ifndef SYNTHESIS
    reg [31:0] word [1:15];
    assign debug_registers[31:0] = 0;
    for (genvar r=1; r<16; r++) begin : rows
        wire [31:0] special;
        if (r==1) assign special = round_a;
        else if (r==5) assign special = round_e;
        else if (r<=8) assign special = word[r-1];
        else if (r==15) assign special = trap_data;
        else assign special = 0;
        wire take_special = (r<=8 && round_write) || (r==15 && trap_write);
        always @(posedge clk)
            word[r] <= (word[r] & {32{keep[r]}}) | (write_data & {32{from_bus[r]}}) |
                       (special & {32{take_special}});
        assign debug_registers[r*32+:32] = word[r];
    end
    for (genvar b=0; b<32; b++) begin : buses
        wire [15:1] q;
        for (genvar r=1; r<16; r++) assign q[r] = word[r][b];
        assign read_a[b] = |(q & select_a) | (bypass_data[b] & bypass_a);
        assign read_b[b] = |(q & select_b) | (bypass_data[b] & bypass_b);
        assign read_d[b] = |(q & select_d) | (bypass_data[b] & bypass_d);
    end
`endif
endmodule
