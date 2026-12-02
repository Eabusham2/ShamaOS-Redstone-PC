`include "shama_native_cells.svh"

// Each binary bit is the last stage of its own twisted ring.
// The 1-, 2-, 4- and 8-stage rings all count the same admitted raw edges.
module phase_digit (
    input wire clk, data_reset, gate_reset, advance,
    output wire [14:0] state,
    output wire [3:0] binary
);
    wire counted;
    CLOCK_GUARD gate(.A(clk), .B(!(advance || gate_reset)), .Y(counted));
    for (genvar b = 0; b < 4; b = b+1) begin : ring
        localparam integer LENGTH = 1 << b;
        localparam integer BASE = LENGTH-1;
        reg [LENGTH-1:0] phase = '0;
        wire [LENGTH-1:0] shifted;
        assign shifted[0] = !(phase[LENGTH-1] || data_reset);
        for (genvar i = 1; i < LENGTH; i = i+1) begin : shift
            WRITE_GUARD transfer(.A(phase[i-1]), .B(data_reset), .Y(shifted[i]));
        end
        always @(posedge counted) phase <= shifted;
        assign binary[b] = phase[LENGTH-1];
        assign state[BASE +: LENGTH] = phase;
    end
endmodule

// All three pulse inputs are routed from the same admitted upstream clock.
// Data, forecast, and outgoing qualification have separate sampled-reset routes.
module binary_carry_stage(
    input wire clk, forecast_clk, carry_clk, data_rst, forecast_rst, carry_rst,
    output wire [3:0] binary, output wire next_clk
);
    wire [14:0] phase_state;
    phase_digit storage(.clk, .data_reset(data_rst), .gate_reset(data_rst),
                       .advance(1'b1), .state(phase_state), .binary);
    wire fourteen, next_arm;
    WRITE_GUARD at_fourteen(.A(phase_state[13]), .B(phase_state[12]), .Y(fourteen));
    WRITE_GUARD cancel_forecast(.A(fourteen), .B(forecast_rst), .Y(next_arm));
    reg arm = 1'b0;
    always @(posedge forecast_clk) arm <= next_arm;
    CLOCK_GUARD next_digit(.A(carry_clk), .B(!(arm || carry_rst)), .Y(next_clk));
endmodule

// The physical counter replicates each admitted pulse and its sampled reset
// along separately timed data, predicate and carry-clock branches.
module shama_raw_counter(
    input wire clk, rst, request_ticket,
    output wire [63:0] value,
    output reg cleared_valid = 1'b0,
    output reg cleared_ticket = 1'b0
);
    // The physical implementation samples this receipt at its real reset
    // receiver and returns it only after every published counter bit settles.
    always @(posedge clk) begin
        cleared_valid <= rst;
        cleared_ticket <= request_ticket;
    end
    wire [16:0] admitted;
    assign admitted[0] = clk;
    for (genvar n = 0; n < 16; n=n+1) begin : digit
        binary_carry_stage stage(.clk(admitted[n]),
            .forecast_clk(admitted[n]), .carry_clk(admitted[n]),
            .data_rst(rst), .forecast_rst(rst), .carry_rst(rst),
            .binary(value[4*n+:4]), .next_clk(admitted[n+1]));
    end
endmodule
