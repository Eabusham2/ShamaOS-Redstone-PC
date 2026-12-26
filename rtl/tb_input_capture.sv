`timescale 1ns/1ps
// One simulation unit per RT. The independent queue clock can stop indefinitely.
module tb_input_capture;
    reg clk=0, queue_clk=0, rst=1;
    reg [7:0] kb_rows=0, kb_cols=0;
    reg [9:0] controller=0;
    wire [7:0] rows_out, cols_out;
    wire [9:0] controller_out;
    wire queue_reset, input_busy, capture_overflow;
    wire [25:0] feedback;
    wire feedback_reset;
    reg event_ack=0;
    reg [25:0] event_ack_data=0;
    wire event_valid, input_overflow, keyboard_shift;
    wire [7:0] event_code,key_code,queued_count;
    wire [9:0] controller_latched;
    integer phase,i,observed;
    reg [25:0] last_observed;
    reg checking=0;
    always #35 clk=~clk;
    shama_input_capture catcher(.*);
    shama_input fifo(.clk(queue_clk),.rst(queue_reset),.kb_rows(rows_out),
        .kb_cols(cols_out),.controller(controller_out),.event_valid,.event_code,
        .key_code,.controller_latched,.event_ack,.event_ack_data,.input_overflow,
        .queued_count,.keyboard_shift);

    // The concurrent run sends deliberately ignored chords. Inspect the
    // actual levels, including every intervening release, at the FIFO pins.
    always @(negedge queue_clk) begin
        if(checking && {controller_out,cols_out,rows_out}!==last_observed) begin
            last_observed={controller_out,cols_out,rows_out};
            if(observed>=80 || last_observed!==
                    (observed%2 ? 26'b0 : {10'd0,8'b1<<((observed/2)%8),8'd3}))
                $fatal(1,"wrong transition %d during concurrent transfer",observed);
            observed=observed+1;
        end
    end

    task automatic step_queue;
        begin #153;queue_clk=1;#158;queue_clk=0;end
    endtask
    task automatic settle;
        integer steps;
        begin
            steps=0;
            while(input_busy!==0 && steps<56) begin step_queue();steps=steps+1;end
            if(input_busy!==0) $fatal(1,"capture did not rearm");
            // Presented levels enter the real FIFO's capture and admission.
            repeat(2) step_queue();
            if({controller_out,cols_out,rows_out}!==26'd0) $fatal(1,"missed release");
        end
    endtask
    task automatic tap(input [7:0] rows,cols,input [9:0] controls,input integer width,offset);
        begin
            @(negedge clk);#(offset);kb_rows=rows;kb_cols=cols;controller=controls;
            #(width);kb_rows=0;kb_cols=0;controller=0;
            repeat(2) @(negedge clk);
        end
    endtask
    task automatic consume(input [7:0] code,key,input [9:0] controls);
        reg [7:0] count;
        begin
            count=queued_count;
            if(event_valid!==1 || {controller_latched,key_code,event_code}!=={controls,key,code})
                $fatal(1,"expected %h/%h/%h got %h/%h/%h count=%d",controls,key,code,
                       controller_latched,key_code,event_code,count);
            event_ack_data={controls,key,code};event_ack=1;step_queue();
`ifdef CHECK_CORE_ACK
            if(queued_count!==count-1) $fatal(1,"core ack arrived a clock late");
`endif
            event_ack=0;step_queue();
            if(queued_count!==count-1) $fatal(1,"incorrect ACK credit");
        end
    endtask
    task automatic idle;
        if(queued_count!==0 || event_valid!==0 || capture_overflow!==0 || input_overflow!==0)
            $fatal(1,"unexpected event or overflow count=%d",queued_count);
    endtask

    initial begin
        // No queue edges during reset. The very first post-reset tap survives.
        repeat(3) @(negedge clk);rst=0;
        tap(1,1,0,94,0);
        if(queue_reset!==1) $fatal(1,"lost reset while queue was stopped");
        settle();consume(1,"A",0);idle();
        for(phase=0;phase<70;phase=phase+1) begin
            tap(1,2,0,94,phase);settle();consume(1,"B",0);idle();
            tap(2,1,0,119,phase);settle();consume(1,"I",0);idle();
        end
        $display("CAPTURE 140 PHASES PASS");

        // A completely stopped reader and 16 ordered taps.
        for(i=0;i<16;i=i+1) tap(1<<(i/8),1<<(i%8),0,94,13);
        settle();
        if(queued_count!==16 || capture_overflow!==0) $fatal(1,"16-tap burst dropped");
        for(i=0;i<16;i=i+1) consume(1,"A"+i,0);
        idle();
        $display("CAPTURE 16 TAP BURST PASS");

        observed=0;last_observed=0;checking=1;
        fork
            for(i=0;i<40;i=i+1) begin
                tap(3,1<<(i%8),0,119,23);
                repeat(3) @(negedge clk);
            end
            repeat(100) step_queue();
        join
        settle();checking=0;idle();
        if(observed!==80) $fatal(1,"concurrent transfer lost changes");
        $display("CAPTURE CONCURRENT WRAPS PASS");

        // A held control must not repeat or be lost when a key changes.
        @(negedge clk);controller=1;
        repeat(12) step_queue();consume(8'h10,0,1);
        repeat(5) step_queue();
        if(controller_latched!==1 || input_busy!==1) $fatal(1,"lost held level");
        kb_rows=1;kb_cols=1;repeat(9) step_queue();
        kb_cols=2;repeat(9) step_queue();
        kb_rows=0;kb_cols=0;controller=0;settle();
        consume(1,"A",1);consume(1,"B",1);idle();

        tap(3,3,0,119,4);
        tap(128,128,0,119,9);
        tap(1,4,10'h3c1,94,53);
        settle();
        if(keyboard_shift!==1) $fatal(1,"Shift press was lost");
        consume(8'h18,0,10'h3c1);consume(8'h19,0,10'h3c1);
        consume(8'h17,0,10'h3c1);consume(8'h16,0,10'h3c1);
        consume(8'h10,0,10'h3c1);consume(1,"c",10'h3c1);idle();
        $display("CAPTURE HELD CHORD SHIFT PRIORITY PASS");

        // Leave an event in the FIFO, one token in transit and the reader
        // stopped across a one-raw-edge reset. Only the fresh key may survive.
        tap(1,1,0,94,1);settle();
        tap(1,2,0,94,1);repeat(5) @(negedge clk);
        rst=1;@(negedge clk);rst=0;
        tap(1,4,0,94,9);
        if(queue_reset!==1) $fatal(1,"missing held reset");
        settle();consume(1,"C",0);idle();
        if(keyboard_shift!==0) $fatal(1,"reset left stale Shift");

        // Fill with 30 ignored chord changes plus two controls. A release
        // beyond capacity must report loss and eventually restore idle levels.
        for(i=0;i<15;i=i+1) tap(3,3,0,94,4);
        controller=1;repeat(2) @(negedge clk);
        controller=3;repeat(2) @(negedge clk);
        controller=0;repeat(10) @(negedge clk);
        if(capture_overflow!==1) $fatal(1,"missed saturation");
        settle();consume(8'h10,0,1);consume(8'h11,0,3);
        if(capture_overflow!==1 || controller_latched!==0 || queued_count!==0)
            $fatal(1,"sticky overflow or final level mismatch");
        rst=1;repeat(2) @(negedge clk);rst=0;settle();idle();
        $display("CAPTURE STOPPED RESET AND OVERFLOW PASS");
        $finish;
    end
endmodule
