// Exercise the production CPU pipeline directly. The same bus can return
// reads immediately or stall for a fixed number of clocks. Clock holds,
// interrupted fetches and MMIO side effects are explicit independent inputs.
module cpu_pipeline;
    logic clk=0, rst=1;
    always #5 clk=~clk;
    integer tick=0, stall=0, delay=0, hold=0, inject=0;
    wire freeze = hold!=0 && tick%17<3;
    wire valid, we, supervisor, halted, event_ack;
    wire [31:0] addr, wdata, pc, instruction;
    wire [3:0] strobe;
    wire [7:0] fault;
    wire [4:0] flags;
    wire [5:0] state;
    wire [511:0] registers;
    wire [25:0] event_ack_data;
    reg [31:0] memory[0:32767], firmware[0:31];
    integer io_reads=0, reads=0, writes=0, fetches=0, issued=0;
    integer first=0, active=0, chain_count=0, overlaps=0, misses=0, data_hits=0;
    logic interrupted=0, event_valid=0;
    wire ready = valid && !freeze && delay==stall;
    wire [31:0] rdata = addr[25] ? 32'd65+io_reads :
                        addr[18] ? firmware[addr[6:2]] : memory[addr[16:2]];
    wire [7:0] call_row, data_row;
    wire [31:0] stack_word;
    wire call_write, data_write;
    reg [31:0] call_stack [0:255], data_stack [0:255];

    shama_cpu cpu(
        .clk,.rst,.mem_valid(valid),.mem_we(we),.mem_addr(addr),.mem_wdata(wdata),
        .mem_wstrb(strobe),.mem_ready(ready),.mem_rdata(rdata),
        .supervisor,.event_valid,.event_code(8'h16),.key_code(8'd0),
        .input_queued_count({7'd0,event_valid}),.controller_latched(10'h040),
        .keyboard_shift(1'b0),.input_overflow(1'b0),.event_ack,.event_ack_data,
        .shutdown_request(1'b0),.gpu_capacity_fault(1'b0),.flash_notice(1'b0),
        .time_counter(64'd12345678),.external_hold(freeze),.halted,.fault_code(fault),
        .debug_flags(flags),.debug_pc(pc),.debug_instruction(instruction),
        .debug_registers(registers),.debug_state(state),
        .call_row_address(call_row),.data_row_address(data_row),.stack_write_data(stack_word),
        .call_write_commit(call_write),.data_write_commit(data_write),
        .call_selected_word(call_stack[call_row]),.data_selected_word(data_stack[data_row])
    );

    initial begin
        if (!$value$plusargs("stall=%d",stall) || !$value$plusargs("hold=%d",hold)
             || !$value$plusargs("inject=%d",inject)) $fatal(1,"test arguments missing");
        for(integer i=0;i<32768;i=i+1) memory[i]=0;
        $readmemh("program.hex",memory);
        $readmemh("firmware.hex",firmware);
        repeat(4) @(negedge clk);
        rst=0;
    end

    // The handler must acknowledge a single interrupt and IRET must
    // restart at the correct PC across all the selected machine states.
    always @(negedge clk) if(!rst) begin
        if(!interrupted && !supervisor && (
           (inject==1 && state==2 && instruction[31:24]==8'h47 && valid && !ready) ||
           (inject==2 && state==2 && instruction[31:24]==8'h19 && !freeze) ||
`ifndef BASELINE
           (inject==3 && state==0 && instruction[31:24]==8'h52 && cpu.front_valid) ||
           (inject==5 && state==3 && cpu.data_hit && !freeze) ||
`endif
           (inject==4 && state==2 && instruction[31:24]==8'h43 && !freeze))) begin
            event_valid=1;
            interrupted=1;
        end
        if(event_ack) begin
            if(!event_valid || event_ack_data!=={10'h040,8'd0,8'h16})
                $fatal(1,"stale event consumed");
            event_valid=0;
        end
    end

`ifdef SHAMA_CPU_TRACE
    // Align architectures at instruction boundaries, independent of
    // speculative reads and bubbles. The previous scalar may still be
    // on WB. Overlay just that word on the architectural entry state.
    integer trace, bus;
    initial begin
        trace=$fopen("retire.log","w");
        bus=$fopen("bus.log","w");
        if (!trace || !bus) $fatal(1,"unable to open CPU traces");
    end
    reg [63:0] expected_cycles=0, expected_retired=0;
    reg [511:0] entry;
    always @(posedge clk) if (!rst) begin
        if ({cpu.cycle_counter,cpu.retired_counter} !== {expected_cycles,expected_retired})
            $fatal(1,"counter mismatch at PC %h",pc);
        if (!freeze && !cpu.external_jump_valid) begin
            expected_cycles <= expected_cycles+1;
            if (state==2) expected_retired <= expected_retired+1;
        end
        if (cpu.writeback_valid && (cpu.load_register || cpu.arithmetic_write))
            $fatal(1,"two scalar writers at PC %h",pc);
        if (!freeze && state==2) begin
            entry=registers;
            if (cpu.writeback_valid) entry[32*cpu.writeback_rd+:32]=cpu.effective_addr;
            if (^entry===1'bx || entry[31:0]!==0) $fatal(1,"bad register bank");
            $fdisplay(trace,"I %h %h %h %h %h %h %h %h %h %h %h %h",expected_retired,
                supervisor,pc,instruction,flags,fault,cpu.call_sp,cpu.data_sp,
                cpu.kernel_calls,cpu.kernel_data,cpu.round_counter,entry);
            if (instruction[31:24]==8'h65) case(instruction[11:0])
                0: if (cpu.result!==expected_cycles[31:0]) $fatal(1,"RDPMC cycle");
                1: if (cpu.result!==expected_retired[31:0]) $fatal(1,"RDPMC retired");
                default: begin end
            endcase
        end
        if (ready) begin
            $fdisplay(bus,"%0d %0d %0d %0d %0d %h",tick,state,supervisor,cpu.fetch_active,we,addr);
            if (we || addr[25]) $fdisplay(trace,"B %h %h %h %h",we,addr,wdata,strobe);
        end
        if (event_ack) $fdisplay(trace,"A %h",event_ack_data);
        if (call_write || data_write)
            $fdisplay(trace,"S %h %h %h",call_write,call_write ? call_row : data_row,stack_word);
    end
`endif

    logic waiting=0;
    logic [68:0] transaction;
    always @(posedge clk) if(!rst) begin
        tick<=tick+1;
        if(tick>120000) $fatal(1,"watchdog PC %h state %d",pc,state);
        if (waiting && (!valid || transaction!=={addr,we,wdata,strobe}))
            $fatal(1,"in-flight transaction changed at PC %h",pc);
        waiting<=valid && !ready;
        transaction<={addr,we,wdata,strobe};
        if(!freeze) delay <= valid && !ready ? delay+1 : 0;
        if(call_write) call_stack[call_row] <= stack_word;
        if(data_write) data_stack[data_row] <= stack_word;
        if(!supervisor && !first) first=tick;
        if(!supervisor && !freeze && state==2) issued<=issued+1;
        if(!freeze && !supervisor) begin
            active<=active+1;
`ifndef BASELINE
            if(cpu.chain) chain_count<=chain_count+1;
            if(cpu.lookup && cpu.chain && cpu.writeback_valid) overlaps<=overlaps+1;
            if(cpu.data_hit) data_hits<=data_hits+1;
            if(cpu.execute_branch && state==2 && !cpu.prediction_ok) misses<=misses+1;
            if(cpu.fetch_active && (we || addr>=8192))
                $fatal(1,"out-of-range user instruction read %h",addr);
`endif
        end
        if(ready) begin
            if(we) begin
                if(addr>=32'h18000) $fatal(1,"unexpected store %h",addr);
                for(integer b=0;b<4;b=b+1)
                    if(strobe[b]) memory[addr[16:2]][8*b+:8] <= wdata[8*b+:8];
                writes<=writes+1;
            end else if(addr[25]) io_reads<=io_reads+1;
            else if(!supervisor) begin
`ifdef BASELINE
                if(state==0 || state==1) fetches<=fetches+1;
`else
                if(cpu.fetch_active) fetches<=fetches+1;
`endif
                else reads<=reads+1;
            end
        end
        if(halted) begin
            if(inject!=0 && (!interrupted || event_valid)) $fatal(1,"interrupt not handled");
            $display("STOP %h %h %h %h",fault,flags,pc,registers);
            $display("COUNTS %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d",
                tick-first,issued,fetches,reads,writes,io_reads,chain_count,overlaps,misses,data_hits);
            $finish;
        end
    end
endmodule
