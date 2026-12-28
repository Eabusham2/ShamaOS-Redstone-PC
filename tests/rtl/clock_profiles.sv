// Exercise both synchronous rates, including mode changes during a pulse.
// The counter is live. No state is forced.
`timescale 1ns/1ps
module clock_profiles;
    localparam integer TAP=9;
    localparam integer H=1<<TAP;
    logic clk=0,power_switch=0,reset_button=0,pause_switch=0,step_button=0;
    logic shutdown_ready=0,step_delivered_ticket=0,turbo_switch=0;
    wire [63:0] time_counter;
    wire fast_tap=time_counter[TAP],phase_tap=time_counter[TAP+1];
    wire clock_hold,core_clk,rst,step_issue_ticket,received,owner;
    integer count=0,last=0,cycles=0;
    shama_clock_control dut(.*);
    DFF_CLOCK_RECEIPT receipt(.C(core_clk),.D(1'b0),.Q(owner),.Y(received));
    always @(posedge received) step_delivered_ticket<=step_issue_ticket;
    always @(posedge core_clk)
        if(rst===0) begin
            count=count+1;
            if(last!=0 && cycles-last<2*H) $fatal(1,"short pulse interval");
            last=cycles;
            #1;
            if(time_counter[TAP:0]!==H[TAP:0]) $fatal(1,"off-phase rise");
        end
    always @(negedge core_clk)
        if(rst===0 && count && cycles-last!=H) $fatal(1,"clipped pulse");
    task automatic advance(input integer n);
        repeat(n) begin
            cycles=cycles+1;
            #5;clk=1;#5;clk=0;#5;
        end
    endtask
    initial begin
        #10;power_switch=1;
        repeat(20) if(rst!==0) advance(1);
        if(rst!==0 || time_counter!==0) $fatal(1,"reset");
        advance(H);
        if(count || core_clk) $fatal(1,"normal mode bypassed the gate");
        turbo_switch=1;
        advance(2*H);
        if(count!=1 || !core_clk) $fatal(1,"first complete high");
        advance(2*H);
        if(count!=2 || !core_clk) $fatal(1,"turbo");
        turbo_switch=0; advance(H-1);
        if(!core_clk) $fatal(1,"switch clipped active pulse");
        advance(1+5*H);
        if(count!=4 || !core_clk) $fatal(1,"normal period");
        pause_switch=1;advance(4*H);
        if(count!=4 || core_clk) $fatal(1,"pause");
        turbo_switch=1; step_button=1; advance(6*H);
        if(count!=5 || !step_delivered_ticket || core_clk) $fatal(1,"STEP");
        step_button=0; power_switch=0; advance(3*H);
        if(count!=6) $fatal(1,"shutdown override");
        shutdown_ready=1;advance(6);
        if(clock_hold || !rst) $fatal(1,"shutdown");
        $display("TWO SPEEDS PASS %d",count);
        $finish;
    end
endmodule
