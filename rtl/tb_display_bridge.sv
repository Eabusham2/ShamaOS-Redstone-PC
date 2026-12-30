module tb_display_bridge;
    localparam integer W=8;
    localparam integer H=3;
    logic clk=0,rst=1;
    logic pixel_valid=0,pixel_data=0,pixel_ready,pixel_drained;
    logic [$clog2(W*H)-1:0] pixel_index=0;
    logic [W-1:0] row_data;
    logic [$clog2(H)-1:0] row_index;
    logic row_commit;
    logic row_ready=1;
    always #5 clk=~clk;

    shama_display_bridge #(.WIDTH(W),.HEIGHT(H)) dut(
        .clk,.rst,.pixel_valid,.pixel_index,.pixel_data,.pixel_ready,.pixel_drained,
        .row_data,.row_index,.row_commit,.row_ready
    );

    integer i;
    integer commits=0;
    always @(posedge clk) if(row_commit) begin
        commits=commits+1;
        // H=3 has its top physical row at even Y, so rows zero and two
        // invert. The real H=180 panel instead inverts logical odd rows.
        if(row_index==0 && row_data!==8'b01010101) begin
            $display("bridge row0 fail %b",row_data);$fatal(1);
        end
        if(row_index==1 && row_data!==8'b01010101) begin
            $display("bridge row1 fail %b",row_data);$fatal(1);
        end
    end

    task automatic sendbit(input logic b,input integer idx);
        begin
            while(!pixel_ready) @(posedge clk);
            @(negedge clk);pixel_valid<=1;pixel_data<=b;pixel_index<=idx;
            @(negedge clk);pixel_valid<=0;
            if(pixel_drained) $fatal(1,"accepted pixel retired before its row commit");
        end
    endtask

    initial begin
        repeat(3) @(posedge clk);rst<=0;
        for(i=0;i<8;i=i+1) sendbit(i[0] ? 1'b1 : 1'b0,i);
        for(i=0;i<8;i=i+1) sendbit(i[0] ? 1'b0 : 1'b1,8+i);
        repeat(10) @(posedge clk);
        if(commits!=2) begin $display("commit count %0d",commits);$fatal(1);end
        if(!pixel_drained) $fatal(1,"bridge failed to drain after both row commits");
        $display("DISPLAY BRIDGE PASS");
        $finish;
    end
endmodule

// Exercise the full scan path from a GPU MMIO command through the real memory
// adapter to the physical panel's 320-bit row interface.
module tb_frame_scanout;
    localparam integer WIDTH=320, HEIGHT=180, WORDS_PER_ROW=WIDTH/32;
    localparam integer FRAME_WORDS=HEIGHT*WORDS_PER_ROW;

    logic clk=0, rst=1, mmio_valid=0;
    logic [11:0] mmio_addr=0;
    logic [31:0] mmio_wdata=0;
    wire mmio_ready,busy,vram_valid,vram_we,vram_ready;
    wire [14:0] vram_addr;
    wire [31:0] vram_rdata,vram_wdata;
    wire [3:0] vram_wstrb;
    wire [7:0] bank_select;
    wire [9:0] row_address;
    wire disp_valid,disp_ready,disp_drained,row_commit;
`ifdef SHAMA_GUARDED_PANEL
    wire [7:0] disp_row;
    wire [3:0] disp_column;
    wire [15:0] disp_index=disp_row*WIDTH+disp_column*32;
    wire [HEIGHT-1:0] row_select;
`else
    wire [15:0] disp_index;
`endif
    wire [31:0] disp_data;
    wire [WIDTH-1:0] row_data;
    wire [7:0] row_index;

    always #5 clk=~clk;
`ifdef SHAMA_PRIVATE_GPU_QUEUE
    wire [7:0] queue_row_address;
    wire [127:0] queue_write_data,queue_selected_word;
    wire queue_write_commit;
    queue_test_banks banks(.*);
`endif
    shama_gpu gpu(
`ifdef SHAMA_PRIVATE_GPU_QUEUE
        .queue_row_address,.queue_write_data,.queue_write_commit,.queue_selected_word,
`endif
`ifdef SHAMA_GUARDED_PANEL
        .disp_row,.disp_column,
`else
        .disp_index,
`endif
        .clk,.rst,.mmio_valid,.mmio_we(1'b1),.mmio_addr,.mmio_wdata,.mmio_wstrb(4'hf),.mmio_ready,
        .vram_valid,.vram_we,.vram_addr,.vram_wdata,.vram_wstrb,.vram_ready,.vram_rdata,
        .disp_valid,.disp_data,.disp_ready,.disp_drained,.busy,.clear_capacity_fault(1'b0)
    );

    // Address-dependent data exposes skipped reads and ordering errors at
    // the physical row outputs.
    function automatic [31:0] frame_word(input integer index);
        frame_word=(32'hbeadcafe ^ index)*32'h27d4eb2d;
    endfunction

    logic [31:0] selected_word;
    always_comb begin
        case(bank_select)
            8'b00000001: selected_word=frame_word(row_address);
            8'b00000010: selected_word=frame_word(1024+row_address);
            default: selected_word='x;
        endcase
    end
    shama_vram_adapter vram(
        .clk,.rst,.req_valid(vram_valid),.req_we(vram_we),
`ifdef SHAMA_GUARDED_PANEL
        .req_addr(vram_addr[14:2]),
`else
        .req_addr({17'd0,vram_addr}),
`endif
        .req_wdata(vram_wdata),.req_wstrb(vram_wstrb),.req_ready(vram_ready),.req_rdata(vram_rdata),
        .bank_select,.row_address,.selected_word
    );

    integer cycles=0;
    bit stall_panel,hold_final_row;
    bit release_final_row=0;
    wire row_ready=(!stall_panel || cycles%73>=37) &&
                   (!hold_final_row || row_index!=HEIGHT-1 || release_final_row);
    shama_display_bridge bridge(
        .clk,.rst,.pixel_valid(disp_valid),.pixel_data(disp_data),
`ifdef SHAMA_GUARDED_PANEL
        .pixel_row(disp_row),.pixel_column(disp_column),.row_select,
`else
        .pixel_index(disp_index),
`endif
        .pixel_ready(disp_ready),.pixel_drained(disp_drained),.row_data,.row_index,.row_commit,.row_ready
    );

    bit measuring=0,word_stalled=0,row_pending=0,previous_row_ready=0;
    integer scan_cycles=0,reads=0,beats=0,rows=0,stall_cycles=0;
    logic [15:0] held_index;
    logic [31:0] held_word;
    logic [7:0] held_row_index;
    logic [WIDTH-1:0] held_row_data;
    always @(posedge clk) begin
        cycles<=cycles+1;
        previous_row_ready<=row_ready;
        if(measuring) scan_cycles=scan_cycles+1;
        if(!rst) begin
`ifdef SHAMA_GUARDED_PANEL
            if(row_select!==(row_commit ? (180'b1<<row_index) : 180'b0))
                $fatal(1,"incorrect guarded row strobe");
            if(disp_valid && (disp_row!==beats/10 || disp_column!==beats%10))
                $fatal(1,"unexpected direct display address %d/%d",disp_row,disp_column);
`endif
            if(vram_valid && vram_ready) begin
                if(vram_we || vram_addr!==4*reads)
                    $fatal(1,"VRAM read %0d used address %h (write=%b)",reads,vram_addr,vram_we);
                reads=reads+1;
            end
            if(word_stalled && (!disp_valid || {disp_index,disp_data}!=={held_index,held_word}))
                $fatal(1,"GPU changed scanout while the bridge held ready low");
            if(row_pending && {row_index,row_data}!=={held_row_index,held_row_data})
                $fatal(1,"bridge changed a completed row before the panel accepted it");
            row_pending<=!disp_ready;
            if(!disp_ready) begin
                held_row_index<=row_index;
                held_row_data<=row_data;
            end
            word_stalled<=disp_valid && !disp_ready;
            if(disp_valid && !disp_ready) begin
                stall_cycles=stall_cycles+1;
                held_index<=disp_index;
                held_word<=disp_data;
            end
            if(disp_valid && disp_ready) begin
                if(disp_index!==32*beats || disp_data!==frame_word(beats))
                    $fatal(1,"word %0d index %0d data %h",beats,disp_index,disp_data);
                beats=beats+1;
            end
            if(row_commit) begin
                if(!previous_row_ready || row_index!==rows[7:0])
                    $fatal(1,"unexpected row %0d, expected %0d",row_index,rows);
                for(integer word=0;word<WORDS_PER_ROW;word=word+1) begin
                    if(row_data[word*32+:32] !== (frame_word(rows*WORDS_PER_ROW+word) ^ {32{rows[0]}}))
                        $fatal(1,"incorrect panel data at row %0d word %0d",rows,word);
                end
                rows=rows+1;
            end
        end
        if(cycles>100000) $fatal(1,"full-frame scanout timed out");
    end

    task automatic write_mmio(input [11:0] address,input [31:0] value);
        @(negedge clk);
        mmio_valid=1;mmio_addr=address;mmio_wdata=value;
        @(posedge clk);
        if(!mmio_ready) $fatal(1,"GPU rejected scanout command");
        @(negedge clk);mmio_valid=0;
    endtask

    initial begin
        stall_panel=$test$plusargs("STALL_PANEL");
        hold_final_row=$test$plusargs("STALL_FINAL_ROW");
        repeat(3) @(negedge clk);
        rst=0;
        write_mmio(12'h004,32'h15); // PUSH_DIRTY after reset presents the complete front frame.
        write_mmio(12'h028,32'd1);
        wait(gpu.state==gpu.ST_PUSH_FIND);
        measuring=1;
        if(hold_final_row) begin
            write_mmio(12'h004,32'h16); // FENCE must wait for the panel's final commit.
            write_mmio(12'h028,32'd1);
        end
        if(hold_final_row) begin
            wait(beats==FRAME_WORDS);
            repeat(32) @(negedge clk);
            if(!busy || gpu.fence_count!=0 || rows!=HEIGHT-1 || disp_ready)
                $fatal(1,"final row escaped fence: busy=%b fence=%0d rows=%0d ready=%b",
                       busy,gpu.fence_count,rows,disp_ready);
            release_final_row=1;
        end
        wait(!busy);
        if(!disp_drained || row_commit || rows!=HEIGHT)
            $fatal(1,"GPU completed before the display retired its final row");
        measuring=0;
        wait(rows==HEIGHT);
        repeat(3) @(negedge clk);
        if(reads!=FRAME_WORDS || beats!=FRAME_WORDS || rows!=HEIGHT)
            $fatal(1,"full frame used %0d reads, %0d accepted words and %0d rows",reads,beats,rows);
        if(hold_final_row && gpu.fence_count!=1)
            $fatal(1,"final row did not retire exactly one fence");
        // One find cycle per row plus its terminating check, five adapter
        // cycles per VRAM read, one output beat per word, then two cycles for
        // the final row commit pulse to retire before returning idle.
        if(!stall_panel && !hold_final_row && scan_cycles!=HEIGHT+1+FRAME_WORDS*6+2)
            $fatal(1,"plain full frame took %0d core cycles",scan_cycles);
        if(stall_panel && stall_cycles==0)
            $fatal(1,"panel backpressure did not reach the GPU");
        $display("FULL FRAME SCANOUT PASS reads=%0d beats=%0d rows=%0d cycles=%0d stalls=%0d",
                 reads,beats,rows,scan_cycles,stall_cycles);
        $finish;
    end
endmodule
