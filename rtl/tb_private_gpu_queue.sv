// The same four bank instances serve the timing stress bench below and the
// ordinary frame-by-frame GPU differential bench in test_private_gpu_queue.
module queue_test_banks(
    input wire clk,rst,
    input wire [7:0] queue_row_address,
    input wire [127:0] queue_write_data,
    input wire queue_write_commit,
    output wire [127:0] queue_selected_word
);
    for(genvar lane=0;lane<4;lane=lane+1) begin: lanes
        shama_stack_bank bank(.row_address(queue_row_address),
            .write_data(queue_write_data[lane*32+:32]),.write_commit(queue_write_commit),
            .selected_word(queue_selected_word[lane*32+:32]));
    end
    time changed=0,rose=0,fell=0;
    integer pulses=0;
    always @(queue_row_address or queue_write_data) begin
        if(queue_write_commit || (fell && $time-fell<10))
            $fatal(1,"bank address/data changed during write or post-write hold");
        changed=$time;
    end
    always @(posedge queue_write_commit) begin
        if(rst || !clk || $time-changed<10 || (^{queue_row_address,queue_write_data}===1'bx))
            $fatal(1,"invalid bank write setup");
        rose=$time;pulses=pulses+1;
    end
    always @(negedge queue_write_commit) if(rose) begin
        if($time-rose!=10 && !(rst && $time-rose==5))
            $fatal(1,"short or repeated bank pulse");
        fell=$time;
    end
endmodule

module tb_private_gpu_queue #(parameter integer DEPTH=256);
    logic clk=0,rst=1,clear_capacity_fault=0,mmio_valid=0,mmio_we=0,vram_ready=1;
    always #5 clk=~clk;
    logic [11:0] mmio_addr=0;
    logic [31:0] mmio_wdata=0;
    wire [31:0] mmio_rdata;
    wire busy,capacity_fault,mmio_ready;
    wire [7:0] queue_row_address;
    wire [127:0] queue_write_data,queue_selected_word;
    wire queue_write_commit;
    queue_test_banks banks(.*);
    shama_gpu #(.WIDTH(32),.HEIGHT(2),.QUEUE_DEPTH(DEPTH)) dut(
        .clk,.rst,.mmio_valid,.mmio_we,.mmio_addr,.mmio_wdata,.mmio_wstrb(4'hf),
        .mmio_ready,.mmio_rdata,.busy,.capacity_fault,.clear_capacity_fault,
        .vram_ready,.vram_rdata(32'd0),.disp_ready(1'b1),.disp_drained(1'b1),
        .queue_row_address,.queue_write_data,.queue_write_commit,.queue_selected_word
    );

    // Track the exact order at the MMIO handshake, independently of the
    // GPU's pointers, including when a sampled read and a submit coincide.
    logic [128:0] expected[0:255],sampled;
    logic [135:0] staged;
    logic expect_sample=0,expect_pulse=0,expect_setup=0,prior_fault=0;
    integer head=0,tail=0,count=0,simultaneous=0,stalls=0,writes=0,tick=0;
    wire submitting=mmio_valid && mmio_we && mmio_addr==12'h028;
    always @(posedge clk) begin
        tick=tick+1;
        if(tick>50000) $fatal(1,"stalled FIFO state=%0d count=%0d",dut.state,dut.q_count);
        if(rst || (capacity_fault && !prior_fault)) begin
            head=0;tail=0;count=0;expect_sample=0;expect_setup=0;expect_pulse=0;
        end
        prior_fault=capacity_fault;
        if(queue_write_commit!==expect_pulse) $fatal(1,"unexpected pulse at %0t",$time);
        if(!rst) begin
            if(dut.q_count!==count || dut.q_tail!==tail || dut.q_head!==head)
                $fatal(1,"ring mismatch at %0t",$time);
            if(expect_sample && dut.current!==sampled) $fatal(1,"wrong tag/payload");
            if((expect_setup || expect_pulse) && {queue_row_address,queue_write_data}!==staged)
                $fatal(1,"write pins do not match accepted submission");
            if(queue_write_commit) writes=writes+1;
            expect_pulse=expect_setup;
            expect_setup=submitting && mmio_ready;
            expect_sample=dut.pop_event;
            if(dut.pop_event) begin
                if(count==0 || queue_write_commit || $time-banks.changed<10 ||
                   queue_row_address!==head || queue_selected_word!==expected[head][127:0])
                    $fatal(1,"unsettled or incorrect read at head %d",head);
                sampled=expected[head];head=(head+1)%DEPTH;count=count-1;
                if(expect_setup) simultaneous=simultaneous+1;
            end
            if(expect_setup) begin
                if(count==DEPTH) $fatal(1,"accepted submit beyond full capacity");
                expected[tail]=dut.submitted;
                staged={tail[7:0],dut.submitted[127:0]};
                tail=(tail+1)%DEPTH;count=count+1;
            end else if(submitting) stalls=stalls+1;
        end
    end

    // Each task starts and ends on a falling edge. Consecutive transactions
    // have no idle cycle. Inputs stay asserted for every backpressured beat.
    task automatic write_reg(input [11:0] addr,input [31:0] value);
        begin
            mmio_valid=1;mmio_we=1;mmio_addr=addr;mmio_wdata=value;
            @(posedge clk);while(!mmio_ready) @(posedge clk);
            @(negedge clk);mmio_valid=0;mmio_we=0;
        end
    endtask
    task automatic read_reg(input [11:0] addr,input [31:0] value);
        begin
            mmio_valid=1;mmio_we=0;mmio_addr=addr;
            @(posedge clk);while(!mmio_ready) @(posedge clk);
            if(mmio_rdata!==value) $fatal(1,"MMIO %h: expected %h got %h",addr,value,mmio_rdata);
            @(negedge clk);mmio_valid=0;
        end
    endtask
    task automatic drain;
        begin
            while(busy) @(negedge clk);
            if(count || queue_write_commit || expect_setup || expect_pulse)
                $fatal(1,"idle with queued work");
        end
    endtask
    integer before_fault;
    logic [135:0] reset_pins;
    initial begin
        repeat(3) @(negedge clk);rst=0;
        // Freeze CLEAR at VRAM. Every slot must be usable, including row
        // 255, and the 129th bit must distinguish arbitrary clip words.
        vram_ready=0;
        write_reg(4,1);write_reg(40,1);
        while(dut.state!=dut.ST_CLEAR_WRITE) @(negedge clk);
        for(integer i=0;i<DEPTH;i=i+1) begin
            write_reg(4,(i%2==0 || i==DEPTH-1) ? 8'h0e : 8'h12);
            write_reg(8,32'h8000ffff^i);write_reg(12,32'h9000beef+i);
            write_reg(16,32'h7fff0000+i);write_reg(20,32'h6abcde00+i);
            write_reg(40,1);
        end
        read_reg(0,(DEPTH<<4)|1);
        write_reg(4,8'h16);
        mmio_valid=1;mmio_we=1;mmio_addr=40;mmio_wdata=1;
        repeat(5) begin
            @(posedge clk);if(mmio_ready) $fatal(1,"queue accepted while full");
        end
        @(negedge clk);vram_ready=1;write_reg(40,1);
        // Saturate the submit register while the consumer drains the ring.
        repeat(2*DEPTH+7) write_reg(40,1);
        drain();read_reg(48,2*DEPTH+8);
        read_reg(68,32'h8000ffff^(DEPTH-1));read_reg(72,32'h9000beef+DEPTH-1);
        read_reg(76,32'h7fff0000+DEPTH-1);read_reg(80,32'h6abcde00+DEPTH-1);
        // Start below capacity so the read-sampling edge also accepts a
        // submit, except at depth one where the single slot is still full.
        repeat(4) write_reg(40,1);
        drain();read_reg(48,2*DEPTH+12);
        if(!stalls || (DEPTH>1 && !simultaneous)) $fatal(1,"missing port contention");
        // When the bad DRAW_TEXT dispatches, the immediately following
        // accepted FENCE must be discarded before its write pulse starts.
        before_fault=banks.pulses;
        write_reg(8,255);write_reg(12,2);write_reg(4,8'h0c);write_reg(40,1);
        write_reg(4,8'h16);write_reg(40,1);
        while(!capacity_fault) @(negedge clk);
        repeat(4) @(negedge clk);
        if(busy || banks.pulses!=before_fault+1) $fatal(1,"fault leaked a private write");
        read_reg(48,2*DEPTH+12);
        clear_capacity_fault=1;@(negedge clk);clear_capacity_fault=0;
        write_reg(40,1);drain();read_reg(48,2*DEPTH+13);
        if(writes!=banks.pulses) $fatal(1,"unexpected bank edge");

        // Interrupt setup, high pulse, hold and the pending read. Empty
        // pointers must hide all stale data as soon as reset is released.
        for(integer phase=0;phase<4;phase=phase+1) begin
            write_reg(4,8'h0e);write_reg(20,32'hac000000+phase);write_reg(40,1);
            repeat(phase) @(negedge clk);
            reset_pins={queue_row_address,queue_write_data};rst=1;
            repeat(2) begin
                @(negedge clk);
                if(queue_write_commit || busy || {queue_row_address,queue_write_data}!==reset_pins)
                    $fatal(1,"reset changed write pins in phase %0d",phase);
            end
            rst=0;read_reg(0,0);
            write_reg(4,8'h16);write_reg(40,1);drain();read_reg(48,1);read_reg(80,1);
        end
        $display("PRIVATE GPU QUEUE PASS depth=%0d simultaneous=%0d stalls=%0d",DEPTH,simultaneous,stalls);
        $finish;
    end
endmodule
