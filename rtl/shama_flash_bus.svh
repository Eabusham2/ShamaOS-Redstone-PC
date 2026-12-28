// Single CPU master. Instruction fetches use the flash adapter, the same
// path as normal data. The GPU retains its own independent VRAM adapter.
// Only row/bank controllers, the STEP receipt and small MMIO latches remain.
wire cpu_active = cpu_mem_valid && !shutdown_ready;
// The four physical capacities are whole 4 KiB banks. Decode the
// original full address first, before reducing any local word address.
wire [19:0] page = cpu_mem_addr[31:12];
wire is_cache = page == 0;
wire is_backing = supervisor && page == 20'h00020;
wire is_ram = (page <= RAM_END[31:12] && !is_cache) || is_backing;
wire is_flash = page[19:6] == FLASH_BASE[31:18] && page[5:0] <= FLASH_END[17:12];
wire is_kernel = supervisor && cpu_mem_addr[31:16] == 16'h0004;
wire is_gpu = page == GPU_BASE[31:12];
wire is_input = page == INPUT_BASE[31:12];
// The flash base is aligned to the 18-bit aperture. An extent starts
// at a multiple of 256 bytes, so only its ten block bits need an adder.
wire [17:0] flash_offset = cpu_mem_addr[17:0];
localparam [9:0] OS_BLOCK = `SHAMA_OS_FLASH >> 8;
wire [9:0] flash_block = is_kernel ? OS_BLOCK + {2'b0,cpu_mem_addr[15:8]} :
                                   cpu_mem_addr[17:8];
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
// The backing alias differs from the hidden page only at address bit 17.
assign ram_req_addr = {15'd0,cpu_mem_addr[16:0]};
assign ram_req_wdata = cpu_mem_wdata;
assign ram_req_wstrb = cpu_mem_wstrb;

assign flash_req_valid = cpu_active && (is_kernel || is_flash) && !raw_flash_write_blocked;
assign flash_req_we = cpu_mem_we && !is_kernel;
assign flash_req_addr = {14'd0,flash_block,cpu_mem_addr[7:0]};
assign flash_req_wdata = cpu_mem_wdata;
assign flash_req_wstrb = cpu_mem_wstrb;

assign gpu_mmio_valid = cpu_active && is_gpu;
assign gpu_mmio_we = cpu_mem_we;
assign gpu_mmio_addr = cpu_mem_addr[11:0];
assign gpu_mmio_wdata = cpu_mem_wdata;
assign gpu_mmio_wstrb = cpu_mem_wstrb;

// Usage is measured over intervals, including time while the Monitor
// is not on screen. The total read latches the three activity counts on
// exactly the edge that produced its value. Subtract readings modulo 2^32.
logic [31:0] total_ticks, executing_ticks, hashing_ticks, drawing_ticks;
logic [31:0] executing_sample, hashing_sample, drawing_sample;
wire sample_total = is_input && cpu_mem_addr[11:0] == 12'd64;
wire sample_cpu   = is_input && cpu_mem_addr[11:0] == 12'd52;
wire sample_sha   = is_input && cpu_mem_addr[11:0] == 12'd56;
wire sample_gpu   = is_input && cpu_mem_addr[11:0] == 12'd60;
wire [31:0] activity_data = ({32{sample_total}} & total_ticks)
                         | ({32{sample_cpu}}   & executing_sample)
                         | ({32{sample_sha}}   & hashing_sample)
                         | ({32{sample_gpu}}   & drawing_sample);
always_ff @(posedge core_clk) begin
    if (rst) begin
        total_ticks <= 0;
        executing_ticks <= 0;
        hashing_ticks <= 0;
        drawing_ticks <= 0;
        executing_sample <= 0;
        hashing_sample <= 0;
        drawing_sample <= 0;
    end else begin
        total_ticks <= total_ticks + 1'b1;
        if (!halted && !debug_stall) executing_ticks <= executing_ticks + 1'b1;
        if (sha_busy) hashing_ticks <= hashing_ticks + 1'b1;
        if (gpu_busy) drawing_ticks <= drawing_ticks + 1'b1;
        if (sample_total && cpu_mem_ready && !cpu_mem_we) begin
            executing_sample <= executing_ticks;
            hashing_sample <= hashing_ticks;
            drawing_sample <= drawing_ticks;
        end
    end
end

// All selects are mutually exclusive. Parallel responses avoid a priority
// chain through every device, including for ordinary instruction fetches.
wire flash_selected = is_kernel || is_flash;
wire lifecycle_read = is_input && cpu_mem_addr[11:0] == 12'd16;
wire status_read = is_input && cpu_mem_addr[11:0] == 12'd40;
wire [3:0] status_word = {flash_notice,gpu_capacity_fault,shutdown_pending,power_switch};
wire adapters_wait = (is_cache && !cache_req_ready) || (is_ram && !ram_req_ready) ||
                     (flash_selected && !raw_flash_write_blocked && !flash_req_ready) ||
                     (is_gpu && !gpu_mmio_ready);
assign cpu_mem_ready = cpu_active && !adapters_wait;
assign cpu_mem_rdata = (({32{is_cache}} & cache_req_rdata) | ({32{is_ram}} & ram_req_rdata)) |
                       (({32{flash_selected}} & flash_req_rdata) | ({32{is_gpu}} & gpu_mmio_rdata)) |
                       activity_data | ({32{lifecycle_read}} & debug_lifecycle) | {28'd0,{4{status_read}} & status_word};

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
wire control = finished_store && is_input && cpu_mem_addr[11:0] == 12'd36;
wire state_store = finished_store && cpu_mem_addr[31:5] == (32'h2100 >> 5);
// Share write and hold enables across the 32 bits of each meter.
// Reset suppresses both terms. Unaccepted stores never reach the panel.
wire publish_flash_used = state_store && cpu_mem_addr[4:0] == 5'h04;
always_ff @(posedge core_clk)
    debug_flash_used <= ({32{!rst && publish_flash_used}} & cpu_mem_wdata) |
                    ({32{!rst && !publish_flash_used}} & debug_flash_used);
wire publish_ram_used = state_store && cpu_mem_addr[4:0] == 5'h0c;
always_ff @(posedge core_clk)
    debug_ram_used <= ({32{!rst && publish_ram_used}} & cpu_mem_wdata) |
                    ({32{!rst && !publish_ram_used}} & debug_ram_used);
wire publish_cache_used = state_store && cpu_mem_addr[4:0] == 5'h10;
always_ff @(posedge core_clk)
    debug_cache_used <= ({32{!rst && publish_cache_used}} & cpu_mem_wdata) |
                    ({32{!rst && !publish_cache_used}} & debug_cache_used);
wire publish_lifecycle = state_store && cpu_mem_addr[4:0] == 5'h14;
always_ff @(posedge core_clk)
    debug_lifecycle <= ({32{!rst && publish_lifecycle}} & cpu_mem_wdata) |
                    ({32{!rst && !publish_lifecycle}} & debug_lifecycle);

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
        if (state_store) case (cpu_mem_addr[4:0])
            5'h00: debug_app <= cpu_mem_wdata[3:0];
            5'h08: flash_write_protected <= cpu_mem_wdata[0];
            default: begin end
        endcase
    end
end
