`include "shama_native_cells.svh"

// The physical clock/reset island publishes the selected next issue ticket.
// The returned ticket is sampled at the actual remote bus-owner clock receiver.
module shama_clock_control #(
    parameter integer CORE_DIV_BIT = 17
)(
    input wire clk, power_switch, reset_button, pause_switch, step_button,
    input wire shutdown_ready, step_delivered_ticket,
    output wire clock_hold, core_clk, rst, step_issue_ticket,
    output wire [63:0] time_counter
);
    wire startup_rst, counter_reset, reset_request, qualified_reset, counter_rst;
    wire reset_phase, counter_reset_phase, core_gate, counter_ticket, counter_valid, returned_ticket;
    (* keep *) wire counter_released;
    wire [CORE_DIV_BIT:0] core_div_counter;

    // The console's physical Reset input is extended locally through the
    // measured startup receipt path before this phase-held receiver.
    CLOCK_GUARD_ACK reset_qualifier(
        .A(clk), .B(reset_button), .Y(reset_phase), .Q(qualified_reset)
    );
    // Assertion takes the direct input path. Only startup's synchronous
    // request receiver waits for the raw clock's safe input phase.
    CLOCK_OR reset_request_join(
        .A(startup_rst), .B(reset_button), .Y(reset_request)
    );
    CLOCK_OR reset_hold_join(
        .A(reset_request), .B(counter_reset), .Y(rst)
    );
    // Qualify the counter's reset at its own raw-clock receiver. Global
    // reset assertion still takes the direct path above.
    CLOCK_GUARD_ACK counter_reset_qualifier(
        .A(clk), .B(rst), .Y(counter_reset_phase), .Q(counter_rst)
    );

    shama_raw_counter u_raw_counter(
        .clk, .rst(counter_rst), .request_ticket(counter_ticket), .value(time_counter),
        .cleared_valid(counter_valid), .cleared_ticket(returned_ticket)
    );
    generate if (CORE_DIV_BIT < 64) begin : native_divider
        assign core_div_counter = time_counter[CORE_DIV_BIT:0];
    end else begin : extended_divider
        logic [CORE_DIV_BIT-64:0] upper = '0;
        always_ff @(posedge clk)
            if (rst) upper <= '0;
            else if (&time_counter) upper <= upper + 1'b1;
        assign core_div_counter = {upper,time_counter};
    end endgenerate

    shama_startup_control u_startup(
        .clk, .power_switch, .reset_button(qualified_reset), .shutdown_ready,
        .divider_high(core_div_counter[CORE_DIV_BIT]), .core_gate,
        .clock_hold, .core_clk, .rst(startup_rst)
    );
    shama_counter_release u_counter_release(
        .raw(clk), .local_reset(reset_request), .cleared_valid(counter_valid),
        .cleared_ticket(returned_ticket), .reset(counter_reset),
        .request_ticket(counter_ticket), .released(counter_released)
    );
    shama_step_control u_step(
        .step_button, .divider_high(core_div_counter[CORE_DIV_BIT]),
        .core_clk_issued(core_clk), .delivered_ticket(step_delivered_ticket),
        .issue_ticket(step_issue_ticket), .pause_switch, .power_switch, .rst, .core_gate
    );
endmodule
