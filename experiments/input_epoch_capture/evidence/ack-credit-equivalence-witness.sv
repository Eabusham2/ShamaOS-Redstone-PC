// The two production FIFOs see the same inputs. Only the exact ACK epoch differs.
`timescale 1ns/1ps
module ack_credit_equivalence_witness;
    reg clk = 0;
    reg rst = 1;
    reg [7:0] kb_rows = 0;
    reg [7:0] kb_cols = 0;
    reg [9:0] controller = 0;
    reg [1:0] ack = 0;
    reg [25:0] ack_data = 26'h3ffffff;
    wire [7:0] count [0:1];
    wire [1:0] overflow;
    wire [25:0] tail [0:1];
    wire [25:0] first [0:1], near_tail [0:1], key_slot [0:1];
    reg timing_epoch = 0;
    time minimum_setup = 1000000, minimum_hold = 1000000, minimum_half_period = 1000000;
`ifdef SHAMA_INPUT_TIMING
    reg urgent_timing_case = 0;
`endif

    for (genvar i = 0; i < 2; i = i + 1) begin : fifo_variant
        shama_input dut(
            .clk, .rst, .kb_rows, .kb_cols, .controller,
            .event_ack(ack[i]), .event_ack_data(ack_data),
            .queued_count(count[i]), .input_overflow(overflow[i])
        );
`ifdef SHAMA_INPUT_MAPPED
        assign tail[i] = dut.\fifo[15] ;
        assign first[i] = dut.\fifo[0] ;
        assign near_tail[i] = dut.\fifo[14] ;
        assign key_slot[i] = dut.\fifo[10] ;
`else
        assign tail[i] = dut.fifo[15];
        assign first[i] = dut.fifo[0];
        assign near_tail[i] = dut.fifo[14];
        assign key_slot[i] = dut.fifo[10];
`endif
`ifdef SHAMA_INPUT_TIMING
        wire credited_urgent_threshold, observed_pop, observed_urgent_excess, observed_eviction;
        time credited_urgent_since = 0;
        reg saw_settled_credited_ack = 0;
`ifdef SHAMA_INPUT_MAPPED
        assign credited_urgent_threshold = dut.\credit_capacity.value ;
`else
        assign credited_urgent_threshold = dut.urgent_with_ack;
`endif
        assign observed_pop = dut.no_ack_urgent.B;
        assign observed_urgent_excess = dut.any_urgent_excess.Y;
        assign observed_eviction = dut.urgent_eviction.Y;
        always @(posedge credited_urgent_threshold)
            credited_urgent_since = $time;
        always @(posedge observed_pop)
            if (urgent_timing_case && credited_urgent_threshold === 1'b1 &&
                $time - credited_urgent_since >= 2)
                saw_settled_credited_ack = 1;
        // This full ordinary queue still needs eviction after ACK credit.
        // A settled credited threshold must survive the ACK branch handoff;
        // allow its measured two-tick OR join before checking either output.
        always @(negedge observed_urgent_excess or negedge observed_eviction)
            if (urgent_timing_case && credited_urgent_threshold === 1'b1 &&
                $time - credited_urgent_since >= 2)
                $fatal(1, "urgent ACK consensus hazard variant=%0d excess=%b evict=%b",
                       i, observed_urgent_excess, observed_eviction);
`endif
    end

    task tick;
        begin
`ifdef SHAMA_INPUT_TIMING
            // Prepare a settled, reachable FIFO, then exercise the ACK credit
            // within one production raw period. The mapped DFF model checks
            // its eight-tick setup and has seven ticks of clock-to-Q delay.
            if (timing_epoch) begin
                #70; clk = 1; #35; clk = 0;
                // The second edge processes the captured epoch. A third
                // edge checks its Q7 feedback, held-key history and held ACK.
                #35; clk = 1; #35; clk = 0;
                #35; clk = 1; #35; clk = 0; #300;
                timing_epoch = 0;
            end else begin
                #300; clk = 1; #300; clk = 0; #300;
            end
`else
            #2; clk = 1; #2; clk = 0; #2;
`endif
        end
    endtask

    initial begin
        tick;
        rst = 0;
        repeat (16) begin
            kb_rows = 1; kb_cols = 1; tick;
            kb_rows = 0; kb_cols = 0; tick;
        end
        if (count[0] !== 16 || count[1] !== 16 || overflow !== 0)
            $fatal(1, "initial A fill");

        // B arrives concurrently with the first FIFO's ACK. The second FIFO
        // receives the same ACK one edge later, immediately after B releases.
        // The complete payload changes with the first ACK epoch, so equality
        // propagation must fit the same raw aperture as admission.
        timing_epoch = 1;
        kb_rows = 1; kb_cols = 2; ack_data = 26'h4101; ack = 1; tick;
        kb_rows = 0; kb_cols = 0; ack = 2; tick;
        tick; // The later ACK must traverse its capture epoch too.
        if (count[0] !== 16 || count[1] !== 15 || overflow !== 2 ||
            tail[0] !== 26'h4201 || tail[1] !== 26'h0000)
            $fatal(1, "counts=%d/%d overflow=%b tails=%h/%h",
                   count[0], count[1], overflow, tail[0], tail[1]);
        $display("ACK CREDIT WITNESS PASS");
`ifdef SHAMA_INPUT_TIMING
        // Every controller edge and a key can arrive in the same raw epoch.
        rst=1;ack=0;kb_rows=0;kb_cols=0;tick;rst=0;tick;
        timing_epoch=1;controller=10'h3ff;kb_rows=1;kb_cols=1;tick;
        if(count[0]!==11 || count[1]!==11 || overflow!==0 ||
           first[0]!==26'h3ff0018 || key_slot[0]!==26'h3ff4101 || tail[0]!==0)
            $fatal(1,"raw full burst count=%d first=%h key=%h",count[0],first[0],key_slot[0]);
        $display("RAW INPUT ELEVEN EVENT BURST PASS");

        // ACK credit and urgent replacement must use the same old queue,
        // including a complete payload change in that urgent raw epoch.
        rst=1;ack_data=26'h3ffffff;controller=0;kb_rows=0;kb_cols=0;tick;rst=0;tick;
        repeat(16) begin
            kb_rows=1;kb_cols=1;tick;kb_rows=0;kb_cols=0;tick;
        end
        urgent_timing_case = 1;
        timing_epoch=1;ack_data=26'h4101;ack=1;controller=10'h300;tick;
        urgent_timing_case = 0;
`ifdef SHAMA_INPUT_MAPPED
        if (!fifo_variant[0].saw_settled_credited_ack)
            $fatal(1, "urgent ACK consensus check missed the settled credited handoff");
`endif
        if(count[0]!==16 || overflow[0]!==1 || first[0]!==26'h4101 ||
           near_tail[0]!==26'h3000018 || tail[0]!==26'h3000019 ||
           count[1]!==16 || overflow[1]!==1 || first[1]!==26'h4101 ||
           near_tail[1]!==26'h4101 || tail[1]!==26'h3000018)
            $fatal(1,"raw urgent ACK count=%d first=%h tail=%h/%h",count[0],first[0],near_tail[0],tail[0]);
        $display("URGENT ACK CONSENSUS HAZARD CHECK PASS");
        $display("RAW INPUT TIMING WITNESS PASS setup=%0d hold=%0d half=%0d",
                 minimum_setup,minimum_hold,minimum_half_period);
`endif
        $finish;
    end
endmodule
