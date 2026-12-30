`include "shama_boot_params.svh"
`include "shama_native_cells.svh"
`ifdef SHAMA_CPU_PLA
`define SHAMA_CPU_EXEC_MATRIX
`elsif SHAMA_CPU_BALANCED
`define SHAMA_CPU_EXEC_MATRIX
`endif
`ifdef SHAMA_CPU_EXEC_MATRIX
`include "shama_control_pla.svh"
`endif
`ifdef SHAMA_FLASH_OS
`ifdef SHAMA_CPU_BALANCED
`define SHAMA_CPU_BYPASS
`define SHAMA_CPU_FLAG_HINTS
`define SHAMA_CPU_LOOP_EXIT
`define SHAMA_CPU_SHA_LANES
`define SHAMA_CPU_RETURN
`endif
`endif

// Simulate the addition directly for long application runs. The explicit
// SLICED option selects the generated gates even in RTL comparison tests.
`ifdef SHAMA_CPU_SLICED
`define SHAMA_CPU_NATIVE_ALU
`elsif SHAMA_CPU_BALANCED
`ifdef SYNTHESIS
`define SHAMA_CPU_NATIVE_ALU
`endif
`endif
`ifdef SHAMA_CPU_NATIVE_ALU
`include "shama_alu_slices.svh"
`endif

`ifdef SHAMA_COMPACT_ARITHMETIC
`ifdef SHAMA_CPU_BALANCED
`define SHAMA_CPU_ARITHMETIC_FETCH
`elsif SHAMA_CPU_INSTRUCTION_PAIRS
`define SHAMA_CPU_ARITHMETIC_FETCH
`endif
`endif

`ifdef SHAMA_CPU_BALANCED
`define SHAMA_CPU_PAIR_READ
`elsif SHAMA_CPU_DATA_PAIRS
`define SHAMA_CPU_PAIR_READ
`endif

module shama_cpu (
    input  logic         clk,
    input  logic         rst,

    output logic         mem_valid,
    output logic         mem_we,
    output logic [31:0]  mem_addr,
    output logic [31:0]  mem_wdata,
    output logic [3:0]   mem_wstrb,
    input  logic         mem_ready,
    input  logic [31:0]  mem_rdata,

`ifdef SHAMA_FLASH_OS
    output logic         supervisor,
    input  wire          event_valid, keyboard_shift, input_overflow,
    input  wire [7:0]    event_code, key_code, input_queued_count,
    input  wire [9:0]    controller_latched,
    output logic         event_ack,
    output logic [25:0]  event_ack_data,
    input  wire          shutdown_request, gpu_capacity_fault, flash_notice,
`else
    output logic         sys_valid,
    output logic [11:0]  sys_id,
    output logic [191:0] sys_args,
    input  logic         sys_ready,
    input  logic [63:0]  sys_ret,
    input  logic         sys_jump_valid,
    input  logic [31:0]  sys_jump_pc,

    output logic         cache_flush,
`endif
    input  logic [63:0]  time_counter,
    input  logic         external_hold,
`ifndef SHAMA_FLASH_OS
    input  logic         external_jump_valid,
    input  logic [31:0]  external_jump_pc,
`endif
    output logic         halted,
    output logic         sha_busy,
    output logic [7:0]   fault_code,
    output logic [31:0]  debug_pc,
    output logic [31:0]  debug_instruction,
    output logic [4:0]   debug_flags,
    output logic [5:0]   debug_sha_round,
    output logic [255:0] debug_sha_state,
`ifdef SHAMA_CPU_REGISTER_LINKS
    // Only the compressor and trap frame need a direct copy of Q.
    // The bank supplies the full unforwarded debug bus at the SoC boundary.
    input  wire [319:0] rf_operands,
    input  wire [31:0]  rf_r15, rf_read_a, rf_read_b, rf_read_d,
    output wire [15:1]  rf_select_a, rf_select_b, rf_select_d, rf_keep, rf_from_bus,
    output wire         rf_bypass_a, rf_bypass_b, rf_bypass_d, rf_round_write, rf_trap_write,
    output wire [31:0]  rf_bypass_data, rf_write_data, rf_round_a, rf_round_e, rf_trap_data,
`else
    output logic [511:0] debug_registers,
`endif
    output logic [5:0]   debug_state,
    output logic         debug_stall
`ifdef SHAMA_PRIVATE_STACKS
    ,output logic [7:0]  call_row_address, data_row_address
    ,output logic [31:0] stack_write_data
    ,output wire         call_write_commit, data_write_commit
    ,input wire [31:0]   call_selected_word, data_selected_word
`endif
);
    localparam [7:0]
        OP_NOP=8'h00, OP_HLT=8'h01, OP_MOV=8'h02, OP_LDI=8'h03, OP_LUI=8'h04,
        OP_LDIS=8'h05,
        OP_ADD=8'h10, OP_ADC=8'h11, OP_SUB=8'h12, OP_SBC=8'h13,
        OP_MUL=8'h14, OP_DIV=8'h15, OP_MOD=8'h16, OP_NEG=8'h17,
        OP_INC=8'h18, OP_DEC=8'h19, OP_ADDI=8'h1a, OP_SUBI=8'h1b,
        OP_ADDIS=8'h1c, OP_SUBIS=8'h1d,
        OP_AND=8'h20, OP_OR=8'h21, OP_XOR=8'h22, OP_NOR=8'h23,
        OP_NAND=8'h24, OP_XNOR=8'h25, OP_NOT=8'h26,
        OP_SHL=8'h27, OP_SHR=8'h28, OP_SAR=8'h29, OP_ROL=8'h2a, OP_ROR=8'h2b,
        OP_ANDI=8'h2c, OP_ORI=8'h2d, OP_XORI=8'h2e, OP_RSH1=8'h2f,
        OP_CMP=8'h30, OP_TEST=8'h31,
        OP_ANDIS=8'h32, OP_ORIS=8'h33, OP_XORIS=8'h34,
        OP_JMP=8'h40, OP_BR=8'h41, OP_CALL=8'h42, OP_RET=8'h43,
        OP_PUSH=8'h44, OP_POP=8'h45,
        OP_JMPS=8'h46, OP_BRS=8'h47, OP_CALLS=8'h48,
        OP_LDB=8'h50, OP_LDH=8'h51, OP_LDW=8'h52,
        OP_STB=8'h53, OP_STH=8'h54, OP_STW=8'h55, OP_LEA=8'h56,
        OP_SYS=8'h60, OP_IRET=8'h61, OP_FENCE=8'h62, OP_CFLUSH=8'h63,
        OP_RDTIME=8'h64, OP_RDPMC=8'h65,
        OP_CH=8'h70, OP_MAJ=8'h71, OP_BSIG0=8'h72, OP_BSIG1=8'h73,
        OP_SSIG0=8'h74, OP_SSIG1=8'h75, OP_SHAROUND=8'h76,
        OP_SHA256=8'h77, OP_DSHA256=8'h78, OP_HASHCMP=8'h79, OP_INCNONCE=8'h7a;

    typedef enum logic [5:0] {
        S_FETCH, S_FETCH_EXT, S_EXEC,
        S_LOAD, S_STORE, S_SYS,
        S_SHA64_LOAD, S_SHA64_START, S_SHA64_WAIT, S_SHA64_WRITE,
        S_DSHA_LOAD, S_DSHA_START, S_DSHA_WAIT, S_DSHA_WRITE,
        S_HASH_LOAD_HASH, S_HASH_LOAD_TARGET, S_HASH_COMPARE,
        S_NONCE_READ, S_NONCE_WRITE,
        S_HALTED
`ifdef SHAMA_PRIVATE_STACKS
        , S_STACK_SETUP
`endif
`ifdef SHAMA_COMPACT_ARITHMETIC
        , S_ARITHMETIC
`endif
    } state_t;

    state_t state;

    wire [31:0] regs [0:15];
`ifndef SHAMA_PRIVATE_STACKS
    logic [31:0] call_stack [0:255];
    logic [31:0] data_stack [0:255];
`endif
    logic [8:0] call_sp, data_sp;

    logic [31:0] pc;
    logic [31:0] ir;
    logic [31:0] immediate_value, branch_target;
    wire [7:0] opcode = ir[31:24];
`ifdef SHAMA_CPU_EXEC_MATRIX
    wire select_third, is_store, read_unary, test_pair, bump, offset_alu, register_pair;
    wire subtract, with_carry, shift_left, rotation, shift_one, shift_signed;
    wire use_or, use_and, use_xor, invert_result, use_sum, use_shift, use_pop;
    wire choose_op, majority_op, big0_op, big1_op, small0_op, small1_op, read_pmc_word;
    wire ex_extended, ex_scalar, ex_zn, ex_memory;
    shama_control_pla execute_controls(
        .opcode, .extended(ex_extended), .memory(ex_memory), .stream(), .jump(), .branch(),
        .is_store, .select_third, .read_unary, .test_pair, .bump, .offset_alu, .register_pair,
        .subtract, .with_carry, .shift_left, .rotation, .shift_one, .shift_signed,
        .use_or, .use_and, .use_xor, .invert_result, .use_sum, .use_shift, .use_pop,
        .choose_op, .majority_op, .big0_op, .big1_op, .small0_op, .small1_op, .read_pmc_word,
        .scalar(ex_scalar), .write_flags(ex_zn));
`endif
    logic [3:0] rd, ra, rb;
    logic signed [11:0] imm12;

    logic flag_z, flag_c, flag_n, flag_v, flag_valid;

    logic [31:0] effective_addr, store_value;
    // Extension fetch and nonce read already sample the same input bus.
    // Neither can overlap a store, a bulk pointer or an arithmetic pair.
    wire [31:0] ext_word = store_value;
    wire [31:0] incremented_nonce;

`ifdef SHAMA_FLASH_OS
    // Fetch and decode share a tagged front register. An outstanding
    // read retains the same word address until its acknowledged transfer.
    logic [16:0] front_pc;
    logic front_valid, fetch_pending;
    wire [31:0] decode_word;
    wire [16:0] fetch_pc;
    wire fetch_active;
    logic [3:0] writeback_rd;
    wire writeback_valid = |writeback_rd;
    // Only the supervisor can commit a foreground replacement. Ordinary
    // SYS instructions enter the fixed trap vector and never drive DMA.
    wire external_jump_valid = supervisor && state == S_EXEC && ir == 32'h60000fff;
    wire [31:0] external_jump_pc = 0;
    wire sys_valid = 0, sys_ready = 0;
    logic cache_flush;
    logic [31:0] saved_pc, saved_r15;
    logic [4:0] saved_flags;
    logic saved_halt, resume_once;
    // Supervisor calls and pushes use reserved RAM, keeping the two user
    // stacks intact even when a program makes a syscall at full depth.
    logic [5:0] kernel_calls;
    logic [6:0] kernel_data;
    wire universal = event_valid && (event_code>=8'h16 && event_code<=8'h19);
    wire [12:0] irq = fault_code != 0 ? 13'h1003 :
                      gpu_capacity_fault ? 13'h1002 :
                      shutdown_request ? 13'h1000 :
                      flash_notice ? 13'h1004 :
                      universal ? 13'h1001 : 0;
    wire [25:0] payload = {controller_latched,key_code,event_code};
    wire read_input = effective_addr[31:12] == 20'h02001;
    wire take_event = supervisor && event_valid &&
        (effective_addr[11:0]==12'h018 ||
        (effective_addr[11:0]==12'h01c && event_code==8'h01) ||
        (effective_addr[11:0]==12'h020 && universal));
`ifdef SHAMA_OS_CODE_BYTES
    // Only the linked instructions are executable. Neither the lookup
    // tables nor the next ShamaFS extent is an extension of the kernel.
    localparam integer CODE_WORDS = `SHAMA_OS_CODE_BYTES >> 2;
    wire invalid_vector = (front_pc == 17'h10000 && decode_word != `SHAMA_OS_RESET_VECTOR) ||
                          (front_pc == 17'h10001 && decode_word != `SHAMA_OS_TRAP_VECTOR);
`else
    // Isolated CPU fixtures supply a different program in the same window.
    localparam integer CODE_WORDS = 16384;
    wire invalid_vector = 0;
`endif
    function automatic logic legal_pc(input logic [31:0] word_address, input logic priv);
        if (priv) legal_pc = word_address[31:14]==18'h4 && word_address[13:0] < CODE_WORDS;
        else legal_pc = word_address < (`SHAMA_APP_BACKING_BYTES>>2);
    endfunction
    wire valid_fetch = legal_pc(pc, supervisor);
    // front_pc is admitted only for a complete, valid 32-bit fetch address.
    // Branch, return, fault and debug addresses retain all 32 bits.
    wire [31:0] next_pc = {15'b0,front_pc + 1'b1};

    // A one-word automatic data cache serves consecutive byte accesses
    // to RAM, firmware constants and flash. Include bit 24 and bits 18:2
    // to distinguish all five mappings, including the hidden backing page.
    // MMIO is never cached. All stores go to the selected physical device.
    wire [17:0] load_tag = {effective_addr[24], effective_addr[18:2]};
    wire cacheable = !effective_addr[25];
    wire data_hit;
    wire load_done = !fetch_pending && (data_hit || mem_ready);
    wire store_done = !fetch_pending && mem_ready;
    // Every write state asserts valid whenever it drives WE. Invalidate
    // directly from the owner's address latch. An unrelated instruction
    // preview then stays off the data and instruction cache write paths.
    wire store_ack = mem_we && mem_ready;
    wire write_storage = store_ack && !(state==S_STORE && effective_addr[25]);
    wire [9:0] stored_word;
    wire rewrites_program;
    wire invalidate_caches = rst || external_jump_valid ||
        (!external_hold && state==S_EXEC && (opcode==OP_CFLUSH || opcode==OP_FENCE));
    wire data_fill = state==S_LOAD && load_done && !data_hit && cacheable && !external_hold;
    // Invalidation may conservatively discard a conflict in another
    // 4 KiB bank. Loads always require a full tag match.
`ifdef SHAMA_CPU_PAIR_READ
    wire next_data_beat;
`endif
`ifdef SHAMA_CPU_DATA_PAIRS
    // Two fully associative pairs. Each half has its own valid bit so
    // neither an unfilled neighbor nor a partial store can give a hit.
    logic data_oldest;
    wire [1:0] present, matching, companion;
    wire [3:0] read_slot;
    wire [31:0] data_words [0:3];
    wire [31:0] data_word;
    wire side = next_data_beat || load_tag[0];
    wire fill_data = data_fill || (next_data_beat && mem_ready);
    wire use_way = matching[1] || (!matching[0] && present[0] && (!present[1] || data_oldest));
    assign data_hit = state==S_LOAD && !fetch_pending && cacheable && |read_slot;
    always_ff @(posedge clk) begin
        if (invalidate_caches) data_oldest <= 0;
        else if (fill_data || (data_hit && !external_hold)) data_oldest <= !use_way;
    end
    for (genvar way=0;way<2;way++) begin : data_pairs
        logic [16:0] tag;
        logic [1:0] valid;
        wire replace_pair = fill_data && use_way==way;
        wire written = write_storage && stored_word[9:1]==tag[8:0];
        assign present[way] = |valid;
        assign matching[way] = present[way] && tag==load_tag[17:1];
        assign companion[way] = matching[way] && valid[1];
        always_ff @(posedge clk) if (replace_pair) tag <= load_tag[17:1];
        for (genvar half=0;half<2;half++) begin : halves
            localparam integer INDEX = 2*way+half;
            logic [31:0] word;
            wire write_slot = replace_pair && side==half;
            assign read_slot[INDEX] = matching[way] && valid[half] && load_tag[0]==half;
            assign data_words[INDEX] = word;
            always_ff @(posedge clk) begin
                if (write_slot) word <= mem_rdata;
                if (invalidate_caches) valid[half] <= 0;
                else if (write_slot) valid[half] <= 1;
                else if ((replace_pair && !matching[way]) || (written && stored_word[0]==half))
                    valid[half] <= 0;
            end
        end
    end
    for (genvar b=0;b<32;b++) begin : data_read
        wire [1:0] selected;
        for (genvar way=0;way<2;way++) begin : pairs
            AO22 choose(.A(data_words[2*way][b]), .B(read_slot[2*way]),
                        .C(data_words[2*way+1][b]), .D(read_slot[2*way+1]), .Y(selected[way]));
        end
        assign data_word[b] = |selected;
    end
`elsif SHAMA_CPU_BALANCED
    // An aligned eight-byte line shares a single full address comparison.
    // Either word can arrive first. A partial write invalidates its own
    // word, leaving the other half usable while the tag still matches.
    logic [1:0] data_valid;
    logic [16:0] data_tag;
    wire [31:0] data_words [0:1];
    wire [31:0] data_word = load_tag[0] ? data_words[1] : data_words[0];
    wire tag_equal = data_tag==load_tag[17:1];
    wire companion = tag_equal && data_valid[1];
    wire same_offset = stored_word[9:1]==data_tag[8:0];
    assign data_hit = state==S_LOAD && !fetch_pending && cacheable && tag_equal &&
                      data_valid[load_tag[0]];
    always_ff @(posedge clk) if (data_fill) data_tag <= load_tag[17:1];
    for (genvar side=0; side<2; side++) begin : data_pair
        logic [31:0] word;
        wire writing = (data_fill && load_tag[0]==side) ||
                       (side==1 && next_data_beat && mem_ready);
        wire written = write_storage && same_offset && stored_word[0]==side;
        always_ff @(posedge clk) begin
            if (writing) word <= mem_rdata;
            if (invalidate_caches) data_valid[side] <= 0;
            else if (writing) data_valid[side] <= 1;
            else if (written || (data_fill && !tag_equal)) data_valid[side] <= 0;
        end
        assign data_words[side]=word;
    end
`else
    logic data_valid;
    logic [17:0] data_tag;
    logic [31:0] data_word;
    assign data_hit = state==S_LOAD && !fetch_pending && cacheable && data_valid && data_tag==load_tag;
    wire same_offset = stored_word==data_tag[9:0];
    always_ff @(posedge clk) begin
        if (invalidate_caches) data_valid <= 0;
        else if (write_storage) begin
            // Invalidate on partial writes, direct SHA/nonce results and
            // raw flash stores, including writes the flash guard rejected.
            if (same_offset) data_valid <= 0;
        end else if (data_fill) begin
            data_valid <= 1;
            data_tag <= load_tag;
            data_word <= mem_rdata;
        end
    end
`endif

    // These status words are sparse. Decode one 64-byte region and
    // merge only the defined lanes beside the ordinary read response.
    // Other input registers, including activity counts, use mem_rdata.
    wire input_lane = read_input && ~|{effective_addr[11:6],effective_addr[1:0]};
    wire [3:0] offset = effective_addr[5:2];
    wire response = input_lane && (offset<=3 || (offset>=5 && offset<=8) ||
                                   offset==11 || offset==12);
    wire controller_read = input_lane && offset==0;
    wire key_read = input_lane && offset==1;
    wire event_read = input_lane && offset==2;
    wire queue_read = input_lane && offset==3;
    wire payload_read = input_lane && ((offset==5 && event_valid) || take_event);
    wire halt_read = input_lane && offset==11;
    wire fault_read = input_lane && offset==12;
    wire [31:0] load_word;
    wire [9:0] queue_bits = {keyboard_shift,input_overflow,input_queued_count};
    wire cached_read = !read_input && data_hit;
    wire normal_read = !response && !cached_read;
    for (genvar b=0; b<32; b++) begin : response_lanes
        wire direct, event_bit, controller_bit, key_bit, halt_bit;
        AO22 bypass(.A(mem_rdata[b]),.B(normal_read),
                    .C(data_word[b]),.D(cached_read),.Y(direct));
        if (b<8) begin : common
            AO22 status(.A(event_code[b]),.B(event_read),.C(fault_code[b]),.D(fault_read),.Y(event_bit));
            AO22 keys(.A(key_code[b]),.B(key_read),.C(queue_bits[b]),.D(queue_read),.Y(key_bit));
        end else begin : high
            assign event_bit = b==8 && event_valid && event_read;
            if (b<10) assign key_bit = queue_bits[b] && queue_read;
            else assign key_bit = 0;
        end
        if (b<10)
            AO22 controls(.A(controller_latched[b]),.B(controller_read),
                          .C(payload[b]),.D(payload_read),.Y(controller_bit));
        else if (b<26) assign controller_bit = payload[b] && payload_read;
        else assign controller_bit = 0;
        assign halt_bit = b==0 && halt_read && saved_halt;
        assign load_word[b] = direct || event_bit || controller_bit || key_bit || halt_bit;
    end
    wire latch_event = !rst && !external_hold && state==S_LOAD &&
                       load_done && read_input && take_event;
    wire [25:0] ack_next;
    for (genvar b=0; b<26; b++) begin : event_lanes
        AO22 hold_or_accept(.A(event_ack_data[b]), .B(!rst && !latch_event),
                            .C(payload[b]), .D(latch_event), .Y(ack_next[b]));
    end
    always_ff @(posedge clk) begin
        event_ack <= latch_event;
        event_ack_data <= ack_next;
    end

    task automatic enter_firmware();
        begin
            supervisor <= 1;
            kernel_calls <= 0;
            kernel_data <= 0;
            halted <= 0;
            state <= S_FETCH;
        end
    endtask
`else
    wire [31:0] load_word = mem_rdata;
    wire load_done = mem_ready, store_done = mem_ready;
    wire [31:0] next_pc = pc + 1'b1;
`endif

    // A counter high word only advances when its low word wraps. Each
    // enable drives one 32-bit word, including the three snapshots.
    wire count_cycle = !external_jump_valid && !external_hold;
    wire count_retired = count_cycle && state==S_EXEC;
    wire read_pmc = count_retired && opcode==OP_RDPMC;
    wire [2:0] take_snapshot = {
        (count_retired && opcode==OP_RDTIME) || (read_pmc && ir[11:0]==4),
        read_pmc && ir[11:0]==1, read_pmc && ir[11:0]==0
    };
    wire [63:0] counters [0:2];
    wire [31:0] snapshots [0:2];
    assign counters[2] = time_counter;
    for (genvar n=0; n<3; n++) begin : performance
        if (n<2) begin : counted
            wire advance = n==0 ? count_cycle : count_retired;
            for (genvar half=0; half<2; half++) begin : words
                logic [31:0] value;
                wire [31:0] incremented = value+1'b1;
                wire step_word = advance && (half==0 || &counters[n][31:0]);
                wire hold_word = !rst && !step_word;
                wire update_word = !rst && step_word;
                wire [31:0] next_value;
                for (genvar b=0; b<32; b++) begin : bits
                    AO22 select_bit(.A(value[b]), .B(hold_word),
                                    .C(incremented[b]), .D(update_word), .Y(next_value[b]));
                end
                always_ff @(posedge clk) value <= next_value;
                assign counters[n][32*half+:32] = value;
            end
        end
        // Pair the pre-increment high half with the low half already
        // on the result bus. A hold or jump suppresses both operations.
        logic [31:0] snapshot;
        wire hold_sample = !rst && !take_snapshot[n];
        wire sample = !rst && take_snapshot[n];
        wire [31:0] next_snapshot;
        for (genvar b=0; b<32; b++) begin : upper
            AO22 select_bit(.A(snapshot[b]), .B(hold_sample),
                            .C(counters[n][32+b]), .D(sample), .Y(next_snapshot[b]));
        end
        always_ff @(posedge clk) snapshot <= next_snapshot;
        assign snapshots[n] = snapshot;
    end
    wire [63:0] cycle_counter = counters[0], retired_counter = counters[1];
    wire [31:0] cycle_snapshot_hi = snapshots[0], retired_snapshot_hi = snapshots[1];
    wire [31:0] time_snapshot_hi = snapshots[2];

    // These instructions are mutually exclusive. Every accepted read shifts
    // in one word. Stalls keep all lanes fixed. Sixteen reads replace the
    // block completely. The longer form reuses four idle result slots.
    wire [31:0] compare_word;
    logic [4:0] sha_word_index;
    // Capture rd in the address latch and ra in the data latch for
    // every bulk operation. HASHCMP reads rd first, SHA writes it last.
    // Swap only the word address feeding the RAM adder, never two words.
    localparam integer RAM_W = $clog2(`SHAMA_RAM_BYTES);
    wire hash_use_ra = state == S_SHA64_LOAD || state == S_DSHA_LOAD || state == S_HASH_LOAD_TARGET;
    wire [RAM_W-1:2] hash_base = hash_use_ra ? store_value[RAM_W-1:2] : effective_addr[RAM_W-1:2];
    wire [4:0] hash_index = (state == S_NONCE_READ || state == S_NONCE_WRITE) ? 5'd19 : sha_word_index;
    wire [RAM_W-1:2] hash_row = hash_base + hash_index;
    wire [31:0] hash_addr = {hash_row, 2'b00};
`ifdef SHAMA_FLASH_OS
    assign stored_word = state==S_STORE ? effective_addr[11:2] : hash_addr[11:2];
    assign rewrites_program = state==S_STORE ? effective_addr<`SHAMA_APP_BACKING_BYTES :
                                             hash_addr<`SHAMA_APP_BACKING_BYTES;
`endif
    wire [31:0] ra_value, rb_value, rd_value;
    wire [31:0] stack_payload = opcode==OP_PUSH ? rd_value : pc;
    logic [5:0] round_counter;
    logic comparison_decided, comparison_less;

    localparam [255:0] HASH_IV = {
        32'h6a09e667,32'hbb67ae85,32'h3c6ef372,32'ha54ff53a,
        32'h510e527f,32'h9b05688c,32'h1f83d9ab,32'h5be0cd19
    };
    localparam [1:0] H_IDLE=0, H_FIRST=1, H_PAD=2, H_SECOND=3;
    logic [1:0] hash_phase;
    logic hash_start, core_start, hash_complete;
    wire core_done;
    wire [31:0] hash_output;
    wire [31:0] round_a, round_e;
    wire [5:0] hash_debug_round;
    wire long_message = opcode == OP_DSHA256;
    wire accepting = mem_ready && !external_hold && !external_jump_valid;
    wire take_block = state==S_SHA64_LOAD || state==S_HASH_LOAD_HASH ||
                      state==S_HASH_LOAD_TARGET || (state==S_DSHA_LOAD && !sha_word_index[4]);
    // A stalled memory bus never advances the loader. The engine keeps
    // running across CPU holds and publishes only the fully retired words.
`ifdef SHAMA_CPU_SHA_LANES
    localparam SHA_LANES = 1;
`else
    localparam SHA_LANES = 0;
`endif
`ifdef SHAMA_CPU_SHA_PORTS
    localparam SHA_PORTS = 1;
`else
    localparam SHA_PORTS = 0;
`endif
    sha256_datapath #(.CPU_STREAM(1),.INITIAL(HASH_IV),
                      .LOCAL_LANES(SHA_LANES),.LOCAL_PORTS(SHA_PORTS)) u_hash(
        .clk(clk), .rst(rst || external_jump_valid), .start(core_start),
        .state_in(256'b0), .seed(256'b0), .block_in(512'b0), .preloaded(1'b1),
        .take_word(accepting && take_block),
        .take_tail(accepting && state==S_DSHA_LOAD && sha_word_index[4]),
        .first_block(hash_phase==H_FIRST), .chained(hash_phase==H_PAD),
        .rehash(hash_phase==H_SECOND), .long_message(long_message),
        .read_index(sha_word_index[2:0]), .read_word(hash_output),
        .manual(hash_phase==H_IDLE),
        .operands({regs[1],regs[2],regs[3],regs[4],regs[5],regs[6],regs[7],regs[8],regs[9],regs[10]}),
        .next_a(round_a), .next_e(round_e),
        .word_in(bswap32(mem_rdata)), .compare_word(compare_word), .busy(), .done(core_done),
        .state_out(), .debug_round(hash_debug_round), .debug_state(debug_sha_state)
    );

    // Each request consumes its own completion. Never reuse a previous
    // done pulse on the first wait edge of a second instruction.
    always_ff @(posedge clk) begin
        if (rst || external_jump_valid) begin
            hash_phase <= H_IDLE;
            core_start <= 0;
            hash_complete <= 0;
        end else begin
            core_start <= 0;
            if (hash_start) begin
                hash_phase <= H_FIRST;
                core_start <= 1;
            end else if (core_done) begin
                if (hash_phase == H_FIRST) begin
                    hash_phase <= H_PAD;
                    core_start <= 1;
                end else if (hash_phase == H_PAD && long_message) begin
                    hash_phase <= H_SECOND;
                    core_start <= 1;
                end else begin
                    hash_phase <= H_IDLE;
                    hash_complete <= 1;
                end
            end else if (!external_hold && (state == S_SHA64_WAIT || state == S_DSHA_WAIT))
                hash_complete <= 0;
        end
    end

    assign sha_busy = hash_phase != H_IDLE;
    assign debug_pc = pc;
    assign debug_instruction = ir;
    assign debug_flags = {flag_valid,flag_v,flag_n,flag_c,flag_z};
    assign debug_sha_round = sha_busy ? hash_debug_round : round_counter;
    assign debug_state = state;
`ifdef SHAMA_PRIVATE_STACKS
    // The pointers count live words. The separate row registers keep both
    // addresses and the data stable across reset or an external jump during
    // a write. Empty stacks ignore those pins until the next valid push.
    logic call_pending = 1'b0, data_pending = 1'b0;
    wire stage_stack = state == S_STACK_SETUP && !external_hold && !external_jump_valid && !rst;
    always_ff @(posedge clk) begin
        call_pending <= stage_stack && opcode != OP_PUSH;
        data_pending <= stage_stack && opcode == OP_PUSH;
    end
    // No combinational opcode decode directly drives a storage cell.
    WRITE_GUARD call_gate(.A(call_pending), .B(rst), .Y(call_write_commit));
    WRITE_GUARD data_gate(.A(data_pending), .B(rst), .Y(data_write_commit));
    wire stack_stall = state == S_STACK_SETUP;
`else
    wire stack_stall = 1'b0;
`endif
`ifdef SHAMA_COMPACT_ARITHMETIC
    // No arithmetic pair overlaps a bulk transfer. Each sequence starts
    // its index at zero and owns the two load/store words until retirement.
    // IR and the source register bank stay stable until the final writeback.
    wire [3:0] arithmetic_pair = sha_word_index[3:0];
    function automatic [63:0] arithmetic_step(
        input logic [63:0] work, input logic [31:0] operand, input logic multiply
    );
        logic [31:0] shifted,addend,partial;
        logic [33:0] sum;
        logic [32:0] trial;
        begin
            // Consume one dividend/multiplier bit, most significant first.
            // For division the partial remainder is bounded by the prefix
            // consumed so far, so its left shift fits through step 32.
            shifted={work[62:32],!multiply && work[31]};
            addend=(operand ^ {32{!multiply}}) & {32{work[31] || !multiply}};
            // A low bit of 1 opposite the carry input feeds it into bit 0.
            sum={1'b0,shifted,1'b1}+{1'b0,addend,!multiply};
            trial=sum[33:1];
            // A subtraction carry accepts the new quotient bit. For zero
            // divisor every bit succeeds and the remainder is the dividend.
            partial=(multiply || trial[32]) ? trial[31:0] : shifted;
            arithmetic_step={partial,work[30:0],!multiply && trial[32]};
        end
    endfunction
    wire arithmetic_stall=state==S_ARITHMETIC;
`else
    wire arithmetic_stall=1'b0;
`endif
    // A pending fetch cannot stall the instruction currently in EX.
    assign debug_stall = external_hold || stack_stall || arithmetic_stall ||
                         (state!=S_EXEC && mem_valid && !mem_ready) ||
                         (sys_valid && !sys_ready) || sha_busy;
`ifdef SHAMA_CPU_REGISTER_LINKS
    for (genvar r=1; r<=10; r++)
        assign regs[r] = rf_operands[32*(r-1)+:32];
    assign regs[15] = rf_r15;
`else
    genvar register_index;
    generate for(register_index=0;register_index<16;register_index=register_index+1) begin: debug_regs
        assign debug_registers[register_index*32 +:32] = register_index==0 ? 32'd0 : regs[register_index];
    end endgenerate
`endif

    // Three concurrent reads suffice. CH/MAJ use the low nibble as
    // their third operand, and RDPMC reads a selected register through
    // the same port. None of those instructions reads the previous rd.
    // CH and MAJ differ only in bit 0. Select their shared four-bit
    // source before decoding it in parallel with the other two ports.
    wire [3:0] third_read = ir[3:0];
`ifndef SHAMA_CPU_EXEC_MATRIX
    wire select_third = opcode[7:1]==OP_CH[7:1] || opcode==OP_RDPMC;
`endif
    wire [3:0] d_index = select_third ? third_read : rd;
    wire [15:1] select_a, select_b, select_d;
    assign regs[0] = 32'b0;
`ifdef SHAMA_CPU_BYPASS
    // The unpaired r15 lane supplies the fourth input of each final
    // product pair. Only three extra taps per bit leave the WB latch.
    // Kill the stale row in the one-hot decoder, never the entire word.
    wire bypass_a = writeback_valid && ra == writeback_rd;
    wire bypass_b = writeback_valid && rb == writeback_rd;
    wire bypass_d = writeback_valid && d_index == writeback_rd;
`endif
    for (genvar r = 1; r < 16; r++) begin : decode
`ifdef SHAMA_CPU_BYPASS
        wire live = writeback_rd != r;
`else
        wire live = 1;
`endif
        assign select_a[r] = live && ra == r;
        assign select_b[r] = live && rb == r;
        assign select_d[r] = live && d_index == r;
    end
`ifdef SHAMA_CPU_REGISTER_LINKS
    assign rf_select_a = select_a;
    assign rf_select_b = select_b;
    assign rf_select_d = select_d;
    assign rf_bypass_a = bypass_a;
    assign rf_bypass_b = bypass_b;
    assign rf_bypass_d = bypass_d;
    assign rf_bypass_data = effective_addr;
    assign ra_value = rf_read_a;
    assign rb_value = rf_read_b;
    assign rd_value = rf_read_d;
`else
    // Seven pairs and the unpaired r15 drive eight positive terms per
    // bit. The subtract comparator passes r15 only when its inhibit is low.
    for (genvar lane = 0; lane < 32; lane++) begin : register_reads
`ifdef SHAMA_NATIVE_CELLS_SVH
        wire [7:0] a, b, d;
        for (genvar p=0; p<7; p++) begin : pairs
            localparam integer LO=2*p+1, HI=LO+1;
            wire x=regs[LO][lane], y=regs[HI][lane];
            AO22 read_a(.A(x),.B(select_a[LO]),.C(y),.D(select_a[HI]),.Y(a[p]));
            AO22 read_b(.A(x),.B(select_b[LO]),.C(y),.D(select_b[HI]),.Y(b[p]));
            AO22 read_d(.A(x),.B(select_d[LO]),.C(y),.D(select_d[HI]),.Y(d[p]));
        end
`ifdef SHAMA_CPU_BYPASS
        AO22 tail_a(.A(regs[15][lane]),.B(select_a[15]),.C(effective_addr[lane]),.D(bypass_a),.Y(a[7]));
        AO22 tail_b(.A(regs[15][lane]),.B(select_b[15]),.C(effective_addr[lane]),.D(bypass_b),.Y(b[7]));
        AO22 tail_d(.A(regs[15][lane]),.B(select_d[15]),.C(effective_addr[lane]),.D(bypass_d),.Y(d[7]));
`else
        WRITE_GUARD tail_a(.A(regs[15][lane]),.B(!select_a[15]),.Y(a[7]));
        WRITE_GUARD tail_b(.A(regs[15][lane]),.B(!select_b[15]),.Y(b[7]));
        WRITE_GUARD tail_d(.A(regs[15][lane]),.B(!select_d[15]),.Y(d[7]));
`endif
        assign ra_value[lane] = |a;
        assign rb_value[lane] = |b;
        assign rd_value[lane] = |d;
`else
        // Standalone logic probes can run without the native cell library.
        wire [15:1] bits;
        for (genvar r = 1; r < 16; r++)
            assign bits[r] = regs[r][lane];
        assign ra_value[lane] = |(bits & select_a);
        assign rb_value[lane] = |(bits & select_b);
        assign rd_value[lane] = |(bits & select_d);
`endif
    end

`endif
    function automatic logic [31:0] bswap32(input logic [31:0] x);
        bswap32 = {x[7:0],x[15:8],x[23:16],x[31:24]};
    endfunction

    function automatic logic [31:0] rotr(input logic [31:0] x, input integer n);
        rotr = (x >> n) | (x << (32-n));
    endfunction

    function automatic logic [31:0] f_bsig0(input logic [31:0] x);
        f_bsig0 = rotr(x,2)^rotr(x,13)^rotr(x,22);
    endfunction
    function automatic logic [31:0] f_bsig1(input logic [31:0] x);
        f_bsig1 = rotr(x,6)^rotr(x,11)^rotr(x,25);
    endfunction
    function automatic logic [31:0] f_ssig0(input logic [31:0] x);
        f_ssig0 = rotr(x,7)^rotr(x,18)^(x>>3);
    endfunction
    function automatic logic [31:0] f_ssig1(input logic [31:0] x);
        f_ssig1 = rotr(x,17)^rotr(x,19)^(x>>10);
    endfunction

    function automatic logic cond_true(input logic [3:0] cond, input logic [4:0] flags);
        logic slt, flag_valid, flag_v, flag_n, flag_c, flag_z;
        begin
            {flag_valid,flag_v,flag_n,flag_c,flag_z} = flags;
            slt = flag_n ^ flag_v;
            case(cond)
                4'd0: cond_true = flag_z;
                4'd1: cond_true = !flag_z;
                4'd2: cond_true = flag_c;
                4'd3: cond_true = !flag_c;
                4'd4: cond_true = slt;
                4'd5: cond_true = slt | flag_z;
                4'd6: cond_true = (!slt) & (!flag_z);
                4'd7: cond_true = !slt;
                4'd8: cond_true = flag_n;
                4'd9: cond_true = !flag_n;
                4'd10: cond_true = flag_valid;
                4'd11: cond_true = !flag_valid;
                default: cond_true = 1'b0;
            endcase
        end
    endfunction

    wire branch_taken = cond_true(rd,debug_flags);

    function automatic logic needs_ext(input logic [7:0] op);
        needs_ext = (op==OP_LDI)||(op==OP_LUI)||(op==OP_JMP)||(op==OP_BR)||(op==OP_CALL)
                 ||(op==OP_ADDI)||(op==OP_SUBI)||(op==OP_ANDI)||(op==OP_ORI)||(op==OP_XORI);
    endfunction

    // A bulk access is at most 80 bytes. Only one page boundary can be
    // crossed. Check the full page number once, then compare the byte
    // offset on the three pages immediately preceding a forbidden range.
    function automatic logic ram_range_ok(input logic [31:0] addr, input logic [7:0] last_offset);
        // Test the high address prefix once. The remaining page bits
        // select the two protected boundaries and the end of RAM.
        localparam integer TOP = $clog2(`SHAMA_RAM_BYTES);
        logic spill;
        begin
            spill = addr[7:0] > last_offset;
            ram_range_ok = (~|addr[31:TOP]) &&
                           (addr[TOP-1:8] < (`SHAMA_RAM_BYTES>>8)) &&
                           !(spill && addr[TOP-1:8]==((`SHAMA_RAM_BYTES>>8)-1));
`ifdef SHAMA_FLASH_OS
            if (!supervisor && ((addr[TOP-1:12]==2 && (addr[11:8]<4 || addr[11:8]>=7)) ||
                (spill && (addr[TOP-1:8]=='h1f || addr[TOP-1:8]=='h26))))
                ram_range_ok = 0;
`endif
        end
    endfunction

    // Largest offset keeping each read/write inside its final 256-byte page.
    localparam [7:0] LAST_32 = 256-32, LAST_64 = 256-64, LAST_80 = 256-80;
    wire source_fits = ram_range_ok(ra_value,
        opcode==OP_SHA256 ? LAST_64 : opcode==OP_DSHA256 ? LAST_80 : LAST_32);
    wire destination_fits = ram_range_ok(rd_value,opcode==OP_INCNONCE ? LAST_80 : LAST_32);

    // The installed RAM, flash and MMIO regions end on 8 KiB boundaries.
    // Check the final whole word before reporting misalignment.
    function automatic logic data_address_ok(input logic [31:0] addr, input logic [1:0] size);
        localparam integer RTOP = $clog2(`SHAMA_RAM_BYTES);
        localparam integer FTOP = $clog2(`SHAMA_FLASH_BYTES);
        logic end_word,ram,flash,io_region;
        begin
            end_word = (&addr[12:2]) && ((size==2 && |addr[1:0]) || (size==1 && &addr[1:0]));
            ram = (~|addr[31:RTOP]) && (addr[RTOP-1:13] < (`SHAMA_RAM_BYTES>>13));
            flash = addr[31:FTOP]==(32'h01000000>>FTOP) &&
                    addr[FTOP-1:13] < (`SHAMA_FLASH_BYTES>>13);
            io_region = addr[31:16]==16'h0200;
            data_address_ok =
                (ram && !(end_word && addr[RTOP-1:13]==((`SHAMA_RAM_BYTES>>13)-1))) ||
                (flash && !(end_word && addr[FTOP-1:13]==((`SHAMA_FLASH_BYTES>>13)-1))) ||
                (io_region && !(end_word && (&addr[15:13])));
`ifdef SHAMA_FLASH_OS
            if (supervisor) begin
                if (addr[31:13]==19'h00010 || (addr[31:16]==16'h0004
`ifdef SHAMA_OS_BYTES
                    && addr[15:0] < `SHAMA_OS_BYTES
`endif
                    )) data_address_ok = 1;
            end else if (ram && addr[RTOP-1:12]==2 &&
                            (addr[11:8]<4 || addr[11:8]>=7)) data_address_ok = 0;
`endif
        end
    endfunction

    task automatic fault(input logic [7:0] code);
        begin fault_code <= code; halted <= 1'b1; state <= S_HALTED; end
    endtask

    task automatic set_zn(input logic [31:0] v);
        begin
            flag_z <= (v == 0);
            flag_n <= v[31];
        end
    endtask

    // IR is held through every wait state. Supervisor stack transfers use
    // the default full-word size, just like LDW and STW.
`ifndef SHAMA_CPU_EXEC_MATRIX
    wire is_store = opcode==OP_STB || opcode==OP_STH || opcode==OP_STW;
`endif
    wire [1:0] mem_size = (opcode==OP_LDB || opcode==OP_STB) ? 2'd0 :
                          (opcode==OP_LDH || opcode==OP_STH) ? 2'd1 : 2'd2;

`ifdef SHAMA_FLASH_OS
    // An outstanding instruction wins until its acknowledgment, even
    // if execution has already reached LOAD or STORE. Fetches need only
    // 17 address bits, and bulk transfers only the installed RAM width.
    wire transfer = state==S_LOAD || state==S_STORE;
`ifdef SHAMA_CPU_PAIR_READ
    wire early_data = next_data_beat;
`else
    wire early_data = 0;
`endif
`ifdef SHAMA_CPU_BALANCED
    // The hit word reaches WB locally. IF can take the otherwise unused
    // bus on that very edge. Pending transfers keep their original owner.
    wire local_load = data_hit;
`else
    wire local_load = 0;
`endif
    wire req_fetch = !early_data && (local_load || state==S_FETCH || state==S_FETCH_EXT || state==S_EXEC ||
`ifdef SHAMA_CPU_RETURN
`ifdef SHAMA_PRIVATE_STACKS
                     state==S_STACK_SETUP ||
`endif
`endif
`ifdef SHAMA_CPU_ARITHMETIC_FETCH
                     (arithmetic_stall && fetch_pending) ||
`endif
                     state==S_HALTED || (transfer && fetch_pending));
    wire req_data = (transfer && !fetch_pending && !local_load) || early_data;
    wire req_hash = state==S_SHA64_LOAD || state==S_DSHA_LOAD || state==S_HASH_LOAD_HASH ||
                    state==S_HASH_LOAD_TARGET || state==S_NONCE_READ || state==S_SHA64_WRITE ||
                    state==S_DSHA_WRITE || state==S_NONCE_WRITE;
    wire [31:0] address_bus;
    assign address_bus[1:0] = 0;
    for (genvar i=2;i<32;i++) begin : address_lanes
        wire primary;
        if (i<19)
            AO22 source(.A(effective_addr[i]),.B(req_data),
                        .C(fetch_pc[i-2]),.D(req_fetch),.Y(primary));
        else assign primary = effective_addr[i] && req_data;
        if (i<RAM_W)
            AO21 secondary(.A(hash_addr[i]),.B(req_hash),.C(primary),.Y(address_bus[i]));
        else assign address_bus[i] = primary;
    end
`endif
    always_comb begin
        rd = ir[23:20];
        ra = ir[19:16];
        rb = ir[15:12];
        imm12 = ir[11:0];
        // Short immediates and branch destinations share the low 20 bits.
        // BRS discards the condition nibble. JMPS and CALLS keep all 24.
        immediate_value = {{12{ir[19]}},ir[19:0]};
        if (opcode==OP_JMPS || opcode==OP_CALLS) immediate_value[31:20] = {8'd0,ir[23:20]};
        if (opcode==OP_BRS) immediate_value[31:20] = 0;
        // INCNONCE uses the same bus after its acknowledged read.
`ifdef SHAMA_CPU_EXEC_MATRIX
        if (ex_extended || opcode==OP_INCNONCE) immediate_value = ext_word;
`else
        if (needs_ext(opcode) || opcode==OP_INCNONCE) immediate_value = ext_word;
`endif
        if (opcode==OP_LUI) immediate_value = {ext_word[19:0],12'd0};
        branch_target = immediate_value;

        mem_valid = 1'b0;
        mem_we = 1'b0;
`ifdef SHAMA_FLASH_OS
        mem_addr = address_bus;
        if (early_data) mem_addr[2] = 1;
`else
        mem_addr = 32'd0;
`endif
        mem_wdata = 32'd0;
        mem_wstrb = 4'b0000;

`ifndef SHAMA_FLASH_OS
        sys_valid = (state == S_SYS);
        sys_id = (opcode==OP_CFLUSH)?12'h014:ir[11:0];
        sys_args = {regs[6],regs[5],regs[4],regs[3],regs[2],regs[1]};
`endif

        case (state)
`ifdef SHAMA_FLASH_OS
`ifdef SHAMA_CPU_RETURN
`ifdef SHAMA_PRIVATE_STACKS
            S_STACK_SETUP: mem_valid = fetch_active;
`endif
`endif
`ifdef SHAMA_CPU_ARITHMETIC_FETCH
            S_ARITHMETIC: mem_valid = fetch_pending;
`endif
            S_FETCH, S_FETCH_EXT, S_EXEC, S_HALTED: begin
                mem_valid = fetch_active || early_data;
            end
`else
            S_FETCH, S_FETCH_EXT: begin
                mem_valid = 1;
                mem_addr = pc << 2;
            end
`endif
            S_LOAD,S_STORE: begin
`ifdef SHAMA_FLASH_OS
                // A predicted instruction read must finish before
                // handing the sole memory master to the data operation.
                mem_valid = !data_hit || (local_load && fetch_active);
                mem_we = state==S_STORE && !fetch_pending;
`else
                mem_valid = 1;
                mem_addr = {effective_addr[31:2],2'b00};
                mem_we = state==S_STORE;
`endif
                if (mem_we) begin
                    // Full words already have offset zero, including
                    // supervisor stack stores. Preserve all inactive bytes.
                    mem_wdata = store_value << {effective_addr[1:0],3'b000};
                    mem_wstrb = (mem_size==0 ? 4'b0001 : mem_size==1 ? 4'b0011 : 4'b1111)
                                << effective_addr[1:0];
                end
            end
            S_SHA64_LOAD, S_DSHA_LOAD, S_HASH_LOAD_HASH, S_HASH_LOAD_TARGET, S_NONCE_READ,
            S_SHA64_WRITE, S_DSHA_WRITE, S_NONCE_WRITE: begin
                mem_valid = 1;
`ifndef SHAMA_FLASH_OS
                mem_addr = hash_addr;
`endif
                mem_we = state==S_SHA64_WRITE || state==S_DSHA_WRITE || state==S_NONCE_WRITE;
                if (mem_we) mem_wstrb = 4'b1111;
                if (state==S_NONCE_WRITE) mem_wdata = incremented_nonce;
                else if (mem_we) mem_wdata = bswap32(hash_output);
            end
            default: begin end
        endcase
    end

    // ADD/ADC, SUB/SBC, unary arithmetic, compare, immediates and
    // effective addresses use one 33-bit adder. A subtract carry is
    // "no borrow", even for 0xffffffff plus an incoming borrow.
    logic [31:0] alu_left, alu_right;
    // Integer and bitwise instructions share both input selectors.
    // The compact machine also uses the adder on the first step of
    // each arithmetic pair and for the unsigned word comparison.
    // Select independent short groups beside each adder lane. Only
    // instructions consuming the ALU or Boolean outputs need a defined
    // pair. Address, immediate and arithmetic consumers are disjoint.
`ifndef SHAMA_CPU_EXEC_MATRIX
    wire read_unary = opcode==OP_NEG || opcode==OP_MOV || opcode==OP_NOT;
    wire test_pair = opcode==OP_CMP || opcode==OP_TEST;
    wire bump = opcode==OP_INC || opcode==OP_DEC;
    wire offset_alu = opcode[7:4]==OP_LDB[7:4];
`endif
    // The 18..1d, 2c..2e and 30..34 families consume rd. Shift
    // instructions use the separate barrel and ignore these selectors.
    wire lhs_d = !opcode[6] && ( (&opcode[5:4]) || (opcode[3] && |opcode[5:4]) );
    // Immediate users in groups 0, 1, 2 and 3 distinguish themselves
    // with bits 3..0. Do not put a full opcode decoder on every word.
    wire rhs_immediate = (!opcode[5] && !opcode[4] && (opcode[2] || opcode[0])) ||
                         (opcode[4] && (opcode[5] || opcode[3]) && (opcode[2] || opcode[1])) ||
                         (opcode[5] && !opcode[4] && opcode[3]);
    wire rhs_a = test_pair || read_unary;
    wire [31:0] byte_offset = {{20{imm12[11]}},imm12};
`ifdef SHAMA_COMPACT_ARITHMETIC
    wire pair_op = opcode[7:2]==OP_MUL[7:2] && opcode[1:0]!=3;
    wire [31:0] compare_target = bswap32(mem_rdata);
    wire [31:0] compare_source = compare_word;
    wire compare_op = opcode==OP_HASHCMP;
    wire [31:0] pair_lhs = {effective_addr[30:0],opcode!=OP_MUL && store_value[31]};
    wire mask_bit = opcode==OP_MUL && !store_value[31];
`else
    wire pair_op = 0, compare_op = 0, mask_bit = 0;
    wire [31:0] compare_target = 0, compare_source = 0, pair_lhs = 0;
`endif
`ifndef SHAMA_CPU_EXEC_MATRIX
    wire register_pair = opcode[7:2]==OP_ADD[7:2] ||
                         opcode[7:2]==OP_AND[7:2] || opcode[7:1]==OP_NAND[7:1] || opcode==OP_MAJ;
`endif
    wire lhs_a = register_pair || offset_alu;
    wire rhs_b = register_pair || (pair_op && !mask_bit);
    for (genvar lane=0; lane<32; lane++) begin : operand_lanes
        wire d_or_a, h_or_pair, b_or_imm, a_or_cmp, combined;
`ifdef SHAMA_NATIVE_CELLS_SVH
        AO22 left_regs(.A(rd_value[lane]),.B(lhs_d),.C(ra_value[lane]),.D(lhs_a),.Y(d_or_a));
        AO22 left_extra(.A(compare_source[lane]),.B(compare_op),.C(pair_lhs[lane]),.D(pair_op),.Y(h_or_pair));
        AO22 right_primary(.A(rb_value[lane]),.B(rhs_b),.C(immediate_value[lane]),.D(rhs_immediate),.Y(b_or_imm));
        AO22 right_extra(.A(ra_value[lane]),.B(rhs_a),.C(compare_target[lane]),.D(compare_op),.Y(a_or_cmp));
        AO21 addressing(.A(byte_offset[lane]),.B(offset_alu),.C(a_or_cmp),.Y(combined));
`else
        // Equivalent logic for isolated operand proofs without the gate library.
        assign d_or_a = (rd_value[lane] && lhs_d) || (ra_value[lane] && lhs_a);
        assign h_or_pair = (compare_source[lane] && compare_op) || (pair_lhs[lane] && pair_op);
        assign b_or_imm = (rb_value[lane] && rhs_b) || (immediate_value[lane] && rhs_immediate);
        assign a_or_cmp = (ra_value[lane] && rhs_a) || (compare_target[lane] && compare_op);
        assign combined = (byte_offset[lane] && offset_alu) || a_or_cmp;
`endif
        // Add one to the latched nonce via the idle immediate path.
        assign alu_left[lane] = d_or_a || h_or_pair || (lane==0 && opcode==OP_INCNONCE);
        assign alu_right[lane] = b_or_imm || combined || (bump && lane==0);
    end
`ifdef SHAMA_CPU_EXEC_MATRIX
    wire alu_subtract = compare_op || subtract;
    wire alu_carry_in = with_carry ? flag_c : alu_subtract;
`else
    // In group 1, use subtraction for 12,13,15..17,19,1b and 1d.
    // Both restoring division operations share the subtract input with CMP.
    wire alu_subtract = compare_op || opcode==OP_CMP ||
        (opcode[7:4]==OP_ADD[7:4] &&
         ((opcode[0] && (opcode[3] || opcode[2])) || (opcode[1] && !opcode[3])));
    wire alu_carry_in=(opcode[7:2]==OP_ADD[7:2] && opcode[0]) ? flag_c : alu_subtract;
`endif
    wire [31:0] alu_b=alu_right ^ {32{alu_subtract}};
`ifdef SHAMA_CPU_NATIVE_ALU
    wire [32:0] alu_wide;
    wire [31:0] slice_and, slice_or, slice_xor;
    shama_alu_slices alu(.left(alu_left),.right(alu_b),.cin(alu_carry_in),
        .sum(alu_wide),.bit_and(slice_and),.bit_or(slice_or),.bit_xor(slice_xor));
`else
    wire [33:0] alu_sum={1'b0,alu_left,1'b1}+{1'b0,alu_b,alu_carry_in};
    wire [32:0] alu_wide=alu_sum[33:1];
`endif
    wire [31:0] alu_value=alu_wide[31:0];
    wire alu_overflow=!(alu_left[31]^alu_b[31]) && (alu_left[31]^alu_value[31]);

`ifdef SHAMA_COMPACT_ARITHMETIC
    wire [31:0] first_partial = (opcode==OP_MUL || alu_wide[32]) ? alu_value : alu_left;
    wire [63:0] first_step = {first_partial,store_value[30:0],opcode!=OP_MUL && alu_wide[32]};
`ifdef SHAMA_CPU_NATIVE_ALU
    // The second half of the pair needs sum and carry only. The carry
    // chooses the restored remainder and supplies one quotient bit.
    wire divide = opcode!=OP_MUL;
    wire [31:0] next_lhs = {first_step[62:32],divide && first_step[31]};
    wire [31:0] next_rhs = (rb_value ^ {32{divide}}) & {32{first_step[31] || divide}};
    wire [32:0] next_sum;
    shama_alu_slices #(.SUM_ONLY(1)) pair_alu(
        .left(next_lhs), .right(next_rhs), .cin(divide), .sum(next_sum),
        .bit_and(), .bit_or(), .bit_xor());
    wire [31:0] next_partial = !divide || next_sum[32] ? next_sum[31:0] : next_lhs;
    wire [63:0] next_pair = {next_partial,first_step[30:0],divide && next_sum[32]};
`else
    wire [63:0] next_pair = arithmetic_step(first_step,rb_value,opcode==OP_MUL);
`endif
`endif

    // A left shift is a right shift with reversed input/output bit order.
    // Each stage supplies its own fill or wraps the shifted bits.
    function automatic [31:0] reverse_bits(input logic [31:0] value);
        for(integer k=0;k<32;k=k+1) reverse_bits[k]=value[31-k];
    endfunction
`ifdef SHAMA_CPU_EXEC_MATRIX
    wire [4:0] shift_count=shift_one ? 5'd1 : rb_value[4:0];
`else
    wire shift_left=opcode==OP_SHL || opcode==OP_ROL;
    wire rotation=opcode==OP_ROL || opcode==OP_ROR;
    wire [4:0] shift_count=opcode==OP_RSH1 ? 5'd1 : rb_value[4:0];
`endif
    wire [31:0] shift_word=shift_left ? reverse_bits(ra_value) : ra_value;
`ifdef SHAMA_CPU_EXEC_MATRIX
    wire sign_fill=shift_signed && ra_value[31];
`else
    wire sign_fill=opcode==OP_SAR && ra_value[31];
`endif
    wire [31:0] barrel [0:5];
    assign barrel[0]=shift_word;
    // Each stage can wrap only the low 1, 2, 4, 8 or 16 bits. Select
    // padding on those bits alone, keeping every intermediate 32 bits.
    for (genvar s=0;s<5;s++) begin : rotate_stage
        localparam integer N = 1<<s;
        wire [N-1:0] pad = rotation ? barrel[s][N-1:0] : {N{sign_fill}};
        assign barrel[s+1] = shift_count[s] ? {pad,barrel[s][31:N]} : barrel[s];
    end
    wire [31:0] shift_value=shift_left ? reverse_bits(barrel[5]) : barrel[5];
    logic [31:0] result;
    assign incremented_nonce = alu_value;
    // A single scalar result bus feeds every ordinary destination.
    // IR remains latched during memory stalls, stack reads and arithmetic,
    // so loads use rd directly and need no separate destination register.
    // Address checks reject any unaligned halfword before LOAD.
    wire [15:0] load_half = effective_addr[1] ? load_word[31:16] : load_word[15:0];
    wire [7:0] load_byte = effective_addr[0] ? load_half[15:8] : load_half[7:0];
    // Alignment guarantees that every size uses the selected low byte,
    // and both halfword and word loads use the same next eight bits.
    wire [31:0] loaded = {mem_size==2 ? load_word[31:16] : 16'd0,
                          mem_size!=0 ? load_half[15:8] : 8'd0, load_byte};
    // Every Boolean instruction leaves the adder's B input uninverted.
    wire [31:0] bit_and, bit_or, bit_xor;
`ifdef SHAMA_CPU_NATIVE_ALU
    assign bit_and = slice_and;
    assign bit_or = slice_or;
    assign bit_xor = slice_xor;
`else
    assign bit_and = alu_left & alu_b;
    assign bit_or = alu_left | alu_b;
    assign bit_xor = alu_left ^ alu_b;
`endif
    wire [31:0] bit_choice;
    for (genvar lane=0;lane<32;lane++)
        assign bit_choice[lane] = ra_value[lane] ? rb_value[lane] : rd_value[lane];
    wire [31:0] bit_majority = bit_and | (bit_xor & rd_value);
    logic scalar_op, write_zn;

`ifndef SHAMA_CPU_EXEC_MATRIX
    // Decode adjacent encodings together. MOV/LDI and LUI/LDIS pass
    // through OR with a zero operand, leaving the flags untouched.
    wire move_op = opcode[7:1]==OP_MOV[7:1] || opcode[7:1]==OP_LUI[7:1];
    wire use_or = move_op || opcode==OP_NOT || opcode==OP_OR || opcode==OP_ORI ||
                  opcode==OP_ORIS || opcode==OP_NOR;
    wire use_and = opcode==OP_AND || opcode==OP_ANDI || opcode==OP_ANDIS ||
                   opcode==OP_NAND || opcode==OP_TEST;
    wire use_xor = opcode==OP_XOR || opcode==OP_XORI || opcode==OP_XORIS || opcode==OP_XNOR;
    wire invert_result = opcode==OP_NOR || opcode[7:1]==OP_NAND[7:1] || opcode==OP_NOT;
    // The adder covers 10-13, 17, 18-1b and 1c-1d in addition to LEA
    // and CMP. The middle four shift opcodes occupy 28-2b.
    wire use_sum = opcode==OP_LEA || opcode==OP_CMP ||
                   opcode[7:2]==OP_ADD[7:2] || opcode==OP_NEG || opcode[7:2]==OP_INC[7:2] ||
                   opcode[7:1]==OP_ADDIS[7:1];
    wire use_shift = opcode==OP_SHL || opcode[7:2]==OP_SHR[7:2] || opcode==OP_RSH1;
    wire use_pop = opcode==OP_POP;
`endif
`ifdef SHAMA_PRIVATE_STACKS
    wire [31:0] popped = data_selected_word;
`else
    wire [31:0] popped = data_stack[(data_sp-1'b1)&8'hff];
`endif
`ifdef SHAMA_FLASH_OS
    wire pop_ready = !supervisor && data_sp!=0;
`else
    wire pop_ready = data_sp!=0;
`endif

    // RDTIME and counter four share the same low word. The bank selects
    // include all upper bits so unassigned counter numbers still read zero.
`ifndef SHAMA_CPU_EXEC_MATRIX
    wire read_pmc_word = opcode==OP_RDPMC;
`endif
    wire read_counts = read_pmc_word && ir[11:3]==0;
    wire read_debug = read_pmc_word && ir[11:3]==4;
    wire use_register = read_pmc_word && ir[11:4]==1;
    wire use_cycles = read_counts && ir[2:0]==0;
    wire use_retired = read_counts && ir[2:0]==1;
    wire use_cycles_hi = read_counts && ir[2:0]==2;
    wire use_retired_hi = read_counts && ir[2:0]==3;
    wire use_time = opcode==OP_RDTIME || (read_counts && ir[2:0]==4);
    wire use_time_hi = read_counts && ir[2:0]==5;
    wire use_pc = read_debug && ir[2:0]==0;
    wire [7:0] status_byte =
        ({8{read_debug && ir[2:0]==2}} & {3'd0,debug_flags}) |
        ({8{read_debug && ir[2:0]==3}} & fault_code) |
        ({8{read_debug && ir[2:0]==4}} & {2'd0,round_counter});
    wire [31:0] status_word = {24'd0,status_byte} |
        ({32{read_debug && ir[2:0]==1}} & {OP_RDPMC,ir[23:12],12'd33});

    // The first pair of rotations in BSIG0 and SSIG0 has the same
    // eleven-bit separation. Rotate the shared XOR before its last tap.
    wire [31:0] spread = ra_value ^ rotr(ra_value,11);
    wire [31:0] big0 = rotr(spread,2) ^ rotr(ra_value,22), big1 = f_bsig1(ra_value);
    wire [31:0] small0 = rotr(spread,7) ^ (ra_value>>3), small1 = f_ssig1(ra_value);
    wire [31:0] selected;
`ifndef SHAMA_CPU_EXEC_MATRIX
    wire choose_op = opcode==OP_CH, majority_op = opcode==OP_MAJ;
    wire big0_op = opcode==OP_BSIG0, big1_op = opcode==OP_BSIG1;
    wire small0_op = opcode==OP_SSIG0, small1_op = opcode==OP_SSIG1;
`endif
    // An inactive pair contributes zero. Join only ten full-width
    // terms and the sparse monitor word on each result bit.
    for (genvar lane=0; lane<32; lane++) begin : scalar_lanes
        wire [9:0] terms;
        AO22 arithmetic(.A(alu_value[lane]),.B(use_sum),.C(shift_value[lane]),.D(use_shift),.Y(terms[0]));
        AO22 boolean_pair(.A(bit_or[lane]),.B(use_or),.C(bit_and[lane]),.D(use_and),.Y(terms[1]));
        AO22 logic_stack(.A(bit_xor[lane]),.B(use_xor),.C(popped[lane]),.D(use_pop),.Y(terms[2]));
        AO22 functions(.A(bit_choice[lane]),.B(choose_op),
                       .C(bit_majority[lane]),.D(majority_op),.Y(terms[3]));
        AO22 big(.A(big0[lane]),.B(big0_op),.C(big1[lane]),.D(big1_op),.Y(terms[4]));
        AO22 small_pair(.A(small0[lane]),.B(small0_op),
                        .C(small1[lane]),.D(small1_op),.Y(terms[5]));
        AO22 lower(.A(cycle_counter[lane]),.B(use_cycles),
                   .C(retired_counter[lane]),.D(use_retired),.Y(terms[6]));
        AO22 upper(.A(cycle_snapshot_hi[lane]),.B(use_cycles_hi),
                   .C(retired_snapshot_hi[lane]),.D(use_retired_hi),.Y(terms[7]));
        AO22 timer(.A(time_counter[lane]),.B(use_time),.C(time_snapshot_hi[lane]),.D(use_time_hi),.Y(terms[8]));
        AO22 monitor(.A(pc[lane]),.B(use_pc),.C(rd_value[lane]),.D(use_register),.Y(terms[9]));
        assign selected[lane] = |{status_word[lane],terms};
    end
    always @* begin
        result = selected ^ {32{invert_result}};
`ifdef SHAMA_CPU_EXEC_MATRIX
        write_zn = ex_zn;
        scalar_op = ex_scalar || (use_pop && pop_ready);
`else
        write_zn = (use_or && !move_op) || use_and || use_xor || use_shift || (use_sum && opcode!=OP_LEA);
        // CMP and TEST update flags only. CH through SSIG1 write a
        // register without disturbing the integer flags.
        scalar_op = use_or || (use_and && opcode!=OP_TEST) || use_xor || use_shift ||
                    (use_sum && opcode!=OP_CMP) || (use_pop && pop_ready) ||
                    opcode[7:2]==OP_CH[7:2] || opcode[7:1]==OP_SSIG0[7:1] ||
                    opcode==OP_RDTIME || read_pmc_word;
`endif
`ifndef SHAMA_COMPACT_ARITHMETIC
        case (opcode)
            OP_MUL: begin result = ra_value*rb_value; scalar_op=1; write_zn=1; end
            OP_DIV: begin result = rb_value==0 ? 32'hffffffff : ra_value/rb_value; scalar_op=1; write_zn=1; end
            OP_MOD: begin result = rb_value==0 ? ra_value : ra_value%rb_value; scalar_op=1; write_zn=1; end
            default: begin end
        endcase
`endif
    end

`ifdef SHAMA_FLASH_OS
    wire take_irq = !supervisor && irq!=0 && ((state==S_HALTED && !fetch_pending) ||
                    (state==S_FETCH && valid_fetch && !fetch_pending && !writeback_valid && !resume_once));
    wire take_sys = !supervisor && state==S_EXEC && (opcode==OP_SYS || opcode==OP_CFLUSH);
    wire [12:0] trap_cause = take_irq ? irq : opcode==OP_CFLUSH ? 13'h1014 : {1'b0,ir[11:0]};
    wire return_irq = supervisor && state==S_EXEC && opcode==OP_IRET &&
                      kernel_calls==0 && kernel_data==0;
    wire load_register = state==S_LOAD && load_done && !(supervisor && opcode==OP_RET);
`else
    wire load_register = state==S_LOAD && mem_ready;
    wire store_sysret = state==S_SYS && sys_ready && opcode!=OP_CFLUSH;
`endif
`ifdef SHAMA_COMPACT_ARITHMETIC
    wire arithmetic_write = state==S_ARITHMETIC && arithmetic_pair==4'd15;
    // Select the retiring half of the arithmetic pair in parallel
    // with the load/scalar choice, keeping arithmetic priority.
    wire take_div = arithmetic_write && opcode==OP_DIV;
    wire take_high = arithmetic_write && opcode!=OP_DIV;
    wire take_load = !arithmetic_write && load_register;
    wire take_scalar = !arithmetic_write && !load_register;
`ifdef SHAMA_FLASH_OS
    // Scalar WB has already captured EX. Load and arithmetic replies
    // cannot coincide with a pending scalar. Select its latched value
    // in the existing pair to avoid a further full-width mux.
    wire [31:0] scalar_value = effective_addr;
`endif
`ifndef SHAMA_FLASH_OS
    wire [31:0] scalar_value = result;
`endif
    wire [31:0] write_data;
    for (genvar lane=0; lane<32; lane++) begin : writeback_lanes
        wire arithmetic, scalar;
        AO22 choose_arithmetic(.A(next_pair[lane]), .B(take_div),
                               .C(next_pair[32+lane]), .D(take_high), .Y(arithmetic));
        AO22 choose_scalar(.A(loaded[lane]), .B(take_load), .C(scalar_value[lane]), .D(take_scalar), .Y(scalar));
        assign write_data[lane] = arithmetic | scalar;
    end
`else
    wire arithmetic_write = 0;
    wire [31:0] write_data = load_register ? loaded : result;
`endif
`ifdef SHAMA_FLASH_OS
    // WB reuses the idle address latch. A scalar feeds that latch in EX,
    // freeing the register-bank write port for the previous instruction.
    // A returning load or multiply is already separated from EX by a stall.
    wire scalar_write = writeback_valid || load_register || arithmetic_write;
    wire [3:0] write_index = writeback_valid ? writeback_rd : rd;
`ifdef SHAMA_COMPACT_ARITHMETIC
    wire [31:0] retiring_value = write_data;
`else
    wire [31:0] retiring_value = writeback_valid ? effective_addr : write_data;
`endif
    always_ff @(posedge clk) begin
        if (rst || external_jump_valid) writeback_rd <= 0;
        else if (!external_hold)
            writeback_rd <= (state==S_EXEC && scalar_op) ? rd : 0;
    end
`else
    wire scalar_write = (state==S_EXEC && scalar_op) || load_register || arithmetic_write;
    wire [3:0] write_index = rd;
    wire [31:0] retiring_value = write_data;
`endif

`ifdef SHAMA_COMPACT_ARITHMETIC
    wire unequal_words = |alu_value;
    wire word_is_smaller = !alu_wide[32];
`else
    wire unequal_words = compare_word != bswap32(mem_rdata);
    wire word_is_smaller = compare_word < bswap32(mem_rdata);
`endif

`ifdef SHAMA_PRIVATE_STACKS
    wire [31:0] stack_result = call_selected_word;
`else
    wire [31:0] stack_result = call_stack[(call_sp-1'b1)&8'hff];
`endif

`ifdef SHAMA_FLASH_OS
    // IF reads only legal executable words. ID predicts short loops before
    // EX sees the condition flags. Neither a misprediction nor a cancelled
    // instruction ever issues a speculative data access or an MMIO read.
    function automatic logic stream_op(input logic [7:0] op);
        begin
            case (op)
                OP_NOP, OP_MOV, OP_LDI, OP_LUI, OP_LDIS,
                OP_ADD, OP_ADC, OP_SUB, OP_SBC, OP_NEG, OP_INC, OP_DEC,
                OP_ADDI, OP_SUBI, OP_ADDIS, OP_SUBIS,
                OP_AND, OP_OR, OP_XOR, OP_NOR, OP_NAND, OP_XNOR, OP_NOT,
                OP_SHL, OP_SHR, OP_SAR, OP_ROL, OP_ROR, OP_RSH1,
                OP_ANDI, OP_ORI, OP_XORI, OP_ANDIS, OP_ORIS, OP_XORIS,
                OP_CMP, OP_TEST, OP_JMP, OP_JMPS, OP_BR, OP_BRS, OP_LEA,
                OP_RDPMC, OP_RDTIME, OP_CH, OP_MAJ, OP_BSIG0, OP_BSIG1,
                OP_SSIG0, OP_SSIG1: stream_op = 1;
                default: stream_op = 0;
            endcase
        end
    endfunction

    wire need_word = state==S_FETCH || state==S_FETCH_EXT;
    wire word_matches = front_valid && front_pc==pc[16:0];
    wire irq_wait = !supervisor && |irq && !resume_once;
    wire execute_branch = opcode==OP_BR || opcode==OP_BRS;
    logic predicted_direction;
    wire prediction_ok = !execute_branch || (predicted_direction==branch_taken);
    wire [7:0] decode_op = decode_word[31:24];
    // SHAROUND reads the fixed ten-word tuple directly. Traps and IRET
    // have priority on r15. Do not overlap any of them with scalar WB.
    wire special_read = decode_op==OP_SHAROUND || decode_op==OP_SYS ||
                        decode_op==OP_CFLUSH || decode_op==OP_IRET;
`ifdef SHAMA_CPU_BYPASS
    wire dependency = scalar_op && rd!=0 && special_read;
`else
    wire decode_branch = decode_op==OP_BR || decode_op==OP_BRS ||
                         decode_op==OP_JMP || decode_op==OP_JMPS;
    wire third_source = decode_op==OP_CH || decode_op==OP_MAJ || decode_op==OP_RDPMC;
    wire dependency = scalar_op && rd!=0 && !decode_branch &&
                      (special_read || decode_word[23:20]==rd || decode_word[19:16]==rd ||
                       decode_word[15:12]==rd || (third_source && decode_word[3:0]==rd));
`endif
    // Data operations may prefetch a successor, but issue it only
    // after completing the current ordered transfer.
    function automatic logic memory_op(input logic [7:0] op);
        memory_op = op[7:3]==OP_LDB[7:3] && op[2:1]!=2'b11;
    endfunction
`ifdef SHAMA_CPU_ARITHMETIC_FETCH
    // On the single-word bus, a pair uses two separately acknowledged
    // beats. Streamed instructions already request the sequential word
    // in ID. The 16 arithmetic cycles leave the port free even when
    // the successor starts the next aligned instruction line.
    wire group_arithmetic = state!=S_FETCH_EXT &&
        (decode_op==OP_MUL || decode_op==OP_DIV || decode_op==OP_MOD);
    wire wait_arithmetic = opcode==OP_MUL || opcode==OP_DIV || opcode==OP_MOD;
`else
    wire group_arithmetic = 0, wait_arithmetic = 0;
`endif
`ifdef SHAMA_CPU_EXEC_MATRIX
    wire executing_memory = ex_memory;
`else
    wire executing_memory = memory_op(opcode);
`endif
    wire chain = state==S_EXEC && front_valid && !executing_memory && !wait_arithmetic && prediction_ok &&
                 !dependency && !irq_wait && !invalid_vector;
    wire stream_load = local_load && executing_memory && word_matches && valid_fetch &&
                       !invalid_vector && !irq_wait;
    wire dispatch = stream_load || chain ||
        (need_word && valid_fetch && word_matches &&
         (state==S_FETCH_EXT || (!invalid_vector && !irq_wait)));
    wire extension = state==S_FETCH_EXT;
    wire [7:0] predict_op = extension ? opcode : decode_op;
    wire [3:0] predict_condition = extension ? rd : decode_word[23:20];
`ifdef SHAMA_CPU_PLA
    // ID and EX overlap. ID needs only the five fetch controls and
    // cannot borrow EX's opcode when the two instructions differ.
    wire predict_branch, predict_jump, front_extended, front_memory, front_stream;
    shama_control_pla fetch_controls(.opcode(predict_op), .extended(front_extended),
        .stream(front_stream), .memory(front_memory), .branch(predict_branch), .jump(predict_jump));
    wire decode_extension = !extension && front_extended;
`else
    wire predict_branch = predict_op==OP_BRS || predict_op==OP_BR;
    wire predict_jump = predict_op==OP_JMPS || predict_op==OP_JMP;
    wire decode_extension = !extension && needs_ext(decode_op);
    wire front_memory = memory_op(predict_op), front_stream = stream_op(predict_op);
`endif
    wire [16:0] decoded_target = decode_word[16:0];
    wire target_high = |decode_word[19:17] || ((extension || !predict_branch) && |decode_word[23:20])
                       || (extension && |decode_word[31:24]);
    // An admitted PC never wraps in 17 bits. Comparing against the
    // header (or extension) avoids waiting for the incrementer.
    wire backward = decoded_target <= front_pc;
`ifdef SHAMA_CPU_FLAG_HINTS
    // Stable flags are an exact hint. On the cycle producing new
    // flags, retain the short static path. EX still owns the decision.
    wire direction_hint = (state==S_EXEC && write_zn) ? backward :
                          cond_true(predict_condition,debug_flags);
`else
    wire direction_hint = backward;
`endif
`ifdef SHAMA_CPU_LOOP_EXIT
    // A subtract without borrow is zero exactly when its operands match.
    // Take the ordinary operand lanes before the hash comparison mux.
    // Its live memory input must never feed a prediction or the address
    // of the transaction that supplies that very word. The instruction
    // and its branch continue to retire independently.
    wire subtract_count = opcode==OP_DEC || opcode==OP_SUB || opcode==OP_SUBI ||
                          opcode==OP_SUBIS || opcode==OP_CMP;
    wire count_branch = predict_op==OP_BRS && predict_condition[3:1]==0 &&
                        !extension && (subtract_count || opcode==OP_INC);
    wire [31:0] count_right;
    for (genvar p=0; p<32; p++) begin : count_lanes
        assign count_right[p] = operand_lanes[p].b_or_imm ||
                                (ra_value[p] && rhs_a) || (bump && p==0);
    end
    wire last_count = opcode==OP_INC ? &rd_value : alu_left==count_right;
    wire count_zero = state==S_EXEC ? last_count : flag_z;
    wire hint_taken = count_branch ? count_zero ^ predict_condition[0] : direction_hint;
`else
    wire hint_taken = direction_hint;
`endif
    wire predict_taken = !decode_extension &&
        (predict_jump || (predict_branch && !target_high && hint_taken));
    wire [16:0] predicted_pc = predict_taken ? decoded_target : next_pc[16:0];
    wire stream_next = decode_extension || group_arithmetic || front_memory ||
        (front_stream && (!predict_branch || predict_condition<=11));
`ifdef SHAMA_CPU_RETURN
    // The dedicated user stack presents the top word throughout RET.
    // Start IF at EX while the row is still stable. A nested RET reads
    // the next row only on its own EX edge. Preserve an illegal target
    // for the normal full-width fetch fault instead of aliasing it.
    wire returning = state==S_EXEC && !supervisor && call_sp!=0 &&
                     (opcode==OP_RET || opcode==OP_IRET) && !irq_wait &&
                     legal_pc(stack_result,1'b0);
`ifdef SHAMA_PRIVATE_STACKS
    // The target was resolved on the last edge. The independent stack
    // setup cycle can fetch it without shortening either write phase.
    wire call_fetch = state==S_STACK_SETUP && opcode!=OP_PUSH;
`else
    wire call_fetch = 0;
`endif
`else
    wire returning = 0, call_fetch = 0;
`endif
    wire demand = (need_word || call_fetch) && valid_fetch && !word_matches && (extension || !irq_wait);
    wire preview = dispatch && stream_next && !(predict_taken && target_high)
                   && legal_pc({15'd0,predicted_pc},supervisor);
    localparam integer USER_WORDS = `SHAMA_APP_BACKING_BYTES >> 2;
    localparam integer USER_BITS = $clog2(USER_WORDS);
    wire [16:0] user_return_pc = {{(17-USER_BITS){1'b0}},stack_result[USER_BITS-1:0]};
    wire lookup = !rst && !external_hold && !fetch_pending && (demand || preview || returning);
    assign fetch_pc = fetch_pending ? front_pc : demand ? pc[16:0] :
                      returning ? user_return_pc : predicted_pc;

    // Eight resident words share four address tags. Each half of a pair
    // has independent validity. Filling a conflicting tag evicts its pair.
    // A registered index reads an existing word during ID concurrently
    // with IF's tag check. No extra instruction payload register is needed.
    // Both executable regions begin at an aligned origin. Omit high
    // offset bits that legal_pc rejects for both mappings. Keep the
    // separate supervisor bit, even for code with identical low PCs.
    localparam integer OFFSET_BITS = $clog2(CODE_WORDS>USER_WORDS ? CODE_WORDS : USER_WORDS);
`ifdef SHAMA_CPU_INSTRUCTION_PAIRS
    localparam integer INDEX_BITS = 2;
`else
    localparam integer INDEX_BITS = 3;
`endif
    localparam integer TAG_BITS = OFFSET_BITS-INDEX_BITS+1;
    wire [TAG_BITS-1:0] line_tag = {fetch_pc[16],fetch_pc[OFFSET_BITS-1:INDEX_BITS]};
    wire [7:0] hit, fill, resident;
    wire [TAG_BITS-1:0] tags [0:3];
    wire [31:0] words [0:7];
`ifdef SHAMA_CPU_INSTRUCTION_PAIRS
    // Two sets, two ways, eight resident words. Prefer a partial line
    // with the same tag, then an empty way, then the least recently used.
    // Hold the chosen way with front_pc until the transfer is acknowledged.
    logic [1:0] oldest;
    logic front_way;
    wire [1:0] way_valid, way_match;
    for (genvar way=0; way<2; way++) begin : fetch_ways
        wire [1:0] index = {way[0],fetch_pc[1]};
        assign way_valid[way] = |resident[2*index+:2];
        assign way_match[way] = way_valid[way] && tags[index]==line_tag;
    end
    wire choose_way = way_match[1] || (!way_match[0] && way_valid[0] &&
                      (!way_valid[1] || oldest[fetch_pc[1]]));
    wire selected_way = fetch_pending ? front_way : choose_way;
    wire [2:0] slot = {selected_way,fetch_pc[1:0]};
    wire [2:0] decode_slot = {front_way,front_pc[1:0]};
    wire same_line = |way_match;
    always_ff @(posedge clk) begin
        if (invalidate_caches) begin
            oldest <= 0;
            front_way <= 0;
        end else if (lookup) begin
            front_way <= choose_way;
            oldest[fetch_pc[1]] <= !choose_way;
        end
    end
`else
    wire [2:0] slot = fetch_pc[2:0];
    wire [2:0] decode_slot = front_pc[2:0];
    wire same_line = tags[fetch_pc[2:1]]==line_tag;
`endif
    wire instruction_hit = same_line && |hit;
    assign fetch_active = fetch_pending || (lookup && !instruction_hit);
`ifdef SHAMA_CPU_PAIR_READ
    // A second beat is useful only when the very next instruction
    // needs the high word. Require the same unmodified base, signed
    // displacement +4 without wrap, and an aligned cacheable pair.
    // Every permitted RAM/flash page has an 8-byte aligned boundary.
    // Exclude the shorter firmware constant window and all MMIO.
    wire same_base = ir[19:16]==decode_word[19:16] && (rd==0 || rd!=ra);
`ifdef SHAMA_CPU_DATA_PAIRS
    wire consecutive = decode_word[11:0]==ir[11:0]+12'd4 && ir[11:2]!=10'h1ff;
`else
    // The compact path admits pairs within one signed displacement
    // group. Bit 2 can advance without another displacement adder.
    wire consecutive = decode_word[11:3]==ir[11:3] && !ir[2] && decode_word[2] &&
                       decode_word[1:0]==ir[1:0];
`endif
    wire adjacent_load = data_fill && opcode==OP_LDW && decode_op==OP_LDW &&
                         word_matches && same_base && consecutive && !(|companion) &&
                         effective_addr[2:0]==0 && !effective_addr[18];
    logic pair_ready, pair_pending;
    // Commit to the second LDW at dispatch. A trap, an invalid vector
    // or a conflicting IF miss leaves it for the ordinary load path.
    // Use the free port in ID and EX. If still pending on entry to
    // LOAD, its identical full address continues the same transaction.
    wire start_pair = pair_ready && dispatch && state==S_FETCH && !external_hold &&
                      !rst && !fetch_active;
    assign next_data_beat = pair_pending || start_pair;
    always_ff @(posedge clk) begin
        if (invalidate_caches) begin
            pair_ready <= 0;
            pair_pending <= 0;
        end else begin
            if (!external_hold) pair_ready <= adjacent_load;
            if (next_data_beat)
                pair_pending <= !mem_ready && (state==S_FETCH || external_hold);
        end
    end
`endif
    wire fill_word = fetch_active && mem_ready;
    // A write to the visible program window invalidates user words
    // without evicting the loader loop running in protected flash.
    wire rewrite_code = store_ack && rewrites_program;
    for (genvar pair=0; pair<4; pair++) begin : instruction_pairs
        logic [TAG_BITS-1:0] tag;
        wire select_pair = slot[2:1]==pair;
        wire replace_pair = fill_word && select_pair;
        assign tags[pair] = tag;
        wire [TAG_BITS-1:0] next_tag;
        for (genvar b=0; b<TAG_BITS; b++) begin : tag_bits
            AO22 maintain(.A(tag[b]), .B(!replace_pair), .C(line_tag[b]), .D(replace_pair),
                          .Y(next_tag[b]));
        end
        always_ff @(posedge clk) tag <= next_tag;
        for (genvar side=0; side<2; side++) begin : halves
            localparam integer INDEX = 2*pair+side;
            logic valid;
            logic [31:0] word;
            wire selected_slot = select_pair && slot[0]==side;
            assign fill[INDEX] = fill_word && selected_slot;
            assign resident[INDEX] = valid;
            assign hit[INDEX] = selected_slot && valid;
            assign words[INDEX] = word;
            wire [31:0] next_word;
            for (genvar b=0; b<32; b++) begin : data_bits
                AO22 maintain(.A(word[b]), .B(!fill[INDEX]), .C(mem_rdata[b]), .D(fill[INDEX]),
                              .Y(next_word[b]));
            end
            always_ff @(posedge clk) begin
                word <= next_word;
                if (invalidate_caches) valid <= 0;
                else if (fill[INDEX]) valid <= 1;
                else if ((replace_pair && !same_line) || (rewrite_code && !tag[TAG_BITS-1]))
                    valid <= 0;
            end
        end
    end
    wire [7:0] select_decode;
    for (genvar index=0;index<8;index++)
        assign select_decode[index] = decode_slot==index;
    for (genvar lane=0;lane<32;lane++) begin : fetch_read
        wire [3:0] candidates;
        for (genvar pair=0;pair<4;pair++) begin : pairs
            AO22 select_word(.A(words[2*pair][lane]), .B(select_decode[2*pair]),
                             .C(words[2*pair+1][lane]), .D(select_decode[2*pair+1]),
                             .Y(candidates[pair]));
        end
        assign decode_word[lane] = |candidates;
    end
    always_ff @(posedge clk) begin
        if (invalidate_caches) begin
            front_valid <= 0;
            fetch_pending <= 0;
            front_pc <= 0;
            predicted_direction <= 0;
        end else begin
            if (lookup) begin
                front_pc <= fetch_pc;
                predicted_direction <= predict_taken;
            end
            fetch_pending <= fetch_active && !mem_ready;
            if (fill_word || (lookup && instruction_hit)) front_valid <= 1;
            else if ((!external_hold && (lookup || dispatch || take_irq || take_sys || return_irq))
                     || (rewrite_code && !supervisor))
                front_valid <= 0;
        end
    end
`endif

    // The address and data latches also hold a long literal, a pending
    // scalar writeback, or an arithmetic pair. These writers are disjoint.
    // Decode their enables once, in parallel with each operand, instead of
    // routing each source through the whole exception/stack priority tree.
    wire advancing = !rst && !external_jump_valid && !external_hold;
    wire execute = advancing && state==S_EXEC;
    wire access_operand = execute && opcode[7:3]==OP_LDB[7:3] && opcode[2:1]!=2'b11;
    wire write_operand = access_operand && is_store;
    wire bulk = execute && (opcode==OP_SHA256 || opcode==OP_DSHA256 || opcode==OP_HASHCMP);
    wire use_pointer = bulk || (execute && opcode==OP_INCNONCE);
    wire nonce_word = advancing && state==S_NONCE_READ && mem_ready;
`ifdef SHAMA_FLASH_OS
    wire pending_result = execute && scalar_op;
    wire capture_literal = advancing && state==S_FETCH_EXT && dispatch;
    wire [31:0] literal = decode_word;
    wire kernel_call = execute && supervisor && (opcode==OP_CALL || opcode==OP_CALLS) &&
                       kernel_calls!=32;
    wire kernel_push = execute && supervisor && opcode==OP_PUSH && kernel_data!=64;
    wire kernel_pop = execute && supervisor && opcode==OP_POP && kernel_data!=0;
    wire kernel_ret = execute && supervisor && opcode==OP_RET && kernel_calls!=0;
    wire save_stack = kernel_call || kernel_push;
    wire stack_access = save_stack || kernel_pop || kernel_ret;
    // The legal ranges are 0..31 before a call, 1..32 before a return
    // and 0..63 / 1..64 for pushes and pops. The RAM stacks begin at
    // 0x2040 and 0x2200; word 64 decrements to 63 in the six-bit index.
    wire [5:0] call_slot = kernel_calls + (opcode==OP_RET ? 6'd15 : 6'd16);
    wire [5:0] data_slot = kernel_data[5:0] - (opcode==OP_POP);
    wire data_slot_used = kernel_push || kernel_pop;
    wire [13:0] stack_address = {4'b1000,data_slot_used,1'b0,
                                 data_slot_used ? data_slot : call_slot,2'b00};
`else
    wire pending_result = 0, stack_access = 0, save_stack = 0;
    wire [13:0] stack_address = 0;
    wire capture_literal = advancing && state==S_FETCH_EXT && mem_ready;
    wire [31:0] literal = mem_rdata;
`endif
`ifdef SHAMA_COMPACT_ARITHMETIC
    wire begin_pair = execute && (opcode==OP_MUL || opcode==OP_DIV || opcode==OP_MOD);
    wire advance_pair = advancing && state==S_ARITHMETIC && arithmetic_pair!=4'd15;
    wire [63:0] pair_bits = next_pair;
`else
    wire begin_pair = 0, advance_pair = 0;
    wire [63:0] pair_bits = 0;
`endif
    wire operand_a = begin_pair || bulk;
    wire keep_address = !rst && !(pending_result || access_operand || use_pointer ||
                                  begin_pair || advance_pair || stack_access);
    wire keep_data = !rst && !(capture_literal || write_operand || nonce_word ||
                               operand_a || advance_pair || save_stack);
    wire [31:0] address_next, data_next;
    for (genvar b=0;b<32;b++) begin : work_latches
        wire pa,pb,pc_bit;
        AO22 address_a(.A(effective_addr[b]),.B(keep_address),.C(alu_value[b]),.D(access_operand),.Y(pa));
        AO22 address_b(.A(rd_value[b]),.B(use_pointer),.C(result[b]),.D(pending_result),.Y(pb));
        if (b<14)
            AO22 address_c(.A(pair_bits[b+32]),.B(advance_pair),.C(stack_address[b]),.D(stack_access),.Y(pc_bit));
        else assign pc_bit = pair_bits[b+32] && advance_pair;
        assign address_next[b]=pa || pb || pc_bit;
        wire da,db,dc;
        AO22 data_a(.A(store_value[b]),.B(keep_data),.C(rb_value[b]),.D(write_operand),.Y(da));
        AO22 data_b(.A(ra_value[b]),.B(operand_a),.C(pair_bits[b]),.D(advance_pair),.Y(db));
        AO22 data_c(.A(mem_rdata[b]),.B(nonce_word),.C(literal[b]),.D(capture_literal),.Y(dc));
        assign data_next[b]=da || db || dc || (stack_payload[b] && save_stack);
    end
    always_ff @(posedge clk) begin
        effective_addr <= address_next;
        store_value <= data_next;
    end

    // Feed the PC directly from one-hot sources. Dispatch wins over a
    // correctly predicted branch: the decoded successor already has its
    // own PC+1. All exceptions and mispredictions keep full-width targets.
`ifdef SHAMA_FLASH_OS
    wire advance_pc = advancing && dispatch;
    wire read_header = advance_pc && !extension;
    wire [31:0] header = decode_word;
    wire trap_pc = advancing && (take_irq || take_sys);
    wire [31:0] vector = {15'd0,rst || trap_pc,15'd0,trap_pc};
    wire from_link = advancing && return_irq;
    wire [31:0] link_pc = saved_pc;

    // PC dispatch and supervisor frame capture must agree on the trap
    // edge. Split the shared write and hold controls at word boundaries.
    wire [69:0] frame_source = {halted,debug_flags,regs[15],pc};
    wire [69:0] frame_value = {saved_halt,saved_flags,saved_r15,saved_pc};
    wire [69:0] frame_next;
    for (genvar bank=0; bank<3; bank++) begin : supervisor_frame
        wire hold_word, save_word;
        BUF stable(.A(!rst && !trap_pc), .Y(hold_word));
        BUF capture(.A(trap_pc), .Y(save_word));
        for (genvar b=32*bank; b<32*(bank+1) && b<70; b++) begin : lanes
            AO22 hold_or_save(.A(frame_value[b]), .B(hold_word), .C(frame_source[b]),
                              .D(save_word), .Y(frame_next[b]));
        end
    end
    always_ff @(posedge clk)
        {saved_halt,saved_flags,saved_r15,saved_pc} <= frame_next;

    wire from_memory = advancing && state==S_LOAD && load_done && supervisor && opcode==OP_RET;
    wire [31:0] memory_pc = load_word;
    wire user_mode = !supervisor;
    wire call_allowed = supervisor ? kernel_calls!=32 : call_sp!=256;
`else
    wire advance_pc = advancing && (state==S_FETCH || state==S_FETCH_EXT) && mem_ready;
    wire read_header = advance_pc && state==S_FETCH;
    wire [31:0] header = mem_rdata;
    wire trap_pc = 0;
    wire [31:0] vector = 0;
    wire from_link = advancing && state==S_SYS && sys_ready && sys_jump_valid;
    wire [31:0] link_pc = sys_jump_pc;
    wire from_memory = !rst && external_jump_valid;
    wire [31:0] memory_pc = external_jump_pc;
    wire user_mode = 1;
    wire call_allowed = call_sp!=256;
`endif
    wire branch_pc = execute && !advance_pc &&
        (opcode==OP_JMP || opcode==OP_JMPS ||
         ((opcode==OP_BR || opcode==OP_BRS) && rd<=11 && branch_taken) ||
         ((opcode==OP_CALL || opcode==OP_CALLS) && call_allowed));
    wire stack_pc = execute && user_mode && call_sp!=0 && (opcode==OP_RET || opcode==OP_IRET);
    wire keep_pc = !rst && !external_jump_valid &&
                   !(advance_pc || branch_pc || from_link || from_memory || stack_pc || trap_pc);
    wire [31:0] pc_next, ir_next;
    for (genvar b=0;b<32;b++) begin : instruction_flow
        wire a,bits,c;
        AO22 maintain(.A(pc[b]), .B(keep_pc), .C(branch_target[b]), .D(branch_pc), .Y(a));
        AO22 returns(.A(link_pc[b]), .B(from_link), .C(stack_result[b]), .D(stack_pc), .Y(bits));
        AO22 fetched(.A(next_pc[b]), .B(advance_pc), .C(memory_pc[b]), .D(from_memory), .Y(c));
        assign pc_next[b] = a || bits || c || vector[b];
        AO22 decode(.A(ir[b]), .B(!rst && !read_header), .C(header[b]), .D(read_header), .Y(ir_next[b]));
    end
    always_ff @(posedge clk) begin
        pc <= pc_next;
        ir <= ir_next;
    end

    // Z and N have mutually exclusive writers. Keep the reduction of
    // the last arithmetic pair off the state transition priority chain.
    // CMP, TEST and writes to r0 must still publish both flags.
    always_ff @(posedge clk) begin
        if (rst || external_jump_valid) begin
            flag_z <= 0;
            flag_n <= 0;
        end else if (!external_hold) begin
`ifdef SHAMA_FLASH_OS
            if (return_irq) {flag_n,flag_z} <= {saved_flags[2],saved_flags[0]};
`endif
            if (state==S_EXEC && write_zn) set_zn(result);
            if (arithmetic_write) set_zn(write_data);
        end
    end

    // Only SHAROUND replaces eight registers together. Its destinations
    // and shift paths are fixed. Returns and traps also have fixed lanes.
    // Suppress both hold and write on reset. Keep the short enables
    // independent of each word's local 32-bit shift driver.
    wire clear_regs = rst || external_jump_valid;
    wire write_enable = !external_hold && scalar_write;
    wire round_write = !clear_regs && !external_hold && state==S_EXEC && opcode==OP_SHAROUND;
`ifdef SHAMA_CPU_REGISTER_LINKS
    assign rf_trap_write = !clear_regs && !external_hold && (take_irq || take_sys || return_irq);
    assign rf_trap_data = return_irq ? saved_r15 : {19'd0,trap_cause};
    assign rf_round_a = round_a;
    assign rf_round_e = round_e;
    assign rf_round_write = round_write;
    assign rf_write_data = retiring_value;
    for (genvar r = 1; r < 16; r++) begin : bank_enables
        wire addressed = write_enable && write_index==r;
        wire ordinary = !clear_regs && !(r<=8 && round_write) && !(r==15 && rf_trap_write);
        assign rf_keep[r] = ordinary && !addressed;
        assign rf_from_bus[r] = ordinary && addressed;
    end
`else
    for (genvar r = 1; r < 16; r++) begin : register_bank
        wire [31:0] round_value;
        if (r==1) assign round_value = round_a;
        else if (r==5) assign round_value = round_e;
        else assign round_value = regs[r-1];
        logic [31:0] value;
        assign regs[r] = value;
        // Choose the input once per row. If neither source writes, the
        // row holds its value and the input selection is immaterial.
        wire addressed = write_enable && write_index==r;
        wire shift_row;
        if (r<=8) BUF local_round(.A(round_write),.Y(shift_row));
        else assign shift_row = 0;
        wire from_bus = addressed && !clear_regs && !(r<=8 && round_write);
        wire [31:0] incoming;
        wire keep = !addressed && !clear_regs && !(r<=8 && round_write);
        for (genvar lane=0;lane<32;lane++) begin : columns
            wire ordinary;
            AO22 select_value(.A(value[lane]), .B(keep), .C(retiring_value[lane]), .D(from_bus),
                              .Y(ordinary));
            if (r<=8) begin : shift
                AO21 advance(.A(round_value[lane]), .B(shift_row), .C(ordinary), .Y(incoming[lane]));
            end else assign incoming[lane] = ordinary;
        end
        always_ff @(posedge clk) begin
            value <= incoming;
`ifdef SHAMA_FLASH_OS
            if (r==15 && !clear_regs && !external_hold && (take_irq || take_sys || return_irq))
                value <= return_irq ? saved_r15 : {19'd0,trap_cause};
`else
            if (r==1 && !clear_regs && !external_hold && store_sysret) value <= sys_ret[31:0];
            if (r==2 && !clear_regs && !external_hold && store_sysret) value <= sys_ret[63:32];
`endif
        end
    end
`endif

    always_ff @(posedge clk) begin
        if (rst) begin
            state <= S_FETCH;
`ifdef SHAMA_FLASH_OS
            supervisor <= 1;
            kernel_calls <= 0; kernel_data <= 0; resume_once <= 0;
`endif
            // Empty pointers hide old stack words until a push overwrites them.
            call_sp <= 0;
            data_sp <= 0;
            flag_c <= 0; flag_v <= 0; flag_valid <= 0;
            halted <= 0;
            fault_code <= 0;
            round_counter <= 0;
            cache_flush <= 0;
            hash_start <= 0;
            sha_word_index <= 0;
            comparison_decided <= 0; comparison_less <= 0;
        end else if(external_jump_valid) begin
`ifdef SHAMA_FLASH_OS
            supervisor <= 0;
            resume_once <= 0;
            kernel_calls <= 0;
            kernel_data <= 0;
`endif
            state <= S_FETCH;
            halted <= 1'b0;
            fault_code <= 0;
            round_counter <= 0;
            call_sp <= 0;
            data_sp <= 0;
            flag_c <= 0;flag_v <= 0;flag_valid <= 0;
            cache_flush <= 0;
            hash_start <= 0;
        end else if(external_hold) begin
            cache_flush <= 0;
            hash_start <= 0;
        end else begin
            cache_flush <= 0;
            hash_start <= 0;

`ifdef SHAMA_FLASH_OS
            // Drain an already issued speculative read before a fault or
            // interrupt. An aborted prediction never raises a vector fault.
            if (need_word && !valid_fetch && !fetch_pending) fault(8'd8);
            else if (supervisor && state==S_FETCH && word_matches && invalid_vector) fault(8'd1);
            else if (take_irq) enter_firmware();
            else
`endif
            case(state)
`ifdef SHAMA_FLASH_OS
                S_FETCH, S_FETCH_EXT: begin end  // ID dispatch is shared below.
`else
                S_FETCH: if (mem_ready) begin
                    if (needs_ext(mem_rdata[31:24]))
                        state <= S_FETCH_EXT;
                    else
                        state <= S_EXEC;
                end

                S_FETCH_EXT: if (mem_ready) begin
                    state <= S_EXEC;
                end

`endif
                S_EXEC: begin
                    case(opcode)
                        OP_NOP: state <= S_FETCH;
                        OP_HLT: begin halted <= 1; state <= S_HALTED; end

                        OP_ADDI,OP_ADDIS,OP_SUBI,OP_SUBIS,OP_ADD,OP_ADC,OP_SUB,OP_SBC,
                        OP_NEG,OP_INC,OP_DEC,OP_CMP:begin
                            flag_c<=alu_wide[32];flag_v<=alu_overflow;
                            state<=S_FETCH;
                        end
`ifdef SHAMA_COMPACT_ARITHMETIC
                        OP_MUL, OP_DIV, OP_MOD: begin
                            // Count once at EXEC, as for multi-cycle loads.
                            sha_word_index<=0;
                            state<=S_ARITHMETIC;
                        end
`endif
                        OP_TEST: state<=S_FETCH;
                        OP_JMP, OP_JMPS: state<=S_FETCH;
                        OP_BR, OP_BRS: begin if(rd>11) fault(8'd2); else state<=S_FETCH; end
                        OP_CALL, OP_CALLS: begin
`ifdef SHAMA_FLASH_OS
                            if (supervisor) begin
                                if (kernel_calls==32) fault(8'd3);
                                else begin
                                    kernel_calls <= kernel_calls + 1'b1;
                                    state <= S_STORE;
                                end
                            end else
`endif
                            if(call_sp==256) fault(8'd3);
                            else begin
                                call_sp<=call_sp+1'b1;
`ifdef SHAMA_PRIVATE_STACKS
                                call_row_address<=call_sp[7:0];
                                stack_write_data<=stack_payload; state<=S_STACK_SETUP;
`else
                                call_stack[call_sp[7:0]]<=pc; state<=S_FETCH;
`endif
                            end
                        end
                        OP_RET, OP_IRET: begin
`ifdef SHAMA_FLASH_OS
                            if (supervisor && opcode==OP_IRET) begin
                                if (kernel_calls!=0 || kernel_data!=0) fault(8'd4);
                                else begin
                                    supervisor <= 0; resume_once <= 1;
                                    {flag_valid,flag_v,flag_c} <= {saved_flags[4:3],saved_flags[1]};
                                    halted <= saved_halt;
                                    if (saved_halt) state <= S_HALTED;
                                    else state <= S_FETCH;
                                end
                            end else if (supervisor) begin
                                if (kernel_calls==0) fault(8'd4);
                                else begin
                                    kernel_calls <= kernel_calls - 1'b1;
                                    state <= S_LOAD;
                                end
                            end else
`endif
                            if(call_sp==0) fault(8'd4);
                            else begin
                                call_sp<=call_sp-1'b1; state<=S_FETCH;
`ifdef SHAMA_PRIVATE_STACKS
                                call_row_address<=call_sp[7:0]-8'd2;
`endif
                            end
                        end
                        OP_PUSH: begin
`ifdef SHAMA_FLASH_OS
                            if (supervisor) begin
                                if (kernel_data==64) fault(8'd5);
                                else begin
                                    kernel_data <= kernel_data + 1'b1;
                                    state <= S_STORE;
                                end
                            end else
`endif
                            if(data_sp==256) fault(8'd5);
                            else begin
                                data_sp<=data_sp+1'b1;
`ifdef SHAMA_PRIVATE_STACKS
                                data_row_address<=data_sp[7:0];
                                stack_write_data<=stack_payload; state<=S_STACK_SETUP;
`else
                                data_stack[data_sp[7:0]]<=rd_value; state<=S_FETCH;
`endif
                            end
                        end
                        OP_POP: begin
`ifdef SHAMA_FLASH_OS
                            if (supervisor) begin
                                if (kernel_data==0) fault(8'd6);
                                else begin
                                    kernel_data <= kernel_data - 1'b1;
                                    state <= S_LOAD;
                                end
                            end else
`endif
                            if(data_sp==0) fault(8'd6);
                            else begin
                                data_sp<=data_sp-1'b1; state<=S_FETCH;
`ifdef SHAMA_PRIVATE_STACKS
                                data_row_address<=data_sp[7:0]-8'd2;
`endif
                            end
                        end

                        OP_LDB,OP_LDH,OP_LDW,OP_STB,OP_STH,OP_STW: begin
                            if (!data_address_ok(alu_value,mem_size)) fault(8'd8);
`ifdef SHAMA_FLASH_OS
                            else if (is_store && alu_value[31:16]==16'h0004) fault(8'd8);
`endif
                            else if ((mem_size==1 && alu_value[0]) ||
                                     (mem_size==2 && |alu_value[1:0])) fault(8'd7);
                            else if (is_store) state <= S_STORE;
                            else state <= S_LOAD;
                        end

`ifdef SHAMA_FLASH_OS
                        OP_SYS, OP_CFLUSH: begin
                            if (supervisor) fault(8'd1);
                            else enter_firmware();
                        end
`else
                        OP_SYS: state <= S_SYS;
                        OP_CFLUSH: begin cache_flush<=1; state<=S_SYS; end
`endif
                        OP_FENCE: state <= S_FETCH;
                        OP_RDTIME, OP_RDPMC: state<=S_FETCH;
                        OP_SHAROUND: begin
                            round_counter<=round_counter+1'b1;
                            state<=S_FETCH;
                        end
                        OP_SHA256,OP_DSHA256,OP_HASHCMP: begin
                            sha_word_index <= 0;
                            if (|ra_value[1:0] || |rd_value[1:0]) fault(8'd7);
                            else if (!source_fits || !destination_fits) fault(8'd8);
                            else if (opcode==OP_HASHCMP) state<=S_HASH_LOAD_HASH;
                            else if (long_message) state<=S_DSHA_LOAD;
                            else state<=S_SHA64_LOAD;
                        end
                        OP_INCNONCE: begin
                            if (|rd_value[1:0]) fault(8'd7);
                            else if (!destination_fits) fault(8'd8);
                            else state<=S_NONCE_READ;
                        end
                        default: begin
                            if (!scalar_op) fault(8'd1);
                            else begin
                                state <= S_FETCH;
                            end
                        end
                    endcase
                end

`ifdef SHAMA_COMPACT_ARITHMETIC
                S_ARITHMETIC: begin
                    // Holds freeze both words and the counter. A jump or reset
                    // abandons the state and no delayed completion can fire.
                    if(arithmetic_pair==4'd15) begin
                        state<=S_FETCH;
                    end else begin
                        sha_word_index<=sha_word_index+1'b1;
                    end
                end
`endif
                S_LOAD: if(load_done) state<=S_FETCH;
                S_STORE: if(store_done) state <= S_FETCH;

`ifndef SHAMA_FLASH_OS
                S_SYS: if(sys_ready) state<=S_FETCH;

`endif
                S_SHA64_LOAD,S_DSHA_LOAD: if(mem_ready) begin
                    if (sha_word_index == (long_message ? 5'd19 : 5'd15)) begin
                        sha_word_index <= 0;
                        if (long_message) state <= S_DSHA_START;
                        else state <= S_SHA64_START;
                    end else sha_word_index <= sha_word_index+1'b1;
                end
`ifdef SHAMA_PRIVATE_STACKS
                // Address and data settle throughout SETUP. The registered
                // write spans the first FETCH cycle. Even a zero-wait fetch
                // leaves all of the next EXEC cycle for post-write hold.
                S_STACK_SETUP: state<=S_FETCH;
`endif
                S_SHA64_START, S_DSHA_START: begin
                    hash_start <= 1;
                    if (long_message) state <= S_DSHA_WAIT;
                    else state <= S_SHA64_WAIT;
                end
                S_SHA64_WAIT, S_DSHA_WAIT: if(hash_complete) begin
                    sha_word_index <= 0;
                    if (long_message) state <= S_DSHA_WRITE;
                    else state <= S_SHA64_WRITE;
                end
                S_SHA64_WRITE, S_DSHA_WRITE: if(mem_ready) begin
                    if(sha_word_index==7) begin sha_word_index<=0; state<=S_FETCH; end
                    else sha_word_index<=sha_word_index+1'b1;
                end

                S_HASH_LOAD_HASH: if(mem_ready) begin
                    comparison_decided <= 0;
                    comparison_less <= 0;
                    if(sha_word_index==7) begin sha_word_index<=0; state<=S_HASH_LOAD_TARGET; end
                    else sha_word_index<=sha_word_index+1'b1;
                end
                S_HASH_LOAD_TARGET: if(mem_ready) begin
                    // Most significant word first. Retain the first
                    // unequal word, reading all eight even on mismatch.
                    if (!comparison_decided && unequal_words) begin
                        comparison_decided <= 1;
                        comparison_less <= word_is_smaller;
                    end
                    if(sha_word_index==7) begin sha_word_index<=0; state<=S_HASH_COMPARE; end
                    else sha_word_index<=sha_word_index+1'b1;
                end
                S_HASH_COMPARE: begin flag_valid <= !comparison_decided || comparison_less; state<=S_FETCH; end

                S_NONCE_READ: if(mem_ready) state<=S_NONCE_WRITE;
                S_NONCE_WRITE: if(mem_ready) state<=S_FETCH;

                S_HALTED: begin halted<=1; end
                default: state<=S_FETCH;
            endcase
`ifdef SHAMA_FLASH_OS
            if (dispatch) begin
                if (state==S_FETCH_EXT) begin
                    state <= S_EXEC;
                end else begin
                    resume_once <= 0;
                    if (decode_extension) state <= S_FETCH_EXT;
                    else state <= S_EXEC;
                end
            end
`endif
        end
    end
endmodule

`ifdef SHAMA_CPU_BALANCED
`undef SHAMA_CPU_BYPASS
`undef SHAMA_CPU_FLAG_HINTS
`undef SHAMA_CPU_LOOP_EXIT
`undef SHAMA_CPU_SHA_LANES
`undef SHAMA_CPU_RETURN
`endif
`undef SHAMA_CPU_NATIVE_ALU
`undef SHAMA_CPU_ARITHMETIC_FETCH
`undef SHAMA_CPU_PAIR_READ
`undef SHAMA_CPU_EXEC_MATRIX
