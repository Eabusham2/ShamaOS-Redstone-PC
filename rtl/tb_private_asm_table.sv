// Run the same source against the default and the private-table assembler.
// The Python driver compares accepted DMA operations in order across stalls.
`include "shama_boot_params.svh"
module tb_private_asm_table;
    logic clk=0, rst=1, req_valid=0;
    always #5 clk=~clk;
    logic [191:0] req_args=0;
    wire req_ready, dma_valid, dma_we, dma_flash;
    wire [63:0] req_ret;
    wire [31:0] dma_addr,dma_wdata;
    wire [3:0] dma_wstrb;
    logic [7:0] source [0:65539];
    integer cycles=0,probes=0,commits=0,stalls=0,flash=0;
    integer length,seed_length=0,interrupt=0;
    reg [2047:0] source_file,seed_file;
    wire [31:0] offset=dma_addr-`SHAMA_EDIT_BUF;
    wire [31:0] dma_rdata={source[offset+3],source[offset+2],source[offset+1],source[offset]};
    wire dma_ready=dma_valid && (!stalls || (cycles%7!=1 && cycles%11!=2));

`ifdef SHAMA_PRIVATE_ASM_TABLE
    wire [7:0] table_row_address;
    wire [63:0] table_write_data,table_selected_word,read_bus;
    wire table_write_commit;
    shama_stack_bank hashes(.row_address(table_row_address),.write_commit(table_write_commit),
        .write_data(table_write_data[31:0]),.selected_word(read_bus[31:0]));
    shama_stack_bank values(.row_address(table_row_address),.write_commit(table_write_commit),
        .write_data(table_write_data[63:32]),.selected_word(read_bus[63:32]));
    // A same-edge combinational address/sample shortcut would see the last row.
    assign #7 table_selected_word=read_bus;

    reg [71:0] previous_bus;
    reg previous_setup=0,previous_commit=0;
    reg [255:0] written=0;
    always @(posedge clk) begin
        if(rst || !req_valid) written<=0;
        if(table_write_commit!==(!rst && previous_setup))
            $fatal(1,"table write was not one guarded cycle after setup");
        if((table_write_commit || previous_commit) &&
           {table_row_address,table_write_data}!==previous_bus)
            $fatal(1,"table address/data moved before relock");
        if(table_write_commit) begin
            if(dut.pass_two || dma_valid || written[table_row_address] ||
               (^{table_row_address,table_write_data})===1'bx)
                $fatal(1,"invalid table commit");
            if(read_bus!==table_write_data) $fatal(1,"hash/value banks did not commit together");
            written[table_row_address]<=1;
            commits=commits+1;
        end
        if(!rst && (|dut.probing)) begin
            if(dma_valid || table_write_commit || dut.state!=dut.ST_FINALIZE ||
               dut.occupied!==written[table_row_address] ||
               (dut.occupied && table_selected_word!==read_bus))
                $fatal(1,"invalid or unsettled table read");
            probes=probes+1;
        end
        previous_setup<=!rst && dut.state==dut.ST_TABLE_SETUP;
        previous_commit<=table_write_commit;
        previous_bus<={table_row_address,table_write_data};
    end
`endif
    shama_asm_accel dut(.*);

    reg observe=0;
    always @(posedge clk) if(observe && dma_ready) begin
        if(dma_we) begin
            if(dma_flash || dma_wstrb!=15) $fatal(1,"invalid DMA write bank/strobe");
            $display("W %08h %08h",dma_addr,dma_wdata);
        end else begin
            if(dma_flash!=flash) $fatal(1,"source bank changed");
            $display("R %08h",dma_addr);
        end
    end

    task automatic start_request(input integer size);
        begin
            req_args[31:0]=`SHAMA_EDIT_BUF+(flash?32'h01000000:0);
            req_args[63:32]=size;
            req_args[95:64]=flash?`SHAMA_EDIT_BUF:`SHAMA_RUN_STAGING;
            req_args[127:96]=16380;
            cycles=0;commits=0;probes=0;
            req_valid=1;
        end
    endtask
    task automatic tick;
        begin
            @(negedge clk);
            cycles=cycles+1;
            if(cycles>3000000) $fatal(1,"assembler timeout");
        end
    endtask
    initial begin
        if(!$value$plusargs("SRC=%s",source_file) || !$value$plusargs("LEN=%d",length))
            $fatal(1,"missing source");
        stalls=$test$plusargs("STALL");
        flash=$test$plusargs("FLASH");
        repeat(3) @(negedge clk);
        rst=0;
        if($value$plusargs("SEED_LEN=%d",seed_length)) begin
            if(!$value$plusargs("SEED_FILE=%s",seed_file)) $fatal(1,"missing seed");
            $readmemh(seed_file,source,0,seed_length-1);
            start_request(seed_length);
            while(!req_ready) tick();
            if(req_ret[63:32]!=0) $fatal(1,"seed request failed");
            req_valid=0;
            repeat(2) tick();
        end
        $readmemh(source_file,source,0,length-1);
`ifdef SHAMA_PRIVATE_ASM_TABLE
        if($value$plusargs("RESET_PHASE=%d",interrupt)) begin
            start_request(length);
            while(!(interrupt==1 ? dut.state==dut.ST_TABLE_SETUP :
                    interrupt==2 ? table_write_commit : dut.state==dut.ST_TABLE_HOLD)) tick();
            rst=1;req_valid=0;
            #1;
            if(table_write_commit) $fatal(1,"reset failed to inhibit write");
            repeat(2) tick();
            rst=0;
        end
`endif
        start_request(length);
        observe=1;
        while(!req_ready) tick();
        $display("END %016h %0d %0d %0d",req_ret,cycles,commits,probes);
        $finish;
    end
endmodule
