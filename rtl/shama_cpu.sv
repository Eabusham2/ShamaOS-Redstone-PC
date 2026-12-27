`include "shama_boot_params.svh"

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
    output logic [511:0] debug_registers,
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

    logic [31:0] regs [0:15];
`ifndef SHAMA_PRIVATE_STACKS
    logic [31:0] call_stack [0:255];
    logic [31:0] data_stack [0:255];
`endif
    logic [8:0] call_sp, data_sp;

    logic [31:0] pc;
    logic [31:0] ir, ext_word;
    logic [31:0] immediate_value, branch_target;
    logic [7:0] opcode;
    logic [3:0] rd, ra, rb;
    logic signed [11:0] imm12;

    logic flag_z, flag_c, flag_n, flag_v, flag_valid;

    logic [31:0] effective_addr, store_value;
    logic [1:0] mem_size;
    logic [3:0] load_dest;

    logic [63:0] cycle_counter;
    logic [63:0] retired_counter;
    logic [31:0] cycle_snapshot_hi,retired_snapshot_hi,time_snapshot_hi;

`ifdef SHAMA_FLASH_OS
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
    wire valid_kernel_pc = pc[31:14]==18'h4 && pc[13:0] < (`SHAMA_OS_CODE_BYTES >> 2);
    wire invalid_vector = (pc == 32'h10000 && mem_rdata != `SHAMA_OS_RESET_VECTOR) ||
                          (pc == 32'h10001 && mem_rdata != `SHAMA_OS_TRAP_VECTOR);
`else
    // Isolated CPU fixtures supply a different program in the same window.
    wire valid_kernel_pc = pc[31:14]==18'h4;
    wire invalid_vector = 0;
`endif
    wire valid_fetch = supervisor ? valid_kernel_pc : pc < (`SHAMA_APP_BACKING_BYTES>>2);
    logic [31:0] load_word;
    always_comb begin
        load_word = mem_rdata;
        if (read_input) begin
            case (effective_addr[11:0])
                0: load_word = {22'd0,controller_latched};
                4: load_word = {24'd0,key_code};
                8: load_word = {23'd0,event_valid,event_code};
                12: load_word = {22'd0,keyboard_shift,input_overflow,input_queued_count};
                20: load_word = event_valid ? {6'd0,payload} : 0;
                24,28,32: load_word = take_event ? {6'd0,payload} : 0;
                44: load_word = {31'd0,saved_halt};
                48: load_word = {24'd0,fault_code};
                default: load_word = mem_rdata;
            endcase
        end
    end
    always_ff @(posedge clk) begin
        event_ack <= !rst && !external_hold && state==S_LOAD && mem_ready && read_input && take_event;
        if (rst) event_ack_data <= 0;
        else if (!external_hold && state==S_LOAD && mem_ready && read_input && take_event)
            event_ack_data <= payload;
    end
    task automatic enter_firmware(input logic [12:0] reason);
        begin
            saved_pc <= pc;
            saved_flags <= {flag_valid,flag_v,flag_n,flag_c,flag_z};
            saved_r15 <= regs[15];
            saved_halt <= halted;
            regs[15] <= {19'd0,reason};
            supervisor <= 1;
            kernel_calls <= 0;
            kernel_data <= 0;
            halted <= 0;
            pc <= 32'h10001;
            state <= S_FETCH;
        end
    endtask
`else
    wire [31:0] load_word = mem_rdata;
`endif
    // These instructions are mutually exclusive. Every accepted read shifts
    // in one word. Stalls keep all lanes fixed. Sixteen reads replace the
    // block completely, then the longer form takes four more words in tail.
    logic [511:0] input_block;
    logic [127:0] input_tail;
    logic [4:0] sha_word_index;
    // Bulk operations already own the load/store latches until retirement.
    // Validate the original full-width pointers in EXEC, then address the
    // installed RAM with one shared word adder.
    localparam integer RAM_W = $clog2(`SHAMA_RAM_BYTES);
    wire hash_dst = state == S_SHA64_WRITE || state == S_DSHA_WRITE || state == S_HASH_LOAD_TARGET;
    wire [RAM_W-1:2] hash_base = hash_dst ? store_value[RAM_W-1:2] : effective_addr[RAM_W-1:2];
    wire [4:0] hash_index = (state == S_NONCE_READ || state == S_NONCE_WRITE) ? 5'd19 : sha_word_index;
    wire [RAM_W-1:2] hash_row = hash_base + hash_index;
    wire [31:0] hash_addr = {hash_row, 2'b00};
    logic [31:0] ra_value, rb_value, rd_value;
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
    wire [255:0] core_result, hash_debug_state;
    wire [5:0] hash_debug_round;
    wire long_message = opcode == OP_DSHA256;
    // The instruction and input registers are stable until all eight
    // result stores finish. Reuse the core's result register between
    // blocks and during output stalls, including a debug hold.
    wire [255:0] hash_state = hash_phase == H_PAD ? core_result : HASH_IV;
    wire [511:0] pad_block = long_message ?
        {input_tail, 8'h80, 312'd0, 64'd640} : {8'h80, 440'd0, 64'd512};
    wire [511:0] hash_block = hash_phase == H_FIRST ? input_block :
        hash_phase == H_PAD ? pad_block : {core_result, 8'h80, 184'd0, 64'd256};

    sha256_compress u_hash(
        .clk(clk), .rst(rst || external_jump_valid), .start(core_start),
        .state_in(hash_state), .block_in(hash_block), .busy(), .done(core_done),
        .state_out(core_result), .debug_round(hash_debug_round), .debug_state(hash_debug_state)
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
    assign debug_sha_state = sha_busy ? hash_debug_state :
                             {regs[1],regs[2],regs[3],regs[4],regs[5],regs[6],regs[7],regs[8]};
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
    // No data transfer can overlap this state. Reuse the load/store latches
    // for {partial product or remainder, unread dividend bits and quotient}.
    // IR and the source register bank stay stable until the final writeback.
    logic [3:0] arithmetic_pair;
    function automatic [63:0] arithmetic_step(
        input logic [63:0] work, input logic [31:0] operand, input logic multiply
    );
        logic [31:0] shifted,addend,partial;
        logic [32:0] trial;
        begin
            // Consume one dividend/multiplier bit, most significant first.
            // For division the partial remainder is bounded by the prefix
            // consumed so far, so its left shift fits through step 32.
            shifted={work[62:32],!multiply && work[31]};
            addend=multiply ? (work[31] ? operand : 32'd0) : ~operand;
            trial={1'b0,shifted}+{1'b0,addend}+!multiply;
            // A subtraction carry accepts the new quotient bit. For zero
            // divisor every bit succeeds and the remainder is the dividend.
            partial=(multiply || trial[32]) ? trial[31:0] : shifted;
            arithmetic_step={partial,work[30:0],!multiply && trial[32]};
        end
    endfunction
    wire [63:0] first_step=arithmetic_step({effective_addr,store_value},rb_value,opcode==OP_MUL);
    wire [63:0] next_pair=arithmetic_step(first_step,rb_value,opcode==OP_MUL);
    wire arithmetic_stall=state==S_ARITHMETIC;
`else
    wire arithmetic_stall=1'b0;
`endif
    assign debug_stall = external_hold || stack_stall || arithmetic_stall ||
                         (mem_valid && !mem_ready) || (sys_valid && !sys_ready) || sha_busy;
    genvar register_index;
    generate for(register_index=0;register_index<16;register_index=register_index+1) begin: debug_regs
        assign debug_registers[register_index*32 +:32] = register_index==0 ? 32'd0 : regs[register_index];
    end endgenerate

    function automatic logic [31:0] rreg(input logic [3:0] idx);
        rreg = (idx == 0) ? 32'd0 : regs[idx];
    endfunction

    function automatic logic [31:0] bswap32(input logic [31:0] x);
        bswap32 = {x[7:0],x[15:8],x[23:16],x[31:24]};
    endfunction

    function automatic logic [31:0] rotr(input logic [31:0] x, input integer n);
        rotr = (x >> n) | (x << (32-n));
    endfunction

    function automatic logic [31:0] f_ch(input logic [31:0] x,y,z);
        f_ch = (x & y) ^ ((~x) & z);
    endfunction
    function automatic logic [31:0] f_maj(input logic [31:0] x,y,z);
        f_maj = (x & y) ^ (x & z) ^ (y & z);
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

    function automatic logic cond_true(input logic [3:0] cond);
        logic slt;
        begin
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

    function automatic logic needs_ext(input logic [7:0] op);
        needs_ext = (op==OP_LDI)||(op==OP_LUI)||(op==OP_JMP)||(op==OP_BR)||(op==OP_CALL)
                 ||(op==OP_ADDI)||(op==OP_SUBI)||(op==OP_ANDI)||(op==OP_ORI)||(op==OP_XORI);
    endfunction

    function automatic logic ram_range_ok(input logic [31:0] addr, input logic [6:0] size);
        ram_range_ok = addr <= `SHAMA_RAM_BYTES - size;
`ifdef SHAMA_FLASH_OS
        if (!supervisor && ((addr < 32'h2400 && addr > 32'h2000 - size) ||
                            (addr < 32'h3000 && addr > 32'h2700 - size)))
            ram_range_ok = 0;
`endif
    endfunction

    function automatic logic data_address_ok(input logic [31:0] addr, input logic [2:0] size);
        data_address_ok = ((addr <= `SHAMA_RAM_BYTES - size)
`ifdef SHAMA_FLASH_OS
                         ||(supervisor && addr >= 32'h20000 && addr < 32'h21000)
                         ||(supervisor && addr >= 32'h40000
`ifdef SHAMA_OS_BYTES
                            && addr < 32'h40000 + `SHAMA_OS_BYTES)
`else
                            && addr < 32'h50000)
`endif
`endif
                         ||(addr >= 32'h01000000 && addr <= 32'h01000000 + `SHAMA_FLASH_BYTES - size)
                         ||(addr >= 32'h02000000 && addr <= 32'h02010000 - size));
`ifdef SHAMA_FLASH_OS
        if (!supervisor && ((addr>=32'h2000 && addr<32'h2400) ||
                            (addr>=32'h2700 && addr<32'h3000)))
            data_address_ok = 0;
`endif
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

    always_comb begin
        opcode = ir[31:24];
        rd = ir[23:20];
        ra = ir[19:16];
        rb = ir[15:12];
        imm12 = ir[11:0];
        // Short instructions use the existing datapath and flag logic. They
        // simply supply the operand from the instruction instead of fetching
        // an extension word; old binary encodings remain unchanged.
        immediate_value = needs_ext(opcode) ? ext_word : {{12{ir[19]}},ir[19:0]};
        branch_target = (opcode==OP_JMPS || opcode==OP_CALLS) ? {8'd0,ir[23:0]} :
                        (opcode==OP_BRS) ? {12'd0,ir[19:0]} : ext_word;
        ra_value = rreg(ra);
        rb_value = rreg(rb);
        rd_value = rreg(rd);

        mem_valid = 1'b0;
        mem_we = 1'b0;
        mem_addr = 32'd0;
        mem_wdata = 32'd0;
        mem_wstrb = 4'b0000;

`ifndef SHAMA_FLASH_OS
        sys_valid = (state == S_SYS);
        sys_id = (opcode==OP_CFLUSH)?12'h014:ir[11:0];
        sys_args = {rreg(4'd6),rreg(4'd5),rreg(4'd4),rreg(4'd3),rreg(4'd2),rreg(4'd1)};
`endif

        case (state)
            S_FETCH: begin
`ifdef SHAMA_FLASH_OS
                mem_valid = valid_fetch;
`else
                mem_valid = 1;
`endif
                mem_addr = pc << 2;
            end
            S_FETCH_EXT: begin
`ifdef SHAMA_FLASH_OS
                mem_valid = valid_fetch;
`else
                mem_valid = 1;
`endif
                mem_addr = pc << 2;
            end
            S_LOAD: begin
                mem_valid = 1;
                mem_addr = {effective_addr[31:2],2'b00};
            end
            S_STORE: begin
                mem_valid = 1;
                mem_we = 1;
                mem_addr = {effective_addr[31:2],2'b00};
                case(mem_size)
                    2'd0: begin
                        mem_wdata = store_value << (8*effective_addr[1:0]);
                        mem_wstrb = 4'b0001 << effective_addr[1:0];
                    end
                    2'd1: begin
                        mem_wdata = store_value << (8*effective_addr[1:0]);
                        mem_wstrb = 4'b0011 << effective_addr[1:0];
                    end
                    default: begin
                        mem_wdata = store_value;
                        mem_wstrb = 4'b1111;
                    end
                endcase
            end
            S_SHA64_LOAD, S_DSHA_LOAD: begin
                mem_valid = 1;
                mem_addr = hash_addr;
            end
            S_SHA64_WRITE, S_DSHA_WRITE: begin
                mem_valid = 1;
                mem_we = 1;
                mem_addr = hash_addr;
                mem_wstrb = 4'b1111;
                case (sha_word_index[2:0])
                    3'd0: mem_wdata = bswap32(core_result[255:224]);
                    3'd1: mem_wdata = bswap32(core_result[223:192]);
                    3'd2: mem_wdata = bswap32(core_result[191:160]);
                    3'd3: mem_wdata = bswap32(core_result[159:128]);
                    3'd4: mem_wdata = bswap32(core_result[127:96]);
                    3'd5: mem_wdata = bswap32(core_result[95:64]);
                    3'd6: mem_wdata = bswap32(core_result[63:32]);
                    3'd7: mem_wdata = bswap32(core_result[31:0]);
                endcase
            end
            S_HASH_LOAD_HASH: begin
                mem_valid = 1;
                mem_addr = hash_addr;
            end
            S_HASH_LOAD_TARGET: begin
                mem_valid = 1;
                mem_addr = hash_addr;
            end
            S_NONCE_READ: begin
                mem_valid = 1;
                mem_addr = hash_addr;
            end
            S_NONCE_WRITE: begin
                mem_valid = 1;
                mem_we = 1;
                mem_addr = hash_addr;
                mem_wdata = store_value + 1'b1;
                mem_wstrb = 4'b1111;
            end
            default: begin end
        endcase
    end

    integer i;
    // ADD/ADC, SUB/SBC, unary arithmetic, compare, immediates and
    // effective addresses use one 33-bit adder. A subtract carry is
    // "no borrow", even for 0xffffffff plus an incoming borrow.
    logic [31:0] alu_left, alu_right;
    always @* begin
        alu_left=ra_value;
        alu_right=rb_value;
        case(opcode)
            OP_ADDI,OP_ADDIS,OP_SUBI,OP_SUBIS:begin alu_left=rd_value;alu_right=immediate_value;end
            OP_CMP:begin alu_left=rd_value;alu_right=ra_value;end
            OP_NEG:begin alu_left=0;alu_right=ra_value;end
            OP_INC,OP_DEC:begin alu_left=rd_value;alu_right=1;end
            OP_LDB,OP_LDH,OP_LDW,OP_STB,OP_STH,OP_STW,OP_LEA:
                alu_right={{20{imm12[11]}},imm12};
            default:begin end
        endcase
    end
    wire alu_subtract=opcode==OP_SUB || opcode==OP_SUBI || opcode==OP_SUBIS ||
                      opcode==OP_SBC || opcode==OP_NEG || opcode==OP_DEC || opcode==OP_CMP;
    wire alu_carry_in=(opcode==OP_ADC || opcode==OP_SBC) ? flag_c : alu_subtract;
    wire [31:0] alu_b=alu_right ^ {32{alu_subtract}};
    wire [32:0] alu_wide={1'b0,alu_left}+{1'b0,alu_b}+alu_carry_in;
    wire [31:0] alu_value=alu_wide[31:0];
    wire alu_overflow=!(alu_left[31]^alu_b[31]) && (alu_left[31]^alu_value[31]);

    // A left shift is a right shift with reversed input/output bit order.
    // Reversal is fixed wiring. The upper half supplies ones, zeros or a
    // second copy of the operand for a rotate.
    function automatic [31:0] reverse_bits(input logic [31:0] value);
        for(integer k=0;k<32;k=k+1) reverse_bits[k]=value[31-k];
    endfunction
    wire shift_left=opcode==OP_SHL || opcode==OP_ROL;
    wire rotation=opcode==OP_ROL || opcode==OP_ROR;
    wire [31:0] shift_word=shift_left ? reverse_bits(ra_value) : ra_value;
    wire [31:0] shift_fill=rotation ? shift_word : {32{opcode==OP_SAR && ra_value[31]}};
    wire [63:0] barrel={shift_fill,shift_word} >> rb_value[4:0];
    wire [31:0] shift_value=shift_left ? reverse_bits(barrel[31:0]) : barrel[31:0];
    logic [31:0] result;
    logic [31:0] t1_dbg, t2_dbg;

    always_ff @(posedge clk) begin
        if (rst) begin
            state <= S_FETCH;
`ifdef SHAMA_FLASH_OS
            pc <= 32'h10000;
            supervisor <= 1;
            saved_pc <= 0; saved_r15 <= 0; saved_flags <= 0; saved_halt <= 0;
            kernel_calls <= 0; kernel_data <= 0; resume_once <= 0;
`else
            pc <= 0;
`endif
            ir <= 0;
            ext_word <= 0;
            // Empty pointers hide old stack words until a push overwrites them.
            call_sp <= 0;
            data_sp <= 0;
            flag_z <= 0; flag_c <= 0; flag_n <= 0; flag_v <= 0; flag_valid <= 0;
            halted <= 0;
            fault_code <= 0;
            round_counter <= 0;
            cache_flush <= 0;
            cycle_counter <= 0;
            retired_counter <= 0;
            cycle_snapshot_hi<=0;retired_snapshot_hi<=0;time_snapshot_hi<=0;
            effective_addr <= 0; store_value <= 0; mem_size <= 0; load_dest <= 0;
`ifdef SHAMA_COMPACT_ARITHMETIC
            arithmetic_pair <= 0;
`endif
            input_block <= 0; input_tail <= 0;
            hash_start <= 0;
            sha_word_index <= 0;
            comparison_decided <= 0; comparison_less <= 0;
            for (i=0;i<16;i=i+1) regs[i] <= 0;
        end else if(external_jump_valid) begin
`ifdef SHAMA_FLASH_OS
            supervisor <= 0;
            resume_once <= 0;
            kernel_calls <= 0;
            kernel_data <= 0;
`endif
            pc <= external_jump_pc;
            state <= S_FETCH;
            halted <= 1'b0;
            fault_code <= 0;
            round_counter <= 0;
            call_sp <= 0;
            data_sp <= 0;
            flag_z <= 0;flag_c <= 0;flag_n <= 0;flag_v <= 0;flag_valid <= 0;
            cache_flush <= 0;
            hash_start <= 0;
            for (i=0;i<16;i=i+1) regs[i] <= 0;
        end else if(external_hold) begin
            cache_flush <= 0;
            hash_start <= 0;
        end else begin
            cycle_counter <= cycle_counter + 1'b1;
            cache_flush <= 0;
            hash_start <= 0;
            regs[0] <= 0;

`ifdef SHAMA_FLASH_OS
            // Always finish an accepted fetch. An asynchronous request
            // discards the fetched word and resumes at the same PC.
            if ((state==S_FETCH || state==S_FETCH_EXT) && !valid_fetch) fault(8'd8);
            else if (supervisor && state==S_FETCH && mem_ready && invalid_vector) fault(8'd1);
            else if (!supervisor && irq!=0 && (state==S_HALTED ||
                    (state==S_FETCH && mem_ready && !resume_once))) enter_firmware(irq);
            else
`endif
            case(state)
                S_FETCH: if (mem_ready) begin
`ifdef SHAMA_FLASH_OS
                    resume_once <= 0;
`endif
                    ir <= mem_rdata;
                    pc <= pc + 1'b1;
                    if (needs_ext(mem_rdata[31:24]))
                        state <= S_FETCH_EXT;
                    else
                        state <= S_EXEC;
                end

                S_FETCH_EXT: if (mem_ready) begin
                    ext_word <= mem_rdata;
                    pc <= pc + 1'b1;
                    state <= S_EXEC;
                end

                S_EXEC: begin
                    retired_counter <= retired_counter + 1'b1;
                    case(opcode)
                        OP_NOP: state <= S_FETCH;
                        OP_HLT: begin halted <= 1; state <= S_HALTED; end
                        OP_MOV: begin regs[rd] <= rreg(ra); state <= S_FETCH; end
                        OP_LDI, OP_LDIS: begin regs[rd] <= immediate_value; state <= S_FETCH; end
                        OP_LUI: begin regs[rd] <= ext_word << 12; state <= S_FETCH; end
                        OP_ADDI,OP_ADDIS,OP_SUBI,OP_SUBIS,OP_ADD,OP_ADC,OP_SUB,OP_SBC,
                        OP_NEG,OP_INC,OP_DEC,OP_CMP:begin
                            if(opcode!=OP_CMP) regs[rd]<=alu_value;
                            flag_c<=alu_wide[32];flag_v<=alu_overflow;set_zn(alu_value);
                            state<=S_FETCH;
                        end
                        OP_ANDI, OP_ANDIS: begin result=rd_value&immediate_value; regs[rd]<=result; set_zn(result); state<=S_FETCH; end
                        OP_ORI, OP_ORIS: begin result=rd_value|immediate_value; regs[rd]<=result; set_zn(result); state<=S_FETCH; end
                        OP_XORI, OP_XORIS: begin result=rd_value^immediate_value; regs[rd]<=result; set_zn(result); state<=S_FETCH; end

`ifdef SHAMA_COMPACT_ARITHMETIC
                        OP_MUL, OP_DIV, OP_MOD: begin
                            // Count once at EXEC, as for multi-cycle loads.
                            effective_addr<=0;
                            store_value<=ra_value;
                            arithmetic_pair<=0;
                            state<=S_ARITHMETIC;
                        end
`else
                        OP_MUL: begin result=rreg(ra)*rreg(rb); regs[rd]<=result; set_zn(result); state<=S_FETCH; end
                        OP_DIV: begin result=(rreg(rb)==0)?32'hffffffff:(rreg(ra)/rreg(rb)); regs[rd]<=result; set_zn(result); state<=S_FETCH; end
                        OP_MOD: begin result=(rreg(rb)==0)?rreg(ra):(rreg(ra)%rreg(rb)); regs[rd]<=result; set_zn(result); state<=S_FETCH; end
`endif

                        OP_AND: begin result=rreg(ra)&rreg(rb); regs[rd]<=result; set_zn(result); state<=S_FETCH; end
                        OP_OR: begin result=rreg(ra)|rreg(rb); regs[rd]<=result; set_zn(result); state<=S_FETCH; end
                        OP_XOR: begin result=rreg(ra)^rreg(rb); regs[rd]<=result; set_zn(result); state<=S_FETCH; end
                        OP_NOR: begin result=~(rreg(ra)|rreg(rb)); regs[rd]<=result; set_zn(result); state<=S_FETCH; end
                        OP_NAND: begin result=~(rreg(ra)&rreg(rb)); regs[rd]<=result; set_zn(result); state<=S_FETCH; end
                        OP_XNOR: begin result=~(rreg(ra)^rreg(rb)); regs[rd]<=result; set_zn(result); state<=S_FETCH; end
                        OP_NOT: begin result=~rreg(ra); regs[rd]<=result; set_zn(result); state<=S_FETCH; end
                        OP_SHL,OP_SHR,OP_SAR,OP_ROL,OP_ROR:begin regs[rd]<=shift_value;set_zn(shift_value);state<=S_FETCH;end
                        OP_RSH1: begin result=rreg(ra)>>1; regs[rd]<=result; set_zn(result); state<=S_FETCH; end
                        OP_TEST: begin result=rreg(rd)&rreg(ra); set_zn(result); state<=S_FETCH; end

                        OP_JMP, OP_JMPS: begin pc<=branch_target; state<=S_FETCH; end
                        OP_BR, OP_BRS: begin if(rd>11) fault(8'd2); else begin if(cond_true(rd)) pc<=branch_target; state<=S_FETCH; end end
                        OP_CALL, OP_CALLS: begin
`ifdef SHAMA_FLASH_OS
                            if (supervisor) begin
                                if (kernel_calls==32) fault(8'd3);
                                else begin
                                    effective_addr <= 32'h2040 + {25'd0,kernel_calls[4:0],2'b0};
                                    mem_size <= 2; store_value <= pc;
                                    kernel_calls <= kernel_calls + 1'b1;
                                    pc <= branch_target; state <= S_STORE;
                                end
                            end else
`endif
                            if(call_sp==256) fault(8'd3);
                            else begin
                                call_sp<=call_sp+1'b1; pc<=branch_target;
`ifdef SHAMA_PRIVATE_STACKS
                                call_row_address<=call_sp[7:0];
                                stack_write_data<=pc; state<=S_STACK_SETUP;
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
                                    regs[15] <= saved_r15; pc <= saved_pc;
                                    {flag_valid,flag_v,flag_n,flag_c,flag_z} <= saved_flags;
                                    halted <= saved_halt;
                                    if (saved_halt) state <= S_HALTED;
                                    else state <= S_FETCH;
                                end
                            end else if (supervisor) begin
                                if (kernel_calls==0) fault(8'd4);
                                else begin
                                    effective_addr <= 32'h203c + {24'd0,kernel_calls,2'b0};
                                    kernel_calls <= kernel_calls - 1'b1;
                                    mem_size <= 2; state <= S_LOAD;
                                end
                            end else
`endif
                            if(call_sp==0) fault(8'd4);
                            else begin
                                call_sp<=call_sp-1'b1; state<=S_FETCH;
`ifdef SHAMA_PRIVATE_STACKS
                                call_row_address<=call_sp[7:0]-8'd2;
                                pc<=call_selected_word;
`else
                                pc<=call_stack[(call_sp-1'b1)&8'hff];
`endif
                            end
                        end
                        OP_PUSH: begin
`ifdef SHAMA_FLASH_OS
                            if (supervisor) begin
                                if (kernel_data==64) fault(8'd5);
                                else begin
                                    effective_addr <= 32'h2200 + {24'd0,kernel_data[5:0],2'b0};
                                    mem_size <= 2; store_value <= rd_value;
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
                                stack_write_data<=rd_value; state<=S_STACK_SETUP;
`else
                                data_stack[data_sp[7:0]]<=rreg(rd); state<=S_FETCH;
`endif
                            end
                        end
                        OP_POP: begin
`ifdef SHAMA_FLASH_OS
                            if (supervisor) begin
                                if (kernel_data==0) fault(8'd6);
                                else begin
                                    effective_addr <= 32'h21fc + {23'd0,kernel_data,2'b0};
                                    kernel_data <= kernel_data - 1'b1;
                                    mem_size <= 2; load_dest <= rd; state <= S_LOAD;
                                end
                            end else
`endif
                            if(data_sp==0) fault(8'd6);
                            else begin
                                data_sp<=data_sp-1'b1; state<=S_FETCH;
`ifdef SHAMA_PRIVATE_STACKS
                                data_row_address<=data_sp[7:0]-8'd2;
                                regs[rd]<=data_selected_word;
`else
                                regs[rd]<=data_stack[(data_sp-1'b1)&8'hff];
`endif
                            end
                        end

                        OP_LDB,OP_LDH,OP_LDW: begin
                            effective_addr <= alu_value;
                            load_dest <= rd;
                            mem_size <= (opcode==OP_LDB)?0:(opcode==OP_LDH)?1:2;
                            result=alu_value;
                            if(!data_address_ok(result,(opcode==OP_LDB)?1:(opcode==OP_LDH)?2:4)) fault(8'd8);
                            else if((opcode==OP_LDH && result[0])||(opcode==OP_LDW && |result[1:0])) fault(8'd7);
                            else state <= S_LOAD;
                        end
                        OP_STB,OP_STH,OP_STW: begin
                            effective_addr <= alu_value;
                            store_value <= rreg(rb);
                            mem_size <= (opcode==OP_STB)?0:(opcode==OP_STH)?1:2;
                            result=alu_value;
                            if(!data_address_ok(result,(opcode==OP_STB)?1:(opcode==OP_STH)?2:4)) fault(8'd8);
`ifdef SHAMA_FLASH_OS
                            else if (result[31:16]==16'h0004) fault(8'd8);
`endif
                            else if((opcode==OP_STH && result[0])||(opcode==OP_STW && |result[1:0])) fault(8'd7);
                            else state <= S_STORE;
                        end
                        OP_LEA: begin regs[rd]<=alu_value; state<=S_FETCH; end

`ifdef SHAMA_FLASH_OS
                        OP_SYS, OP_CFLUSH: begin
                            if (supervisor) fault(8'd1);
                            else enter_firmware(opcode==OP_CFLUSH ? 13'h1014 : {1'b0,ir[11:0]});
                        end
`else
                        OP_SYS: state <= S_SYS;
                        OP_CFLUSH: begin cache_flush<=1; state<=S_SYS; end
`endif
                        OP_FENCE: state <= S_FETCH;
                        OP_RDTIME: begin regs[rd]<=time_counter[31:0]; time_snapshot_hi<=time_counter[63:32]; state<=S_FETCH; end
                        OP_RDPMC: begin
                            case(ir[11:0])
                                12'd0: begin regs[rd]<=cycle_counter[31:0];cycle_snapshot_hi<=cycle_counter[63:32];end
                                12'd1: begin regs[rd]<=retired_counter[31:0];retired_snapshot_hi<=retired_counter[63:32];end
                                12'd2: regs[rd] <= cycle_snapshot_hi;
                                12'd3: regs[rd] <= retired_snapshot_hi;
                                12'd4: begin regs[rd]<=time_counter[31:0];time_snapshot_hi<=time_counter[63:32];end
                                12'd5: regs[rd] <= time_snapshot_hi;
                                12'd32: regs[rd] <= pc;
                                12'd33: regs[rd] <= ir;
                                12'd34: regs[rd] <= {27'd0,debug_flags};
                                12'd35: regs[rd] <= {24'd0,fault_code};
                                12'd36: regs[rd] <= {26'd0,round_counter};
                                default: regs[rd] <= (ir[11:0]>=16 && ir[11:0]<32) ? rreg(ir[3:0]) : 0;
                            endcase
                            state<=S_FETCH;
                        end

                        OP_CH: begin regs[rd]<=f_ch(rreg(ra),rreg(rb),rreg(ir[3:0])); state<=S_FETCH; end
                        OP_MAJ: begin regs[rd]<=f_maj(rreg(ra),rreg(rb),rreg(ir[3:0])); state<=S_FETCH; end
                        OP_BSIG0: begin regs[rd]<=f_bsig0(rreg(ra)); state<=S_FETCH; end
                        OP_BSIG1: begin regs[rd]<=f_bsig1(rreg(ra)); state<=S_FETCH; end
                        OP_SSIG0: begin regs[rd]<=f_ssig0(rreg(ra)); state<=S_FETCH; end
                        OP_SSIG1: begin regs[rd]<=f_ssig1(rreg(ra)); state<=S_FETCH; end
                        OP_SHAROUND: begin
                            // Architected round ABI: r1..r8=A..H, r9=W, r10=K.
                            t1_dbg = rreg(8)+f_bsig1(rreg(5))+f_ch(rreg(5),rreg(6),rreg(7))+rreg(9)+rreg(10);
                            t2_dbg = f_bsig0(rreg(1))+f_maj(rreg(1),rreg(2),rreg(3));
                            regs[8]<=rreg(7); regs[7]<=rreg(6); regs[6]<=rreg(5); regs[5]<=rreg(4)+t1_dbg;
                            regs[4]<=rreg(3); regs[3]<=rreg(2); regs[2]<=rreg(1); regs[1]<=t1_dbg+t2_dbg;
                            round_counter<=round_counter+1'b1;
                            state<=S_FETCH;
                        end

                        OP_SHA256: begin
                            effective_addr <= ra_value; store_value <= rd_value; sha_word_index<=0;
                            if(|ra_value[1:0] || |rd_value[1:0]) fault(8'd7);
                            else if(!ram_range_ok(ra_value,64) || !ram_range_ok(rd_value,32)) fault(8'd8);
                            else state<=S_SHA64_LOAD;
                        end
                        OP_DSHA256: begin
                            effective_addr <= ra_value; store_value <= rd_value; sha_word_index<=0;
                            if(|ra_value[1:0] || |rd_value[1:0]) fault(8'd7);
                            else if(!ram_range_ok(ra_value,80) || !ram_range_ok(rd_value,32)) fault(8'd8);
                            else state<=S_DSHA_LOAD;
                        end
                        OP_HASHCMP: begin
                            effective_addr <= rd_value; store_value <= ra_value; sha_word_index<=0;
                            if(|ra_value[1:0] || |rd_value[1:0]) fault(8'd7);
                            else if(!ram_range_ok(ra_value,32) || !ram_range_ok(rd_value,32)) fault(8'd8);
                            else state<=S_HASH_LOAD_HASH;
                        end
                        OP_INCNONCE: begin effective_addr <= rd_value; if(|rd_value[1:0]) fault(8'd7); else if(!ram_range_ok(rd_value,80)) fault(8'd8); else state<=S_NONCE_READ; end
                        default: fault(8'd1);
                    endcase
                end

`ifdef SHAMA_COMPACT_ARITHMETIC
                S_ARITHMETIC: begin
                    // Holds freeze both words and the counter. A jump or reset
                    // abandons the state and no delayed completion can fire.
                    if(arithmetic_pair==4'd15) begin
                        result=(opcode==OP_DIV) ? next_pair[31:0] : next_pair[63:32];
                        regs[rd]<=result;
                        set_zn(result);
                        state<=S_FETCH;
                    end else begin
                        {effective_addr,store_value}<=next_pair;
                        arithmetic_pair<=arithmetic_pair+1'b1;
                    end
                end
`endif
                S_LOAD: if(mem_ready) begin
`ifdef SHAMA_FLASH_OS
                    if (supervisor && opcode==OP_RET) pc <= load_word;
                    else
`endif
                    case(mem_size)
                        0: regs[load_dest] <= (load_word >> (8*effective_addr[1:0])) & 32'hff;
                        1: regs[load_dest] <= (load_word >> (8*effective_addr[1:0])) & 32'hffff;
                        default: regs[load_dest] <= load_word;
                    endcase
                    state <= S_FETCH;
                end
                S_STORE: if(mem_ready) state <= S_FETCH;

`ifndef SHAMA_FLASH_OS
                S_SYS: if(sys_ready) begin
                    if(opcode!=OP_CFLUSH) begin
                        regs[1] <= sys_ret[31:0];
                        regs[2] <= sys_ret[63:32];
                    end
                    if(sys_jump_valid)
                        pc <= sys_jump_pc;
                    state <= S_FETCH;
                end

`endif
                S_SHA64_LOAD: if(mem_ready) begin
                    input_block <= {input_block[479:0], bswap32(mem_rdata)};
                    if(sha_word_index==15) begin sha_word_index<=0; state<=S_SHA64_START; end
                    else sha_word_index<=sha_word_index+1'b1;
                end
`ifdef SHAMA_PRIVATE_STACKS
                // Address and data settle throughout SETUP. The registered
                // write spans the first FETCH cycle. Even a zero-wait fetch
                // leaves all of the next EXEC cycle for post-write hold.
                S_STACK_SETUP: state<=S_FETCH;
`endif
                S_DSHA_LOAD: if(mem_ready) begin
                    if (sha_word_index[4]) input_tail <= {input_tail[95:0], bswap32(mem_rdata)};
                    else input_block <= {input_block[479:0], bswap32(mem_rdata)};
                    if(sha_word_index==19) begin sha_word_index<=0; state<=S_DSHA_START; end
                    else sha_word_index<=sha_word_index+1'b1;
                end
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
                    input_block <= {input_block[479:0], bswap32(mem_rdata)};
                    comparison_decided <= 0;
                    comparison_less <= 0;
                    if(sha_word_index==7) begin sha_word_index<=0; state<=S_HASH_LOAD_TARGET; end
                    else sha_word_index<=sha_word_index+1'b1;
                end
                S_HASH_LOAD_TARGET: if(mem_ready) begin
                    // Most significant word first. Retain the first
                    // unequal word, reading all eight even on mismatch.
                    if (!comparison_decided && input_block[255:224] != bswap32(mem_rdata)) begin
                        comparison_decided <= 1;
                        comparison_less <= input_block[255:224] < bswap32(mem_rdata);
                    end
                    input_block <= {input_block[479:0], bswap32(mem_rdata)};
                    if(sha_word_index==7) begin sha_word_index<=0; state<=S_HASH_COMPARE; end
                    else sha_word_index<=sha_word_index+1'b1;
                end
                S_HASH_COMPARE: begin flag_valid <= !comparison_decided || comparison_less; state<=S_FETCH; end

                S_NONCE_READ: if(mem_ready) begin store_value<=mem_rdata; state<=S_NONCE_WRITE; end
                S_NONCE_WRITE: if(mem_ready) state<=S_FETCH;

                S_HALTED: begin halted<=1; end
                default: state<=S_FETCH;
            endcase
        end
    end
endmodule
