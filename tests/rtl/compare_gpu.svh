// Included in the standard GPU scenario bench for a side-by-side comparison.
    wire [7:0] queue_row_address;
    wire [127:0] queue_write_data,queue_selected_word;
    wire queue_write_commit;
    queue_test_banks banks(.*);
    wire ref_ready,ref_valid,ref_we,ref_disp,ref_busy,ref_fault,ref_commit;
    wire [31:0] ref_rdata,ref_wdata;
    wire [14:0] ref_addr;
    wire [3:0] ref_wstrb;
    wire [15:0] ref_index;
    wire [SCAN_BITS-1:0] ref_data;
    wire [7:0] ref_qaddr;
    wire [127:0] ref_qdata;
    gold_gpu #(.WIDTH(WIDTH),.HEIGHT(HEIGHT),.QUEUE_DEPTH(QUEUE_DEPTH)) trusted(
      .mmio_ready(ref_ready),.mmio_rdata(ref_rdata),.vram_valid(ref_valid),.vram_we(ref_we),
      .vram_addr(ref_addr),.vram_wdata(ref_wdata),.vram_wstrb(ref_wstrb),.disp_valid(ref_disp),
      .disp_index(ref_index),.disp_data(ref_data),.busy(ref_busy),.capacity_fault(ref_fault),
      .queue_row_address(ref_qaddr),.queue_write_data(ref_qdata),.queue_write_commit(ref_commit),.*);
    // The new bridge carries a row and column. Reconstruct its index
    // on every valid transfer, including all stalled beats. Idle wires
    // have no consumer and the compact renderer reuses their registers.
    always @(posedge clk) if(!rst) begin
        if((dut.state==dut.ST_DISPATCH && dut.current!==trusted.current) ||
           (dut.state!=dut.ST_IDLE && dut.cur_op!==trusted.cur_op) ||
           {mmio_ready, mmio_rdata, vram_valid, vram_we, vram_addr, vram_wdata,vram_wstrb,
            disp_valid,(disp_valid ? {disp_index,disp_data} : {(16+SCAN_BITS){1'b0}}),busy,capacity_fault,
            queue_row_address,queue_write_data,queue_write_commit,dut.state,
            dut.buffer_diff_rows,dut.pending_centers} !==
           {ref_ready,ref_rdata,ref_valid,ref_we,ref_addr,ref_wdata,ref_wstrb,ref_disp,(ref_disp ? {ref_index,ref_data} : {(16+SCAN_BITS){1'b0}}),
            ref_busy,ref_fault,ref_qaddr,ref_qdata,ref_commit,trusted.state,
            trusted.buffer_diff_rows,trusted.pending_centers}) begin
          $display("expected addr=%x data=%x out=%x state %d",ref_addr,ref_wdata,ref_data,trusted.state);
          $fatal(1,"divergence at clock %d addr=%x data=%x out=%x state %d",cycle,vram_addr,vram_wdata,disp_data,dut.state);
        end
    end
    final $display("paired cycles=%0d",cycle);
