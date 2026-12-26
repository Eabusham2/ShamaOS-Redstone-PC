`include "shama_boot_params.svh"
module tb_compact_services;
    localparam integer BASE=`SHAMA_HEAP_BASE,PAGE=`SHAMA_HEAP_PAGE_BYTES,PAGES=`SHAMA_HEAP_PAGES;
    localparam [11:0] ALLOC=12'h010,FREE=12'h011;
    logic clk=0,rst=1,sys_valid=0;
    logic [11:0] sys_id=0;
    logic [191:0] sys_args=0;
    wire sys_ready,dma_valid,dma_we,dma_flash,dma_cache,cpu_force_jump,os_loaded;
    wire [31:0] dma_addr,dma_wdata,ram_used_bytes;
    wire [3:0] dma_wstrb,foreground_app;
    wire [7:0] notice_code;
    wire [63:0] sys_ret;
    integer cycles=0,used=0,i;
    wire dma_ready=cycles[1:0]!=0;
    always #5 clk=~clk;
    always @(posedge clk) begin
        cycles<=cycles+1;
        if(cycles>200000) $fatal(1,"heap test timeout");
    end
    shama_services dut(
        .clk,.rst,.sys_valid,.sys_id,.sys_args,.sys_ready,.sys_ret,
        .event_valid(1'b0),.event_code(8'd0),.key_code(8'd0),.controller_latched(10'd0),
        .input_overflow(1'b0),.input_queued_count(8'd0),.keyboard_shift(1'b0),
        .cpu_fault_code(8'd0),.gpu_capacity_fault(1'b0),.flash_write_protected(1'b0),
        .raw_flash_write_blocked(1'b0),.notice_busy(1'b0),.notice_ready(1'b1),
        .shutdown_request(1'b0),.fs_cleanup_ready(1'b1),.flash_used_bytes(32'd0),
        .time_counter(64'd0),.ram_used_bytes,.dma_valid,.dma_we,.dma_flash,
        .dma_cache,.dma_addr,.dma_wdata,.dma_wstrb,.dma_ready,.dma_rdata(32'd4),
        .ext_ready(1'b0),.ext_ret(64'd0),.ext_jump_valid(1'b0),.ext_jump_pc(32'd0),
        .ext_load_app(1'b0),.ext_app_id(4'd0),.os_loaded,.foreground_app,.cpu_force_jump,.notice_code);

    // The test starts before boot so RAM accounting consists solely of the
    // heap. Check every DMA word, including the address held during stalls.
    task automatic request(input [11:0] id,input [31:0] arg,input integer first,pages);
        integer cleared;
        logic [63:0] expected;
        begin
            expected=0;
            if(!pages) expected=64'hffffffffffffffff;
            else if(id==ALLOC) expected=BASE+first*PAGE;
            @(negedge clk);sys_valid=1;sys_id=id;sys_args=arg;
            cleared=0;
            @(posedge clk);
            while(!sys_ready) begin
                if(dma_valid) begin
                    if(dma_addr!==BASE+first*PAGE+cleared || dma_wdata!==0 ||
                       {dma_we,dma_flash,dma_cache,dma_wstrb}!==7'b1001111 || cleared>=pages*PAGE)
                        $fatal(1,"wrong zeroing range id=%h arg=%h addr=%h done=%d",id,arg,dma_addr,cleared);
                    if(dma_ready) cleared=cleared+4;
                end
                @(posedge clk);
            end
            if(id==ALLOC) used=used+pages;
            else used=used-pages;
            if(sys_ret!==expected || cleared!=pages*PAGE || ram_used_bytes!==used*PAGE)
                $fatal(1,"allocator mismatch id=%h arg=%h ret=%h usage=%d",id,arg,sys_ret,ram_used_bytes);
            @(negedge clk);sys_valid=0;
        end
    endtask
    initial begin
        repeat(2) @(negedge clk);rst=0;
        request(ALLOC,0,0,0);
        request(ALLOC,PAGE+1,0,2);
        request(FREE,BASE+1,0,0);
        request(FREE,BASE+PAGE,0,0);
        request(FREE,BASE+32*PAGE,0,0);
        request(FREE,32'h01000000+BASE,0,0);
        request(FREE,32'h80000000+BASE,0,0);
        request(ALLOC,3*PAGE,2,3);
        request(ALLOC,1,5,1);
        request(ALLOC,(PAGES-6)*PAGE-3,6,PAGES-6);
        request(FREE,BASE+2*PAGE,2,3);
        request(FREE,BASE+2*PAGE,0,0);
        request(ALLOC,2*PAGE-1,2,2);
        request(ALLOC,PAGE,4,1);
        request(FREE,BASE,0,2);
        request(FREE,BASE+2*PAGE,2,2);
        request(FREE,BASE+4*PAGE,4,1);
        request(FREE,BASE+5*PAGE,5,1);
        request(FREE,BASE+6*PAGE,6,PAGES-6);

        // A reset in the middle of zeroing cannot leave stale table entries.
        @(negedge clk);sys_id=ALLOC;sys_valid=1;sys_args=PAGE;
        repeat(15) @(negedge clk);
        if(!dma_valid) $fatal(1,"missing in-flight allocation");
        rst=1;sys_valid=0;@(negedge clk);rst=0;
        if(ram_used_bytes!==0 || dma_valid!==0) $fatal(1,"reset did not clear allocator");

        // Fill all sixteen slots with free pages remaining. The seventeenth
        // request must follow the normal recovery and Desktop cleanup path.
        for(i=0;i<16;i=i+1) request(ALLOC,1,i,1);
        @(negedge clk);sys_id=ALLOC;sys_valid=1;sys_args=1;
        while(!cpu_force_jump) begin
            @(negedge clk);
            if(sys_ready) $fatal(1,"full allocation table reused a slot");
        end
        if(notice_code!==2 || ram_used_bytes!==4 || os_loaded!==1 || foreground_app!==0)
            $fatal(1,"table exhaustion did not clear the heap and restart Desktop");
        $display("COMPACT SERVICES FRAGMENTATION ALIASES STALLS RESET TABLE PASS");
        $finish;
    end
endmodule
