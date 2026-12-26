// Run the actual flash-mode CPU against a small stalled memory bus.
// No assembler, filesystem or OS service accelerator is instantiated.
module flash_assembler;
    parameter integer KWORDS = 1, SWORDS = 1, EXPECTED = 1;
    reg clk=0, rst=1;
    always #5 clk=~clk;
    wire request, write, supervisor, halted;
    wire [31:0] addr, wdata, pc;
    wire [3:0] strobe;
    wire [7:0] fault;
    wire [511:0] regs;
    wire commit_call, commit_data;
    reg [31:0] text[0:KWORDS-1], source_words[0:SWORDS-1], expected[0:EXPECTED-1];
    reg [31:0] scratch[0:1023], stack[0:31];
    integer cycles=0, writes=0, i;
    wire ready=request && cycles%5!=1;
    wire [31:0] read =
        addr>=32'h40000 && addr<32'h40000+4*KWORDS ? text[(addr-32'h40000)>>2] :
        addr>=32'h01000000 && addr<32'h01000000+4*SWORDS ? source_words[(addr-32'h01000000)>>2] :
        addr>=32'h20000 && addr<32'h21000 ? scratch[addr[11:2]] :
        addr>=32'h2040 && addr<32'h20c0 ? stack[(addr-32'h2040)>>2] : 32'hxxxxxxxx;
    shama_cpu cpu(
        .clk, .rst, .mem_valid(request), .mem_we(write), .mem_addr(addr), .mem_wdata(wdata),
        .mem_wstrb(strobe), .mem_ready(ready), .mem_rdata(read),
        .time_counter(64'd0), .external_hold(1'b0), .shutdown_request(1'b0),
        .gpu_capacity_fault(1'b0), .flash_notice(1'b0), .event_valid(1'b0),
        .keyboard_shift(1'b0), .input_overflow(1'b0), .event_code(8'd0), .key_code(8'd0),
        .input_queued_count(8'd0), .controller_latched(10'd0),
        .supervisor, .halted, .fault_code(fault), .debug_pc(pc), .debug_registers(regs),
        .call_write_commit(commit_call), .data_write_commit(commit_data),
        .call_selected_word(32'd0), .data_selected_word(32'd0));
    initial begin
        $readmemh("kernel.hex", text);
        $readmemh("source.hex", source_words);
        $readmemh("expected.hex", expected);
        repeat(4) @(negedge clk);
        rst=0;
    end
    always @(posedge clk) if (!rst) begin
        cycles<=cycles+1;
        if (cycles>300000 || fault!==0 || supervisor!==1 || commit_call!==0 || commit_data!==0)
            $fatal(1,"fault %h cycles %d PC %h",fault,cycles,pc);
        if (ready && write) begin
            if (addr>=32'h20000 && addr<32'h21000) begin
                for(i=0;i<4;i=i+1) if(strobe[i])
                    scratch[addr[11:2]][i*8+:8]<=wdata[i*8+:8];
            end else if(addr>=32'h2040 && addr<32'h20c0 && strobe==15)
                stack[(addr-32'h2040)>>2]<=wdata;
            else if(addr==32'h14000+4*writes && strobe==15 && writes<EXPECTED) begin
                if (wdata!==expected[writes])
                    $fatal(1,"word %d expected %h observed %h",writes,expected[writes],wdata);
                writes<=writes+1;
            end else $fatal(1,"unexpected or out-of-range write %h",addr);
        end
        if (halted) begin
            if (writes!==EXPECTED || regs[63:32]!==4*EXPECTED || regs[95:64]!==0)
                $fatal(1,"writes=%d size=%h diagnostic=%h",writes,regs[63:32],regs[95:64]);
            $display("FLASH ASSEMBLER PASS words=%d cycles=%d",writes,cycles);
            $finish;
        end
    end
endmodule
