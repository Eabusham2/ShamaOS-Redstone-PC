// Both cores see the same workload, memories, device events and faults.
// Check before and after each rising edge, including all opcode bytes.
module compare_machines;
    logic clk;
    logic rst;
    logic mem_ready;
    logic [31:0] mem_rdata;
    logic event_valid;
    logic keyboard_shift;
    logic input_overflow;
    logic [7:0] event_code;
    logic [7:0] key_code;
    logic [7:0] input_queued_count;
    logic [9:0] controller_latched;
    logic shutdown_request;
    logic gpu_capacity_fault;
    logic flash_notice;
    logic [63:0] time_counter;
    logic external_hold;
    logic [31:0] call_selected_word;
    logic [31:0] data_selected_word;
    wire base_mem_valid, trial_mem_valid;
    wire base_mem_we, trial_mem_we;
    wire [31:0] base_mem_addr, trial_mem_addr;
    wire [31:0] base_mem_wdata, trial_mem_wdata;
    wire [3:0] base_mem_wstrb, trial_mem_wstrb;
    wire base_supervisor, trial_supervisor;
    wire base_event_ack, trial_event_ack;
    wire [25:0] base_event_ack_data, trial_event_ack_data;
    wire base_halted, trial_halted;
    wire base_sha_busy, trial_sha_busy;
    wire [7:0] base_fault_code, trial_fault_code;
    wire [31:0] base_debug_pc, trial_debug_pc;
    wire [31:0] base_debug_instruction, trial_debug_instruction;
    wire [4:0] base_debug_flags, trial_debug_flags;
    wire [5:0] base_debug_sha_round, trial_debug_sha_round;
    wire [255:0] base_debug_sha_state, trial_debug_sha_state;
    wire [511:0] base_debug_registers, trial_debug_registers;
    wire [5:0] base_debug_state, trial_debug_state;
    wire base_debug_stall, trial_debug_stall;
    wire [7:0] base_call_row_address, trial_call_row_address;
    wire [7:0] base_data_row_address, trial_data_row_address;
    wire [31:0] base_stack_write_data, trial_stack_write_data;
    wire base_call_write_commit, trial_call_write_commit;
    wire base_data_write_commit, trial_data_write_commit;

    previous_cpu base (
        .mem_valid(base_mem_valid), .mem_we(base_mem_we),
        .mem_addr(base_mem_addr), .mem_wdata(base_mem_wdata),
        .mem_wstrb(base_mem_wstrb), .supervisor(base_supervisor),
        .event_ack(base_event_ack), .event_ack_data(base_event_ack_data),
        .halted(base_halted), .sha_busy(base_sha_busy),
        .fault_code(base_fault_code), .debug_pc(base_debug_pc),
        .debug_instruction(base_debug_instruction), .debug_flags(base_debug_flags),
        .debug_sha_round(base_debug_sha_round), .debug_sha_state(base_debug_sha_state),
        .debug_registers(base_debug_registers), .debug_state(base_debug_state),
        .debug_stall(base_debug_stall), .call_row_address(base_call_row_address),
        .data_row_address(base_data_row_address), .stack_write_data(base_stack_write_data),
        .call_write_commit(base_call_write_commit), .data_write_commit(base_data_write_commit),
        .*
    );

    shama_cpu trial (
        .mem_valid(trial_mem_valid), .mem_we(trial_mem_we),
        .mem_addr(trial_mem_addr), .mem_wdata(trial_mem_wdata),
        .mem_wstrb(trial_mem_wstrb), .supervisor(trial_supervisor),
        .event_ack(trial_event_ack), .event_ack_data(trial_event_ack_data),
        .halted(trial_halted), .sha_busy(trial_sha_busy),
        .fault_code(trial_fault_code), .debug_pc(trial_debug_pc),
        .debug_instruction(trial_debug_instruction), .debug_flags(trial_debug_flags),
        .debug_sha_round(trial_debug_sha_round), .debug_sha_state(trial_debug_sha_state),
        .debug_registers(trial_debug_registers), .debug_state(trial_debug_state),
        .debug_stall(trial_debug_stall), .call_row_address(trial_call_row_address),
        .data_row_address(trial_data_row_address), .stack_write_data(trial_stack_write_data),
        .call_write_commit(trial_call_write_commit), .data_write_commit(trial_data_write_commit),
        .*
    );

    integer t, sel;
    reg [31:0] a, b;
    reg [255:0] seen = 0;

    task automatic check;
        begin
            if (trial_mem_valid !== base_mem_valid) $fatal(1, "cycle %0d mismatch on mem_valid", t);
            if (trial_mem_we !== base_mem_we) $fatal(1, "cycle %0d mismatch on mem_we", t);
            if (trial_mem_addr !== base_mem_addr) $fatal(1, "cycle %0d mismatch on mem_addr", t);
            if (trial_mem_wdata !== base_mem_wdata) $fatal(1, "cycle %0d mismatch on mem_wdata", t);
            if (trial_mem_wstrb !== base_mem_wstrb) $fatal(1, "cycle %0d mismatch on mem_wstrb", t);
            if (trial_supervisor !== base_supervisor) $fatal(1, "cycle %0d mismatch on supervisor", t);
            if (trial_event_ack !== base_event_ack) $fatal(1, "cycle %0d mismatch on event_ack", t);
            if (trial_event_ack_data !== base_event_ack_data) $fatal(1, "cycle %0d mismatch on event_ack_data", t);
            if (trial_halted !== base_halted) $fatal(1, "cycle %0d mismatch on halted", t);
            if (trial_sha_busy !== base_sha_busy) $fatal(1, "cycle %0d mismatch on sha_busy", t);
            if (trial_fault_code !== base_fault_code) $fatal(1, "cycle %0d mismatch on fault_code", t);
            if (trial_debug_pc !== base_debug_pc) $fatal(1, "cycle %0d mismatch on debug_pc", t);
            if (trial_debug_instruction !== base_debug_instruction) $fatal(1, "cycle %0d mismatch on debug_instruction", t);
            if (trial_debug_flags !== base_debug_flags) $fatal(1, "cycle %0d mismatch on debug_flags", t);
            if (trial_debug_sha_round !== base_debug_sha_round) $fatal(1, "cycle %0d mismatch on debug_sha_round", t);
            if (trial_debug_sha_state !== base_debug_sha_state) $fatal(1, "cycle %0d mismatch on debug_sha_state", t);
            if (trial_debug_registers !== base_debug_registers) $fatal(1, "cycle %0d mismatch on debug_registers", t);
            if (trial_debug_state !== base_debug_state) $fatal(1, "cycle %0d mismatch on debug_state", t);
            if (trial_debug_stall !== base_debug_stall) $fatal(1, "cycle %0d mismatch on debug_stall", t);
            if (trial_call_row_address !== base_call_row_address) $fatal(1, "cycle %0d mismatch on call_row_address", t);
            if (trial_data_row_address !== base_data_row_address) $fatal(1, "cycle %0d mismatch on data_row_address", t);
            if (trial_stack_write_data !== base_stack_write_data) $fatal(1, "cycle %0d mismatch on stack_write_data", t);
            if (trial_call_write_commit !== base_call_write_commit) $fatal(1, "cycle %0d mismatch on call_write_commit", t);
            if (trial_data_write_commit !== base_data_write_commit) $fatal(1, "cycle %0d mismatch on data_write_commit", t);
            if (trial.saved_pc !== base.saved_pc) $fatal(1, "cycle %0d mismatch in saved_pc", t);
            if (trial.saved_flags !== base.saved_flags) $fatal(1, "cycle %0d mismatch in saved_flags", t);
            if (trial.saved_r15 !== base.saved_r15) $fatal(1, "cycle %0d mismatch in saved_r15", t);
            if (trial.saved_halt !== base.saved_halt) $fatal(1, "cycle %0d mismatch in saved_halt", t);
            if (trial.kernel_calls !== base.kernel_calls) $fatal(1, "cycle %0d mismatch in kernel_calls", t);
            if (trial.kernel_data !== base.kernel_data) $fatal(1, "cycle %0d mismatch in kernel_data", t);
            if (trial.pc !== base.pc) $fatal(1, "cycle %0d mismatch in pc", t);
            if (trial.effective_addr !== base.effective_addr) $fatal(1, "cycle %0d mismatch in effective_addr", t);
            if (trial.store_value !== base.store_value) $fatal(1, "cycle %0d mismatch in store_value", t);
            if (trial.cycle_counter !== base.cycle_counter) $fatal(1, "cycle %0d mismatch in cycle_counter", t);
            if (trial.retired_counter !== base.retired_counter) $fatal(1, "cycle %0d mismatch in retired_counter", t);
            if (trial.hash_phase !== base.hash_phase) $fatal(1, "cycle %0d mismatch in hash_phase", t);
            if (trial.comparison_decided !== base.comparison_decided) $fatal(1, "cycle %0d mismatch in comparison_decided", t);
            if (trial.comparison_less !== base.comparison_less) $fatal(1, "cycle %0d mismatch in comparison_less", t);
            if (trial.front_pc !== base.front_pc) $fatal(1, "cycle %0d mismatch in front_pc", t);
            if (trial.front_valid !== base.front_valid) $fatal(1, "cycle %0d mismatch in front_valid", t);
            if (trial.fetch_pending !== base.fetch_pending) $fatal(1, "cycle %0d mismatch in fetch_pending", t);
            if (trial.writeback_rd !== base.writeback_rd) $fatal(1, "cycle %0d mismatch in writeback_rd", t);
            if (trial.predicted_direction !== base.predicted_direction) $fatal(1, "cycle %0d mismatch in predicted_direction", t);
            if (trial.data_word !== base.data_word) $fatal(1, "cycle %0d mismatch in data_word", t);
            if (trial.data_tag !== base.data_tag) $fatal(1, "cycle %0d mismatch in data_tag", t);
            if (trial.data_valid !== base.data_valid) $fatal(1, "cycle %0d mismatch in data_valid", t);
        end
    endtask

    initial begin
     clk=0;
     // Give each opcode a fresh reset for 64 cycles. Then vary holds,
     // memory latency, shutdown and interrupts in one continuous run.
     for (t=0;t<100000;t=t+1) begin
      keyboard_shift={$random,$random};
      input_overflow={$random,$random};
      event_code={$random,$random};
      key_code={$random,$random};
      input_queued_count={$random,$random};
      controller_latched={$random,$random};
      time_counter={$random,$random};
      call_selected_word={$random,$random};
      data_selected_word={$random,$random};

       a=$random;
       b=$random;
       rst=(t<16384) ? t%64==0 : (t==16384 || a[10:0]==0 || (base_supervisor && base_halted));
       event_valid=t>=16384 && a[25];
       shutdown_request=t>=16384 && a[10:0]==1;
       gpu_capacity_fault=t>=16384 && a[10:0]==2;
       flash_notice=t>=16384 && a[10:0]==3;
       external_hold=t>=16384 && a[15:13]==0;
       mem_ready=!external_hold && (t<16384 || |a[12:11]);
       #1;
       if (base_supervisor && base_mem_addr[31:16]==4) begin
          case(base_mem_addr[15:0])
             0: mem_rdata=`SHAMA_OS_RESET_VECTOR;
             4: mem_rdata=`SHAMA_OS_TRAP_VECTOR;
             default:begin
                 if(t<16384 || a[28:27]==0) mem_rdata=32'h60000fff;
                 else if(a[31:28]==1) mem_rdata=32'h61000000;
                 else if(a[31:29]==7) mem_rdata={8'h47,b[27:24],4'h1,16'h0002};
                 else if(a[31:29]==6) mem_rdata={8'h44,b[23:0]};
                 else if(a[31:29]==5) mem_rdata={8'h45,b[23:0]};
                 else mem_rdata={8'h05,b[23:0]};
             end
          endcase
       end else if(t<16384 && !base_supervisor && base_mem_addr==0) begin
           sel=t/64;
           mem_rdata={sel[7:0],b[23:0]};
       end else begin
          case(a[19:16])
           0,1,2:sel=5;
           3:sel=3;
           4,5:sel=16+b[31:28];
           6,7:sel=32+b[31:28];
           8:sel=48+b[31:30];
           9:sel=64+(b[31:28]%9);
           10:sel=80+(b[31:28]%7);
           11:sel=96+(b[31:28]%6);
           12,13:sel=112+(b[31:28]%11);
           14:sel=119+(b[31:28]%4);
           default:sel=b[31:24];
          endcase
          mem_rdata={sel[7:0],b[23:0]};
          if (sel>=119 && sel<=122) mem_rdata[23:16]=0;
          if (sel>=80 && sel<=86) begin mem_rdata[19:16]=0;mem_rdata[1:0]=0;end
          if (base_debug_state==1 && a[19]) mem_rdata=b&'h00017ffc;
       end
       #2;
       if (t>0) check();
       if(!base_supervisor && base_debug_state==2) seen[base_debug_instruction[31:24]]=1;
       clk=1; #2;
       check();
       clk=0; #2;
     end
     if (!(&seen)) $fatal(1, "incomplete opcode coverage");
     $display("CPU matched %0d clocks across 24 outputs and all 256 opcode bytes",t);
     $finish;
    end
endmodule
