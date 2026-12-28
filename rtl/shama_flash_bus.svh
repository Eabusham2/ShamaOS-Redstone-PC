// Single CPU master. Instruction fetches use the flash adapter, the same
// path as normal data. The GPU retains its own independent VRAM adapter.
// Only row/bank controllers, the STEP receipt and small MMIO latches remain.
wire cpu_active = cpu_mem_valid && !shutdown_ready;
// The four physical capacities are whole 4 KiB banks. Decode the
// original full address first, before reducing any local word address.
wire [19:0] page = cpu_mem_addr[31:12];
// The two cache banks cover the whole executable window. The high
// address bits select the full RAM and flash apertures without a range
// comparator on the lower address or an alias on either upper boundary.
wire is_cache = page[19:1] == 0;
wire is_backing = supervisor && page[19:1] == 19'h00010;
wire is_ram = (page[19:5] == 0 && !is_cache) || is_backing;
wire is_flash = page[19:6] == FLASH_BASE[31:18];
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

// A loader or teardown store feeds both independent write ports on
// one request. Both controllers use the same registered full-word path.
// App writes, partial updates and the supervisor's scratch alias stay local.
wire mirror_cache = supervisor && is_cache && cpu_mem_we &&
                    (&cpu_mem_wstrb) && cpu_mem_addr[1:0] == 2'b00;
wire ram_selected = is_ram || mirror_cache;
assign ram_req_valid = cpu_active && ram_selected;
assign ram_req_we = cpu_mem_we;
// Both hidden RAM pages have a supervisor-only alias at bit 17.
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
wire sample_total = is_input && cpu_mem_addr[11:0] == 12'd64;
wire sample_cpu   = is_input && cpu_mem_addr[11:0] == 12'd52;
wire sample_sha   = is_input && cpu_mem_addr[11:0] == 12'd56;
wire sample_gpu   = is_input && cpu_mem_addr[11:0] == 12'd60;
wire capture_activity = sample_total && cpu_mem_ready && !cpu_mem_we;
// One local hold/count pair per activity word. The fourth counter
// advances every cycle. Snapshot enables reach all three words on the
// same core clock edge through individual control repeaters.
wire [2:0] activity = {gpu_busy, sha_busy, !halted && !debug_stall};
wire [31:0] live [0:3], sampled [0:2];
wire clear_ticks;
BUF counter_clear(.A(rst),.Y(clear_ticks));
for (genvar k=0;k<4;k++) begin : monitor_bank
    logic [31:0] value;
    wire [31:0] incremented = value+1'b1;
    wire [31:0] count_next;
    assign live[k] = value;
    for (genvar b=0;b<32;b++) begin : bits
        if (k<3)
            AO22 apply(.A(value[b]),.B(!rst && !activity[k]),
                       .C(incremented[b]),.D(!rst && activity[k]),.Y(count_next[b]));
        else
            WRITE_GUARD clear_total(.A(incremented[b]),.B(clear_ticks),.Y(count_next[b]));
    end
    always_ff @(posedge core_clk) value <= count_next;

    if (k<3) begin : snapshot
        logic [31:0] saved;
        wire [31:0] saved_next;
        wire load, keep;
        BUF write_gate(.A(!rst && capture_activity),.Y(load));
        BUF hold_gate(.A(!rst && !capture_activity),.Y(keep));
        for (genvar b=0;b<32;b++) begin : bits
            AO22 capture(.A(saved[b]),.B(keep),.C(value[b]),.D(load),.Y(saved_next[b]));
        end
        always_ff @(posedge core_clk) saved <= saved_next;
        assign sampled[k] = saved;
    end
end
wire [31:0] activity_data;
for (genvar b=0;b<32;b++) begin : monitor_reply
    wire first,second;
    AO22 counts(.A(live[3][b]),.B(sample_total),.C(sampled[0][b]),.D(sample_cpu),.Y(first));
    AO22 engines(.A(sampled[1][b]),.B(sample_sha),.C(sampled[2][b]),.D(sample_gpu),.Y(second));
    assign activity_data[b] = first || second;
end

// All selects are mutually exclusive. Parallel responses avoid a priority
// chain through every device, including for ordinary instruction fetches.
wire flash_selected = is_kernel || is_flash;
wire lifecycle_read = is_input && cpu_mem_addr[11:0] == 12'd16;
wire status_read = is_input && cpu_mem_addr[11:0] == 12'd40;
wire [3:0] status_word = {flash_notice,gpu_capacity_fault,shutdown_pending,power_switch};
wire adapters_wait = (is_cache && !cache_req_ready) || (ram_selected && !ram_req_ready) ||
                     (flash_selected && !raw_flash_write_blocked && !flash_req_ready) ||
                     (is_gpu && !gpu_mmio_ready);
assign cpu_mem_ready = cpu_active && !adapters_wait;
for (genvar b=0;b<32;b++) begin : bus_reply
    wire main_word,device_word,service_word;
    AO22 main(.A(cache_req_rdata[b]),.B(is_cache),.C(ram_req_rdata[b]),.D(is_ram),.Y(main_word));
    AO22 devices(.A(flash_req_rdata[b]),.B(flash_selected),.C(gpu_mmio_rdata[b]),.D(is_gpu),.Y(device_word));
    if (b<4)
        AO22 services(.A(debug_lifecycle[b]),.B(lifecycle_read),.C(status_word[b]),.D(status_read),.Y(service_word));
    else assign service_word = debug_lifecycle[b] && lifecycle_read;
    assign cpu_mem_rdata[b] = main_word || device_word || service_word || activity_data[b];
end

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
wire [3:0] publish = {state_store && cpu_mem_addr[4:0]==5'h14,
                      state_store && cpu_mem_addr[4:0]==5'h10,
                      state_store && cpu_mem_addr[4:0]==5'h0c,
                      state_store && cpu_mem_addr[4:0]==5'h04};
wire [127:0] meter_next;
wire [127:0] meters = {debug_lifecycle,debug_cache_used,debug_ram_used,debug_flash_used};
for (genvar k=0;k<4;k++) begin : usage_meter
    for (genvar b=0;b<32;b++) begin : bits
        localparam integer N = 32*k+b;
        AO22 retain(.A(meters[N]),.B(!rst && !publish[k]),
                    .C(cpu_mem_wdata[b]),.D(!rst && publish[k]),.Y(meter_next[N]));
    end
end
always_ff @(posedge core_clk)
    {debug_lifecycle,debug_cache_used,debug_ram_used,debug_flash_used} <= meter_next;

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
