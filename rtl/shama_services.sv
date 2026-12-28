`include "shama_boot_params.svh"

// OS service sequencer. A replacement/shutdown first completes requested saves,
// then closes app-owned handles and zeroes allocations/workspaces. Refused saves
// preserve the foreground program and offer a cancel-first explicit discard.
module shama_services #(
    parameter integer APP_SLOT_BYTES=16*1024
)(
    input logic clk,rst,
    input logic sys_valid,
    input logic [11:0] sys_id,
    input logic [191:0] sys_args,
    output logic sys_ready,
    output logic [63:0] sys_ret,
    output logic sys_jump_valid,
    output logic [31:0] sys_jump_pc,
    input logic event_valid,
    input logic [7:0] event_code,key_code,
    input logic [9:0] controller_latched,
    output logic event_ack,
    output logic [25:0] event_ack_data,
    input logic input_overflow,
    input logic [7:0] input_queued_count,
    input logic keyboard_shift,
    input logic [7:0] cpu_fault_code,
    input logic gpu_capacity_fault,
    output logic clear_gpu_capacity_fault,
    input logic flash_write_protected,raw_flash_write_blocked,
    output logic [7:0] notice_code,
    input logic notice_busy,notice_ready,
    input logic shutdown_request,
    output logic shutdown_ready,
    output logic [31:0] lifecycle_error,
    output logic fs_cleanup_valid,
    output logic [3:0] fs_cleanup_owner,
    input logic fs_cleanup_ready,
    input logic [31:0] flash_used_bytes,
    input logic [63:0] time_counter,
    output logic [31:0] ram_used_bytes,cache_used_bytes,
    output logic dma_valid,dma_we,dma_flash,dma_cache,
    output logic [31:0] dma_addr,dma_wdata,
    output logic [3:0] dma_wstrb,
    input logic dma_ready,
    input logic [31:0] dma_rdata,
    output logic ext_valid,
    output logic [11:0] ext_id,
    output logic [191:0] ext_args,
    input logic ext_ready,
    input logic [63:0] ext_ret,
    input logic ext_jump_valid,
    input logic [31:0] ext_jump_pc,
    input logic ext_load_app,
    input logic [3:0] ext_app_id,
    output logic os_loaded,
    output logic [3:0] foreground_app,
    output logic cpu_hold,cpu_force_jump,
    output logic [31:0] cpu_force_pc
);
    localparam [11:0]
        SYS_EXIT=12'h001,SYS_YIELD=12'h002,SYS_GET_EVENT=12'h003,
        SYS_GET_TIME=12'h004,SYS_GET_COUNTER=12'h005,SYS_APP_LAUNCH=12'h006,
        SYS_APP_EXIT_FOREGROUND=12'h007,SYS_BOOT_LOAD_OS=12'h009,
        SYS_LIFECYCLE_STATUS=12'h00b,SYS_SHUTDOWN=12'h00c,
        SYS_ALLOC=12'h010,SYS_FREE=12'h011,SYS_RAM_USAGE=12'h012,
        SYS_CACHE_USAGE=12'h013,SYS_CACHE_FLUSH_APP=12'h014,SYS_EDITOR_RESIZE=12'h015,
        SYS_FLASH_USAGE=12'h02a,SYS_GET_KEY=12'h030,
        SYS_GET_CONTROLLER=12'h031,SYS_INPUT_STATUS=12'h032,
        SYS_RUN_BUFFER=12'h061;
    localparam [7:0] EVT_HOME=8'h16,EVT_EXIT=8'h17,EVT_EDITOR=8'h18,EVT_FILES=8'h19;
    localparam integer HEAP_BASE=`SHAMA_HEAP_BASE,HEAP_PAGE_BYTES=`SHAMA_HEAP_PAGE_BYTES,HEAP_PAGES=`SHAMA_HEAP_PAGES,MAX_ALLOCS=16;
    localparam [31:0] EDIT_CTX=`SHAMA_EDIT_CTX,EDIT_BUF=`SHAMA_EDIT_BUF,MINER_RECORD=`SHAMA_MINER_RECORD;
    localparam [31:0] RUN_STAGING=`SHAMA_RUN_STAGING;
    localparam integer FAST_BYTES=(APP_SLOT_BYTES<`SHAMA_CACHE_BYTES)?APP_SLOT_BYTES:`SHAMA_CACHE_BYTES;
    localparam integer EXEC_BYTES=(APP_SLOT_BYTES<`SHAMA_APP_BACKING_BYTES)?APP_SLOT_BYTES:`SHAMA_APP_BACKING_BYTES;
    // Size the internal registers for the generated memory map. Syscall
    // addresses and counts remain 32 bits and are checked before narrowing.
    localparam integer PAGE_SHIFT=$clog2(HEAP_PAGE_BYTES);
    localparam integer PAGE_BITS=$clog2(HEAP_PAGES+1),SLOT_BITS=$clog2(MAX_ALLOCS);
    localparam integer CLEAR_BITS=$clog2(((APP_SLOT_BYTES>`SHAMA_RAM_BYTES)?APP_SLOT_BYTES:`SHAMA_RAM_BYTES)+1);
    localparam integer SOURCE_BITS=$clog2((`SHAMA_FLASH_BYTES>`SHAMA_RAM_BYTES)?`SHAMA_FLASH_BYTES:`SHAMA_RAM_BYTES);
    localparam integer COPY_BITS=$clog2(((EXEC_BYTES>`SHAMA_KERNEL_SLOT_BYTES)?EXEC_BYTES:`SHAMA_KERNEL_SLOT_BYTES)+1);
    localparam [31:0] FLASH_BASE=32'h01000000;
    // Files is the single foreground owner. Its filesystem STAT validates the
    // selected extent, and the loader bounds the whole DMA before cleanup.
    wire run_flash=(foreground_app==2 && sys_args[31:24]==FLASH_BASE[31:24]);
    wire [31:0] run_offset=run_flash?{8'd0,sys_args[23:0]}:sys_args[31:0];
    wire [31:0] run_limit=run_flash?`SHAMA_FLASH_BYTES:`SHAMA_RAM_BYTES;
    // Only consulted after the full length and starting offset pass their
    // independent limits. Keep the carry so the final byte cannot wrap.
    wire [SOURCE_BITS:0] run_end={1'b0,run_offset[SOURCE_BITS-1:0]}+sys_args[32+:COPY_BITS];
    typedef enum logic [5:0] {
        ST_IDLE,ST_SLOT_LENGTH,ST_COPY_READ,ST_COPY_RAM_WRITE,ST_COPY_CACHE_WRITE,
        ST_APP_CLEAR_RAM,ST_APP_CLEAR_CACHE,ST_EXT,ST_RESP,
        ST_CLOSE_BEGIN,ST_CLOSE_EDITOR_HANDLE,ST_CLOSE_EDITOR_LENGTH,
        ST_CLOSE_EDITOR_DIRTY,ST_CLOSE_MINER_STOP,ST_CLOSE_SAVE,ST_CLOSE_SAVE_DROP,
        ST_CLOSE_HANDLES,ST_HEAP_NEXT,ST_HEAP_CLEAR,ST_HEAP_INIT,ST_WORK_NEXT,ST_WORK_CLEAR,
        ST_FLUSH_READ,ST_FLUSH_WRITE,ST_SHUTDOWN_DONE,ST_SNAPSHOT_READ,ST_SNAPSHOT_DELAY,
        ST_RUN_CLEAR,ST_CLOSE_DECISION,ST_CLOSE_DECISION_FINISH
    } state_t;
    state_t state;
    logic [11:0] latched_id;
    logic [191:0] latched_args;
    logic [CLEAR_BITS-1:0] copy_offset;
    logic [31:0] copy_word;
    logic [SOURCE_BITS-1:0] copy_source_base;
    logic [COPY_BITS-1:0] copy_bytes;
    logic copy_source_flash,copy_is_kernel;
    wire [31:0] copy_ram_base=copy_is_kernel?`SHAMA_KERNEL_RAM_BASE:`SHAMA_APP_RAM_BASE;
    wire [CLEAR_BITS:0] next_offset={1'b0,copy_offset}+4;
    logic [3:0] target_app;
    logic run_staged;
    logic staged_from_text;
    logic staged_flash;
    logic [SOURCE_BITS-1:0] staged_offset;
    logic [COPY_BITS-1:0] staged_bytes;
    wire [SOURCE_BITS:0] staged_end={1'b0,staged_offset}+staged_bytes;
    logic recovering_app,recovery_writer_stopped,flash_notice_latched,raw_flash_block_previous;
    logic [7:0] recovery_reason;
    logic [$clog2(`SHAMA_KERNEL_SLOT_BYTES+1)-1:0] kernel_loaded_bytes;
    logic [COPY_BITS-1:0] app_loaded_bytes;
    logic [PAGE_BITS-1:0] heap_used_pages;
    wire [31:0] heap_used_bytes=heap_used_pages*HEAP_PAGE_BYTES;
    logic [HEAP_PAGES-1:0] heap_bitmap;
    // A zero length is the unused-slot marker. Store heap-relative indices,
    // never user-provided byte pointers.
    logic [PAGE_BITS-1:0] alloc_first [0:MAX_ALLOCS-1];
    logic [PAGE_BITS-1:0] alloc_pages [0:MAX_ALLOCS-1];
    logic [63:0] response;
    logic response_jump;
    logic [31:0] response_pc;
    logic async_switch,force_jump_pulse,close_shutdown,force_discard;
    logic close_discard_confirmed;
    logic shutdown_pending,shutdown_prev;
    logic [31:0] close_handle;
    logic [15:0] close_length;
    logic close_too_long;
    logic [4:0] clear_slot;
    logic free_one;
    logic [3:0] workspace_index;
    logic [CLEAR_BITS-1:0] clear_base,clear_bytes;
    logic [3:0] snapshot_delay;
    integer i;

    function automatic [31:0] app_flash(input logic [3:0] app_id);
        begin
            case(app_id)
                4'd0: app_flash = `SHAMA_REFERENCE_DESKTOP_FLASH;
                4'd1: app_flash = `SHAMA_REFERENCE_EDITOR_FLASH;
                4'd2: app_flash = `SHAMA_REFERENCE_FILES_FLASH;
                4'd3: app_flash = `SHAMA_REFERENCE_MINER_FLASH;
                4'd4: app_flash = `SHAMA_REFERENCE_MONITOR_FLASH;
                4'd5: app_flash = `SHAMA_REFERENCE_TERMINAL_FLASH;
                4'd6: app_flash = `SHAMA_REFERENCE_CALCULATOR_FLASH;
                4'd7: app_flash = `SHAMA_REFERENCE_PAINT_FLASH;
                4'd8: app_flash = `SHAMA_REFERENCE_SETTINGS_FLASH;
                default: app_flash = `SHAMA_REFERENCE_DESKTOP_FLASH;
            endcase
        end
    endfunction

    function automatic logic valid_app(input logic [31:0] app_id);
        valid_app = app_id <= 8;
    endfunction

    function automatic [31:0] app_binary_limit(input logic [3:0] app_id);
        case(app_id)
            0:app_binary_limit=`SHAMA_DESKTOP_BINARY_BYTES;
            1:app_binary_limit=`SHAMA_EDITOR_BINARY_BYTES;
            2:app_binary_limit=`SHAMA_FILES_BINARY_BYTES;
            3:app_binary_limit=`SHAMA_MINER_BINARY_BYTES;
            4:app_binary_limit=`SHAMA_MONITOR_BINARY_BYTES;
            5:app_binary_limit=`SHAMA_TERMINAL_BINARY_BYTES;
            6:app_binary_limit=`SHAMA_CALCULATOR_BINARY_BYTES;
            7:app_binary_limit=`SHAMA_PAINT_BINARY_BYTES;
            8:app_binary_limit=`SHAMA_SETTINGS_BINARY_BYTES;
            default:app_binary_limit=0;
        endcase
    endfunction

    function automatic logic universal_event(input logic [7:0] code);
        universal_event =
            code==EVT_HOME || code==EVT_EXIT ||
            code==EVT_EDITOR || code==EVT_FILES;
    endfunction

    function automatic [3:0] universal_app(input logic [7:0] code);
        begin
            case(code)
                EVT_EDITOR: universal_app=4'd1;
                EVT_FILES:  universal_app=4'd2;
                default:    universal_app=4'd0;
            endcase
        end
    endfunction

    // Only the foreground app owns workspace pages. These reservations protect
    // future accesses as well as current data. Allocated pages have their own
    // bitmap. Files reads selected text and executables from flash.
    function automatic logic heap_page_reserved(input logic [3:0] app,input integer page);
        reg [31:0] addr;
        begin
            addr=HEAP_BASE+page*HEAP_PAGE_BYTES;
            case(app)
                1:heap_page_reserved=addr>=EDIT_BUF && addr<EDIT_BUF+65536;
                3:heap_page_reserved=addr==`SHAMA_MINER_BASE;
                5:heap_page_reserved=addr==(`SHAMA_TERMINAL_BUF/HEAP_PAGE_BYTES)*HEAP_PAGE_BYTES;
                7:heap_page_reserved=addr==(`SHAMA_PAINT_BASE/HEAP_PAGE_BYTES)*HEAP_PAGE_BYTES;
                8:heap_page_reserved=addr==(`SHAMA_SETTINGS_BASE/HEAP_PAGE_BYTES)*HEAP_PAGE_BYTES;
                default:heap_page_reserved=0;
            endcase
        end
    endfunction

    // starts[k] means a run of the requested size can begin at page k.
    // Start with one page, then prepend a free span of 1, 2, 4, ... pages
    // for each set bit of the additional count. Each shift is constant.
    function automatic [HEAP_PAGES-1:0] heap_runs(
        input logic [HEAP_PAGES-1:0] available,input logic [PAGE_BITS-1:0] extra);
        logic [HEAP_PAGES-1:0] span,starts;
        begin
            span=available;starts=available;
            for(integer j=0;j<PAGE_BITS;j=j+1) begin
                if(extra[j]) starts=span & (starts>>(1<<j));
                span=span & (span>>(1<<j));
            end
            heap_runs=starts;
        end
    endfunction
    function automatic [PAGE_BITS-1:0] first_run(input logic [HEAP_PAGES-1:0] starts);
        begin
            first_run=0;
            for(integer k=HEAP_PAGES-1;k>=0;k=k-1)
                if(starts[k]) first_run=k;
        end
    endfunction
    function automatic [SLOT_BITS-1:0] first_slot(input logic [MAX_ALLOCS-1:0] choices);
        begin
            first_slot=0;
            for(integer k=MAX_ALLOCS-1;k>=0;k=k-1)
                if(choices[k]) first_slot=k;
        end
    endfunction

    wire [HEAP_PAGES-1:0] available;
    for(genvar page=0;page<HEAP_PAGES;page=page+1)
        assign available[page]=!heap_bitmap[page] && !heap_page_reserved(foreground_app,page);
    wire [PAGE_BITS-1:0] extra_pages=(sys_args[31:0]-1'b1)>>PAGE_SHIFT;
    wire [PAGE_BITS-1:0] needed_pages=extra_pages+1'b1;
    wire [HEAP_PAGES-1:0] run_choices=heap_runs(available,extra_pages);
    wire [PAGE_BITS-1:0] run_start=first_run(run_choices);
    wire [31:0] run_base=HEAP_BASE+run_start*HEAP_PAGE_BYTES;

    // Reject out-of-range pointers and interior bytes before comparing
    // the smaller page indices, including aliases in the flash address space.
    wire in_heap=sys_args[31:0]>=HEAP_BASE && sys_args[31:0]<HEAP_BASE+HEAP_PAGES*HEAP_PAGE_BYTES
                 && sys_args[PAGE_SHIFT-1:0]==0;
    wire [PAGE_BITS-1:0] requested_page=(sys_args[31:0]-HEAP_BASE)>>PAGE_SHIFT;
    wire [MAX_ALLOCS-1:0] unused_slots,matching_slots;
    for(genvar slot=0;slot<MAX_ALLOCS;slot=slot+1) begin : allocation_table
        assign unused_slots[slot]=alloc_pages[slot]==0;
        assign matching_slots[slot]=!unused_slots[slot] && alloc_first[slot]==requested_page;
    end
    wire [SLOT_BITS-1:0] new_slot=first_slot(unused_slots);
    wire [SLOT_BITS-1:0] selected_slot=state==ST_IDLE?first_slot(matching_slots):clear_slot[SLOT_BITS-1:0];
    wire [PAGE_BITS-1:0] selected_start=alloc_first[selected_slot];
    wire [PAGE_BITS-1:0] selected_pages=alloc_pages[selected_slot];
    wire [31:0] selected_base=HEAP_BASE+selected_start*HEAP_PAGE_BYTES;
    wire [31:0] selected_bytes=selected_pages*HEAP_PAGE_BYTES;
    // The same two boundaries set an extent on allocation and clear it on
    // the final acknowledged zero write. The end can equal HEAP_PAGES.
    wire [PAGE_BITS-1:0] extent_first=state==ST_HEAP_CLEAR?selected_start:run_start;
    wire [PAGE_BITS-1:0] extent_pages=state==ST_HEAP_CLEAR?selected_pages:needed_pages;
    wire [PAGE_BITS-1:0] extent_end=extent_first+extent_pages;
    localparam [HEAP_PAGES-1:0] ALL_PAGES={HEAP_PAGES{1'b1}};
    wire [HEAP_PAGES-1:0] extent_mask=(ALL_PAGES<<extent_first) & ~(ALL_PAGES<<extent_end);

    function automatic [31:0] workspace_bytes(input logic [3:0] app_id);
        case(app_id)
            1:workspace_bytes=`SHAMA_EDIT_NAME_BYTES+68+65536;
            2:workspace_bytes=`SHAMA_EDIT_NAME_BYTES+68;
            3:workspace_bytes=`SHAMA_MINER_WORKSPACE_BYTES;
            5:workspace_bytes=`SHAMA_TERMINAL_WORKSPACE_BYTES;
            7,8:workspace_bytes=272; // config record plus filename staging at +0x100
            default:workspace_bytes=0;
        endcase
    endfunction
    function automatic [31:0] workspace_base(input logic [3:0] idx);
        case(idx)
            0:workspace_base=`SHAMA_EDIT_NAME;
            1:workspace_base=EDIT_CTX;
            2:workspace_base=EDIT_BUF;
            4:workspace_base=`SHAMA_MINER_BASE;
            5:workspace_base=`SHAMA_TERMINAL_BUF;
            6:workspace_base=`SHAMA_SETTINGS_BASE;
            7:workspace_base=`SHAMA_PAINT_BASE;
            default:workspace_base=0;
        endcase
    endfunction
    function automatic [31:0] workspace_size(input logic [3:0] idx);
        logic handoff;
        begin
            handoff=(foreground_app==2 && target_app==1 && !close_shutdown);
            workspace_size=0;
            case(idx)
                0:if((foreground_app==1 || foreground_app==2) && !handoff) workspace_size=`SHAMA_EDIT_NAME_BYTES;
                1:if((foreground_app==1 || foreground_app==2) && !handoff) workspace_size=68;
                2:if(!(run_staged && staged_from_text)) begin
                    if(foreground_app==1) workspace_size=65536;
                end
                4:if(foreground_app==3) workspace_size=`SHAMA_MINER_WORKSPACE_BYTES;
                5:if(foreground_app==5) workspace_size=`SHAMA_TERMINAL_WORKSPACE_BYTES;
                6:if(foreground_app==8) workspace_size=272;
                7:if(foreground_app==7) workspace_size=272;
                default:begin end
            endcase
        end
    endfunction
    function automatic logic is_local(input logic [11:0] id);
        case(id)
            SYS_EXIT,SYS_YIELD,SYS_GET_EVENT,SYS_GET_TIME,SYS_GET_COUNTER,
            SYS_APP_LAUNCH,SYS_APP_EXIT_FOREGROUND,SYS_BOOT_LOAD_OS,
            SYS_LIFECYCLE_STATUS,SYS_SHUTDOWN,SYS_ALLOC,SYS_FREE,
            SYS_RAM_USAGE,SYS_CACHE_USAGE,SYS_CACHE_FLUSH_APP,SYS_EDITOR_RESIZE,
            SYS_FLASH_USAGE,SYS_GET_KEY,SYS_GET_CONTROLLER,SYS_INPUT_STATUS,
            SYS_RUN_BUFFER:is_local=1;
            default:is_local=0;
        endcase
    endfunction
    task automatic begin_app_replace(input logic [3:0] app_id);
        begin
            target_app<=app_id;async_switch<=0;run_staged<=0;close_shutdown<=0;
            force_discard<=0;copy_offset<=0;lifecycle_error<=0;state<=ST_CLOSE_BEGIN;
        end
    endtask
    task automatic finish_app_copy;
        begin
            app_loaded_bytes<=copy_bytes;foreground_app<=target_app;os_loaded<=1;
            run_staged<=0;staged_from_text<=0;
            if(recovering_app) begin
                notice_code<=recovery_reason;recovering_app<=0;recovery_writer_stopped<=0;
            end
            if(async_switch) begin force_jump_pulse<=1;async_switch<=0;state<=ST_IDLE;end
            else begin response<=copy_bytes;response_jump<=1;response_pc<=`SHAMA_PC_APP;state<=ST_RESP;end
        end
    endtask
    task automatic advance_app_copy;
        begin
            if(next_offset>=copy_bytes) begin
                if(run_staged && !copy_source_flash) begin
                    // Keep the source live until every word is in RAM and
                    // the cached prefix is complete; only then release it.
                    clear_base<=staged_from_text?EDIT_BUF:RUN_STAGING;
                    clear_bytes<=staged_from_text?65536:APP_SLOT_BYTES;
                    copy_offset<=0;state<=ST_RUN_CLEAR;
                end else finish_app_copy();
            end else begin copy_offset<=next_offset;state<=ST_COPY_READ;end
        end
    endtask
    task automatic begin_recovery(input logic [7:0] reason,input logic writer_stopped);
        begin
            recovering_app<=1;recovery_reason<=reason;recovery_writer_stopped<=writer_stopped;
            async_switch<=1;target_app<=0;run_staged<=0;close_shutdown<=0;force_discard<=0;
            lifecycle_error<=32'hfffffff6;clear_gpu_capacity_fault<=gpu_capacity_fault;
            if(foreground_app==1 || foreground_app==3) state<=ST_SNAPSHOT_READ;else state<=ST_CLOSE_BEGIN;
        end
    endtask
    task automatic refuse_close(input logic [31:0] error_code);
        begin
            lifecycle_error<=error_code;response<={32'hffffffff,error_code};
            if(recovering_app) begin
                // Recovery may not wait on a writer that has already stopped.
                // Keep the prior committed file and explicitly report the
                // unsaved edits when persistence cannot complete safely.
                recovery_reason[7]<=1;force_discard<=1;state<=ST_CLOSE_SAVE_DROP;
            end else begin
                // Keep the requested launch/shutdown and all live buffers
                // while the user chooses. A failed save must not trap Miner
                // away from Files, nor silently discard an Editor document.
                close_discard_confirmed<=0;notice_code<=6;
                if(error_code==32'hfffffff8) flash_notice_latched<=1;
                state<=ST_CLOSE_DECISION;
            end
        end
    endtask
    task automatic finish_heap_clear;
        begin
            heap_bitmap<=heap_bitmap & ~extent_mask;
            heap_used_pages<=heap_used_pages-selected_pages;
            alloc_first[selected_slot]<=0;alloc_pages[selected_slot]<=0;
            copy_offset<=0;
            if(free_one) begin free_one<=0;response<=0;state<=ST_RESP;end
            else begin clear_slot<=clear_slot+1'b1;state<=ST_HEAP_NEXT;end
        end
    endtask

    always_comb begin
        sys_ready=state==ST_RESP;sys_ret=response;
        sys_jump_valid=state==ST_RESP && response_jump;sys_jump_pc=response_pc;
        cpu_hold=(async_switch && state!=ST_SNAPSHOT_READ && state!=ST_SNAPSHOT_DELAY && state!=ST_EXT && state!=ST_RESP) || shutdown_ready || notice_code!=0 || notice_busy;
        cpu_force_jump=force_jump_pulse;cpu_force_pc=`SHAMA_PC_APP;
        ext_valid=state==ST_EXT || state==ST_CLOSE_SAVE;
        ext_id=latched_id;ext_args=latched_args;
        fs_cleanup_valid=state==ST_CLOSE_HANDLES;
        fs_cleanup_owner=foreground_app;
        ram_used_bytes=kernel_loaded_bytes+app_loaded_bytes+heap_used_bytes+
                       (os_loaded?workspace_bytes(foreground_app):0);
        cache_used_bytes=(app_loaded_bytes<FAST_BYTES)?app_loaded_bytes:FAST_BYTES;
        dma_valid=0;dma_we=0;dma_flash=0;dma_cache=0;
        dma_addr=0;dma_wdata=copy_word;dma_wstrb=4'b1111;
        case(state)
            ST_SLOT_LENGTH:begin dma_valid=1;dma_flash=1;dma_addr=copy_source_base;end
            ST_COPY_READ:begin dma_valid=1;dma_flash=copy_source_flash;dma_addr=copy_source_base+copy_offset;end
            ST_COPY_RAM_WRITE:begin dma_valid=1;dma_we=1;dma_addr=copy_ram_base+copy_offset;end
            ST_COPY_CACHE_WRITE:begin dma_valid=1;dma_we=1;dma_cache=1;dma_addr=copy_offset;end
            ST_APP_CLEAR_RAM:begin dma_valid=1;dma_we=1;dma_addr=`SHAMA_APP_RAM_BASE+copy_offset;dma_wdata=0;end
            ST_APP_CLEAR_CACHE:begin dma_valid=1;dma_we=1;dma_cache=1;dma_addr=copy_offset;dma_wdata=0;end
            ST_SNAPSHOT_READ:begin dma_valid=1;dma_addr=(foreground_app==3)?MINER_RECORD+252:EDIT_CTX+36;end
            ST_CLOSE_EDITOR_HANDLE:begin dma_valid=1;dma_addr=EDIT_CTX;end
            ST_CLOSE_EDITOR_LENGTH:begin dma_valid=1;dma_addr=EDIT_CTX+8;end
            ST_CLOSE_EDITOR_DIRTY:begin dma_valid=1;dma_addr=EDIT_CTX+20;end
            ST_CLOSE_MINER_STOP:begin dma_valid=1;dma_we=1;dma_addr=MINER_RECORD+24;dma_wdata=0;end
            ST_HEAP_CLEAR:begin
                dma_valid=1;dma_addr=clear_base+copy_offset;dma_wdata=0;
                // A non-Editor app may have allocated the otherwise free RUN
                // pages. Retain only the launch source until both code copies
                // finish; ST_RUN_CLEAR then erases those last words too.
                dma_we=!(run_staged && !staged_flash && dma_addr>=staged_offset && dma_addr<staged_end);
            end
            ST_HEAP_INIT,ST_WORK_CLEAR,ST_RUN_CLEAR:begin dma_valid=1;dma_we=1;dma_addr=clear_base+copy_offset;dma_wdata=0;end
            ST_FLUSH_READ:begin dma_valid=1;dma_cache=1;dma_addr=copy_offset;end
            ST_FLUSH_WRITE:begin dma_valid=1;dma_we=1;dma_addr=`SHAMA_APP_RAM_BASE+copy_offset;end
            default:begin end
        endcase
    end

    // The raw FIFO consumes a rising ACK and compares its full payload.
    // Leave a low core cycle between records, including identical queued keys.
    wire can_ack_input = event_valid && !event_ack;

    always_ff @(posedge clk) begin
        if(rst) begin
            state<=ST_IDLE;latched_id<=0;latched_args<=0;
            copy_offset<=0;copy_word<=0;copy_source_base<=0;copy_bytes<=0;
            copy_source_flash<=1;copy_is_kernel<=0;
            target_app<=0;run_staged<=0;staged_from_text<=0;staged_flash<=0;staged_offset<=0;staged_bytes<=0;
            recovering_app<=0;recovery_writer_stopped<=0;recovery_reason<=0;
            notice_code<=0;clear_gpu_capacity_fault<=0;flash_notice_latched<=0;raw_flash_block_previous<=0;
            kernel_loaded_bytes<=0;app_loaded_bytes<=0;heap_used_pages<=0;heap_bitmap<=0;
            for(i=0;i<MAX_ALLOCS;i=i+1) begin alloc_first[i]<=0;alloc_pages[i]<=0;end
            response<=0;response_jump<=0;response_pc<=0;async_switch<=0;force_jump_pulse<=0;
            event_ack<=0;event_ack_data<=0;os_loaded<=0;foreground_app<=0;
            close_shutdown<=0;force_discard<=0;shutdown_pending<=0;shutdown_prev<=0;shutdown_ready<=0;
            close_discard_confirmed<=0;
            lifecycle_error<=0;close_handle<=0;close_length<=0;close_too_long<=0;clear_slot<=0;free_one<=0;
            workspace_index<=0;clear_base<=0;clear_bytes<=0;snapshot_delay<=0;
        end else begin
            event_ack<=0;force_jump_pulse<=0;shutdown_prev<=shutdown_request;clear_gpu_capacity_fault<=0;
            raw_flash_block_previous<=raw_flash_write_blocked;
            if(!flash_write_protected) flash_notice_latched<=0;
            if(os_loaded && raw_flash_write_blocked && !raw_flash_block_previous && !recovering_app && notice_code==0) begin
                notice_code<=1;flash_notice_latched<=1;
            end
            if(notice_code!=0 && notice_ready && can_ack_input && state!=ST_CLOSE_DECISION) begin
                // Consume irrelevant modal input too, so a queued ordinary
                // key cannot block Enter/A behind it indefinitely.
                event_ack<=1;event_ack_data<={controller_latched,key_code,event_code};
                if(event_code==8'h14 || event_code==8'h15 || universal_event(event_code) ||
                   (event_code==8'h01 && (key_code==8'h0d || key_code==8'h1b))) notice_code<=0;
            end
            if(shutdown_request && !shutdown_prev && !shutdown_ready) shutdown_pending<=1;
            if(!shutdown_request && !close_shutdown) shutdown_ready<=0;
            if(state==ST_RESP && !sys_valid) begin
                if(async_switch) state<=ST_SNAPSHOT_READ;else state<=ST_IDLE;
                response_jump<=0;
            end
            case(state)
                ST_IDLE:begin
                    if(notice_code!=0 || notice_busy) begin end
                    else if(os_loaded && cpu_fault_code!=0) begin_recovery(cpu_fault_code==8?8'd2:8'd5,1);
                    else if(os_loaded && gpu_capacity_fault) begin_recovery(8'd4,0);
                    else if(os_loaded && flash_write_protected && !flash_notice_latched) begin
                        notice_code<=1;flash_notice_latched<=1;
                    end else if(shutdown_pending) begin
                        async_switch<=1;close_shutdown<=1;force_discard<=0;run_staged<=0;target_app<=0;
                        lifecycle_error<=0;
                        if(foreground_app==1 || foreground_app==3) state<=ST_SNAPSHOT_READ;else state<=ST_CLOSE_BEGIN;
                    end else if(event_valid && event_ack) begin
                        // Wait until the raw FIFO can distinguish another ACK.
                    end else if(event_valid && universal_event(event_code)) begin
                        event_ack<=1;event_ack_data<={controller_latched,key_code,event_code};
                        async_switch<=1;target_app<=universal_app(event_code);
                        close_shutdown<=0;force_discard<=0;run_staged<=0;lifecycle_error<=0;
                        if(foreground_app==1 || foreground_app==3) state<=ST_SNAPSHOT_READ;else state<=ST_CLOSE_BEGIN;
                    end else if(sys_valid) begin
                        latched_id<=sys_id;latched_args<=sys_args;response<=0;response_jump<=0;response_pc<=0;
                        if(!is_local(sys_id)) state<=ST_EXT;
                        else case(sys_id)
                            SYS_EXIT,SYS_APP_EXIT_FOREGROUND:begin_app_replace(0);
                            SYS_YIELD:state<=ST_RESP;
                            SYS_SHUTDOWN:begin
                                async_switch<=0;close_shutdown<=1;force_discard<=0;run_staged<=0;target_app<=0;
                                lifecycle_error<=0;state<=ST_CLOSE_BEGIN;
                            end
                            SYS_LIFECYCLE_STATUS:begin response<={27'd0,close_shutdown,target_app,lifecycle_error};state<=ST_RESP;end
                            SYS_BOOT_LOAD_OS:begin
                                copy_source_base<=`SHAMA_REFERENCE_KERNEL_FLASH;copy_offset<=0;
                                copy_source_flash<=1;copy_is_kernel<=1;
                                close_shutdown<=0;state<=ST_SLOT_LENGTH;
                            end
                            SYS_APP_LAUNCH:begin
                                if(valid_app(sys_args[31:0])) begin begin_app_replace(sys_args[3:0]);force_discard<=sys_args[32];end
                                else begin response<=64'hffffffffffffffff;state<=ST_RESP;end
                            end
                            SYS_RUN_BUFFER:begin
                                if(sys_args[63:32]>EXEC_BYTES) begin_recovery(8'd3,1);
                                else if(run_offset>=run_limit || run_end>run_limit) begin_recovery(8'd2,1);
                                else if(sys_args[63:32]==0 ||
                                   !(run_flash || (sys_args[31:0]>=RUN_STAGING && run_end<=RUN_STAGING+APP_SLOT_BYTES) ||
                                     ((foreground_app==1 || foreground_app==2) && sys_args[31:0]>=EDIT_BUF && run_end<=EDIT_BUF+65536)) ||
                                   sys_args[1:0]!=0 || sys_args[33:32]!=0) begin
                                    response<=64'hfffffffffffffffa;state<=ST_RESP;
                                end else begin
                                    target_app<=15;async_switch<=0;run_staged<=1;close_shutdown<=0;force_discard<=0;
                                    staged_flash<=run_flash;staged_offset<=run_offset;staged_bytes<=sys_args[63:32];
                                    staged_from_text<=sys_args[31:0]>=EDIT_BUF && sys_args[31:0]<EDIT_BUF+65536;
                                    lifecycle_error<=0;state<=ST_CLOSE_BEGIN;
                                end
                            end
                            SYS_GET_EVENT:begin
                                if(event_valid) begin
                                    response<={28'd0,controller_latched,key_code,event_code,10'd0};
                                    event_ack<=1;event_ack_data<={controller_latched,key_code,event_code};
                                end
                                state<=ST_RESP;
                            end
                            SYS_GET_KEY:begin
                                if(event_valid && event_code==8'h01) begin
                                    response<={56'd0,key_code};event_ack<=1;
                                    event_ack_data<={controller_latched,key_code,event_code};
                                end
                                state<=ST_RESP;
                            end
                            SYS_GET_CONTROLLER:begin response<={54'd0,controller_latched};state<=ST_RESP;end
                            SYS_INPUT_STATUS:begin response<={54'd0,keyboard_shift,input_overflow,input_queued_count};state<=ST_RESP;end
                            SYS_GET_TIME,SYS_GET_COUNTER:begin response<=time_counter;state<=ST_RESP;end
                            SYS_ALLOC:begin
                                if(sys_args[31:0]==0) begin response<=64'hffffffffffffffff;state<=ST_RESP;end
                                else if(sys_args[31:0]>HEAP_PAGES*HEAP_PAGE_BYTES || !(|run_choices) || !(|unused_slots))
                                    begin_recovery(8'd2,1);
                                else begin
                                    heap_bitmap<=heap_bitmap | extent_mask;
                                    alloc_first[new_slot]<=run_start;alloc_pages[new_slot]<=needed_pages;
                                    heap_used_pages<=heap_used_pages+needed_pages;response<=run_base;
                                    clear_base<=run_base;clear_bytes<=needed_pages*HEAP_PAGE_BYTES;
                                    copy_offset<=0;state<=ST_HEAP_INIT;
                                end
                            end
                            SYS_FREE:begin
                                if(!in_heap || !(|matching_slots)) begin response<=64'hffffffffffffffff;state<=ST_RESP;end
                                else begin
                                    clear_slot<=selected_slot;free_one<=1;clear_base<=selected_base;clear_bytes<=selected_bytes;
                                    copy_offset<=0;state<=ST_HEAP_CLEAR;
                                end
                            end
                            // The reference accelerator owns the complete arena throughout editing.
                            SYS_EDITOR_RESIZE: begin
                                response <= foreground_app==1 && sys_args[31:0]<=65536 ?
                                            64'd65536 : 64'hffffffffffffffff;
                                state <= ST_RESP;
                            end
                            SYS_RAM_USAGE:begin response<={`SHAMA_RAM_BYTES,ram_used_bytes};state<=ST_RESP;end
                            SYS_CACHE_USAGE:begin response<={`SHAMA_CACHE_BYTES,cache_used_bytes};state<=ST_RESP;end
                            SYS_FLASH_USAGE:begin response<={`SHAMA_FLASH_BYTES,flash_used_bytes};state<=ST_RESP;end
                            SYS_CACHE_FLUSH_APP:begin copy_offset<=0;if(app_loaded_bytes==0) state<=ST_RESP;else state<=ST_FLUSH_READ;end
                            default:state<=ST_RESP;
                        endcase
                    end
                end
                ST_SNAPSHOT_READ:if(dma_ready) begin
                    if(!dma_rdata[0]) state<=ST_CLOSE_BEGIN;
                    else if(recovering_app && (recovery_writer_stopped || cpu_fault_code!=0)) begin
                        recovery_reason[7]<=1;force_discard<=1;state<=ST_CLOSE_HANDLES;
                    end
                    // An odd writer may need another filesystem or assembler
                    // response before it can publish an even snapshot. Drain
                    // that request and resume this pending close after ST_RESP.
                    else if(sys_valid && !is_local(sys_id)) begin
                        latched_id<=sys_id;latched_args<=sys_args;
                        response_jump<=0;state<=ST_EXT;
                    end else begin snapshot_delay<=15;state<=ST_SNAPSHOT_DELAY;end
                end
                ST_SNAPSHOT_DELAY:begin
                    if(snapshot_delay==0) state<=ST_SNAPSHOT_READ;
                    else snapshot_delay<=snapshot_delay-1'b1;
                end
                ST_CLOSE_BEGIN:begin
                    if(foreground_app==1 && os_loaded && !force_discard) state<=ST_CLOSE_EDITOR_HANDLE;
                    else if(foreground_app==3 && os_loaded && !force_discard) state<=ST_CLOSE_MINER_STOP;
                    else state<=ST_CLOSE_HANDLES;
                end
                ST_CLOSE_EDITOR_HANDLE:if(dma_ready) begin close_handle<=dma_rdata;state<=ST_CLOSE_EDITOR_LENGTH;end
                ST_CLOSE_EDITOR_LENGTH:if(dma_ready) begin
                    close_length<=dma_rdata[15:0];close_too_long<=|dma_rdata[31:16];
                    state<=ST_CLOSE_EDITOR_DIRTY;
                end
                ST_CLOSE_EDITOR_DIRTY:if(dma_ready) begin
                    if(dma_rdata==0) state<=ST_CLOSE_HANDLES;
                    else if(close_handle==0 || close_too_long) refuse_close(32'hfffffffa);
                    else begin
                        latched_id<=12'h024;latched_args<=0;
                        latched_args[31:0]<=close_handle;latched_args[63:32]<=EDIT_BUF;latched_args[95:64]<=close_length;
                        state<=ST_CLOSE_SAVE;
                    end
                end
                ST_CLOSE_MINER_STOP:if(dma_ready) begin
                    latched_id<=12'h051;latched_args<=0;latched_args[31:0]<=MINER_RECORD;latched_args[63:32]<=256;state<=ST_CLOSE_SAVE;
                end
                ST_CLOSE_SAVE:if(ext_ready) begin
                    if(ext_ret[63:32]==32'hffffffff) refuse_close(ext_ret[31:0]);
                    else state<=ST_CLOSE_SAVE_DROP;
                end
                ST_CLOSE_DECISION:if(notice_ready && can_ack_input) begin
                    event_ack<=1;event_ack_data<={controller_latched,key_code,event_code};
                    if(event_code==8'h12 || (event_code==8'h01 && key_code==8'h82)) notice_code<=6;
                    else if(event_code==8'h13 || (event_code==8'h01 && key_code==8'h83)) notice_code<=7;
                    else if(event_code==8'h14 || (event_code==8'h01 && key_code==8'h0d)) begin
                        close_discard_confirmed<=notice_code==7;notice_code<=0;state<=ST_CLOSE_DECISION_FINISH;
                    end else if(event_code==8'h15 || universal_event(event_code) ||
                                (event_code==8'h01 && key_code==8'h1b)) begin
                        close_discard_confirmed<=0;notice_code<=0;state<=ST_CLOSE_DECISION_FINISH;
                    end
                end
                ST_CLOSE_DECISION_FINISH:if(!notice_busy && !ext_ready) begin
                    // Both the failed storage handshake and overlay restore
                    // have finished before any cleanup or CPU continuation.
                    if(close_discard_confirmed) begin force_discard<=1;state<=ST_CLOSE_BEGIN;end
                    else begin
                        close_shutdown<=0;shutdown_pending<=0;run_staged<=0;force_discard<=0;
                        if(async_switch) begin async_switch<=0;state<=ST_IDLE;end
                        else state<=ST_RESP;
                    end
                end
                ST_CLOSE_SAVE_DROP:if(!ext_ready) state<=ST_CLOSE_HANDLES;
                ST_CLOSE_HANDLES:if(fs_cleanup_ready) begin clear_slot<=0;free_one<=0;state<=ST_HEAP_NEXT;end
                ST_HEAP_NEXT:begin
                    if(clear_slot>=MAX_ALLOCS) begin workspace_index<=0;state<=ST_WORK_NEXT;end
                    else if(selected_pages!=0) begin
                        clear_base<=selected_base;clear_bytes<=selected_bytes;copy_offset<=0;state<=ST_HEAP_CLEAR;
                    end else clear_slot<=clear_slot+1'b1;
                end
                ST_HEAP_INIT:if(dma_ready) begin
                    if(next_offset>=clear_bytes) begin copy_offset<=0;state<=ST_RESP;end
                    else copy_offset<=next_offset;
                end
                ST_HEAP_CLEAR:if(dma_ready) begin
                    if(next_offset>=clear_bytes) finish_heap_clear();
                    else copy_offset<=next_offset;
                end
                ST_WORK_NEXT:begin
                    if(workspace_index>=8) begin copy_offset<=0;state<=ST_APP_CLEAR_RAM;end
                    else if(workspace_size(workspace_index)!=0) begin
                        clear_base<=workspace_base(workspace_index);clear_bytes<=workspace_size(workspace_index);copy_offset<=0;state<=ST_WORK_CLEAR;
                    end else workspace_index<=workspace_index+1'b1;
                end
                ST_WORK_CLEAR:if(dma_ready) begin
                    if(next_offset>=clear_bytes) begin workspace_index<=workspace_index+1'b1;copy_offset<=0;state<=ST_WORK_NEXT;end
                    else copy_offset<=next_offset;
                end
                ST_APP_CLEAR_RAM:if(dma_ready) begin
                    // Backing includes the cached prefix and direct RAM tail.
                    // Clearing the assembly slot size here would erase
                    // the resident kernel and Editor name/context metadata.
                    if(next_offset>=EXEC_BYTES) begin copy_offset<=0;state<=ST_APP_CLEAR_CACHE;end
                    else copy_offset<=next_offset;
                end
                ST_APP_CLEAR_CACHE:if(dma_ready) begin
                    if(next_offset>=FAST_BYTES) begin
                        copy_offset<=0;app_loaded_bytes<=0;
                        if(close_shutdown) begin os_loaded<=0;state<=ST_SHUTDOWN_DONE;end
                        else if(run_staged) begin
                            // The saved memory-space bit distinguishes flash from
                            // equal numerical RAM offsets during heap cleanup.
                            copy_source_base<=staged_offset;copy_source_flash<=staged_flash;
                            copy_bytes<=staged_bytes;copy_is_kernel<=0;state<=ST_COPY_READ;
                        end else begin
                            copy_source_base<=app_flash(target_app);copy_source_flash<=1;
                            copy_is_kernel<=0;state<=ST_SLOT_LENGTH;
                        end
                    end else copy_offset<=next_offset;
                end
                ST_SLOT_LENGTH:if(dma_ready) begin
                    if(dma_rdata==0 || dma_rdata>APP_SLOT_BYTES-4 || (!copy_is_kernel && dma_rdata>EXEC_BYTES) ||
                       (copy_is_kernel && dma_rdata>`SHAMA_KERNEL_SLOT_BYTES) || dma_rdata[1:0]!=0 ||
                       dma_rdata>(copy_is_kernel?`SHAMA_KERNEL_BINARY_BYTES:app_binary_limit(target_app))) begin
                        response<=64'hfffffffffffffff9;lifecycle_error<=32'hfffffff9;
                        if(os_loaded && !copy_is_kernel && target_app!=0) begin
                            recovering_app<=1;recovery_reason<=3;async_switch<=1;target_app<=0;
                            copy_source_base<=`SHAMA_REFERENCE_DESKTOP_FLASH;copy_offset<=0;state<=ST_SLOT_LENGTH;
                        end else if(async_switch) begin async_switch<=0;state<=ST_IDLE;end else state<=ST_RESP;
                    end else begin copy_bytes<=dma_rdata;copy_source_base<=copy_source_base+`SHAMA_SLOT_DATA_OFFSET;copy_offset<=0;state<=ST_COPY_READ;end
                end
                ST_COPY_READ:if(dma_ready) begin copy_word<=dma_rdata;state<=ST_COPY_RAM_WRITE;end
                ST_COPY_RAM_WRITE:if(dma_ready) begin
                    if(!copy_is_kernel) begin
                        if(copy_offset<FAST_BYTES) state<=ST_COPY_CACHE_WRITE;
                        else advance_app_copy();
                    end
                    else if(next_offset>=copy_bytes) begin
                        kernel_loaded_bytes<=copy_bytes;
                        target_app<=0;run_staged<=0;copy_offset<=0;copy_is_kernel<=0;state<=ST_APP_CLEAR_RAM;
                    end else begin copy_offset<=next_offset;state<=ST_COPY_READ;end
                end
                ST_COPY_CACHE_WRITE:if(dma_ready) begin
                    advance_app_copy();
                end
                ST_RUN_CLEAR:if(dma_ready) begin
                    if(next_offset>=clear_bytes) finish_app_copy();
                    else copy_offset<=next_offset;
                end
                ST_FLUSH_READ:if(dma_ready) begin copy_word<=dma_rdata;state<=ST_FLUSH_WRITE;end
                ST_FLUSH_WRITE:if(dma_ready) begin
                    if(next_offset>=cache_used_bytes) begin response<=cache_used_bytes;state<=ST_RESP;end
                    else begin copy_offset<=next_offset;state<=ST_FLUSH_READ;end
                end
                ST_EXT:if(ext_ready) begin
                    if(ext_ret==64'hfffffffffffffff8 && !recovering_app) begin notice_code<=1;flash_notice_latched<=1;end
                    if(ext_load_app && !async_switch) begin
                        if(valid_app(ext_app_id)) begin_app_replace(ext_app_id);
                        else begin response<=64'hffffffffffffffff;state<=ST_RESP;end
                    end else begin response<=ext_ret;response_jump<=ext_jump_valid && !async_switch;response_pc<=ext_jump_pc;state<=ST_RESP;end
                end
                ST_SHUTDOWN_DONE:begin
                    shutdown_ready<=1;shutdown_pending<=0;
                    if(!async_switch) begin response<=0;state<=ST_RESP;end
                end
                ST_RESP:begin end
                default:state<=ST_IDLE;
            endcase
        end
    end
endmodule
