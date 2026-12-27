`include "shama_boot_params.svh"

// Latched direct addressing. Local physical decoders turn row_address into
// isolated word selects beside each storage tile; no rotating row seek is used.
module shama_memory_adapter #(
    parameter integer BANK_BITS = 8,
    parameter integer ROW_BITS = 10,
    parameter integer BANK_COUNT = (1 << BANK_BITS),
    // The final physical bank may be shorter than the row-address envelope.
    // Address validity must follow installed bytes, not the rounded bank count.
    parameter integer CAPACITY_BYTES = BANK_COUNT*(1 << ROW_BITS)*4,
    parameter integer GUARDED_WRITE = 0  // Production wrappers select 1 to protect native storage during startup.
)(
    input logic clk,rst,req_valid,req_we,
    input logic [31:0] req_addr,req_wdata,
    input logic [3:0] req_wstrb,
    output logic req_ready,
    output logic [31:0] req_rdata,
    output logic [BANK_COUNT-1:0] bank_select,
    output logic [ROW_BITS-1:0] row_address,
    output logic read_enable,write_commit,
    output logic [31:0] write_data,
    input logic [31:0] selected_word
);
`ifdef SHAMA_COMPACT_MEMORY
    // At acceptance (edge 0), latch the entire request with both enables low.
    // Read is active from edge 1. Edge 3 samples the delayed return. Writes
    // then get a full setup cycle, the edge 4..5 pulse and a 5..6 hold cycle.
    typedef enum logic [2:0] {
        IDLE, ADDRESS_SETTLE, READ_SETTLE, ACCESS, DATA_SETTLE, COMMIT, POST_COMMIT, RESP
    } state_t;
    state_t state;
    logic [BANK_BITS-1:0] selected_bank;
    logic [ROW_BITS-1:0] selected_row;
    logic latched_we;
    logic [3:0] written_lanes;
    logic [31:0] word_data;
    logic read_pending = 1'b0;
    logic commit_pending = 1'b0;

    for(genvar bank=0;bank<BANK_COUNT;bank=bank+1)
        assign bank_select[bank]=(BANK_COUNT==1) || selected_bank==bank;
    assign row_address=selected_row;
    assign req_ready=!rst && state==RESP;
    assign read_enable=!rst && read_pending;
    // One register holds the submitted bytes, then the merged word. The
    // response is consumed only on ready and the write bus only on commit.
    assign req_rdata=word_data;
    assign write_data=word_data;

    // The native startup guard consumes a registered pulse, never the
    // combinational state decode. Reset inhibits the physical pin directly.
    always_ff @(posedge clk)
        commit_pending <= !rst && state==DATA_SETTLE;
    if (GUARDED_WRITE) begin : guarded_write
        WRITE_GUARD gate(.A(commit_pending), .B(rst), .Y(write_commit));
    end else begin : direct_write
        assign write_commit=!rst && commit_pending;
    end

    always_ff @(posedge clk) begin
        if(rst) begin
            state<=IDLE;read_pending<=0;latched_we<=0;written_lanes<=0;
            // If reset cuts a write pulse short, leave its data and address
            // untouched at this edge. They can change on the following edge.
            if(!commit_pending) begin
                selected_bank<=0;selected_row<=0;word_data<=0;
            end
        end else case(state)
            IDLE:if(req_valid) begin
                if(req_addr>=CAPACITY_BYTES) begin word_data<=0;state<=RESP;end
                else begin
                    selected_bank<=req_addr[ROW_BITS+2+:BANK_BITS];
                    selected_row<=req_addr[2+:ROW_BITS];
                    latched_we<=req_we;
                    written_lanes<=req_we ? req_wstrb : 4'b0;
                    word_data<=req_wdata;
                    state<=ADDRESS_SETTLE;
                end
            end
            ADDRESS_SETTLE:begin read_pending<=1;state<=READ_SETTLE;end
            READ_SETTLE:state<=ACCESS;
            ACCESS:begin
                // Preserve strobed lanes in place. A zero-strobe write
                // commits the unchanged word exactly once, as before.
                for(integer lane=0;lane<4;lane=lane+1)
                    if(!written_lanes[lane]) word_data[lane*8+:8]<=selected_word[lane*8+:8];
                if(latched_we) state<=DATA_SETTLE;
                else begin read_pending<=0;state<=RESP;end
            end
            DATA_SETTLE:state<=COMMIT;
            COMMIT:state<=POST_COMMIT;
            POST_COMMIT:begin read_pending<=0;state<=RESP;end
            RESP:state<=IDLE;
            default:begin read_pending<=0;state<=IDLE;end
        endcase
    end
`else
    // Address changes occur with reads/writes disabled. A complete read-settle
    // phase precedes sampling, and a post-commit phase holds the selected word
    // after the write pulse. Core clock routing/settling remains a physical
    // timing contract, separately exercised by literal memory runtime tests.
    typedef enum logic [2:0] {
        IDLE, ADDRESS_SETTLE, READ_SETTLE, ACCESS, COMMIT, POST_COMMIT, RESP
    } state_t;
    state_t state;
    logic [BANK_BITS-1:0] selected_bank;
    logic [ROW_BITS-1:0] selected_row;
    logic latched_we;
    logic [31:0] latched_wdata,merged,response;
    logic [3:0] latched_wstrb;

    function automatic [31:0] merge_bytes(input [31:0] old_word,new_word,input [3:0] strobes);
        begin
            merge_bytes=old_word;
            for(integer lane=0;lane<4;lane=lane+1)
                if(strobes[lane]) merge_bytes[lane*8+:8]=new_word[lane*8+:8];
        end
    endfunction

    for(genvar bank=0;bank<BANK_COUNT;bank=bank+1)
        assign bank_select[bank]=selected_bank==bank;
    assign row_address=selected_row;

    assign req_ready=!rst && state==RESP;
    assign req_rdata=response;
    assign read_enable=!rst && (state==READ_SETTLE || state==ACCESS || state==COMMIT || state==POST_COMMIT);
    if (GUARDED_WRITE) begin : guarded_write
        // Stage the commit alongside merged data. The native guard has no
        // torch that can energize its output while the controller settles.
        logic commit_pending = 1'b0;
        always_ff @(posedge clk)
            commit_pending <= !rst && state == ACCESS && latched_we;
        WRITE_GUARD gate(.A(commit_pending), .B(rst), .Y(write_commit));
    end else begin : direct_write
        assign write_commit=!rst && state==COMMIT;
    end
    assign write_data=merged;

    always_ff @(posedge clk) begin
        if(rst) begin
            state<=IDLE;selected_bank<=0;selected_row<=0;latched_we<=0;
            latched_wdata<=0;latched_wstrb<=0;merged<=0;response<=0;
        end else case(state)
            IDLE:if(req_valid) begin
                if(req_addr>=CAPACITY_BYTES) begin response<=0;state<=RESP;end
                else begin
                    selected_bank<=req_addr[ROW_BITS+2+:BANK_BITS];
                    selected_row<=req_addr[2+:ROW_BITS];
                    latched_we<=req_we;latched_wdata<=req_wdata;latched_wstrb<=req_wstrb;
                    state<=ADDRESS_SETTLE;
                end
            end
            ADDRESS_SETTLE:state<=READ_SETTLE;
            READ_SETTLE:state<=ACCESS;
            ACCESS:begin
                if(latched_we) begin
                    merged<=merge_bytes(selected_word,latched_wdata,latched_wstrb);
                    response<=merge_bytes(selected_word,latched_wdata,latched_wstrb);
                    state<=COMMIT;
                end else begin response<=selected_word;state<=RESP;end
            end
            COMMIT:state<=POST_COMMIT;
            POST_COMMIT:state<=RESP;
            // A one-cycle completion allows a master to retain req_valid and
            // advance its address on ready without repeating the old write.
            RESP:state<=IDLE;
            default:state<=IDLE;
        endcase
    end
`endif
endmodule

module shama_cache_adapter(
    input  logic clk,rst,
    input  logic req_valid,req_we,
`ifdef SHAMA_WORD_LINKS
    input  logic [9:0] req_addr,
`else
    input  logic [31:0] req_addr,
`endif
    input  logic [31:0] req_wdata,
    input  logic [3:0] req_wstrb,
    output logic req_ready,
    output logic [31:0] req_rdata,
    output logic [`SHAMA_CACHE_BANKS-1:0] bank_select,
    output logic [9:0] row_address,
    output logic read_enable,write_commit,
    output logic [31:0] write_data,
    input  logic [31:0] selected_word
);
`ifdef SHAMA_WORD_LINKS
    wire [31:0] byte_address = {20'b0,req_addr,2'b00};
`else
    wire [31:0] byte_address = req_addr;
`endif
    // Keep the bank field legal for a single physical bank. Capacity checking
    // guarantees its selected value is zero; synthesis can fold it away.
    shama_memory_adapter #(.BANK_BITS((`SHAMA_CACHE_BANKS > 1) ? $clog2(`SHAMA_CACHE_BANKS) : 1),.ROW_BITS(10),.BANK_COUNT(`SHAMA_CACHE_BANKS),.CAPACITY_BYTES(`SHAMA_CACHE_BYTES),.GUARDED_WRITE(1)) u(
        .clk,.rst,.req_valid,.req_we,.req_addr(byte_address),.req_wdata,.req_wstrb,
        .req_ready,.req_rdata,.bank_select,.row_address,.read_enable,
        .write_commit,.write_data,.selected_word
    );
endmodule


module shama_ram_adapter(
    input  logic clk,rst,
    input  logic req_valid,req_we,
`ifdef SHAMA_WORD_LINKS
    input  logic [14:0] req_addr,
`else
    input  logic [31:0] req_addr,
`endif
    input  logic [31:0] req_wdata,
    input  logic [3:0] req_wstrb,
    output logic req_ready,
    output logic [31:0] req_rdata,
    output logic [`SHAMA_RAM_BANKS-1:0] bank_select,
    output logic [9:0] row_address,
    output logic read_enable,write_commit,
    output logic [31:0] write_data,
    input  logic [31:0] selected_word
);
`ifdef SHAMA_WORD_LINKS
    wire [31:0] byte_address = {15'b0,req_addr,2'b00};
`else
    wire [31:0] byte_address = req_addr;
`endif
    shama_memory_adapter #(.BANK_BITS((`SHAMA_RAM_BANKS > 1) ? $clog2(`SHAMA_RAM_BANKS) : 1),.ROW_BITS(10),.BANK_COUNT(`SHAMA_RAM_BANKS),.CAPACITY_BYTES(`SHAMA_RAM_BYTES),.GUARDED_WRITE(1)) u(
        .clk,.rst,.req_valid,.req_we,.req_addr(byte_address),.req_wdata,.req_wstrb,
        .req_ready,.req_rdata,.bank_select,.row_address,.read_enable,
        .write_commit,.write_data,.selected_word
    );
endmodule


module shama_flash_adapter(
    input  logic clk,rst,
    input  logic req_valid,req_we,
`ifdef SHAMA_WORD_LINKS
    input  logic [15:0] req_addr,
`else
    input  logic [31:0] req_addr,
`endif
    input  logic [31:0] req_wdata,
    input  logic [3:0] req_wstrb,
    output logic req_ready,
    output logic [31:0] req_rdata,
    output logic [`SHAMA_FLASH_BANKS-1:0] bank_select,
    output logic [9:0] row_address,
    output logic read_enable,write_commit,
    output logic [31:0] write_data,
    input  logic [31:0] selected_word
);
`ifdef SHAMA_WORD_LINKS
    wire [31:0] byte_address = {14'b0,req_addr,2'b00};
`else
    wire [31:0] byte_address = req_addr;
`endif
    shama_memory_adapter #(.BANK_BITS((`SHAMA_FLASH_BANKS > 1) ? $clog2(`SHAMA_FLASH_BANKS) : 1),.ROW_BITS(10),.BANK_COUNT(`SHAMA_FLASH_BANKS),.CAPACITY_BYTES(`SHAMA_FLASH_BYTES),.GUARDED_WRITE(1)) u(
        .clk,.rst,.req_valid,.req_we,.req_addr(byte_address),.req_wdata,.req_wstrb,
        .req_ready,.req_rdata,.bank_select,.row_address,.read_enable,
        .write_commit,.write_data,.selected_word
    );
endmodule


module shama_vram_adapter(
    input  logic clk,rst,
    input  logic req_valid,req_we,
`ifdef SHAMA_WORD_LINKS
    input  logic [12:0] req_addr,
`else
    input  logic [31:0] req_addr,
`endif
    input  logic [31:0] req_wdata,
    input  logic [3:0] req_wstrb,
    output logic req_ready,
    output logic [31:0] req_rdata,
    output logic [`SHAMA_VRAM_BANKS-1:0] bank_select,
    output logic [9:0] row_address,
    output logic read_enable,write_commit,
    output logic [31:0] write_data,
    input  logic [31:0] selected_word
);
`ifdef SHAMA_WORD_LINKS
    wire [31:0] byte_address = {17'b0,req_addr,2'b00};
`else
    wire [31:0] byte_address = req_addr;
`endif
    shama_memory_adapter #(.BANK_BITS((`SHAMA_VRAM_BANKS > 1) ? $clog2(`SHAMA_VRAM_BANKS) : 1),.ROW_BITS(10),.BANK_COUNT(`SHAMA_VRAM_BANKS),.CAPACITY_BYTES(`SHAMA_VRAM_BYTES),.GUARDED_WRITE(1)) u(
        .clk,.rst,.req_valid,.req_we,.req_addr(byte_address),.req_wdata,.req_wstrb,
        .req_ready,.req_rdata,.bank_select,.row_address,.read_enable,
        .write_commit,.write_data,.selected_word
    );
endmodule

`include "shama_native_cells.svh"
