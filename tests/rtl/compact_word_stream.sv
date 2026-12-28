// Hold req_valid continuously across ready handshakes. The same passive
// read-return and persistent write model is used by compact_session.sv.
`include "shama_boot_params.svh"
module compact_word_stream #(parameter integer KIND=0);
    localparam integer BANKS=KIND==0 ? `SHAMA_CACHE_BANKS :
                             KIND==1 ? `SHAMA_RAM_BANKS :
                             KIND==2 ? `SHAMA_FLASH_BANKS : `SHAMA_VRAM_BANKS;
    localparam integer WORDS=BANKS*1024;
    logic clk=0,rst=1,req_valid=0,req_we=0;
    logic [15:0] address=0;
    logic [31:0] req_wdata=0;
    logic [3:0] req_wstrb=0;
    wire [BANKS-1:0] bank_select;
    wire [9:0] row_address;
    wire [31:0] write_data,req_rdata,selected_word;
    wire req_ready,write_commit,read_enable;
    always #5 clk=~clk;
    if(KIND==0) shama_cache_adapter dut(.req_addr(address[10:0]),.*);
    else if(KIND==1) shama_ram_adapter dut(.req_addr(address[14:0]),.*);
    else if(KIND==2) shama_flash_adapter dut(.req_addr(address),.*);
    else shama_vram_adapter dut(.req_addr(address[12:0]),.*);
    shama_persistent_bank_model #(.BANKS(BANKS)) storage(.*);

    integer elapsed=0,ack=0,expected_writes=0;
    always @(posedge clk) if(!rst) begin
        elapsed<=elapsed+1;
        if(req_ready) ack<=ack+1;
        if(!req_valid || elapsed>2000) $fatal(1,"broken stream");
    end
    task automatic transfer(input integer word_number, input bit wr,
                            input [3:0] mask, input [31:0] value,expected);
        integer latency;
        begin
            @(negedge clk);
            req_valid=1;req_we=wr;req_wdata=value;req_wstrb=mask;address=word_number;
            latency=wr ? ((&mask) ? 4 : 6) : 3;
            for(integer phase=0;phase<=latency;phase++) begin
                @(posedge clk);#1;
                if(row_address!==word_number%1024 || bank_select[word_number/1024]!==1 ||
                   !$onehot(bank_select)) $fatal(1,"wrong selection");
                if(read_enable!==(phase>=1 && phase<latency) ||
                   write_commit!==(wr && phase==latency-2) || req_ready!==(phase==latency))
                    $fatal(1,"phase error at word %d, phase %d",word_number,phase);
            end
            if(req_rdata!==expected) $fatal(1,"incorrect return %h, expected %h",req_rdata,expected);
            if(wr) expected_writes++;
            if(storage.memory[word_number]!==expected || storage.committed_writes!==expected_writes)
                $fatal(1,"missing or duplicate commit");
            @(posedge clk);#1;
            if(req_ready || write_commit || read_enable) $fatal(1,"duplicate acknowledgement");
        end
    endtask
    initial begin
        repeat(3) @(posedge clk);#1;
        rst=0;
        // Each bank's last word and the next bank's first word use distinct
        // lanes. The intervening byte write must not damage either neighbor.
        for(integer b=0;b<BANKS;b++) begin
            transfer(1024*b,1,15,32'h56780000+b,32'h56780000+b);
            transfer(1024*b+1023,1,15,32'h12340000+b,32'h12340000+b);
            transfer(1024*b+1023,1,4'b0100,32'h00ab0000,32'h12ab0000+b);
            transfer(1024*b,0,15,32'hffffffff,32'h56780000+b);
            transfer(1024*b+1023,0,0,0,32'h12ab0000+b);
        end
        if(elapsed!==BANKS*(6+6+8+5+5) || ack!==5*BANKS || expected_writes!==3*BANKS)
            $fatal(1,"stream latency or count mismatch");
        $display("STREAM PASS banks=%0d clocks=%0d",BANKS,elapsed);
        $finish;
    end
endmodule
