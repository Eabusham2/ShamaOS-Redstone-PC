// Compare transactions, commits and core edges from dispatch through
// return to idle. Use the real private queue and compact VRAM adapter.
module gpu_raster_latency;
    logic clk=0,rst=1,mmio_valid=0;
    logic [11:0] mmio_addr=0;
    logic [31:0] mmio_wdata=0;
    wire mmio_ready,busy,capacity_fault,disp_valid;
    wire [7:0] queue_row_address;
    wire [127:0] queue_write_data,queue_selected_word;
    wire queue_write_commit;
    wire vram_valid,vram_we,vram_ready,write_commit;
    wire [14:0] vram_addr;
    wire [31:0] vram_rdata,vram_wdata,write_data;
    wire [3:0] vram_wstrb;
    wire [7:0] bank_select;
    wire [9:0] row_address;
    reg [31:0] memory[0:8191],previous[0:8191];
    wire [2:0] bank={|(bank_select & 8'hf0),|(bank_select & 8'hcc),|(bank_select & 8'haa)};
    wire [12:0] address={bank,row_address};
    always #5 clk=~clk;
    queue_test_banks banks(.*);
    shama_gpu gpu(
        .clk,.rst,.queue_row_address,.queue_write_data,.queue_write_commit,.queue_selected_word,
        .mmio_valid,.mmio_we(1'b1),.mmio_addr,.mmio_wdata,.mmio_wstrb(4'hf),.mmio_ready,
        .vram_valid,.vram_we,.vram_addr,.vram_wdata,.vram_wstrb,.vram_ready,.vram_rdata,
        .disp_valid,.disp_ready(1'b1),.disp_drained(1'b1),.busy,.capacity_fault,.clear_capacity_fault(1'b0)
    );
    shama_vram_adapter adapter(
        .clk,.rst,.req_valid(vram_valid),.req_we(vram_we),.req_addr(vram_addr[14:2]),
        .req_wdata(vram_wdata),.req_wstrb(vram_wstrb),.req_ready(vram_ready),.req_rdata(vram_rdata),
        .bank_select,.row_address,.write_commit,.write_data,.selected_word(memory[address])
    );
    integer cycle=0,reads=0,writes=0,commits=0;
    always @(posedge clk) begin
        cycle=cycle+1;
        if(cycle>150000 || disp_valid || capacity_fault || gpu.queue_error)
            $fatal(1,"timeout, unexpected scanout or command error");
        if(write_commit) begin
            if(!vram_valid || !vram_we || write_data!==vram_wdata ||
               address!==vram_addr[14:2] || bank_select!==(8'b1<<bank))
                $fatal(1,"invalid VRAM commit");
            memory[address]<=write_data;
            commits=commits+1;
        end
        if(vram_valid && vram_ready) begin
            if(vram_we) writes=writes+1;
            else reads=reads+1;
        end
    end
    task automatic write_mmio(input integer addr,value);
        @(negedge clk);mmio_valid=1;mmio_addr=addr;mmio_wdata=value;
        @(posedge clk);while(!mmio_ready) @(posedge clk);
        @(negedge clk);mmio_valid=0;
    endtask
    task automatic measure(input string label,input integer op,a,b,c,d,e);
        integer start;
        begin
            write_mmio(8,a);write_mmio(12,b);write_mmio(16,c);
            write_mmio(20,d);write_mmio(24,e);
            write_mmio(4,op);write_mmio(40,1);
            wait(gpu.state==gpu.ST_DISPATCH);
            @(negedge clk);start=cycle;reads=0;writes=0;commits=0;
            wait(!busy);
            @(negedge clk);
            if(commits!=writes) $fatal(1,"write handshake and commit counts differ");
            $display("RASTER %s %0d %0d %0d",label,cycle-start,reads,writes);
            // Emit the complete difference from the preceding checkpoint.
            // The paired runs must change exactly the same words.
            $write("CHANGES %s",label);
            for(integer i=0;i<8192;i++) begin
                if((^memory[i])===1'bx) $fatal(1,"unknown VRAM word");
                if(memory[i]!==previous[i]) $write(" %0d=%h",i,memory[i]);
                previous[i]=memory[i];
            end
            $display("");
        end
    endtask
    initial begin
        for(integer i=0;i<8192;i++) begin
            if(i<3600) memory[i]=32'h55555555;
            else if(i<3664) memory[i]=32'h476d3857;
            else memory[i]=32'h01fe0300;
            previous[i]=memory[i];
        end
        repeat(3) @(negedge clk); rst=0;
        if(gpu.SERIAL_RASTER) begin
            // Interrupt the shared word register while it holds a product.
            // No VRAM request may precede validation or survive reset.
            write_mmio(20,31);write_mmio(24,33);
            write_mmio(4,gpu.GPU_BLIT);write_mmio(40,1);
            wait(gpu.product_step==4);
            @(negedge clk);rst=1;
            repeat(3) @(negedge clk);
            if(busy || vram_valid || commits || reads || writes || gpu.product_step!=0)
                $fatal(1,"interrupted multiply escaped reset");
            rst=0;
        end
        measure("full_copy",gpu.GPU_COPY_BUFFER,0,0,0,0,0);
        measure("pixel",gpu.GPU_CLEAR_PIXEL,18,42,0,0,0);
        measure("one_word",gpu.GPU_COPY_BUFFER,0,0,0,0,0);
        measure("clean",gpu.GPU_COPY_BUFFER,0,0,0,0,0);
        measure("glyph",gpu.GPU_DRAW_CHAR,87,4,0,0,0);
        measure("split",gpu.GPU_DRAW_CHAR,87,30,7,0,0);
        measure("text",gpu.GPU_DRAW_TEXT,1,12,29,14,0);
        measure("blit",gpu.GPU_BLIT,0,64,22,32,8);
        measure("sprite",gpu.GPU_SPRITE,3,31,31,33,3);
        measure("one_blit",gpu.GPU_BLIT,1,17,33,1,1);
        measure("tiny_sprite",gpu.GPU_SPRITE,3,-100,-100,2,2);
        measure("word_fill",gpu.GPU_FILL_RECT,0,35,32,1,0);
        measure("edge_fill",gpu.GPU_FILL_RECT,1,36,94,5,0);
        measure("circle",gpu.GPU_CIRCLE,48,82,40,0,0);
        measure("dot",gpu.GPU_CIRCLE,0,0,0,0,0);
        measure("small_circle",gpu.GPU_CIRCLE,0,0,2,0,0);
        measure("offscreen",gpu.GPU_CIRCLE,-1024,-1024,512,0,0);
        // A one-point clipped bounding box has no traversal to offset
        // the iterative square. Keep its setup cost visible in the report.
        measure("corner",gpu.GPU_CIRCLE,-4,-4,4,0,0);
        measure("edge_ring",gpu.GPU_CIRCLE,-1,181,3,0,0);
        measure("right_ring",gpu.GPU_CIRCLE,322,-1,4,0,0);
        measure("far_corner",gpu.GPU_CIRCLE,831,691,512,0,0);
        measure("large_clip",gpu.GPU_CIRCLE,-511,-511,512,0,0);
        measure("horizontal",gpu.GPU_LINE,319,129,0,129,0);
        measure("shallow",gpu.GPU_LINE,0,130,319,149,0);
        measure("vertical",gpu.GPU_LINE,7,179,7,140,0);
        measure("fence",gpu.GPU_FENCE,0,0,0,0,0);
        if(gpu.fence_count!==1) $fatal(1,"lost fence");
        $finish;
    end
endmodule
