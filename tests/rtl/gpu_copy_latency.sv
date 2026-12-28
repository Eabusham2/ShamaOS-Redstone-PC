module gpu_copy_latency;
    logic clk=0, rst=1, mmio_valid=0;
    logic [11:0] mmio_addr;
    logic [31:0] mmio_wdata;
    wire busy, mmio_ready, vram_valid, vram_we, vram_ready, disp_valid, write_commit;
    wire [31:0] vram_rdata, vram_wdata;
    wire [14:0] vram_addr;
    wire [3:0] vram_wstrb;
    always #5 clk=~clk;
    shama_gpu #(.QUEUE_DEPTH(1)) gpu(
        .clk,.rst,.mmio_valid,.mmio_we(1'b1),.mmio_addr,.mmio_wdata,.mmio_wstrb(4'hf),.mmio_ready,
        .vram_valid,.vram_we,.vram_addr,.vram_wdata,.vram_wstrb,.vram_ready,.vram_rdata,
        .disp_valid,.disp_ready(1'b1),.disp_drained(1'b1),.busy,.clear_capacity_fault(1'b0)
    );
    shama_vram_adapter vram(
        .clk,.rst,.req_valid(vram_valid),.req_we(vram_we),.req_addr(vram_addr[14:2]),
        .req_wdata(vram_wdata),.req_wstrb(vram_wstrb),.req_ready(vram_ready),.req_rdata(vram_rdata),
        .write_commit,.selected_word(32'hffffffff)
    );
    integer cycles=0, copies=0, reads=0, writes=0, commits=0;
    always @(posedge clk) begin
        cycles=cycles+1;
        if(cycles>100000 || disp_valid) $fatal(1,"copy stalled or sent a pixel");
        if(!rst && (gpu.state==gpu.ST_COPY_READ || gpu.state==gpu.ST_COPY_WRITE ||
                    gpu.state==gpu.ST_COPY_FIND)) begin
            copies=copies+1;
            if(vram_valid && vram_ready) begin
                if(vram_we) writes=writes+1;
                else reads=reads+1;
            end
            if(write_commit) commits=commits+1;
        end
    end
    task automatic write_mmio(input integer address, value);
        @(negedge clk);mmio_valid=1;mmio_addr=address;mmio_wdata=value;
        @(posedge clk);
        if(mmio_ready!==1) $fatal(1,"command port stalled");
        @(negedge clk);mmio_valid=0;
    endtask
    task automatic run_cmd(input integer op);
        write_mmio(4,op);
        write_mmio(40,1);
        wait(!busy);
        @(negedge clk);
    endtask
    task automatic check_copy(input integer words, edges);
        copies=0;reads=0;writes=0;commits=0;
        run_cmd(gpu.GPU_COPY_BUFFER);
        if(reads!=words || writes!=words || commits!=words || copies!=edges || gpu.buffer_diff_rows!=='0)
            $fatal(1,"copy %d reads %d writes %d commits %d cycles",reads,writes,commits,copies);
        $display("COPY words=%0d cycles=%0d",words,copies);
    endtask
    // A read occupies five clocks and a complete word occupies six,
    // including the response handshake and return to the idle state.
    localparam integer PAIR_CLOCKS=5+6;
    initial begin
        repeat(3) @(negedge clk);
        rst=0;
        check_copy(1800,1800*PAIR_CLOCKS);
        check_copy(0,181);
        write_mmio(8,18); write_mmio(12,42); run_cmd(gpu.GPU_CLEAR_PIXEL);
        check_copy(10,181+10*PAIR_CLOCKS);
        write_mmio(12,179); run_cmd(gpu.GPU_CLEAR_PIXEL);
        check_copy(10,180+10*PAIR_CLOCKS);
        run_cmd(gpu.GPU_CLEAR);
        check_copy(1800,1800*PAIR_CLOCKS);
        write_mmio(12,37); run_cmd(gpu.GPU_CLEAR_PIXEL);
        write_mmio(4,gpu.GPU_COPY_BUFFER); write_mmio(40,1);
        wait(gpu.state==gpu.ST_COPY_WRITE);
        @(negedge clk); rst=1;
        repeat(3) @(negedge clk); rst=0;
        check_copy(1800,1800*PAIR_CLOCKS);
        $display("COPY LATENCY PASS");
        $finish;
    end
endmodule
