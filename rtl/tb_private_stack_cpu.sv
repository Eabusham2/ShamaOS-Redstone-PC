// CPU-only lockstep comparison. The second CPU is the original array-backed
// RTL with its module renamed by the pytest fixture. Only its clock-enable
// during the private bank's extra setup cycle differs from the DUT's.
module tb_private_stack_cpu;
    logic clk=0, rst=1, external_hold=0, external_jump_valid=0;
    logic [31:0] external_jump_pc=0;
    always #5 clk=~clk;
    wire mem_valid,mem_we,mem_ready,halted,debug_stall;
    wire [31:0] mem_addr,mem_wdata,mem_rdata,stack_write_data;
    wire [3:0] mem_wstrb;
    wire [7:0] call_row_address,data_row_address;
    wire [31:0] call_selected_word,data_selected_word;
    wire call_write_commit,data_write_commit;
    wire [1:0] commits={call_write_commit,data_write_commit};
    wire [47:0] pins={call_row_address,data_row_address,stack_write_data};
    wire setup=dut.state==dut.S_STACK_SETUP;
    wire pushing=dut.opcode==dut.OP_PUSH;
    integer tick=0,stall=0,hold=0,interrupt=0,at_pulse=0,data_bank=0,dump_words=0;
    reg [31:0] memory [0:8191];
    assign mem_ready=mem_valid && !rst && !external_hold && !external_jump_valid &&
                     ((tick+1)%(stall+1)==0);
    assign mem_rdata=memory[mem_addr>>2];

    shama_cpu dut(
        .clk,.rst,.mem_valid,.mem_we,.mem_addr,.mem_wdata,.mem_wstrb,.mem_ready,.mem_rdata,
        .sys_ready(1'b1),.sys_ret(64'd0),.sys_jump_valid(1'b0),.sys_jump_pc(32'd0),
        .time_counter(64'd0),.external_hold,.external_jump_valid,.external_jump_pc,
        .halted,.debug_stall,.call_row_address,.data_row_address,.stack_write_data,
        .call_write_commit,.data_write_commit,.call_selected_word,.data_selected_word
    );
    shama_stack_bank calls(.row_address(call_row_address),.write_data(stack_write_data),
        .write_commit(call_write_commit),.selected_word(call_selected_word));
    shama_stack_bank data(.row_address(data_row_address),.write_data(stack_write_data),
        .write_commit(data_write_commit),.selected_word(data_selected_word));
    shama_cpu_reference baseline(
        .clk,.rst,.mem_ready,.mem_rdata,.sys_ready(1'b1),.sys_ret(64'd0),
        .sys_jump_valid(1'b0),.sys_jump_pc(32'd0),.time_counter(64'd0),
        .external_hold(external_hold || setup),.external_jump_valid,.external_jump_pc
    );

    integer setups=0,pulses=0,rises=0,waits=0,loads=0,holds_left=0,hold_point;
    logic [7:0] held=0;
    logic interrupted=0,full=0,check_pins=0;
    logic [47:0] saved_pins;
    logic [1:0] expected_commit=0;
    logic [31:0] expected_calls [0:255], expected_data [0:255];
    time pulse_start;
    always @(posedge call_write_commit or posedge data_write_commit) begin
        if(rst || {call_write_commit,data_write_commit}!==expected_commit || pins!==saved_pins)
            $fatal(1,"write before stable setup at %0t",$time);
        pulse_start=$time;
        rises=rises+1;
    end
    always @(negedge call_write_commit or negedge data_write_commit)
        if(rises && $time-pulse_start!=10 && !(rst && $time-pulse_start==5))
            $fatal(1,"unexpected write pulse width %0t",$time-pulse_start);
    always @(pins)
        if(|commits && pins!==saved_pins) $fatal(1,"stack pins moved during write");

    task automatic compare_cpu;
        begin
            if({dut.debug_pc,dut.debug_instruction,dut.ext_word,dut.debug_registers,
                dut.debug_flags,dut.retired_counter,dut.call_sp,dut.data_sp,halted,dut.fault_code} !==
               {baseline.debug_pc,baseline.debug_instruction,baseline.ext_word,baseline.debug_registers,
                baseline.debug_flags,baseline.retired_counter,baseline.call_sp,baseline.data_sp,
                baseline.halted,baseline.fault_code})
                $fatal(1,"architectural mismatch at tick %0d pc=%h state=%d",tick,dut.pc,dut.state);
            if(dut.cycle_counter!==baseline.cycle_counter+setups)
                $fatal(1,"unexpected cycles beyond one unheld SETUP per write");
            if(setup) begin
                if(baseline.state!==baseline.S_FETCH || mem_valid || !debug_stall)
                    $fatal(1,"SETUP must stall before fetch without a memory request");
                if(!pushing && dut.opcode!=dut.OP_CALL && dut.opcode!=dut.OP_CALLS)
                    $fatal(1,"unexpected stack opcode");
            end else if({dut.state,mem_valid,mem_we,mem_addr,mem_wdata,mem_wstrb} !==
                       {baseline.state,baseline.mem_valid,baseline.mem_we,baseline.mem_addr,
                        baseline.mem_wdata,baseline.mem_wstrb})
                $fatal(1,"state or memory transaction diverged at tick %0d",tick);
            if(dut.call_sp>256 || dut.data_sp>256) $fatal(1,"stack depth wrapped");
            if(dut.call_sp!=0 && (call_row_address!==dut.call_sp[7:0]-8'd1 ||
               ((setup && !pushing) ? stack_write_data : call_selected_word) !==
               baseline.call_stack[dut.call_sp-1])) $fatal(1,"bad call top %d",dut.call_sp);
            if(dut.data_sp!=0 && (data_row_address!==dut.data_sp[7:0]-8'd1 ||
               ((setup && pushing) ? stack_write_data : data_selected_word) !==
               baseline.data_stack[dut.data_sp-1])) $fatal(1,"bad data top %d",dut.data_sp);
            if(!setup && dut.call_sp==256 && dut.data_sp==256 && !full) begin
                full=1;
                for(integer row=0;row<256;row=row+1)
                    if(calls.words[row]!==baseline.call_stack[row] ||
                       data.words[row]!==baseline.data_stack[row])
                        $fatal(1,"bad concurrent live words at %d",row);
            end
        end
    endtask

    // Interrupt the second write to the requested bank. Both stacks are live.
    // Holds cover both banks' setup and commit, reads, and memory transactions.
    task automatic drive_controls;
        begin
            rst=0;external_jump_valid=0;external_hold=0;
            if(interrupt && !interrupted &&
               (data_bank ? dut.data_sp==2 : dut.call_sp==2) &&
               (at_pulse ? commits==(data_bank ? 1 : 2) : setup && pushing==data_bank)) begin
                interrupted=1;external_hold=1;
                rst=interrupt==2;
                external_jump_valid=interrupt==1;
            end else if(hold) begin
                hold_point=-1;
                if(setup) hold_point=pushing ? 0 : 1;
                else if(|commits) hold_point=data_write_commit ? 2 : 3;
                else if(dut.state==dut.S_EXEC && dut.opcode==dut.OP_POP) hold_point=4;
                else if(dut.state==dut.S_EXEC && dut.opcode==dut.OP_RET) hold_point=5;
                else if(dut.state==dut.S_LOAD) hold_point=6;
                else if(dut.state==dut.S_STORE) hold_point=7;
                if(hold_point>=0 && !held[hold_point]) begin
                    held[hold_point]=1;holds_left=3;
                end
                if(holds_left>0) begin external_hold=1;holds_left=holds_left-1;end
            end
        end
    endtask

    string program_file;
    integer ignored;
    initial begin
        if(!$value$plusargs("program=%s",program_file)) $fatal(1,"missing program");
        ignored=$value$plusargs("stall=%d",stall);
        ignored=$value$plusargs("hold=%d",hold);
        ignored=$value$plusargs("interrupt=%d",interrupt);
        ignored=$value$plusargs("data_bank=%d",data_bank);
        ignored=$value$plusargs("at_pulse=%d",at_pulse);
        ignored=$value$plusargs("jump_pc=%d",external_jump_pc);
        ignored=$value$plusargs("dump=%d",dump_words);
        for(integer i=0;i<8192;i=i+1) memory[i]=0;
        $readmemh(program_file,memory);
        repeat(3) @(negedge clk);
        forever begin
            // Sample halfway through each cycle, before changing inputs.
            if(tick>100000) $fatal(1,"watchdog pc=%h state=%d",dut.pc,dut.state);
            compare_cpu();
            if(check_pins && pins!==saved_pins) $fatal(1,"stack setup/hold violated");
            if(commits!==expected_commit) $fatal(1,"bad commit %b expected %b",commits,expected_commit);
            if(|commits) begin
                if(dut.state!=dut.S_FETCH) $fatal(1,"commit outside first fetch");
                if(call_write_commit) expected_calls[call_row_address]=stack_write_data;
                if(data_write_commit) expected_data[data_row_address]=stack_write_data;
                pulses=pulses+1;
            end
            if(halted) begin
                if(rises!=pulses || commits!=0) $fatal(1,"extra write edge");
                for(integer i=0;i<256;i=i+1)
                    if(calls.words[i]!==expected_calls[i] || data.words[i]!==expected_data[i])
                        $fatal(1,"unselected stack row changed at %d",i);
                $display("END %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d",
                    dut.fault_code,dut.pc,dut.retired_counter,dut.call_sp,dut.data_sp,
                    dut.debug_flags,full,pulses,interrupted,held,waits,loads);
                for(integer i=0;i<16;i=i+1) $display("REG %08h",dut.debug_registers[32*i+:32]);
                for(integer i=0;i<dump_words;i=i+1) $display("MEM %08h",memory[6144+i]);
                $finish;
            end
            saved_pins=pins;
            check_pins=setup || |commits;
            drive_controls();
            @(posedge clk);
            check_pins=check_pins || rst || external_jump_valid || external_hold;
            if(rst && |commits) $fatal(1,"reset did not inhibit bank");
            if((external_hold || (mem_valid && !mem_ready)) && !debug_stall)
                $fatal(1,"missing debug stall");
            expected_commit=0;
            if(rst) setups=0;
            else if(!external_jump_valid && !external_hold) begin
                if(setup) begin setups=setups+1;expected_commit=pushing ? 1 : 2;end
                if(mem_valid && !mem_ready) waits=waits+1;
                if(mem_ready && dut.state==dut.S_LOAD) loads=loads+1;
                if(mem_ready && (mem_addr>=32768 || ^mem_addr===1'bx))
                    $fatal(1,"invalid RAM address %h",mem_addr);
                if(mem_ready && mem_we)
                    for(integer lane=0;lane<4;lane=lane+1)
                        if(mem_wstrb[lane]) memory[mem_addr>>2][lane*8+:8]<=mem_wdata[lane*8+:8];
            end
            tick<=tick+1;
            @(negedge clk);
        end
    end
endmodule
