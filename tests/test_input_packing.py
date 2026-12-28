"""Check the input writer and the two-removal path through all FIFO positions."""
from test_input_compaction import run_bench


def test_raw_producer_matches_indexed_writer_on_every_edge(tmp_path):
    run_bench(tmp_path, "shama_input_capture.sv", "producer", PRODUCER)


def test_all_universal_symbols_can_move_two_positions(tmp_path):
    run_bench(tmp_path, "shama_compact_input.svh", "eviction", EVICTION)


EVICTION = r"""
module eviction;
    reg clk=0, rst=0, event_ack=0;
    reg [7:0] kb_rows=0, kb_cols=0;
    reg [9:0] controller=0;
    reg [25:0] event_ack_data;
    wire event_valid, input_overflow, keyboard_shift;
    wire [7:0] event_code, key_code, queued_count;
    wire [9:0] controller_latched;
    shama_input dut(.*);
    task automatic tick;
        begin #1; clk=1; #1; clk=0; end
    endtask
    integer phase, i, button;
    initial begin
        for(phase=0;phase<4;phase=phase+1) begin
            rst=1; tick(); rst=0;
            // The only ordinary events are A and B. Acknowledge either,
            // evict the other and shift all fourteen universal survivors.
            kb_rows=1; kb_cols=1; tick(); kb_cols=2; tick();
            kb_rows=0; kb_cols=0; tick();
            for(i=0;i<14;i=i+1) begin
                controller=10'd1<<(6+(phase+i)%4); tick();
                controller=0; tick();
            end
            if (queued_count!==16 || input_overflow) $fatal(1,"bad full queue");
            controller=10'h3c0; tick(); controller=0;
            event_ack_data=(phase%2) ? 26'h4201 : 26'h4101;
            event_ack=1; tick(); event_ack=0;
            if (queued_count!==16 || !input_overflow ||
                dut.fifo[14]!=={10'h3c0,16'h0018} || dut.fifo[15]!=={10'h3c0,16'h0019})
                $fatal(1,"bad urgent admission");
            for(i=0;i<14;i=i+1) begin
                button=6+(phase+i)%4;
                if(dut.fifo[i]!=={10'd1<<button,8'd0,8'h10+button[7:0]})
                    $fatal(1,"bad shifted event at %d",i);
            end
        end
        $display("eviction PASS");
        $finish;
    end
endmodule
"""


PRODUCER = r"""
module producer;
    reg clk=0, queue_clk=0, rst=1;
    reg [25:0] pins=0;
    wire [7:0] kb_rows=pins[7:0], kb_cols=pins[15:8];
    wire [9:0] controller=pins[25:16];
    wire [7:0] rows_out, cols_out;
    wire [9:0] controller_out;
    wire [25:0] feedback;
    wire feedback_reset,queue_reset,input_busy,capture_overflow;
    shama_input_capture dut(.*);

    // Detect edges on the pins first, then delay the decision and the
    // complete sample by three raw edges. Use a binary write address and
    // one pending flag. A full slot must keep its original data intact.
    reg [25:0] first, second, third, slots[0:31];
    reg [2:0] changes, resets=0;
    reg [4:0] address;
    reg [31:0] phases, meta, receipts, stalled=0, retried=0;
    reg pending, overflow;
    integer slot;
    always @(posedge clk) begin
        resets <= {resets[1:0],rst};
        meta <= rst || dut.reset_pending ? 0 : dut.received;
        receipts <= rst || dut.reset_pending ? 0 : meta;
        if (rst) begin
            first<=0; second<=0; third<=0; changes<=0;
            address<=0; phases<=0; pending<=0; overflow<=0;
        end else begin
            changes <= {changes[1:0],pins!=first};
            first<=pins; second<=first; third<=second;
            if (pending) overflow<=1;
            if (changes[2] || pending) begin
                if (phases[address]!=receipts[address]) begin
                    stalled[address]<=1;
                    pending<=1;
                end else begin
                    if (pending) retried[address]<=1;
                    pending<=0;
                    slots[address]<=third;
                    phases[address]<=!phases[address];
                    address<=address+1'b1;
                end
            end
        end
        #1;
        if (dut.issued!==phases || dut.ack_meta!==meta || dut.ack_sync!==receipts ||
            capture_overflow!==overflow || feedback_reset!==resets[2] ||
            feedback!==(rst ? 26'h3ffffff : second))
            $fatal(1,"wrong raw handshake or feedback at %t", $time);
        if (input_busy!==(queue_reset || (|first) || (|second) || (|changes[2:1]) ||
                           pending || phases!=receipts))
            $fatal(1,"busy changed on the wrong edge at %t", $time);
        for(slot=0;slot<32;slot=slot+1)
            if (dut.payload[slot]!==slots[slot])
                $fatal(1,"wrong retained sample in slot %d at %t",slot,$time);
    end
    integer n, seed=1387;
    reg [31:0] random;
    initial begin
        for(n=0;n<5000;n=n+1) begin
            random=$random(seed);
            rst=(n<6 || n==1380 || n==3039);
            if(n<60) pins=26'd1<<(n%26);
            else if(n>=4900) pins=0;
            else if(random[31:30]!=0) pins=random[25:0];
            #2; clk=1;
            queue_clk=(n<6 || n>=4900 || (n%79>=32 && random[28]));
            #2; clk=0; queue_clk=0;
        end
        if (stalled!==32'hffffffff || retried!==stalled || input_busy!==0)
            $fatal(1,"incomplete stall coverage %h/%h or missing final release",stalled,retried);
        $display("producer PASS");
        $finish;
    end
endmodule
"""
