`timescale 1ns/1ps
module tb_step_receipt;
    logic clk=0, raw_enabled=1, power_switch=0, reset_button=0, shutdown_ready=0;
    logic step_button=0, pause_switch=1, divider_high=0;
    wire core_gate, core_clk, rst, clock_hold;
    always #5 if (raw_enabled) clk = !clk;

    shama_startup_control startup(.*);
    shama_step_control step(.*);
    integer divided_edges=0;
    always @(posedge core_clk)
        if (!rst) divided_edges++;

    task automatic press;
        step_button=1; #119; step_button=0;
    endtask

    task automatic divider_phase(input integer expected);
        integer previous;
        previous=divided_edges;
        #24; divider_high=1; #420; divider_high=0; #24;
        if (divided_edges != previous + expected)
            $fatal(1, "expected %0d admitted pulses, got %0d", expected, divided_edges-previous);
    endtask

    initial begin
        #43; power_switch=1;
        wait(rst === 0); #90;
        divider_phase(0);
        press(); #50; raw_enabled=0; #350; raw_enabled=1; #100;
        divider_phase(1); divider_phase(0);

        // An inhibited high phase cannot consume a new request.
        divider_high=1; #25; press(); #25; divider_high=0; #50;
        divider_phase(1); divider_phase(0);

        // Accept a second press during an already admitted pulse.
        press(); #60; divider_high=1; #50; press(); #200; divider_high=0; #50;
        divider_phase(1); divider_phase(0);

        press(); #40; reset_button=1; #200; press(); #100; reset_button=0;
        wait(rst === 0); #60; divider_phase(0);
        pause_switch=0; #40; divider_phase(1); divider_phase(1);
        pause_switch=1; #40; divider_phase(0);
        $display("STEP receipt PASS"); $finish;
    end
    initial begin #20000; $fatal(1,"STEP receipt timed out"); end
endmodule
