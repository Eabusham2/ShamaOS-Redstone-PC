// Run the actual 64-bit raw counter at the production divider with the
// bus-owner receipt loop. There is no accelerated clock or forced state.
`timescale 1ns/1ps
module compact_clock;
    localparam integer HALF = 131072;
    logic clk = 0, power_switch = 0, reset_button = 0, pause_switch = 0, step_button = 0;
    logic shutdown_ready = 0, step_delivered_ticket = 0;
    wire clock_hold, core_clk, rst, step_issue_ticket, received, owner;
    wire [63:0] time_counter;
    integer edges = 0, raw_edges = 0;

    wire turbo_switch=1;
    wire fast_tap=time_counter[17], phase_tap=time_counter[18];
    shama_clock_control dut(.*);
    DFF_CLOCK_RECEIPT bus_owner_receipt(.C(core_clk), .D(1'b0), .Q(owner), .Y(received));
    always @(posedge received) step_delivered_ticket <= step_issue_ticket;
    always @(posedge core_clk) begin
        if (rst === 1'b0) begin
            edges = edges + 1;
            #1;
            if (time_counter[17:0] !== HALF[17:0]) $fatal(1, "off-phase core edge at %d",time_counter);
        end
    end

    task automatic pulse;
        begin
            #5 clk = 1;
            #5 clk = 0;
            #5 raw_edges = raw_edges + 1;
        end
    endtask

    task automatic boot;
        integer i;
        begin
            power_switch = 1;
            for (i = 0; i < 32 && rst !== 0; i = i + 1) pulse();
            if (rst !== 0 || clock_hold !== 1 || time_counter !== 0 || core_clk !== 0)
                $fatal(1, "failed startup rst=%b held=%b counter=%d core=%b",rst,clock_hold,time_counter,core_clk);
        end
    endtask

    task automatic advance(input integer n, input integer total, input integer count, input logic high);
        begin
            repeat(n) pulse();
            if (time_counter !== total || edges != count || core_clk !== high || rst !== 0 || clock_hold !== 1)
                $fatal(1, "at %d saw timer=%d edges=%d high=%b rst=%b hold=%b",
                       total,time_counter,edges,core_clk,rst,clock_hold);
        end
    endtask

    initial begin
        #10;
        boot();
        advance(HALF-1, HALF-1, 0, 0);
        advance(1, HALF, 1, 1);
        advance(HALF, 2*HALF, 1, 0);
        advance(HALF, 3*HALF, 2, 1);

        // Pause during high. The admitted high phase must finish, then
        // the raw counter advances without a third core edge.
        pause_switch = 1;
        advance(HALF-1, 4*HALF-1, 2, 1);
        advance(1, 4*HALF, 2, 0);
        advance(HALF, 5*HALF, 2, 0);

        // A press during a blocked high phase waits for the next full
        // pulse. Holding it through a second divider cycle cannot repeat.
        step_button = 1;
        advance(2*HALF-1, 7*HALF-1, 2, 0);
        advance(1, 7*HALF, 3, 1);
        if (step_delivered_ticket !== 1) $fatal(1, "no STEP receipt");
        advance(2*HALF, 9*HALF, 3, 0);
        step_button = 0;

        // A power-off request overrides pause until services finish.
        power_switch = 0;
        advance(2*HALF, 11*HALF, 4, 1);
        advance(HALF, 12*HALF, 4, 0);
        shutdown_ready = 1;
        repeat(6) pulse();
        if (clock_hold !== 0 || rst !== 1 || edges != 4) $fatal(1, "shutdown did not release hold");
        // A stale acknowledgment from the stopped services cannot start
        // a normal divided pulse. A fresh startup must clear the counter.
        pause_switch = 0;
        power_switch = 1;
        repeat(8) pulse();
        if (rst !== 1 || edges != 4) $fatal(1, "stale shutdown acknowledgment accepted");
        shutdown_ready = 0;
        boot();
        advance(HALF, HALF, 5, 1);
        reset_button = 1;
        #1;
        if (rst !== 1) $fatal(1, "reset assertion waited for a clock");
        repeat(8) pulse();
        reset_button = 0;
        boot();
        advance(HALF, HALF, 6, 1);
        $display("CLOCK PASS divider=17 half=%0d admitted=%0d raw=%0d", HALF,edges,raw_edges);
        $finish;
    end
endmodule
