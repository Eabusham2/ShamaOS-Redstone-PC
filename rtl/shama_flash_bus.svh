// Single CPU master. Instruction fetches use the flash adapter, the same
// path as normal data. The GPU retains its own independent VRAM adapter.
// Only row/bank controllers, the STEP receipt and small MMIO latches remain.
wire cpu_active = cpu_mem_valid && !shutdown_ready;
wire is_cache = cpu_mem_addr <= CACHE_END;
wire is_backing = supervisor && cpu_mem_addr[31:12] == 20'h00020;
wire is_ram = (cpu_mem_addr <= RAM_END && !is_cache) || is_backing;
wire is_flash = cpu_mem_addr >= FLASH_BASE && cpu_mem_addr <= FLASH_END;
wire is_kernel = supervisor && cpu_mem_addr[31:16] == 16'h0004;
wire is_gpu = cpu_mem_addr >= GPU_BASE && cpu_mem_addr <= GPU_END;
wire [31:0] flash_offset = cpu_mem_addr - FLASH_BASE;
wire [31:0] os_offset = `SHAMA_OS_FLASH + {16'd0,cpu_mem_addr[15:0]};
wire immutable = (flash_offset >= `SHAMA_OS_FLASH &&
                  flash_offset < `SHAMA_OS_FLASH + `SHAMA_OS_BYTES) ||
                 (flash_offset >= `SHAMA_BUNDLE_FLASH_OFFSET &&
                  flash_offset < `SHAMA_BUNDLE_FLASH_OFFSET + `SHAMA_BUNDLE_BYTES);
// Never revoke an access already admitted by the adapter. The journal,
// recovery and deletion routines are privileged while the foreground is not.
assign raw_flash_write_blocked = cpu_active && is_flash && cpu_mem_we && !bus_owner[0] &&
    (immutable || (!supervisor && (flash_write_protected || flash_offset < `SHAMA_BUNDLE_FLASH_OFFSET)));

assign cache_req_valid = cpu_active && is_cache;
assign cache_req_we = cpu_mem_we;
assign cache_req_addr = cpu_mem_addr;
assign cache_req_wdata = cpu_mem_wdata;
assign cache_req_wstrb = cpu_mem_wstrb;

assign ram_req_valid = cpu_active && is_ram;
assign ram_req_we = cpu_mem_we;
assign ram_req_addr = is_backing ? {20'd0,cpu_mem_addr[11:0]} : cpu_mem_addr;
assign ram_req_wdata = cpu_mem_wdata;
assign ram_req_wstrb = cpu_mem_wstrb;

assign flash_req_valid = cpu_active && (is_kernel || is_flash) && !raw_flash_write_blocked;
assign flash_req_we = cpu_mem_we && !is_kernel;
assign flash_req_addr = is_kernel ? os_offset : flash_offset;
assign flash_req_wdata = cpu_mem_wdata;
assign flash_req_wstrb = cpu_mem_wstrb;

assign gpu_mmio_valid = cpu_active && is_gpu;
assign gpu_mmio_we = cpu_mem_we;
assign gpu_mmio_addr = cpu_mem_addr[11:0];
assign gpu_mmio_wdata = cpu_mem_wdata;
assign gpu_mmio_wstrb = cpu_mem_wstrb;

wire [31:0] io_value = cpu_mem_addr == INPUT_BASE + 16 ? debug_lifecycle :
                       cpu_mem_addr == INPUT_BASE + 40 ? {28'd0,flash_notice,gpu_capacity_fault,
                                                         shutdown_pending,power_switch} : 0;
assign cpu_mem_ready = cpu_active &&
    (is_cache ? cache_req_ready : is_ram ? ram_req_ready :
     (is_kernel || is_flash) ? (raw_flash_write_blocked || flash_req_ready) :
     is_gpu ? gpu_mmio_ready : 1'b1);
assign cpu_mem_rdata = is_cache ? cache_req_rdata : is_ram ? ram_req_rdata :
                       (is_kernel || is_flash) ? flash_req_rdata : is_gpu ? gpu_mmio_rdata : io_value;

// Preserve the real remote STEP receipt, now sampling whether the sole
// master owns a transaction that must not be interrupted by a guard.
(* keep *) wire [2:0] bus_owner_next = {2'b0,!rst && cpu_active && !cpu_mem_ready};
assign bus_owner[2:1] = 0;
DFF_CLOCK_RECEIPT bus_owner_receipt(
    .C(core_clk), .D(bus_owner_next[0]), .Q(bus_owner[0]), .Y(core_clk_received)
);
always_ff @(posedge core_clk_received)
    step_delivered_ticket <= step_issue_ticket;

logic was_on;
wire finished_store = cpu_mem_ready && cpu_mem_we && supervisor && (&cpu_mem_wstrb);
wire control = finished_store && cpu_mem_addr == INPUT_BASE + 36;
// One-shot requests survive an instruction, a stalled adapter and a
// paused CPU. Only a completed supervisor store acknowledges them.
always_ff @(posedge core_clk) begin
    if (rst) begin
        was_on <= 0;
        shutdown_pending <= 0;
        shutdown_ready <= 0;
        flash_notice <= 0;
        clear_gpu_capacity_fault <= 0;
        debug_app <= 0;
        debug_lifecycle <= 0;
        debug_ram_used <= 0;
        debug_cache_used <= 0;
        debug_flash_used <= 0;
        flash_write_protected <= 0;
    end else begin
        was_on <= power_switch;
        if (was_on && !power_switch) shutdown_pending <= 1;
        else if (control && cpu_mem_wdata[1]) shutdown_pending <= 0;
        if (control && cpu_mem_wdata[0]) shutdown_ready <= 1;
        clear_gpu_capacity_fault <= control && cpu_mem_wdata[2];
        if (raw_flash_write_blocked && !supervisor) flash_notice <= 1;
        else if (control && cpu_mem_wdata[3]) flash_notice <= 0;
        // The OS owns these RAM words. The panel mirrors completed
        // word stores, so it never displays an uncommitted request.
        if (finished_store) case (cpu_mem_addr)
            32'h2100: debug_app <= cpu_mem_wdata[3:0];
            32'h2104: debug_flash_used <= cpu_mem_wdata;
            32'h2108: flash_write_protected <= cpu_mem_wdata[0];
            32'h210c: debug_ram_used <= cpu_mem_wdata;
            32'h2110: debug_cache_used <= cpu_mem_wdata;
            32'h2114: debug_lifecycle <= cpu_mem_wdata;
            default: begin end
        endcase
    end
end
