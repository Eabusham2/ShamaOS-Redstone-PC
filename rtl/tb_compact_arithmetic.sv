// CPU-only timing and interruption checks for the iterative integer unit.
module tb_compact_arithmetic;
    logic clk=0, rst=1, external_hold=0, external_jump_valid=0;
    always #5 clk=~clk;
    wire [31:0] mem_addr;
    logic [31:0] memory [0:15];
    wire [31:0] mem_rdata=memory[mem_addr[5:2]];
    wire mem_valid,mem_we,sys_valid,cache_flush,halted,debug_stall;
    wire mem_ready=mem_valid && !external_hold && !external_jump_valid && !rst;
    wire [511:0] debug_registers;
    wire [4:0] debug_flags;
    wire [7:0] fault_code;
    shama_cpu dut(
        .clk,.rst,.mem_valid,.mem_we,.mem_addr,.mem_ready,.mem_rdata,
        .sys_valid,.sys_ready(1'b1),.sys_ret(64'd0),.sys_jump_valid(1'b0),.sys_jump_pc(32'd0),
        .cache_flush,.time_counter(64'd0),.external_hold,.external_jump_valid,.external_jump_pc(32'd10),
        .halted,.fault_code,.debug_registers,.debug_flags,.debug_stall
    );

    integer op,interrupt,at_pair;
    integer clocks=0,cycles=0,retired=0;
    logic [15:0] held=0;
    logic interrupted=0;
    logic [511:0] pending_registers;
    logic [4:0] pending_flags;
    logic [67:0] frozen;
    integer expected_pair=0;

    initial begin
        if(!$value$plusargs("op=%d",op) || !$value$plusargs("interrupt=%d",interrupt) ||
           !$value$plusargs("pair=%d",at_pair)) $fatal(1,"missing test settings");
        // Two high operands set both C and V on the ADD. Arithmetic must
        // leave those flags alone, including while a debugger holds the CPU.
        memory[0]=32'h03100000; memory[1]=32'h81234567;
        memory[2]=32'h03200000; memory[3]=32'h87654321;
        memory[4]=32'h10012000;                        // ADD r0 r1 r2
        memory[5]={op[7:0],4'd3,4'd1,4'd2,12'd0};
        memory[6]=32'h65700022;                        // RDPMC r7 flags
        memory[7]=32'h65800001;                        // RDPMC r8 retired
        memory[8]=32'h65900000;                        // RDPMC r9 cycles
        memory[9]=32'h01000000;                        // HLT
        // External jump enters a fresh instruction stream. Check for a late
        // result from the discarded operation while the new DIV is in flight.
        memory[10]=32'h03100000; memory[11]=9;
        memory[12]=32'h03200000; memory[13]=3;
        memory[14]=32'h15412000;                       // DIV r4 r1 r2
        memory[15]=32'h01000000;
        repeat(3) @(negedge clk);
        rst=0;
        while(!halted) begin
            clocks=clocks+1;
            if(clocks>150 || fault_code || mem_we || sys_valid || cache_flush)
                $fatal(1,"unexpected CPU activity during arithmetic");
            if(dut.cycle_counter!==cycles || dut.retired_counter!==retired)
                $fatal(1,"counter mismatch at clock %d",clocks);
            if(dut.state==dut.S_EXEC && (dut.pc==6 || dut.pc==15)) begin
                pending_registers=debug_registers;
                pending_flags=debug_flags;
                expected_pair=0;
            end
            if(dut.state==dut.S_ARITHMETIC) begin
                if(mem_valid || !debug_stall || dut.arithmetic_pair!==expected_pair ||
                   debug_registers!==pending_registers || debug_flags!==pending_flags)
                    $fatal(1,"bus access, early write, missing stall or skipped bit pair");
                if(!held[expected_pair]) begin
                    held[expected_pair]=1;
                    external_hold=1;
                    frozen={dut.arithmetic_pair,dut.effective_addr,dut.store_value};
                end else if(interrupt!=0 && !interrupted && expected_pair==at_pair) begin
                    interrupted=1;
                    external_hold=1;
                    external_jump_valid=1;
                    rst=interrupt==2;  // Reset wins even with hold and jump high.
                end else
                    expected_pair=expected_pair+1;
            end
            if(rst) begin cycles=0;retired=0;end
            else if(!external_hold && !external_jump_valid) begin
                cycles=cycles+1;
                if(dut.state==dut.S_EXEC) retired=retired+1;
            end
            @(negedge clk);
            if(external_jump_valid) begin
                if(dut.state!=dut.S_FETCH || dut.pc!==(rst ? 32'd0 : 32'd10) ||
                   debug_registers!==0 || debug_flags!==0)
                    $fatal(1,"reset or jump did not discard arithmetic");
            end else if(external_hold) begin
                if(dut.state!=dut.S_ARITHMETIC ||
                   {dut.arithmetic_pair,dut.effective_addr,dut.store_value}!==frozen)
                    $fatal(1,"debug hold advanced the iterative unit");
            end
            external_hold=0;external_jump_valid=0;rst=0;
        end
        if(clocks>=150 || fault_code!==0 || held!==16'hffff || interrupted!==(interrupt!=0) ||
           dut.retired_counter!==retired || dut.cycle_counter!==cycles)
            $fatal(1,"incomplete arithmetic control coverage");
        $display("END %0d %0d %08h %08h %02h %08h %08h %08h",
                 cycles,retired,dut.regs[3],dut.regs[4],debug_flags,
                 dut.regs[7],dut.regs[8],dut.regs[9]);
        $finish;
    end
endmodule
