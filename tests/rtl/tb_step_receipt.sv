`timescale 1ns/1ps
module tb_step_receipt;
    logic clk=0, raw_enabled=1, power_switch=0, reset_button=0, shutdown_ready=0;
    logic step_button=0, pause_switch=1, divider_high=0;
    wire core_gate, core_clk, rst, clock_hold, issue_ticket, core_clk_received, owner_q;
    wire core_clk_issued = core_clk;
    logic delivered_ticket=0;
    always #5 if (raw_enabled) clk = !clk;

    shama_startup_control startup(.*);
    shama_step_control step(.*);
    DFF_CLOCK_RECEIPT owner(.C(core_clk), .D(1'b1), .Q(owner_q), .Y(core_clk_received));
    always @(posedge core_clk_received)
        delivered_ticket <= issue_ticket;
    wire delayed_case_done;
    step_delayed_receipt_case delayed_case(.done(delayed_case_done));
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
        wait(delayed_case_done);
        $display("STEP receipt PASS"); $finish;
    end
    initial begin #20000; $fatal(1,"STEP receipt timed out"); end
endmodule


// A finite interface model exercises receipt latency beyond several divider
// opportunities. Equal C/D transport preserves each source edge's identity;
// the native hierarchy checker qualifies physical routes separately.
module step_delayed_receipt_case(output logic done=0);
    logic clk=0, power_switch=0, reset_button=0, shutdown_ready=0;
    logic step_button=0, pause_switch=1, divider_high=0;
    wire core_gate, core_clk, rst, clock_hold, issue_ticket;
    wire core_clk_issued=core_clk;
    logic delivered_ticket=0, remote_c=0, remote_d=0;
    always #5 clk=!clk;
    shama_startup_control startup(.*);
    shama_step_control step(.*);
    always @(core_clk) remote_c <= #700 core_clk;
    always @(issue_ticket) remote_d <= #700 issue_ticket;
    always @(posedge remote_c) delivered_ticket <= #1200 remote_d;

    logic expected_ticket[0:4095];
    integer issued=0, received=0, divided_edges=0;
    always @(posedge core_clk) begin
        expected_ticket[issued]=issue_ticket;
        issued++;
        if(!rst) divided_edges++;
    end
    always @(posedge remote_c) begin
        if(remote_d !== expected_ticket[received])
            $fatal(1,"delayed receipt changed issued edge %0d",received);
        received++;
    end
    task automatic press;
        step_button=1; #119; step_button=0;
    endtask
    task automatic phase(input integer expected);
        integer previous;
        previous=divided_edges;
        #24; divider_high=1; #420; divider_high=0; #24;
        if(divided_edges != previous+expected)
            $fatal(1,"delayed receipt expected %0d pulse, got %0d",expected,divided_edges-previous);
    endtask
    initial begin
        #43; power_switch=1;
        wait(rst===0); #2200;
        press(); #50; phase(1);
        // A press while busy remains held through receipt. It cannot become
        // a new request when the receipt arrives or retry the issued pulse.
        step_button=1;
        repeat(6) phase(0);
        step_button=0; #119;
        press(); #50; phase(1);
        repeat(5) phase(0);
        #100; pause_switch=0; #30; phase(1);
        // An older RUN edge is still in flight when the next STEP is granted.
        pause_switch=1; #30; press(); #50; phase(1);
        repeat(5) phase(0);
        // Reset cancels a request through real generated reset-clock edges.
        press(); #40; reset_button=1; #200;
        press(); #100; reset_button=0;
        wait(rst===0); #2200; phase(0);
        #2200;
        if(issued!=received)$fatal(1,"delayed receipt did not drain");
        done=1;
    end
endmodule
