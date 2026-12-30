    // Follow actual top-level pins. Every stored row is decoded back to its
    // visible logical polarity, with the leftmost pixel in bit 0.
    integer ticks=0, rows=0;
    reg [1:0] mirrored_banks=0;
    reg [179:0] touched=0;
    reg [319:0] frame[0:179];
    always @(posedge dut.core_clk) begin
        ticks<=ticks+1;
        // The two controllers accept the same full-word transaction.
        // Their registered pulses, response and selected pages must agree.
        if (!dut.rst && dut.cache_req_valid && dut.ram_req_valid) begin
            if (!dut.supervisor || !dut.cpu_mem_we || dut.cpu_mem_wstrb!==4'hf ||
                dut.cache_req_ready!==dut.ram_req_ready ||
                cache_write_commit!==ram_write_commit || cache_read_enable!==ram_read_enable)
                $fatal(1,"cache and RAM diverged on a loader store");
            if (cache_write_commit) begin
                if (!$onehot(cache_bank_select) || ram_bank_select!==cache_bank_select ||
                    cache_row_address!==ram_row_address || cache_write_data!==ram_write_data)
                    $fatal(1,"cache mirror changed the selected word");
                mirrored_banks<=mirrored_banks|cache_bank_select;
            end
        end
        if(!dut.rst && dut.display_row_commit) begin
            if(!$onehot(dut.display_row_select) || dut.display_row_index>=180 ||
                    dut.display_row_select!==(180'b1<<dut.display_row_index) ||
                    (^dut.display_row_data)===1'bx)
                $fatal(1,"unknown or incorrectly addressed screen row");
            frame[dut.display_row_index]<=dut.display_row_data ^ {320{dut.display_row_index[0]}};
            rows<=rows+1;
            touched<=touched|dut.display_row_select;
        end
        if(!dut.rst && (debug_fault!==0 || dut.gpu_capacity_fault!==0 || input_overflow!==0))
            $fatal(1,"fault at PC %x CPU %x GPU %b overflow %b",debug_pc,debug_fault,dut.gpu_capacity_fault,input_overflow);
        if(ticks%250000==1000) begin
            $display("clock %0d pc=%x ir=%x gpu=%0d flash=%0d supervisor=%b app=%0d rows=%0d",
                 ticks,debug_pc,debug_instruction,dut.u_gpu.state,flash_store.read_samples,
                 dut.supervisor,debug_app,rows);
            $fflush();
        end
        if(ticks>32000000) $fatal(1,"core clock watchdog");
    end
    integer raw_ticks=0;
    always @(posedge clk) begin
        raw_ticks<=raw_ticks+1;
        if(raw_ticks>66000000) $fatal(1,"raw clock watchdog");
    end

    task automatic capture(input [8*48-1:0] label);
        integer fh,j;
        begin
            if(!(&touched) || halted || input_overflow || dut.gpu_capacity_fault)
                $fatal(1,"missing screen or fault");
            fh=$fopen($sformatf("%0s.hex",label),"w");
            if(fh==0) $fatal(1,"cannot open frame");
            for(j=0;j<180;j=j+1) $fdisplay(fh,"%080x",frame[j]);
            $fclose(fh);
            $display("FRAME %0s core=%0d commits=%0d app=%0d pc=%0d",label,ticks,rows,debug_app,debug_pc);
            $fflush();
        end
    endtask
    task automatic idle(input [3:0] app);
        begin
            // Observe SYS_GET_EVENT at an application instruction boundary.
            // Supervisor temporaries are not application register values.
            wait(!dut.supervisor && debug_app==app && debug_instruction==32'h60000003 &&
                 dut.u_cpu.debug_state==2 && !dut.event_ack && !dut.event_valid && !dut.input_capture_busy);
            @(negedge dut.core_clk);
        end
    endtask
    task automatic press_control(input integer bit_number);
        begin
            @(negedge clk);
            controller[bit_number]=1;
            #94; controller[bit_number]=0;
            wait(dut.event_ack===1);
            if(dut.event_ack_data[7:0]!==8'h10+bit_number)
                $fatal(1,"wrong control ACK %h",dut.event_ack_data);
            wait(!dut.event_ack);
        end
    endtask
    task automatic control(input integer bit_number, input [3:0] target);
        begin
            press_control(bit_number);
            idle(target);
        end
    endtask
    task automatic key(input integer r, input integer c, input [7:0] code, input [3:0] app);
        integer t0,r0;
        begin
            @(negedge clk);
            t0=ticks; r0=rows;
            kb_rows[r]=1;
            #18;kb_cols[c]=1;
            #101;kb_rows[r]=0;
            #18;kb_cols[c]=0;
            wait(dut.event_ack===1);
            if(dut.event_ack_data[15:0]!=={code,8'h01})
                $fatal(1,"wrong key ACK %h expected %h",dut.event_ack_data,code);
            wait(!dut.event_ack);
            idle(app);
            $display("KEY app=%0d code=%02x cycles=%0d rows=%0d",app,code,ticks-t0,rows-r0);
        end
    endtask
    task automatic program_test;
        integer source,binary,i,base,sa,ba;
        begin
            // Use only front-panel controls to create and run Z.ASM.
            control(8,1);
            control(1,1);
            control(4,1);
            key(3,1,"Z",1);key(4,5,8'h0d,1);
            key(1,3,"L",1);key(0,3,"D",1);key(1,0,"I",1);key(4,4," ",1);
            key(2,1,"R",1);key(3,3,"1",1);key(4,4," ",1);key(3,6,"4",1);
            key(3,4,"2",1);key(4,5,8'h0d,1);
            key(0,7,"H",1);key(1,3,"L",1);key(2,3,"T",1);key(4,5,8'h0d,1);
            if(ram_store.memory[(`SHAMA_EDIT_CTX+8)>>2]!==14) $fatal(1,"typed source length");
            capture("source");
            control(5,1);
            repeat(5) control(1,1);
            capture("assemble");
            press_control(4);
            wait(debug_app==15 && halted);
            repeat(4) @(negedge dut.core_clk);
            if(dut.debug_registers[1*32+:32]!==32'd42) $fatal(1,"program failed to load R1");
            source=-1;binary=-1;
            for(i=0;i<64;i=i+1) begin
                base=(`SHAMA_FS_TABLE_FLASH_OFFSET+i*64)>>2;
                if(flash_store.memory[base][7:0]!=0) begin
                    if(flash_store.memory[base+5]==32'h412e5a05 &&
                       flash_store.memory[base+6][15:0]==16'h4d53) source=base;
                    if(flash_store.memory[base+5]==32'h422e5a05 &&
                       flash_store.memory[base+6][15:0]==16'h4e49) binary=base;
                end
            end
            if(source<0 || binary<0 || flash_store.memory[source][15:8]!==2 ||
               flash_store.memory[source+1]!==14 || flash_store.memory[binary][15:8]!==3 ||
               flash_store.memory[binary+1]!==12) $fatal(1,"source or executable metadata");
            sa=flash_store.memory[source+2]*64;
            ba=flash_store.memory[binary+2]*64;
            if(flash_store.memory[sa]!==32'h2049444c || flash_store.memory[sa+1]!==32'h34203152 ||
               flash_store.memory[sa+2]!==32'h4c480a32 || flash_store.memory[sa+3][15:0]!==16'h0a54 ||
               flash_store.memory[ba]!==32'h03100000 || flash_store.memory[ba+1]!==32'd42 ||
               flash_store.memory[ba+2]!==32'h01000000) $fatal(1,"saved code differs");
            $display("PROGRAM PASS Z.ASM=14 Z.BIN=12 R1=%0d HLT",dut.debug_registers[1*32+:32]);
            control(6,0);
            if(ram_store.memory[`SHAMA_RUN_STAGING>>2]!==0 || debug_lifecycle!==0)
                $fatal(1,"running program retained staging");
            capture("home");
        end
    endtask
    task automatic open_menu(input integer app);
        begin
            // Home reloads Desktop at selection one.
            repeat(app-1) control(1,0);
            if (dut.debug_registers[8*32+:32]!==app) $fatal(1,"desktop selection %0d",app);
            control(4,app);
        end
    endtask
    task automatic remaining_apps;
        integer head, initial_desktop, mining, last_desktop;
        begin
            open_menu(3);
            key(0,2,"C",3);
            if (ram_store.memory[(16'h40b0+236)>>2]!==1 ||
                ram_store.memory[(16'h40b0+112)>>2]==0 ||
                ram_store.memory[(16'h40b0+116)>>2]==0)
                $fatal(1,"native and software Miner digests disagree");
            $display("COMPARE native=%0d software=%0d",
                ram_store.memory[(16'h40b0+112)>>2],ram_store.memory[(16'h40b0+116)>>2]);
            capture("miner");
            control(6,0);
            if (flash_store.memory[(`SHAMA_FS_TABLE_FLASH_OFFSET>>2)+`SHAMA_MINER_HISTORY_ENTRY*16+2]===0)
                $fatal(1,"missing history extent");
            if (flash_store.memory[flash_store.memory[(`SHAMA_FS_TABLE_FLASH_OFFSET>>2)+
                    `SHAMA_MINER_HISTORY_ENTRY*16+2]*64]!==32'h31524d53)
                $fatal(1,"Home did not commit the history record");
            open_menu(4);
            if (ram_store.memory['h2164>>2]<3 || ram_store.memory['h4010>>2]===0)
                $fatal(1,"missing historical or live monitor interval");
            // The head may have wrapped when +program and +apps run in
            // one session. PUSH and POP must not overwrite any interval.
            head=ram_store.memory['h2160>>2];
            initial_desktop=('h2300>>2)+((head-3)&7)*8;
            mining=('h2300>>2)+((head-2)&7)*8;
            last_desktop=('h2300>>2)+((head-1)&7)*8;
            if ((!$test$plusargs("session") && !$test$plusargs("program") &&
                    (head!==3 || ram_store.memory['h2164>>2]!==3)) ||
                    ram_store.memory[initial_desktop]!==0 || ram_store.memory[mining]!==3 ||
                    ram_store.memory[last_desktop]!==0 ||
                    ram_store.memory[initial_desktop+5]!==1920+`SHAMA_DESKTOP_BINARY_BYTES ||
                    ram_store.memory[mining+5]!==1920+`SHAMA_MINER_WORKSPACE_BYTES+`SHAMA_MINER_BINARY_BYTES)
                $fatal(1,"corrupted Monitor history after supervisor calls");
            if (ram_store.memory[mining+3]===0 ||
                    (100*ram_store.memory[mining+3])>=ram_store.memory[mining+1])
                $fatal(1,"expected a short nonzero SHA interval");
            capture("monitor");
            control(2,4);
            if (dut.debug_registers[13*32+:32]!==6 ||
                    ram_store.memory['h20c0>>2]!==1920 ||
                    ram_store.memory['h20c4>>2]!==`SHAMA_MONITOR_BINARY_BYTES ||
                    ram_store.memory['h20c8>>2]!==64 ||
                    ram_store.memory['h20cc>>2]+dut.debug_ram_used!==`SHAMA_RAM_BYTES ||
                    ram_store.memory['h20f8>>2]+dut.debug_flash_used!==`SHAMA_FLASH_BYTES ||
                    ram_store.memory['h20fc>>2]+dut.debug_flash_used!==(`SHAMA_FS_WRITE_LIMIT_BLOCKS*256))
                $fatal(1,"Monitor allocations do not match physical meters");
            capture("allocations");
            control(6,0);

            open_menu(5);
            key(0,2,"C",5); key(0,0,"A",5); key(1,3,"L",5); key(0,2,"C",5);
            capture("terminal");
            key(4,5,8'h0d,6);
            key(4,0,"6",6); key(6,6,"*",6); key(4,1,"7",6); key(4,5,8'h0d,6);
            if (dut.debug_registers[8*32+:32]!==42 || dut.debug_registers[11*32+:32]!==2)
                $fatal(1,"calculator result");
            capture("calculator");
            control(6,0);

            open_menu(8);
            control(1,8); control(4,8);
            if (dut.debug_registers[11*32+:32]!==3 || dut.debug_registers[9*32+:32]!==0)
                $fatal(1,"settings save");
            capture("settings");
            control(6,0);
            open_menu(7);
            if (dut.debug_registers[11*32+:32]!==3 || !dut.u_gpu.cursor_single)
                $fatal(1,"paint did not restore the saved cursor");
            control(4,7); control(3,7);
            if (dut.debug_registers[8*32+:32]!==161 || frame[90][160]!==1 ||
                vram_store.memory[(dut.u_gpu.front_sel ? 1800 : 0)+905][0]!==1)
                $fatal(1,"moving the cursor lost the painted pixel");
            capture("paint");
            control(6,0);
            $display("APPS PASS miner monitor terminal calculator settings paint");
        end
    endtask
    integer frozen;
    initial begin
        repeat(5) @(negedge clk);
        power_switch=1;reset_button=0;
        idle(0);
        capture("desktop");
        if($test$plusargs("session")) begin
            pause_switch=1;repeat(12) @(negedge clk);
            frozen=dut.u_cpu.cycle_counter;
            repeat(16) @(negedge clk);
            if(dut.u_cpu.cycle_counter!==frozen) $fatal(1,"pause did not hold");
            step_button=1;repeat(6) @(negedge clk);step_button=0;repeat(12) @(negedge clk);
            if(dut.u_cpu.cycle_counter!==frozen+1) $fatal(1,"STEP credit error");
            pause_switch=0;
            control(8,1);
            if (ram_store.memory['h214c>>2]!==0 ||
                    dut.debug_ram_used!==1920+212+`SHAMA_EDITOR_BINARY_BYTES)
                $fatal(1,"Editor menu reserved a document");
            capture("editor");
            control(4,1);
            key(2,7,"X",1);
            key(4,5,8'h0d,1);
            if(!dut.debug_registers[10*32+:32]) $fatal(1,"document handle missing");
            key(0,0,"A",1); key(0,1,"B",1); key(0,2,"C",1);
            if(ram_store.memory[`SHAMA_EDIT_BUF>>2][23:0]!==24'h434241 ||
               ram_store.memory[(`SHAMA_EDIT_CTX+20)>>2]!==1) $fatal(1,"typed content or dirty flag missing");
            if (ram_store.memory['h214c>>2]!==4096 ||
                    dut.debug_ram_used!==1920+212+4096+`SHAMA_EDITOR_BINARY_BYTES)
                $fatal(1,"wrong document allocation");
            capture("typed");
            control(6,0);
            if(ram_store.memory[`SHAMA_EDIT_BUF>>2]!==0 || debug_lifecycle!==0)
                $fatal(1,"dirty close or cleanup");
            pause_switch=1; power_switch=0;
            wait(shutdown_ready);wait(!clock_hold);
            repeat(12) @(negedge clk);
            if(cache_store.memory[0]!==0) $fatal(1,"uncleared cache");
            pause_switch=0;power_switch=1;
            idle(0);
            capture("reboot");
            control(9,2);key(2,7,"X",2);
            if(ram_store.memory[`SHAMA_EDIT_NAME>>2]!==32'h58542e58)
                $fatal(1,"X.TXT missing from the directory");
            capture("files");
            control(2,1);
            if(ram_store.memory[`SHAMA_EDIT_BUF>>2][23:0]!==24'h434241)
                $fatal(1,"lost saved text");
            capture("reopened");
        end
        if($test$plusargs("program")) begin
            if($test$plusargs("session")) control(6,0);
            program_test();
        end
        if($test$plusargs("apps")) begin
            if($test$plusargs("session") && !$test$plusargs("program")) control(6,0);
            remaining_apps();
        end
        if (mirrored_banks!==2'b11) $fatal(1,"loader did not initialize both cache banks");
        if(cache_store.committed_writes==0 || ram_store.committed_writes==0 ||
           flash_store.committed_writes==0 || vram_store.committed_writes==0 ||
           cache_store.read_samples==0 || ram_store.read_samples==0 ||
           flash_store.read_samples==0 || vram_store.read_samples==0)
            $fatal(1,"incomplete memory bus exercise");
        $display("COMPACT RTL PASS writes cache=%0d ram=%0d flash=%0d vram=%0d",
            cache_store.committed_writes,ram_store.committed_writes,flash_store.committed_writes,vram_store.committed_writes);
        $finish;
    end
endmodule
