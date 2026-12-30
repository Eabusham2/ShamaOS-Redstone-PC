`include "shama_boot_params.svh"

module shama_soc #(
    parameter integer CORE_DIV_BIT = 17
)(
    input  logic         clk,
    input  logic         power_switch,
    input  logic         reset_button,
    input  logic         pause_switch,
    input  logic         step_button,
    input  wire          turbo_switch,
    output logic         clock_hold,
    output logic         shutdown_ready,
    output logic         input_overflow,
`ifdef SHAMA_BUFFERED_INPUT
    output wire          input_capture_busy,
    output wire          debug_sha_busy,
`endif
    output logic [31:0]  debug_pc,debug_instruction,
    output logic [4:0]   debug_flags,
    output logic [5:0]   debug_sha_round,
    output logic [255:0] debug_sha_state,
    output logic [7:0]   debug_fault,
    output logic [3:0]   debug_app,
    output logic [31:0]  debug_lifecycle,
    output logic [511:0] debug_registers,
    output logic [5:0]   debug_state,
    output logic         debug_stall,
    output logic [31:0]  debug_ram_used,debug_cache_used,debug_flash_used,

    input  logic [7:0]   kb_rows,
    input  logic [7:0]   kb_cols,
    input  logic [9:0]   controller,

    input  logic [31:0]  cache_selected_word,
    output logic [`SHAMA_CACHE_BANKS-1:0] cache_bank_select,
    output logic [9:0] cache_row_address,
    output logic         cache_read_enable,
    output logic         cache_write_commit,
    output logic [31:0]  cache_write_data,

    input  logic [31:0]  ram_selected_word,
    output logic [`SHAMA_RAM_BANKS-1:0] ram_bank_select,
    output logic [9:0] ram_row_address,
    output logic         ram_read_enable,
    output logic         ram_write_commit,
    output logic [31:0]  ram_write_data,

    input  logic [31:0]  flash_selected_word,
    output logic [`SHAMA_FLASH_BANKS-1:0] flash_bank_select,
    output logic [9:0] flash_row_address,
    output logic         flash_read_enable,
    output logic         flash_write_commit,
    output logic [31:0]  flash_write_data,

    input  logic [31:0]  vram_selected_word,
    output logic [`SHAMA_VRAM_BANKS-1:0] vram_bank_select,
    output logic [9:0] vram_row_address,
    output logic         vram_read_enable,
    output logic         vram_write_commit,
    output logic [31:0]  vram_write_data,

    output logic [319:0] display_row_data,
    output logic [7:0]   display_row_index,
    output logic         display_row_commit,
    output logic [179:0] display_row_select,
    input  logic         display_row_ready,

    output logic         halted
);
    localparam [31:0]
        CACHE_END  = `SHAMA_CACHE_BYTES-1,
        RAM_END    = `SHAMA_RAM_BYTES-1,
        FLASH_BASE = 32'h01000000,
        FLASH_END  = 32'h01000000+`SHAMA_FLASH_BYTES-1,
        GPU_BASE   = 32'h02000000,
        GPU_END    = 32'h02000fff,
        INPUT_BASE = 32'h02001000,
        INPUT_END  = 32'h02001fff;

    logic rst, core_clk;
    wire core_clk_received;
    wire step_issue_ticket;
    (* keep *) logic step_delivered_ticket = 1'b0;
    wire [63:0] time_counter;
    shama_clock_control #(.CORE_DIV_BIT(CORE_DIV_BIT)) u_clock_control(
        .clk, .power_switch, .reset_button, .pause_switch, .step_button,
        .fast_tap(time_counter[CORE_DIV_BIT]), .phase_tap(time_counter[CORE_DIV_BIT+1]),
        .turbo_switch,
        .shutdown_ready, .step_delivered_ticket, .step_issue_ticket,
        .clock_hold, .core_clk, .rst, .time_counter
    );

    // The core admits one edge at the divider midpoint. Publish that same
    // timer value even while the native counter's low bits are in transit.
    localparam logic [63:0] TIME_MIDPOINT = 64'd1 << CORE_DIV_BIT;
    localparam logic [63:0] TIME_LOW_MASK = (TIME_MIDPOINT << 1) - 64'd1;
    wire [63:0] core_time = (time_counter & ~TIME_LOW_MASK) | TIME_MIDPOINT;

    // ---------------- CPU ----------------
    logic cpu_mem_valid,cpu_mem_we,cpu_mem_ready;
    logic [31:0] cpu_mem_addr,cpu_mem_wdata,cpu_mem_rdata;
    logic [3:0] cpu_mem_wstrb;
    logic sha_busy;
`ifdef SHAMA_BUFFERED_INPUT
    assign debug_sha_busy = sha_busy;
`endif
    logic [2:0] bus_owner;
    logic event_valid,event_ack;
    logic [25:0] event_ack_data;
    logic [7:0] event_code,key_code;
    logic [9:0] controller_latched;
    logic [7:0] input_queued_count;
    logic keyboard_shift;
    logic gpu_capacity_fault,clear_gpu_capacity_fault;
    logic flash_write_protected, raw_flash_write_blocked;
`ifdef SHAMA_FLASH_OS
    wire supervisor;
    logic shutdown_pending,flash_notice;
`else
    logic sys_valid,sys_ready,sys_jump_valid;
    logic [11:0] sys_id;
    logic [191:0] sys_args;
    logic [63:0] sys_ret;
    logic [31:0] sys_jump_pc;
    logic cache_flush;
    logic cpu_hold,svc_cpu_hold,cpu_force_jump;
    logic [2:0] bus_choice;
    logic bus_complete,bus_active;
    // Drain an already accepted CPU transaction before holding it. Neither a
    // DMA requester nor a snapshot may steal the memory adapter's response.
    assign cpu_hold=svc_cpu_hold && bus_owner!=3'd4;
    logic [31:0] cpu_force_pc;
`endif

`ifdef SHAMA_PRIVATE_STACKS
    wire [7:0] call_row_address, data_row_address;
    wire [31:0] stack_write_data, call_selected_word, data_selected_word;
    wire call_write_commit, data_write_commit;
    shama_stack_bank u_call_stack(
        .row_address(call_row_address), .write_data(stack_write_data),
        .write_commit(call_write_commit), .selected_word(call_selected_word));
    shama_stack_bank u_data_stack(
        .row_address(data_row_address), .write_data(stack_write_data),
        .write_commit(data_write_commit), .selected_word(data_selected_word));
`endif

`ifdef SHAMA_CPU_REGISTER_LINKS
    wire [31:0] rf_read_a, rf_read_b, rf_read_d, rf_bypass_data;
    wire [31:0] rf_write_data, rf_round_a, rf_round_e, rf_trap_data;
    wire [15:1] rf_select_a, rf_select_b, rf_select_d, rf_keep, rf_from_bus;
    wire rf_bypass_a, rf_bypass_b, rf_bypass_d, rf_round_write, rf_trap_write;
    shama_register_bank u_registers(
        .clk(core_clk), .debug_registers,
        .read_a(rf_read_a), .read_b(rf_read_b), .read_d(rf_read_d),
        .select_a(rf_select_a), .select_b(rf_select_b), .select_d(rf_select_d),
        .bypass_a(rf_bypass_a), .bypass_b(rf_bypass_b), .bypass_d(rf_bypass_d),
        .bypass_data(rf_bypass_data), .keep(rf_keep), .from_bus(rf_from_bus),
        .round_write(rf_round_write), .trap_write(rf_trap_write),
        .write_data(rf_write_data), .round_a(rf_round_a), .round_e(rf_round_e),
        .trap_data(rf_trap_data));
`endif

    shama_cpu u_cpu(
        .clk(core_clk),.rst,
        .mem_valid(cpu_mem_valid),.mem_we(cpu_mem_we),.mem_addr(cpu_mem_addr),
        .mem_wdata(cpu_mem_wdata),.mem_wstrb(cpu_mem_wstrb),
        .mem_ready(cpu_mem_ready),.mem_rdata(cpu_mem_rdata),
`ifdef SHAMA_FLASH_OS
        .supervisor, .event_valid, .event_code, .key_code, .controller_latched, .input_overflow,
        .keyboard_shift, .input_queued_count, .event_ack, .event_ack_data,
        .shutdown_request(shutdown_pending), .gpu_capacity_fault, .flash_notice,
        .time_counter(core_time), .external_hold(shutdown_ready),
`else
        .sys_valid,.sys_id,.sys_args,.sys_ready,.sys_ret,
        .sys_jump_valid,.sys_jump_pc,
        .cache_flush,.time_counter(core_time),
        .external_hold(cpu_hold),.external_jump_valid(cpu_force_jump),
        .external_jump_pc(cpu_force_pc),
`endif
        .halted,.sha_busy,.fault_code(debug_fault),
        .debug_pc,.debug_instruction,.debug_flags,.debug_sha_round,.debug_sha_state
        ,.debug_state,.debug_stall
`ifdef SHAMA_CPU_REGISTER_LINKS
        ,.rf_operands(debug_registers[351:32]), .rf_r15(debug_registers[511:480])
        ,.rf_read_a, .rf_read_b, .rf_read_d, .rf_bypass_data
        ,.rf_write_data, .rf_round_a, .rf_round_e, .rf_trap_data
        ,.rf_select_a, .rf_select_b, .rf_select_d, .rf_keep, .rf_from_bus
        ,.rf_bypass_a, .rf_bypass_b, .rf_bypass_d, .rf_round_write, .rf_trap_write
`else
        ,.debug_registers
`endif
`ifdef SHAMA_PRIVATE_STACKS
        ,.call_row_address,.data_row_address,.stack_write_data
        ,.call_write_commit,.data_write_commit,.call_selected_word,.data_selected_word
`endif
    );

    // ---------------- Physical input ----------------
`ifdef SHAMA_BUFFERED_INPUT
    // The wiring pass chooses the fastest safe producer tap. Everything
    // downstream of the toggle synchronizers uses the same CPU clock.
    wire [25:0] panel_sample, held_panel, panel_feedback;
    wire panel_reset, input_reset, capture_overflow, fifo_overflow, panel_feedback_reset;
    wire [7:0] rows_out, cols_out;
    wire [9:0] controller_out;
    shama_panel_sample u_panel_sample(.clk, .kb_rows, .kb_cols, .controller, .sample(panel_sample));
    shama_input_latch_bank u_panel_pulse(.sample(panel_sample), .rst, .held(held_panel),
        .feedback(panel_feedback),.feedback_reset(panel_feedback_reset),.held_reset(panel_reset));
    shama_input_capture u_input_capture(
        .clk(time_counter[0]), .queue_clk(core_clk), .rst(panel_reset),
        .kb_rows(held_panel[7:0]), .kb_cols(held_panel[15:8]), .controller(held_panel[25:16]),
        .rows_out, .cols_out, .controller_out, .queue_reset(input_reset),
        .feedback(panel_feedback),.feedback_reset(panel_feedback_reset),
        .input_busy(input_capture_busy), .capture_overflow
    );
    (* async_reg = "true", keep *) logic overflow_meta, overflow_seen;
    always_ff @(posedge core_clk) begin
        overflow_meta <= !rst && capture_overflow;
        overflow_seen <= !rst && overflow_meta;
    end
    assign input_overflow = overflow_seen || fifo_overflow;
    shama_input u_input(
        .clk(core_clk), .rst(input_reset), .kb_rows(rows_out), .kb_cols(cols_out),
        .controller(controller_out),
        .event_valid,.event_code,.key_code,.controller_latched,.event_ack,.event_ack_data,
        .input_overflow(fifo_overflow),.queued_count(input_queued_count),.keyboard_shift
    );
`else
    shama_input u_input(
        .clk,.rst,.kb_rows,.kb_cols,.controller,
        .event_valid,.event_code,.key_code,.controller_latched,.event_ack,.event_ack_data,
        .input_overflow,.queued_count(input_queued_count),.keyboard_shift
    );
`endif

    // ---------------- GPU / 320x180 display ----------------
    logic gpu_mmio_valid,gpu_mmio_we,gpu_mmio_ready;
    logic [11:0] gpu_mmio_addr;
    logic [31:0] gpu_mmio_wdata,gpu_mmio_rdata;
    logic [3:0] gpu_mmio_wstrb;
    logic gpu_disp_valid,gpu_disp_ready,gpu_disp_drained;
    logic [31:0] gpu_disp_data;
`ifdef SHAMA_GUARDED_PANEL
    wire [7:0] gpu_disp_row;
    wire [3:0] gpu_disp_column;
`else
    logic [15:0] gpu_disp_index;
`endif
    logic gpu_busy;
    logic gpu_vram_valid,gpu_vram_we,gpu_vram_ready;
    logic [14:0] gpu_vram_addr;
    logic [31:0] gpu_vram_wdata,gpu_vram_rdata;
    logic [3:0] gpu_vram_wstrb;

`ifdef SHAMA_PRIVATE_GPU_QUEUE
    wire [7:0] queue_row_address;
    wire [127:0] queue_write_data, queue_selected_word;
    wire queue_write_commit;
    // Explicit instance names survive black-box synthesis and are checked
    // against the real lane offsets before the physical banks are placed.
    shama_stack_bank u_gpu_queue_0(.row_address(queue_row_address), .write_commit(queue_write_commit),
        .write_data(queue_write_data[31:0]), .selected_word(queue_selected_word[31:0]));
    shama_stack_bank u_gpu_queue_1(.row_address(queue_row_address), .write_commit(queue_write_commit),
        .write_data(queue_write_data[63:32]), .selected_word(queue_selected_word[63:32]));
    shama_stack_bank u_gpu_queue_2(.row_address(queue_row_address), .write_commit(queue_write_commit),
        .write_data(queue_write_data[95:64]), .selected_word(queue_selected_word[95:64]));
    shama_stack_bank u_gpu_queue_3(.row_address(queue_row_address), .write_commit(queue_write_commit),
        .write_data(queue_write_data[127:96]), .selected_word(queue_selected_word[127:96]));
`endif

    shama_gpu u_gpu(
`ifdef SHAMA_PRIVATE_GPU_QUEUE
        .queue_row_address, .queue_write_data, .queue_selected_word, .queue_write_commit,
`endif
        .clk(core_clk),.rst,
        .mmio_valid(gpu_mmio_valid),.mmio_we(gpu_mmio_we),
        .mmio_addr(gpu_mmio_addr),.mmio_wdata(gpu_mmio_wdata),
        .mmio_wstrb(gpu_mmio_wstrb),.mmio_ready(gpu_mmio_ready),.mmio_rdata(gpu_mmio_rdata),
        .vram_valid(gpu_vram_valid),.vram_we(gpu_vram_we),.vram_addr(gpu_vram_addr),
        .vram_wdata(gpu_vram_wdata),.vram_wstrb(gpu_vram_wstrb),
        .vram_ready(gpu_vram_ready),.vram_rdata(gpu_vram_rdata),
        .disp_valid(gpu_disp_valid),
`ifdef SHAMA_GUARDED_PANEL
        .disp_row(gpu_disp_row),.disp_column(gpu_disp_column),
`else
        .disp_index(gpu_disp_index),
`endif
        .disp_data(gpu_disp_data),.disp_ready(gpu_disp_ready),.disp_drained(gpu_disp_drained),.busy(gpu_busy),
        .capacity_fault(gpu_capacity_fault),.clear_capacity_fault(clear_gpu_capacity_fault)
    );

    shama_display_bridge u_display_bridge(
        .clk(core_clk),.rst,
        .pixel_valid(gpu_disp_valid),
`ifdef SHAMA_GUARDED_PANEL
        .pixel_row(gpu_disp_row),.pixel_column(gpu_disp_column),
`else
        .pixel_index(gpu_disp_index),
`endif
        .pixel_data(gpu_disp_data),
        .pixel_ready(gpu_disp_ready),
        .pixel_drained(gpu_disp_drained),
        .row_data(display_row_data),
        .row_index(display_row_index),
        .row_commit(display_row_commit),
`ifdef SHAMA_GUARDED_PANEL
        .row_select(display_row_select),
`endif
        .row_ready(display_row_ready)
    );

`ifndef SHAMA_GUARDED_PANEL
    always_comb begin
        display_row_select = '0;
        if(display_row_commit && display_row_index < 8'd180)
            display_row_select[display_row_index] = 1'b1;
    end
`endif

    // ---------------- Dedicated physical 32 KiB VRAM ----------------
    shama_vram_adapter u_vram(
        .clk(core_clk),.rst,
        .req_valid(gpu_vram_valid),.req_we(gpu_vram_we),
`ifdef SHAMA_WORD_LINKS
        .req_addr(gpu_vram_addr[14:2]),
`else
        .req_addr({17'd0,gpu_vram_addr}),
`endif
        .req_wdata(gpu_vram_wdata),
        .req_wstrb(gpu_vram_wstrb),
        .req_ready(gpu_vram_ready),.req_rdata(gpu_vram_rdata),
        .bank_select(vram_bank_select),.row_address(vram_row_address),
        .read_enable(vram_read_enable),.write_commit(vram_write_commit),
        .write_data(vram_write_data),.selected_word(vram_selected_word)
    );

`ifndef SHAMA_FLASH_OS
    // Reference accelerator topology, retained for differential tests.
    logic [7:0] notice_code;
    logic notice_busy,notice_ready;
    logic svc_dma_valid,svc_dma_we,svc_dma_flash,svc_dma_cache,svc_dma_ready;
    logic [31:0] svc_dma_addr,svc_dma_wdata,svc_dma_rdata;
    logic [3:0] svc_dma_wstrb;
    logic ext_valid,ext_ready,ext_jump_valid,ext_load_app;
    logic [3:0] ext_app_id;
    logic [11:0] ext_id;
    logic [191:0] ext_args;
    logic [63:0] ext_ret;
    logic [31:0] ext_jump_pc;
    logic os_loaded;

    logic [31:0] ram_used_bytes,cache_used_bytes,flash_used_bytes;
    logic [3:0] foreground_app;
    logic fs_cleanup_valid,fs_cleanup_ready;
    logic [3:0] fs_cleanup_owner;
    assign debug_app=foreground_app;
    assign debug_ram_used=ram_used_bytes;
    assign debug_cache_used=cache_used_bytes;
    assign debug_flash_used=flash_used_bytes;

    shama_services u_services(
        .clk(core_clk),.rst,
        .sys_valid,.sys_id,.sys_args,.sys_ready,.sys_ret,.sys_jump_valid,.sys_jump_pc,
        .event_valid,.event_code,.key_code,.controller_latched,.event_ack,.event_ack_data,
        .input_overflow,.input_queued_count,.keyboard_shift,.shutdown_request(!power_switch),
        .cpu_fault_code(debug_fault),.gpu_capacity_fault,.clear_gpu_capacity_fault,
        .flash_write_protected,.raw_flash_write_blocked,.notice_code,.notice_busy,.notice_ready,
        .shutdown_ready,.lifecycle_error(debug_lifecycle),
        .fs_cleanup_valid,.fs_cleanup_owner,.fs_cleanup_ready,
        .flash_used_bytes,.time_counter(core_time),.ram_used_bytes,.cache_used_bytes,
        .dma_valid(svc_dma_valid),.dma_we(svc_dma_we),.dma_flash(svc_dma_flash),
        .dma_cache(svc_dma_cache),.dma_addr(svc_dma_addr),.dma_wdata(svc_dma_wdata),.dma_wstrb(svc_dma_wstrb),
        .dma_ready(svc_dma_ready),.dma_rdata(svc_dma_rdata),
        .ext_valid(ext_valid),.ext_id(ext_id),.ext_args(ext_args),
        .ext_ready(ext_ready),.ext_ret(ext_ret),
        .ext_jump_valid(ext_jump_valid),.ext_jump_pc(ext_jump_pc),
        .ext_load_app,.ext_app_id,
        .os_loaded,.foreground_app,
        .cpu_hold(svc_cpu_hold),.cpu_force_jump,.cpu_force_pc
    );

    // ---------------- Kernel GUI + syscall dispatcher ----------------
    logic k_gpu_valid,k_gpu_we,k_gpu_ready;
    logic [11:0] k_gpu_addr;
    logic [31:0] k_gpu_wdata,k_gpu_rdata;
    logic [3:0] k_gpu_wstrb;

    logic fs_call_valid,fs_call_ready;
    logic [11:0] fs_call_id;
    logic [191:0] fs_call_args;
    logic [63:0] fs_call_ret;

    logic asm_call_valid,asm_call_ready;
    logic [191:0] asm_call_args;
    logic [63:0] asm_call_ret;

    shama_kernel_accel u_kernel(
        .clk(core_clk),.rst,
        .req_valid(ext_valid),.req_id(ext_id),.req_args(ext_args),
        .req_ready(ext_ready),.req_ret(ext_ret),
        .req_jump_valid(ext_jump_valid),.req_jump_pc(ext_jump_pc),
        .req_load_app(ext_load_app),.req_app_id(ext_app_id),
        .ram_used_bytes,.cache_used_bytes,.flash_used_bytes,
        .cpu_halted(halted),.sha_busy,.gpu_busy,
        .gpu_capacity_fault,.notice_code,.notice_busy,.notice_ready,
        .gpu_valid(k_gpu_valid),.gpu_we(k_gpu_we),.gpu_addr(k_gpu_addr),
        .gpu_wdata(k_gpu_wdata),.gpu_wstrb(k_gpu_wstrb),.gpu_ready(k_gpu_ready),.gpu_rdata(k_gpu_rdata),
        .fs_valid(fs_call_valid),.fs_id(fs_call_id),.fs_args(fs_call_args),
        .fs_ready(fs_call_ready),.fs_ret(fs_call_ret),
        .asm_valid(asm_call_valid),.asm_args(asm_call_args),
        .asm_ready(asm_call_ready),.asm_ret(asm_call_ret)
    );

    // ---------------- Persistent ShamaFS service ----------------
    logic fs_dma_valid,fs_dma_we,fs_dma_flash,fs_dma_ready;
    logic [31:0] fs_dma_addr,fs_dma_wdata,fs_dma_rdata;
    logic [3:0] fs_dma_wstrb;
    logic fs_mounted;

    shama_fs_accel u_fs(
        .clk(core_clk),.rst,
        .req_valid(fs_call_valid),.req_id(fs_call_id),.req_args(fs_call_args),
        .req_owner(foreground_app),.cleanup_valid(fs_cleanup_valid),
        .cleanup_owner(fs_cleanup_owner),.cleanup_ready(fs_cleanup_ready),
        .req_ready(fs_call_ready),.req_ret(fs_call_ret),
        .dma_valid(fs_dma_valid),.dma_we(fs_dma_we),.dma_flash(fs_dma_flash),
        .dma_addr(fs_dma_addr),.dma_wdata(fs_dma_wdata),.dma_wstrb(fs_dma_wstrb),
        .dma_ready(fs_dma_ready),.dma_rdata(fs_dma_rdata),
        .flash_used_bytes,.mounted(fs_mounted),.flash_write_protected
    );

    // The assembler accelerator is connected here. Until its request is
    // active it consumes no resources; its full implementation is synthesized
    // as a separate block and shares the DMA arbiter.
    logic asm_dma_valid,asm_dma_we,asm_dma_flash,asm_dma_ready;
    logic [31:0] asm_dma_addr,asm_dma_wdata,asm_dma_rdata;
    logic [3:0] asm_dma_wstrb;

`ifdef SHAMA_PRIVATE_ASM_TABLE
    wire [7:0] table_row_address;
    wire [63:0] table_write_data, table_selected_word;
    wire table_write_commit;
    shama_stack_bank u_asm_hash(.row_address(table_row_address), .write_commit(table_write_commit),
        .write_data(table_write_data[31:0]), .selected_word(table_selected_word[31:0]));
    shama_stack_bank u_asm_value(.row_address(table_row_address), .write_commit(table_write_commit),
        .write_data(table_write_data[63:32]), .selected_word(table_selected_word[63:32]));
`endif

    shama_asm_accel u_asm(
`ifdef SHAMA_PRIVATE_ASM_TABLE
        .table_row_address, .table_write_data, .table_selected_word, .table_write_commit,
`endif
        .clk(core_clk),.rst,
        .req_valid(asm_call_valid),.req_args(asm_call_args),
        .req_ready(asm_call_ready),.req_ret(asm_call_ret),
        .dma_valid(asm_dma_valid),.dma_we(asm_dma_we),.dma_flash(asm_dma_flash),
        .dma_addr(asm_dma_addr),.dma_wdata(asm_dma_wdata),.dma_wstrb(asm_dma_wstrb),
        .dma_ready(asm_dma_ready),.dma_rdata(asm_dma_rdata)
    );

`endif
    // ---------------- Physical memory adapters ----------------
    logic cache_req_valid,cache_req_we,cache_req_ready;
    logic [31:0] cache_req_addr,cache_req_wdata,cache_req_rdata;
    logic [3:0] cache_req_wstrb;

    shama_cache_adapter u_cache(
        .clk(core_clk),.rst,
        .req_valid(cache_req_valid),.req_we(cache_req_we),
`ifdef SHAMA_WORD_LINKS
        .req_addr(cache_req_addr[12:2]),
`else
        .req_addr(cache_req_addr),
`endif
        .req_wdata(cache_req_wdata),.req_wstrb(cache_req_wstrb),
        .req_ready(cache_req_ready),.req_rdata(cache_req_rdata),
        .bank_select(cache_bank_select),.row_address(cache_row_address),
        .read_enable(cache_read_enable),.write_commit(cache_write_commit),
        .write_data(cache_write_data),.selected_word(cache_selected_word)
    );

    logic ram_req_valid,ram_req_we,ram_req_ready;
    logic [31:0] ram_req_addr,ram_req_wdata,ram_req_rdata;
    logic [3:0] ram_req_wstrb;

    shama_ram_adapter u_ram(
        .clk(core_clk),.rst,
        .req_valid(ram_req_valid),.req_we(ram_req_we),
`ifdef SHAMA_WORD_LINKS
        .req_addr(ram_req_addr[16:2]),
`else
        .req_addr(ram_req_addr),
`endif
        .req_wdata(ram_req_wdata),.req_wstrb(ram_req_wstrb),
        .req_ready(ram_req_ready),.req_rdata(ram_req_rdata),
        .bank_select(ram_bank_select),.row_address(ram_row_address),
        .read_enable(ram_read_enable),.write_commit(ram_write_commit),
        .write_data(ram_write_data),.selected_word(ram_selected_word)
    );

    logic flash_req_valid,flash_req_we,flash_req_ready;
    logic [31:0] flash_req_addr,flash_req_wdata,flash_req_rdata;
    logic [3:0] flash_req_wstrb;

    shama_flash_adapter u_flash(
        .clk(core_clk),.rst,
        .req_valid(flash_req_valid),.req_we(flash_req_we),
`ifdef SHAMA_WORD_LINKS
        .req_addr(flash_req_addr[17:2]),
`else
        .req_addr(flash_req_addr),
`endif
        .req_wdata(flash_req_wdata),.req_wstrb(flash_req_wstrb),
        .req_ready(flash_req_ready),.req_rdata(flash_req_rdata),
        .bank_select(flash_bank_select),.row_address(flash_row_address),
        .read_enable(flash_read_enable),.write_commit(flash_write_commit),
        .write_data(flash_write_data),.selected_word(flash_selected_word)
    );

`ifdef SHAMA_FLASH_OS
    `include "shama_flash_bus.svh"
`else
    // ---------------- CPU/GPU and DMA arbitration ----------------
    logic cpu_gpu_request;
    assign cpu_gpu_request =
        cpu_mem_valid && !cpu_hold && cpu_mem_addr>=GPU_BASE && cpu_mem_addr<=GPU_END;

    always_comb begin
        bus_choice=bus_owner;
        if(bus_owner==0) begin
            if(svc_dma_valid) bus_choice=1;
            else if(fs_dma_valid) bus_choice=2;
            else if(asm_dma_valid) bus_choice=3;
            else if(cpu_mem_valid && !cpu_hold) bus_choice=4;
        end
    end
    always_comb begin
        case(bus_choice)
            1:begin bus_active=svc_dma_valid;bus_complete=svc_dma_ready;end
            2:begin bus_active=fs_dma_valid;bus_complete=fs_dma_ready;end
            3:begin bus_active=asm_dma_valid;bus_complete=asm_dma_ready;end
            4:begin bus_active=cpu_mem_valid;bus_complete=cpu_mem_ready;end
            default:begin bus_active=0;bus_complete=0;end
        endcase
    end
    (* keep *) logic [2:0] bus_owner_next;
    logic [1:0] bus_owner_high;
    always_comb begin
        bus_owner_next = bus_owner;
        if (rst) bus_owner_next = 0;
        else if (bus_active) begin
            if (bus_complete) bus_owner_next = 0;
            else bus_owner_next = bus_choice;
        end
    end
    always_ff @(posedge core_clk)
        bus_owner_high <= bus_owner_next[2:1];
    assign bus_owner[2:1] = bus_owner_high;
    DFF_CLOCK_RECEIPT bus_owner_receipt(
        .C(core_clk), .D(bus_owner_next[0]), .Q(bus_owner[0]), .Y(core_clk_received)
    );
    // This native DFF is clocked by the edge at the actual owner receiver.
    // Physical data/C matching must preserve the source issue-register sample.
    always_ff @(posedge core_clk_received)
        step_delivered_ticket <= step_issue_ticket;


    // Immutable bootstrap ROM consists of actual synthesized gates. The fast
    // memory is deliberately reusable/erasable, so it cannot also be the only
    // copy of the reset program. These words match firmware/boot.asm.
    function automatic [31:0] boot_word(input logic [31:0] addr);
        case(addr)
            0:boot_word=32'h60000008;
            4:boot_word=32'h30200000;
            8:boot_word=32'h41100000;
            12:boot_word=32'h00000011;
            16:boot_word=32'h60000009;
            20:boot_word=32'h30200000;
            24:boot_word=32'h41100000;
            28:boot_word=32'h00000011;
            32:boot_word=32'h03100000;
            36:boot_word=32'h00000000;
            40:boot_word=32'h60000006;
            44:boot_word=32'h30200000;
            48:boot_word=32'h41100000;
            52:boot_word=32'h00000011;
            56:boot_word=32'h60000002;
            60:boot_word=32'h40000000;
            64:boot_word=32'h0000000e;
            68:boot_word=32'h01000000;
            default:boot_word=32'h01000000;
        endcase
    endfunction

    wire gpu_kernel_owner=k_gpu_valid && !(bus_owner==4 && cpu_gpu_request);
    wire cpu_bus_selected=(bus_choice==4 && cpu_mem_valid && !cpu_hold);
    wire cpu_boot_read=!os_loaded && !cpu_mem_we && cpu_mem_addr<=CACHE_END;
    wire cpu_cache_address=cpu_mem_addr<=CACHE_END;
    wire cpu_ram_address=cpu_mem_addr<=RAM_END;
    wire cpu_flash_address=cpu_mem_addr>=FLASH_BASE && cpu_mem_addr<=FLASH_END;
    wire cpu_gpu_address=cpu_mem_addr>=GPU_BASE && cpu_mem_addr<=GPU_END;
    wire cpu_input_address=cpu_mem_addr>=INPUT_BASE && cpu_mem_addr<=INPUT_END;
    // Protection gates admission, never an already accepted memory word.
    // Filesystem DMA remains available for recovery, deletion and admitted COW.
    assign raw_flash_write_blocked=cpu_bus_selected && cpu_flash_address && cpu_mem_we &&
                                   flash_write_protected && bus_owner!=3'd4;
    logic [31:0] input_read_data;

    // Requests depend only on master requests/registered ownership. In
    // particular, returned memory data and ready must not re-enter this mux:
    // DMA clients decode returned bytes combinationally, and coupling the two
    // directions produces zero-time simulation feedback and physical hazards.
    always_comb begin
        cache_req_valid=0;cache_req_we=0;cache_req_addr=0;cache_req_wdata=0;cache_req_wstrb=0;
        ram_req_valid=0;ram_req_we=0;ram_req_addr=0;ram_req_wdata=0;ram_req_wstrb=0;
        flash_req_valid=0;flash_req_we=0;flash_req_addr=0;flash_req_wdata=0;flash_req_wstrb=0;
        if(bus_choice==1 && svc_dma_valid) begin
            if(svc_dma_cache) begin
                cache_req_valid=1;cache_req_we=svc_dma_we;cache_req_addr=svc_dma_addr;
                cache_req_wdata=svc_dma_wdata;cache_req_wstrb=svc_dma_wstrb;
            end else if(svc_dma_flash) begin
                flash_req_valid=1;flash_req_we=svc_dma_we;flash_req_addr=svc_dma_addr;
                flash_req_wdata=svc_dma_wdata;flash_req_wstrb=svc_dma_wstrb;
            end else begin
                ram_req_valid=1;ram_req_we=svc_dma_we;ram_req_addr=svc_dma_addr;
                ram_req_wdata=svc_dma_wdata;ram_req_wstrb=svc_dma_wstrb;
            end
        end else if(bus_choice==2 && fs_dma_valid) begin
            if(fs_dma_flash) begin
                flash_req_valid=1;flash_req_we=fs_dma_we;flash_req_addr=fs_dma_addr;
                flash_req_wdata=fs_dma_wdata;flash_req_wstrb=fs_dma_wstrb;
            end else begin
                ram_req_valid=1;ram_req_we=fs_dma_we;ram_req_addr=fs_dma_addr;
                ram_req_wdata=fs_dma_wdata;ram_req_wstrb=fs_dma_wstrb;
            end
        end else if(bus_choice==3 && asm_dma_valid) begin
            if(asm_dma_flash) begin
                flash_req_valid=1;flash_req_we=asm_dma_we;flash_req_addr=asm_dma_addr;
                flash_req_wdata=asm_dma_wdata;flash_req_wstrb=asm_dma_wstrb;
            end else begin
                ram_req_valid=1;ram_req_we=asm_dma_we;ram_req_addr=asm_dma_addr;
                ram_req_wdata=asm_dma_wdata;ram_req_wstrb=asm_dma_wstrb;
            end
        end else if(cpu_bus_selected && !cpu_boot_read) begin
            if(cpu_cache_address) begin
                cache_req_valid=1;cache_req_we=cpu_mem_we;cache_req_addr=cpu_mem_addr;
                cache_req_wdata=cpu_mem_wdata;cache_req_wstrb=cpu_mem_wstrb;
            end else if(cpu_ram_address) begin
                ram_req_valid=1;ram_req_we=cpu_mem_we;ram_req_addr=cpu_mem_addr;
                ram_req_wdata=cpu_mem_wdata;ram_req_wstrb=cpu_mem_wstrb;
            end else if(cpu_flash_address) begin
                flash_req_valid=!raw_flash_write_blocked;flash_req_we=cpu_mem_we;
                flash_req_addr=cpu_mem_addr-FLASH_BASE;
                flash_req_wdata=cpu_mem_wdata;flash_req_wstrb=cpu_mem_wstrb;
            end
        end
    end

    always_comb begin
        gpu_mmio_valid=0;gpu_mmio_we=0;gpu_mmio_addr=0;gpu_mmio_wdata=0;gpu_mmio_wstrb=0;
        if(gpu_kernel_owner) begin
            gpu_mmio_valid=k_gpu_valid;gpu_mmio_we=k_gpu_we;
            gpu_mmio_addr=k_gpu_addr;gpu_mmio_wdata=k_gpu_wdata;gpu_mmio_wstrb=k_gpu_wstrb;
        end else if(cpu_bus_selected && cpu_gpu_address) begin
            gpu_mmio_valid=1;gpu_mmio_we=cpu_mem_we;
            gpu_mmio_addr=cpu_mem_addr-GPU_BASE;gpu_mmio_wdata=cpu_mem_wdata;
            gpu_mmio_wstrb=cpu_mem_wstrb;
        end
    end

    always_comb begin
        case(cpu_mem_addr[5:2])
            0: input_read_data={22'd0,controller_latched};
            1: input_read_data={24'd0,key_code};
            2: input_read_data={23'd0,event_valid,event_code};
            3: input_read_data={22'd0,keyboard_shift,input_overflow,input_queued_count};
            4: input_read_data=debug_lifecycle;
            default: input_read_data=0;
        endcase
    end

    // Continuous response muxes avoid transient default-zero/data transitions
    // being observed as new upstream requests. An adapter's completion is
    // delivered exclusively to the master that owns its active transaction.
    assign k_gpu_ready=gpu_kernel_owner && gpu_mmio_ready;
    assign k_gpu_rdata=gpu_mmio_rdata;
    assign svc_dma_ready=bus_choice==1 && svc_dma_valid &&
                         (svc_dma_cache?cache_req_ready:svc_dma_flash?flash_req_ready:ram_req_ready);
    assign svc_dma_rdata=bus_choice==1 ?
                         (svc_dma_cache?cache_req_rdata:svc_dma_flash?flash_req_rdata:ram_req_rdata):0;
    assign fs_dma_ready=bus_choice==2 && fs_dma_valid && (fs_dma_flash?flash_req_ready:ram_req_ready);
    assign fs_dma_rdata=bus_choice==2 ? (fs_dma_flash?flash_req_rdata:ram_req_rdata):0;
    assign asm_dma_ready=bus_choice==3 && asm_dma_valid && (asm_dma_flash?flash_req_ready:ram_req_ready);
    assign asm_dma_rdata=bus_choice==3 ? (asm_dma_flash?flash_req_rdata:ram_req_rdata):0;
    assign cpu_mem_ready=cpu_bus_selected && (cpu_boot_read?1'b1:
                         cpu_cache_address?cache_req_ready:cpu_ram_address?ram_req_ready:
                         cpu_flash_address?(raw_flash_write_blocked || flash_req_ready):cpu_gpu_address?(!gpu_kernel_owner && gpu_mmio_ready):1'b1);
    assign cpu_mem_rdata=!cpu_bus_selected?0:cpu_boot_read?boot_word(cpu_mem_addr):
                         cpu_cache_address?cache_req_rdata:cpu_ram_address?ram_req_rdata:
                         cpu_flash_address?(raw_flash_write_blocked?32'd0:flash_req_rdata):cpu_gpu_address?gpu_mmio_rdata:
                         cpu_input_address?input_read_data:0;
`endif

endmodule

`include "shama_native_cells.svh"

// Both real receiving DFFs sample the same next ticket at their actual clocks.
// The global data and clock routes must preserve that per-edge identity.
module shama_step_control(
    input wire step_button,divider_high,core_clk_issued,pause_switch,power_switch,rst,
    input wire delivered_ticket,
    output wire issue_ticket,core_gate
);
    reg request_ticket=1'b0;
    (* keep *) reg issued_ticket=1'b0;
    wire press_clock,granted_ticket;
    CLOCK_GUARD press(.A(step_button),
        .B(rst || !pause_switch || !power_switch || issued_ticket != delivered_ticket),.Y(press_clock));
    always @(posedge press_clock) request_ticket <= !delivered_ticket;
    (* keep *) wire unused_divided_pulse;
    CLOCK_GUARD_ACK grant(.A(divider_high),.B(request_ticket),.Q(granted_ticket),.Y(unused_divided_pulse));
    assign issue_ticket = rst ? request_ticket : granted_ticket;
    always @(posedge core_clk_issued) issued_ticket <= issue_ticket;
    assign core_gate=rst || !power_switch || !pause_switch || granted_ticket != issued_ticket;
endmodule
