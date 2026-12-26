`include "shama_boot_params.svh"
`ifndef SHAMA_MINER_HISTORY_ENTRY
`define SHAMA_MINER_HISTORY_ENTRY 13
`endif
`ifndef SHAMA_MINER_STATE_ENTRY
`define SHAMA_MINER_STATE_ENTRY 14
`endif

// Streaming ShamaFS controller. General file changes use extent copy-on-write
// and a metadata redo journal in superblock bytes 64..139. A Miner history save
// instead journals one complete 128-byte record in bytes 88..215, then replays
// it in place. The two journal types share a final, atomic commit marker.
// Mount validates and replays a committed journal, then rebuilds allocation.
// Reset may interrupt between acknowledged DMA words without losing either the
// old or the complete new file. Corrupt metadata fails mount explicitly.
module shama_fs_accel #(
    parameter integer REQUIRE_BOOT_BUNDLE=1
)(
    input logic clk,rst,
    input logic req_valid,
    input logic [11:0] req_id,
    input logic [191:0] req_args,
    input logic [3:0] req_owner,
    output logic req_ready,
    output logic [63:0] req_ret,
    input logic cleanup_valid,
    input logic [3:0] cleanup_owner,
    output logic cleanup_ready,
    output logic dma_valid,dma_we,dma_flash,
    output logic [31:0] dma_addr,dma_wdata,
    output logic [3:0] dma_wstrb,
    input logic dma_ready,
    input logic [31:0] dma_rdata,
    output logic [31:0] flash_used_bytes,
    output logic flash_write_protected,
    output logic mounted
);
    localparam [11:0]
        SYS_BOOT_MOUNT=12'h008, SYS_FILE_CREATE=12'h020,
        SYS_FILE_OPEN=12'h021, SYS_FILE_CLOSE=12'h022,
        SYS_FILE_READ=12'h023, SYS_FILE_WRITE=12'h024,
        SYS_FILE_TRUNCATE=12'h025, SYS_FILE_RENAME=12'h026,
        SYS_FILE_DELETE=12'h027, SYS_FILE_STAT=12'h028,
        SYS_FILE_LIST=12'h029, SYS_FLASH_USAGE=12'h02a,
        SYS_FILE_TRANSFER=12'h02b, SYS_FS_SYNC=12'h02c,
        SYS_MINER_LOG_RESULT=12'h050, SYS_MINER_SAVE_STATE=12'h051,
        SYS_MINER_LOAD_HISTORY=12'h052, SYS_MINER_LOAD_STATE=12'h053;
    localparam integer BLOCK_SIZE=256, BLOCK_COUNT=`SHAMA_FS_BLOCK_COUNT, BITMAP_WORDS=`SHAMA_FS_BITMAP_WORDS;
    // Keep decoded media fields and syscall arguments at their original
    // width. Only validated extents and internal progress use these bounds.
    // Include the end sentinel even for a power-of-two geometry.
    localparam integer BLOCK_BITS=$clog2(BLOCK_COUNT+1),BITMAP_BITS=$clog2(BITMAP_WORDS+1);
    localparam integer BYTE_BITS=$clog2(`SHAMA_FLASH_BYTES+1);
    localparam integer ADDR_BITS=$clog2(((`SHAMA_FLASH_BYTES>`SHAMA_RAM_BYTES)?`SHAMA_FLASH_BYTES:`SHAMA_RAM_BYTES)+1);
    localparam integer WRITE_LIMIT_BLOCKS=`SHAMA_FS_WRITE_LIMIT_BLOCKS;
    localparam integer MAX_FILES=64, NAME_BYTES=43, DATA_START_BLOCK=`SHAMA_FS_DATA_START_BLOCK;
    // A power-of-two backing array gives every synthesized read-mux leaf a
    // defined source. The public on-disk/path limit remains exactly 43 bytes;
    // spare leaves are zeroed and are never accepted by the range checks.
    localparam integer NAME_STORAGE_BYTES=64;
    localparam integer BITMAP_FLASH_OFFSET=256, TABLE_FLASH_OFFSET=`SHAMA_FS_TABLE_FLASH_OFFSET;
    localparam [31:0] JOURNAL_MAGIC=32'h314e524a, JOURNAL_SEED=32'h53464a31;
    localparam [31:0] HISTORY_JOURNAL_MAGIC=32'h324e524a, HISTORY_JOURNAL_SEED=32'h53464a32;
    localparam integer HISTORY_RECORD_BYTES=128, HISTORY_RECORD_COUNT=256;
    localparam integer HISTORY_JOURNAL_DATA=88;
    localparam [63:0] E_HANDLE=64'hffffffffffffffff,
        E_RANGE=64'hfffffffffffffffe, E_FULL=64'hfffffffffffffffd,
        E_EXISTS=64'hfffffffffffffffc, E_IO=64'hfffffffffffffffb,
        E_PATH=64'hfffffffffffffffa, E_BUSY=64'hfffffffffffffff9,
        E_PROTECTED=64'hfffffffffffffff8,
        E_READONLY=64'hfffffffffffffff7;

    typedef enum logic [6:0] {
        ST_IDLE, ST_SUPER, ST_JCHECK, ST_JINDEX_READ, ST_JPAYLOAD_READ,
        ST_JCHECKSUM_READ, ST_RECOVER_WRITE, ST_REBUILD_CLEAR,
        ST_REBUILD_LOAD, ST_REBUILD_CHECK, ST_REBUILD_MARK_READ,
        ST_REBUILD_MARK_WRITE, ST_MOUNT_DONE,
        ST_NAME_READ, ST_SEARCH_LOAD, ST_SEARCH_CHECK, ST_CREATE_PREP,
        ST_ENTRY_LOAD, ST_ENTRY_DISPATCH, ST_ALLOC_READ, ST_ALLOC_SCAN,
        ST_ALLOC_MARK_READ, ST_ALLOC_MARK_WRITE, ST_FREE_READ, ST_FREE_WRITE,
        ST_COPY_READ, ST_COPY_WRITE, ST_LIST_WRITE,
        ST_JINDEX_WRITE, ST_JPAYLOAD_WRITE, ST_JCHECKSUM_WRITE, ST_JCOMMIT,
        ST_ENTRY_FLUSH, ST_JCLEAR, ST_ENTRY_FLUSH_DONE, ST_NS_LOAD, ST_NS_PREP,
        ST_NS_BEGIN, ST_NS_SCAN, ST_NS_CHECK,
        ST_HJ_SLOT_READ, ST_HJ_START_READ, ST_HJ_GENERATION_READ,
        ST_HJ_CHECKSUM_READ, ST_HJ_DATA_READ, ST_HJ_DATA_CHECK,
        ST_HJ_ENTRY_LOAD, ST_HJ_ENTRY_CHECK, ST_HJ_OWNER_LOAD, ST_HJ_OWNER_CHECK, ST_HJ_HEADER_WRITE,
        ST_HJ_COMMIT, ST_HJ_GENERATION_WRITE, ST_HJ_CLEAR,
        ST_DONE, ST_ERROR
    } state_t;
    typedef enum logic [4:0] {
        ACT_NONE,ACT_OPEN,ACT_CREATE,ACT_READ,ACT_WRITE,ACT_TRUNCATE,
        ACT_RENAME,ACT_RENAME_SEARCH,ACT_RENAME_COMMIT,ACT_DELETE,
        ACT_DELETE_COMMIT,ACT_DIR_DELETE_CHECK,ACT_DIR_RENAME_CHECK,
        ACT_RENAME_NAME,ACT_STAT,ACT_LIST,ACT_MINER_LOG,ACT_MINER_SAVE,
        ACT_MINER_LOAD,ACT_MINER_LOAD_STATE
    } action_t;
    state_t state;
    action_t action,after_flush_action;
    logic [31:0] a1,a2,a3;
    logic [3:0] owner;
    logic [63:0] response;
    logic [BLOCK_BITS-1:0] used_blocks;
    logic [BITMAP_BITS-1:0] bitmap_index;
    logic [3:0] super_word;
    logic entry_used,entry_bad_used_flag;
    logic [7:0] entry_type,entry_name_len;
    logic [15:0] entry_flags;
    logic [31:0] entry_size,entry_start,entry_blocks,entry_generation;
    logic [7:0] entry_name [0:NAME_STORAGE_BYTES-1];
    logic [6:0] entry_index,original_index,first_free_index;
    logic [4:0] entry_word;
    logic first_free_valid,parent_found;
    logic [7:0] query_name [0:NAME_BYTES-1];
    logic [7:0] query_len;
    logic [8:0] path_info;
    wire [5:0] parent_len=path_info[8:3];
    wire path_ok=path_info[2:0]==3'b011 && query_len>0 && query_len<=NAME_BYTES;
    logic query_mismatch,parent_mismatch,child_slash;
    logic [31:0] query_ptr;
    logic leading_slash;
    logic [ADDR_BITS-1:0] copy_src,copy_dst;
    logic [BYTE_BITS-1:0] copy_count,copy_index,copy_keep;
    logic [7:0] copy_byte;
    logic copy_src_flash,copy_dst_flash,copy_commit;
    logic [BLOCK_BITS-1:0] old_start,old_blocks,alloc_needed,alloc_run_len,alloc_start,bitmap_offset;
    logic [BYTE_BITS-1:0] new_size;
    logic [BITMAP_BITS-1:0] alloc_word_index;
    logic [4:0] alloc_bit_index;
    logic [31:0] bitmap_word;
    logic [7:0] list_name_index;
    logic [31:0] journal_checksum;
    // 0: ordinary copy, 1: stage history journal, 2: replay committed record.
    logic [1:0] history_copy_phase;
    logic journal_history;
    logic [7:0] history_slot;
    logic [31:0] history_start,history_generation,history_checksum_expected;
    logic recovering;
    logic boot_bundle_seen;
    logic [31:0] copy_read_address;
    logic copy_read_flash,copy_zero;
    logic [7:0] selected_byte;
    // Only one extent is being marked or released at a time. Its address
    // stays fixed across both halves of the read/modify/write transaction.
    wire rebuilding=state==ST_REBUILD_MARK_READ || state==ST_REBUILD_MARK_WRITE;
    wire releasing=state==ST_FREE_READ || state==ST_FREE_WRITE;
    wire [BLOCK_BITS-1:0] bitmap_base=rebuilding ? entry_start[BLOCK_BITS-1:0] :
                                      releasing ? old_start : alloc_start;
    wire [BLOCK_BITS-1:0] absolute_block=bitmap_base+bitmap_offset;
    wire [4:0] bitmap_bit=absolute_block[4:0];
    wire [31:0] bitmap_mask=32'h1<<bitmap_bit;
    logic [63:0] successful_result;
    integer i;

    function automatic logic ram_range(input logic [31:0] ptr,count);
        ram_range=(ptr<=`SHAMA_RAM_BYTES && count<=`SHAMA_RAM_BYTES-ptr);
    endfunction
    function automatic logic valid_entry(input logic live);
        begin
            valid_entry = !entry_bad_used_flag && (!entry_used ||
                (entry_type<=7 && entry_name_len>0 && entry_name_len<=NAME_BYTES &&
                 entry_size<=`SHAMA_FLASH_BYTES &&
                 entry_blocks==((entry_size+255)>>8) &&
                 ((entry_blocks==0 && entry_start==0) ||
                  (entry_blocks!=0 && entry_start>=DATA_START_BLOCK &&
                   entry_start<BLOCK_COUNT && entry_blocks<=BLOCK_COUNT-entry_start)) &&
                 (entry_type!=7 || entry_size==0)));
        end
    endfunction
    function automatic logic is_boot_bundle(input logic live);
        is_boot_bundle=entry_used && entry_name_len==11 &&
            entry_name[0]=="b" && entry_name[1]=="o" && entry_name[2]=="o" &&
            entry_name[3]=="t" && entry_name[4]=="." && entry_name[5]=="b" &&
            entry_name[6]=="u" && entry_name[7]=="n" && entry_name[8]=="d" &&
            entry_name[9]=="l" && entry_name[10]=="e";
    endfunction
    function automatic logic is_miner_history(input logic live);
        is_miner_history=entry_used && entry_type==5 && entry_size==32768 && entry_name_len==17 &&
            entry_name[0]=="m" && entry_name[1]=="i" && entry_name[2]=="n" && entry_name[3]=="e" &&
            entry_name[4]=="r" && entry_name[5]=="-" && entry_name[6]=="h" && entry_name[7]=="i" &&
            entry_name[8]=="s" && entry_name[9]=="t" && entry_name[10]=="o" && entry_name[11]=="r" &&
            entry_name[12]=="y" && entry_name[13]=="." && entry_name[14]=="l" && entry_name[15]=="o" &&
            entry_name[16]=="g";
    endfunction
    function automatic logic is_miner_state(input logic live);
        is_miner_state=entry_used && entry_type==6 && entry_size==256 && entry_name_len==15 &&
            entry_name[0]=="m" && entry_name[1]=="i" && entry_name[2]=="n" && entry_name[3]=="e" &&
            entry_name[4]=="r" && entry_name[5]=="-" && entry_name[6]=="s" && entry_name[7]=="t" &&
            entry_name[8]=="a" && entry_name[9]=="t" && entry_name[10]=="e" && entry_name[11]=="." &&
            entry_name[12]=="c" && entry_name[13]=="f" && entry_name[14]=="g";
    endfunction
    // Validate an input path as its bytes arrive, without adding DMA cycles.
    // Bits 8:3 hold the last slash position, bit 2 remembers any error, and
    // bits 1:0 classify the current component as empty, ".", ".." or legal.
    function automatic [8:0] path_byte(input [8:0] prev,input [5:0] pos,input [7:0] ch);
        begin
            if(ch=="/") path_byte={pos,prev[2] || prev[1:0]!=3,2'd0};
            else path_byte={prev[8:3],prev[2] || ch<32 || ch==8'h5c,
                            (ch=="." && prev[1:0]<2)?prev[1:0]+1'b1:2'd3};
        end
    endfunction
    // Word 5 starts with the length. Ignore padding beyond the declared
    // length, even if the unused bytes contain slashes or control characters.
    function automatic [8:0] path_word(input [8:0] prev,input [3:0] word_index,
                                       input [7:0] len,input [31:0] data);
        logic [8:0] info;
        logic [5:0] pos;
        begin
            info=word_index==5?9'd0:prev;
            for(integer lane=0;lane<4;lane=lane+1) begin
                pos={word_index,lane[1:0]}-6'd21;
                if(pos<NAME_BYTES && pos<((word_index==5)?data[7:0]:len))
                    info=path_byte(info,pos,data[lane*8+:8]);
            end
            path_word=info;
        end
    endfunction

    // Align names to the eleven on-disk words once. The journal and table
    // share one 16:1 word selector, with no variable byte addresses per lane.
    wire [31:0] entry_words [0:15];
    wire [31:0] query_words [0:15];
    assign entry_words[0]={entry_flags,entry_type,7'd0,entry_used};
    assign entry_words[1]=entry_size;
    assign entry_words[2]=entry_start;
    assign entry_words[3]=entry_blocks;
    assign entry_words[4]=entry_generation;
    assign entry_words[5][7:0]=entry_name_len;
    for(genvar w=0;w<5;w=w+1) assign query_words[w]=0;
    assign query_words[5][7:0]=0;
    for(genvar b=0;b<NAME_BYTES;b=b+1) begin : name_wiring
        assign entry_words[(21+b)/4][((21+b)%4)*8+:8]=entry_name[b];
        assign query_words[(21+b)/4][((21+b)%4)*8+:8]=query_name[b];
    end
    wire [31:0] encoded_entry_word=entry_words[entry_word[3:0]];
    wire [31:0] query_word=query_words[entry_word[3:0]];

    // During table scans compare four bytes per acknowledged word. The length
    // byte maps to position 63, outside every possible query and parent.
    wire [3:0] query_diff,parent_diff,slash_match;
    for(genvar lane=0;lane<4;lane=lane+1) begin : name_comparison
        wire [5:0] pos={entry_word[3:0],lane[1:0]}-6'd21;
        wire different=dma_rdata[lane*8+:8]!=query_word[lane*8+:8];
        assign query_diff[lane]=(pos<query_len) && different;
        assign parent_diff[lane]=(pos<parent_len) && different;
        assign slash_match[lane]=(pos==query_len) && dma_rdata[lane*8+:8]=="/";
    end
    wire names_equal=entry_used && entry_name_len==query_len && !query_mismatch;
    wire is_parent=entry_used && entry_type==7 && entry_name_len==parent_len && !parent_mismatch;
    // A full rebuild validates the live extents and the used flag of every
    // slot. The following namespace pass needs just the header and name.
    // Searches reset first_free_index, so its storage is free during mount.
    wire [6:0] namespace_last=first_free_index;
    wire empty_header=entry_word==0 && !dma_rdata[0];
    wire [7:0] name_length_in=entry_word==5 ? dma_rdata[7:0] : entry_name_len;
    // Name byte zero is record byte 21. A validated 43-byte name ends at
    // byte 63. Use the incoming length when the name fits in word five.
    wire [5:0] name_last_byte=6'd20+name_length_in[5:0];
    wire end_of_name=entry_word==15 || (entry_word>=5 && entry_word[3:0]==name_last_byte[5:2]);
    wire wrong_length=entry_word==5 && name_length_in!=query_len &&
                      (entry_type!=7 || name_length_in!=parent_len);
    wire is_child=entry_used && entry_name_len>query_len && query_len<NAME_BYTES &&
                  !query_mismatch && child_slash;

    // Grants use the latched owner. A close/transfer operates only on a
    // live request in IDLE. Cleanup takes priority over requests there.
    wire accepting=state==ST_IDLE && req_valid && !cleanup_valid;
    wire handle_allowed;
    logic search_valid;
    always_comb search_valid=valid_entry(1'b1);
    wire open_grant=state==ST_SEARCH_CHECK && search_valid && names_equal && action==ACT_OPEN;
    wire flush_done=state==ST_ENTRY_FLUSH_DONE;
    shama_fs_handles handles(
        .clk,.rst,.mount(accepting && req_id==SYS_BOOT_MOUNT),
        .cleanup(state==ST_IDLE && cleanup_valid),.cleanup_owner,
        .handle(req_args[31:0]),.req_owner,.recipient(req_args[63:32]),
        .release_request(accepting && mounted && (req_id==SYS_FILE_CLOSE || req_id==SYS_FILE_TRANSFER)),
        .transfer(req_id==SYS_FILE_TRANSFER),.allowed(handle_allowed),
        .entry_index(entry_index[5:0]),.owner,
        .grant(open_grant || (flush_done && after_flush_action==ACT_CREATE)),
        .remove_file(flush_done && after_flush_action==ACT_DELETE));

    task automatic decode_entry_word(input [4:0] idx,input logic [31:0] v);
        begin
            case(idx)
                0:begin entry_used<=v[0];entry_bad_used_flag<=|v[7:1];entry_type<=v[15:8];entry_flags<=v[31:16];end
                1:entry_size<=v;
                2:entry_start<=v;
                3:entry_blocks<=v;
                4:entry_generation<=v;
                5:entry_name_len<=v[7:0];
                default:begin end
            endcase
            for(integer k=0;k<NAME_BYTES;k=k+1)
                if(idx==(21+k)/4) entry_name[k]<=v[((21+k)%4)*8+:8];
        end
    endtask
    task automatic clear_entry;
        begin
            entry_used<=0;entry_bad_used_flag<=0;entry_type<=0;entry_flags<=0;entry_size<=0;
            entry_start<=0;entry_blocks<=0;entry_generation<=0;entry_name_len<=0;
            for(integer k=0;k<NAME_STORAGE_BYTES;k=k+1) entry_name[k]<=0;
        end
    endtask
    task automatic begin_load(input logic [6:0] idx,input action_t next_action);
        begin entry_index<=idx;entry_word<=0;action<=next_action;state<=ST_ENTRY_LOAD;end
    endtask
    task automatic begin_journal(input action_t next_action);
        begin
            after_flush_action<=next_action;entry_word<=0;
            journal_checksum<=JOURNAL_SEED ^ entry_index;
            recovering<=0;state<=ST_JINDEX_WRITE;
        end
    endtask
    task automatic replay_history_record;
        begin
            copy_src<=HISTORY_JOURNAL_DATA;
            copy_dst<=history_start*BLOCK_SIZE+{17'd0,history_slot,7'd0};
            copy_count<=HISTORY_RECORD_BYTES;copy_keep<=HISTORY_RECORD_BYTES;
            copy_index<=0;copy_src_flash<=1;copy_dst_flash<=1;
            copy_commit<=0;history_copy_phase<=2;
            state<=ST_COPY_READ;
        end
    endtask
    task automatic start_search;
        begin
            entry_index<=0;entry_word<=0;first_free_valid<=0;
            first_free_index<=0;parent_found<=parent_len==0;state<=ST_SEARCH_LOAD;
        end
    endtask
    task automatic begin_name(input logic [31:0] ptr,input action_t next_action);
        begin
            query_ptr<=ptr;query_len<=0;leading_slash<=0;path_info<=0;action<=next_action;
            for(integer k=0;k<NAME_BYTES;k=k+1) query_name[k]<=0;
            state<=ST_NAME_READ;
        end
    endtask
    task automatic start_allocation(input logic [31:0] bytes_to_write);
        begin
            old_start<=entry_start;old_blocks<=entry_blocks;
            new_size<=bytes_to_write;alloc_needed<=(bytes_to_write+255)>>8;
            alloc_word_index<=DATA_START_BLOCK>>5;alloc_bit_index<=DATA_START_BLOCK&31;
            alloc_run_len<=0;alloc_start<=0;bitmap_offset<=0;
            // Check the entire temporary COW reservation before any bitmap,
            // payload or journal write. Existing transactions may complete;
            // explicit deletion/zero-truncate remains a recovery path.
            if((used_blocks>=WRITE_LIMIT_BLOCKS ||
                ((bytes_to_write+255)>>8)>WRITE_LIMIT_BLOCKS-used_blocks) &&
               !(action==ACT_TRUNCATE && bytes_to_write==0)) begin
                response<=E_PROTECTED;state<=ST_ERROR;
            end else if(bytes_to_write==0) begin
                entry_size<=0;entry_start<=0;entry_blocks<=0;
                entry_generation<=entry_generation+1'b1;
                begin_journal(action);
            end else state<=ST_ALLOC_READ;
        end
    endtask
    task automatic next_rebuild_entry;
        begin
            if(entry_index==MAX_FILES-1) begin entry_index<=0;original_index<=0;entry_word<=0;state<=ST_NS_LOAD;end
            else begin entry_index<=entry_index+1'b1;entry_word<=0;state<=ST_REBUILD_LOAD;end
        end
    endtask

    always_comb begin
        req_ready=(state==ST_DONE || state==ST_ERROR);
        req_ret=response;
        cleanup_ready=(state==ST_IDLE);
        flash_used_bytes=used_blocks<<8;
        flash_write_protected=mounted && used_blocks>=WRITE_LIMIT_BLOCKS;
        dma_valid=0;dma_we=0;dma_flash=0;dma_addr=0;dma_wdata=0;dma_wstrb=4'b1111;
        selected_byte=0;
        copy_read_address=copy_src+copy_index;
        copy_read_flash=copy_src_flash;
        copy_zero=copy_index>=copy_keep;
        successful_result=0;
        case(after_flush_action)
            ACT_WRITE:successful_result={32'd0,entry_size};
            ACT_MINER_SAVE,ACT_MINER_LOG:successful_result={32'd0,a2};
            default:successful_result=0;
        endcase
        case(state)
            ST_SUPER:begin dma_valid=1;dma_flash=1;dma_addr={26'd0,super_word,2'b00};end
            ST_JCHECK:begin dma_valid=1;dma_flash=1;dma_addr=64;end
            ST_JINDEX_READ:begin dma_valid=1;dma_flash=1;dma_addr=68;end
            ST_JPAYLOAD_READ:begin dma_valid=1;dma_flash=1;dma_addr=72+(entry_word<<2);end
            ST_JCHECKSUM_READ:begin dma_valid=1;dma_flash=1;dma_addr=136;end
            ST_REBUILD_CLEAR:begin
                dma_valid=1;dma_we=1;dma_flash=1;dma_addr=BITMAP_FLASH_OFFSET+(bitmap_index<<2);
                // Reserve exactly the current geometry's metadata blocks.
                // Mark unused tail bits unavailable without counting them as
                // capacity. A partial bitmap word must not count tail bits.
                dma_wdata=0;
                for(integer b=0;b<32;b=b+1)
                    if(bitmap_index*32+b<DATA_START_BLOCK || bitmap_index*32+b>=BLOCK_COUNT) dma_wdata[b]=1;
            end
            ST_REBUILD_LOAD,ST_SEARCH_LOAD,ST_ENTRY_LOAD,ST_NS_LOAD,ST_NS_SCAN,ST_HJ_ENTRY_LOAD,ST_HJ_OWNER_LOAD:begin
                dma_valid=1;dma_flash=1;dma_addr=TABLE_FLASH_OFFSET+(entry_index<<6)+(entry_word<<2);
            end
            ST_REBUILD_MARK_READ,ST_REBUILD_MARK_WRITE,ST_ALLOC_MARK_READ,ST_ALLOC_MARK_WRITE,
            ST_FREE_READ,ST_FREE_WRITE:begin
                dma_valid=1;dma_flash=1;dma_addr=BITMAP_FLASH_OFFSET+((absolute_block>>5)<<2);
                if(state==ST_REBUILD_MARK_WRITE || state==ST_ALLOC_MARK_WRITE) begin
                    dma_we=1;dma_wdata=bitmap_word | bitmap_mask;
                end else if(state==ST_FREE_WRITE) begin
                    dma_we=1;dma_wdata=bitmap_word & ~bitmap_mask;
                end
            end
            ST_NAME_READ:begin
                // A stripped leading slash advances query_ptr beyond the
                // original 44-byte range check. Validate the final terminator
                // byte as well before it can alias address zero in RAM.
                dma_addr=query_ptr+query_len;dma_valid=ram_range(dma_addr,1);
                selected_byte=dma_rdata >> ((dma_addr&3)*8);
            end
            ST_ALLOC_READ:begin dma_valid=1;dma_flash=1;dma_addr=BITMAP_FLASH_OFFSET+(alloc_word_index<<2);end
            ST_COPY_READ:begin
                dma_valid=!copy_zero;dma_flash=copy_read_flash;dma_addr=copy_read_address;
                selected_byte=dma_rdata >> ((dma_addr&3)*8);
            end
            ST_COPY_WRITE:begin
                dma_valid=1;dma_we=1;dma_flash=copy_dst_flash;dma_addr=copy_dst+copy_index;
                dma_wstrb=4'b0001 << dma_addr[1:0];dma_wdata={24'd0,copy_byte} << (dma_addr[1:0]*8);
            end
            ST_LIST_WRITE:begin
                dma_valid=1;dma_we=1;dma_addr=a2+list_name_index;
                dma_wstrb=4'b0001 << dma_addr[1:0];
                dma_wdata=(list_name_index<entry_name_len)?{24'd0,entry_name[list_name_index]} << (dma_addr[1:0]*8):0;
            end
            ST_JINDEX_WRITE:begin dma_valid=1;dma_we=1;dma_flash=1;dma_addr=68;dma_wdata=entry_index;end
            ST_JPAYLOAD_WRITE:begin
                dma_valid=1;dma_we=1;dma_flash=1;dma_addr=72+(entry_word<<2);dma_wdata=encoded_entry_word;
            end
            ST_JCHECKSUM_WRITE:begin dma_valid=1;dma_we=1;dma_flash=1;dma_addr=136;dma_wdata=journal_checksum;end
            ST_JCOMMIT:begin dma_valid=1;dma_we=1;dma_flash=1;dma_addr=64;dma_wdata=JOURNAL_MAGIC;end
            ST_ENTRY_FLUSH,ST_RECOVER_WRITE:begin
                dma_valid=1;dma_we=1;dma_flash=1;
                dma_addr=TABLE_FLASH_OFFSET+(entry_index<<6)+(entry_word<<2);dma_wdata=encoded_entry_word;
            end
            ST_JCLEAR:begin dma_valid=1;dma_we=1;dma_flash=1;dma_addr=64;dma_wdata=0;end
            ST_HJ_SLOT_READ:begin dma_valid=1;dma_flash=1;dma_addr=72;end
            ST_HJ_START_READ:begin dma_valid=1;dma_flash=1;dma_addr=76;end
            ST_HJ_GENERATION_READ:begin dma_valid=1;dma_flash=1;dma_addr=80;end
            ST_HJ_CHECKSUM_READ:begin dma_valid=1;dma_flash=1;dma_addr=84;end
            ST_HJ_DATA_READ:begin dma_valid=1;dma_flash=1;dma_addr=HISTORY_JOURNAL_DATA+(entry_word<<2);end
            ST_HJ_HEADER_WRITE:begin
                dma_valid=1;dma_we=1;dma_flash=1;dma_addr=68+(entry_word<<2);
                case(entry_word)
                    0:dma_wdata=entry_index;
                    1:dma_wdata={24'd0,history_slot};
                    2:dma_wdata=history_start;
                    3:dma_wdata=history_generation;
                    default:dma_wdata=journal_checksum;
                endcase
            end
            ST_HJ_COMMIT:begin dma_valid=1;dma_we=1;dma_flash=1;dma_addr=64;dma_wdata=HISTORY_JOURNAL_MAGIC;end
            ST_HJ_GENERATION_WRITE:begin
                dma_valid=1;dma_we=1;dma_flash=1;
                dma_addr=TABLE_FLASH_OFFSET+(entry_index<<6)+16;
                dma_wdata=history_generation+1'b1;
            end
            ST_HJ_CLEAR:begin dma_valid=1;dma_we=1;dma_flash=1;dma_addr=64;dma_wdata=0;end
            default:begin end
        endcase
    end

    always_ff @(posedge clk) begin
        if(rst) begin
            state<=ST_IDLE;action<=ACT_NONE;after_flush_action<=ACT_NONE;
            mounted<=0;response<=0;owner<=0;a1<=0;a2<=0;a3<=0;
            used_blocks<=0;bitmap_index<=0;super_word<=0;
            entry_index<=0;original_index<=0;entry_word<=0;
            first_free_index<=0;first_free_valid<=0;parent_found<=0;
            query_len<=0;query_ptr<=0;leading_slash<=0;path_info<=0;
            query_mismatch<=0;parent_mismatch<=0;child_slash<=0;
            copy_src<=0;copy_dst<=0;copy_count<=0;copy_index<=0;copy_byte<=0;
            copy_src_flash<=0;copy_dst_flash<=0;copy_commit<=0;
            copy_keep<=0;
            old_start<=0;old_blocks<=0;new_size<=0;
            alloc_needed<=0;alloc_word_index<=0;alloc_bit_index<=0;
            alloc_run_len<=0;alloc_start<=0;bitmap_offset<=0;
            bitmap_word<=0;list_name_index<=0;
            journal_checksum<=0;recovering<=0;boot_bundle_seen<=0;
            history_copy_phase<=0;journal_history<=0;history_slot<=0;
            history_start<=0;history_generation<=0;history_checksum_expected<=0;
            clear_entry();
            for(i=0;i<NAME_BYTES;i=i+1) query_name[i]<=0;
        end else begin
            if((state==ST_DONE || state==ST_ERROR) && !req_valid) state<=ST_IDLE;
            if(dma_ready) begin
                case(state)
                    ST_JPAYLOAD_READ,ST_HJ_ENTRY_LOAD,ST_HJ_OWNER_LOAD,ST_REBUILD_LOAD,
                    ST_NS_LOAD,ST_NS_SCAN,ST_SEARCH_LOAD,ST_ENTRY_LOAD:
                        decode_entry_word(entry_word,dma_rdata);
                    default:begin end
                endcase
                if(state==ST_NS_LOAD && entry_word>=5)
                    path_info<=path_word(path_info,entry_word[3:0],entry_name_len,dma_rdata);
                if((state==ST_SEARCH_LOAD || state==ST_NS_SCAN) && entry_word>=5) begin
                    query_mismatch<=(entry_word!=5 && query_mismatch) || (|query_diff);
                    parent_mismatch<=(entry_word!=5 && parent_mismatch) || (|parent_diff);
                    child_slash<=(entry_word!=5 && child_slash) || (|slash_match);
                end
            end
            case(state)
                ST_IDLE:begin
                    if(accepting) begin
                        a1<=req_args[31:0];a2<=req_args[63:32];a3<=req_args[95:64];
                        owner<=req_owner;response<=0;copy_commit<=0;
                        history_copy_phase<=0;journal_history<=0;recovering<=0;
                        if(req_id==SYS_BOOT_MOUNT) begin
                            mounted<=0;super_word<=0;boot_bundle_seen<=0;state<=ST_SUPER;
                        end else if(!mounted) begin response<=E_IO;state<=ST_ERROR;end
                        else case(req_id)
                            SYS_FLASH_USAGE:begin response<={`SHAMA_FLASH_BYTES,flash_used_bytes};state<=ST_DONE;end
                            SYS_FS_SYNC:state<=ST_DONE;
                            SYS_FILE_CLOSE,SYS_FILE_TRANSFER:begin
                                if(!handle_allowed) begin response<=E_HANDLE;state<=ST_ERROR;end
                                else state<=ST_DONE;
                            end
                            SYS_FILE_CREATE,SYS_FILE_OPEN:begin
                                if(!ram_range(req_args[31:0],44) || (req_id==SYS_FILE_CREATE && req_args[63:32]>7)) begin response<=E_RANGE;state<=ST_ERROR;end
                                else if(req_id==SYS_FILE_CREATE) begin_name(req_args[31:0],ACT_CREATE);
                                else begin_name(req_args[31:0],ACT_OPEN);
                            end
                            SYS_FILE_READ,SYS_FILE_WRITE,SYS_FILE_TRUNCATE,SYS_FILE_RENAME,SYS_FILE_DELETE,SYS_FILE_STAT:begin
                                if(!handle_allowed) begin response<=E_HANDLE;state<=ST_ERROR;end
                                else begin
                                    original_index<=req_args[6:0]-1'b1;entry_index<=req_args[6:0]-1'b1;entry_word<=0;
                                    case(req_id)
                                        SYS_FILE_READ:action<=ACT_READ;
                                        SYS_FILE_WRITE:action<=ACT_WRITE;
                                        SYS_FILE_TRUNCATE:action<=ACT_TRUNCATE;
                                        SYS_FILE_RENAME:action<=ACT_RENAME;
                                        SYS_FILE_DELETE:action<=ACT_DELETE;
                                        default:action<=ACT_STAT;
                                    endcase
                                    state<=ST_ENTRY_LOAD;
                                end
                            end
                            SYS_FILE_LIST:begin
                                if(req_args[31:0]>=MAX_FILES) state<=ST_DONE;
                                else if(!ram_range(req_args[63:32],44)) begin response<=E_RANGE;state<=ST_ERROR;end
                                else begin_load(req_args[6:0],ACT_LIST);
                            end
                            SYS_MINER_LOG_RESULT:begin_load(`SHAMA_MINER_HISTORY_ENTRY,ACT_MINER_LOG);
                            SYS_MINER_SAVE_STATE:begin_load(`SHAMA_MINER_STATE_ENTRY,ACT_MINER_SAVE);
                            SYS_MINER_LOAD_HISTORY:begin_load(`SHAMA_MINER_HISTORY_ENTRY,ACT_MINER_LOAD);
                            SYS_MINER_LOAD_STATE:begin_load(`SHAMA_MINER_STATE_ENTRY,ACT_MINER_LOAD_STATE);
                            default:begin response<=E_HANDLE;state<=ST_ERROR;end
                        endcase
                    end
                end
                ST_SUPER:if(dma_ready) begin
                    if((super_word==0 && dma_rdata!=32'h4d414853) ||
                       (super_word==1 && dma_rdata!=32'h31534641) ||
                       (super_word==2 && dma_rdata!=1) ||
                       (super_word==3 && dma_rdata!=256) ||
                       (super_word==4 && dma_rdata!=BLOCK_COUNT) ||
                       (super_word==5 && dma_rdata!=1) ||
                       (super_word==6 && dma_rdata!=TABLE_FLASH_OFFSET/BLOCK_SIZE) ||
                       (super_word==7 && dma_rdata!=DATA_START_BLOCK)) begin response<=E_IO;state<=ST_ERROR;end
                    else if(super_word==9) state<=ST_JCHECK;
                    else super_word<=super_word+1'b1;
                end
                ST_JCHECK:if(dma_ready) begin
                    if(dma_rdata==0) begin bitmap_index<=0;used_blocks<=DATA_START_BLOCK;state<=ST_REBUILD_CLEAR;end
                    else if(dma_rdata==JOURNAL_MAGIC) begin journal_history<=0;state<=ST_JINDEX_READ;end
                    else if(dma_rdata==HISTORY_JOURNAL_MAGIC) begin journal_history<=1;recovering<=1;state<=ST_JINDEX_READ;end
                    else begin response<=E_IO;state<=ST_ERROR;end
                end
                ST_JINDEX_READ:if(dma_ready) begin
                    if(dma_rdata>=MAX_FILES) begin response<=E_IO;state<=ST_ERROR;end
                    else begin
                        entry_index<=dma_rdata[6:0];entry_word<=0;
                        journal_checksum<=(journal_history?HISTORY_JOURNAL_SEED:JOURNAL_SEED)^dma_rdata;
                        if(journal_history) state<=ST_HJ_SLOT_READ;
                        else state<=ST_JPAYLOAD_READ;
                    end
                end
                ST_JPAYLOAD_READ:if(dma_ready) begin
                    journal_checksum<=journal_checksum^dma_rdata;
                    if(entry_word==15) state<=ST_JCHECKSUM_READ;
                    else entry_word<=entry_word+1'b1;
                end
                ST_JCHECKSUM_READ:if(dma_ready) begin
                    if(journal_checksum!=dma_rdata || !valid_entry(1'b1)) begin response<=E_IO;state<=ST_ERROR;end
                    else begin entry_word<=0;recovering<=1;state<=ST_RECOVER_WRITE;end
                end
                ST_RECOVER_WRITE:if(dma_ready) begin
                    if(entry_word==15) state<=ST_JCLEAR;
                    else entry_word<=entry_word+1'b1;
                end
                ST_HJ_SLOT_READ:if(dma_ready) begin
                    if(dma_rdata>=HISTORY_RECORD_COUNT) begin response<=E_IO;state<=ST_ERROR;end
                    else begin history_slot<=dma_rdata[7:0];journal_checksum<=journal_checksum^dma_rdata;state<=ST_HJ_START_READ;end
                end
                ST_HJ_START_READ:if(dma_ready) begin
                    if(dma_rdata<DATA_START_BLOCK || dma_rdata>=BLOCK_COUNT ||
                       128>BLOCK_COUNT-dma_rdata) begin response<=E_IO;state<=ST_ERROR;end
                    else begin history_start<=dma_rdata;journal_checksum<=journal_checksum^dma_rdata;state<=ST_HJ_GENERATION_READ;end
                end
                ST_HJ_GENERATION_READ:if(dma_ready) begin
                    history_generation<=dma_rdata;journal_checksum<=journal_checksum^dma_rdata;state<=ST_HJ_CHECKSUM_READ;
                end
                ST_HJ_CHECKSUM_READ:if(dma_ready) begin
                    history_checksum_expected<=dma_rdata;entry_word<=0;state<=ST_HJ_DATA_READ;
                end
                ST_HJ_DATA_READ:if(dma_ready) begin
                    journal_checksum<=journal_checksum^dma_rdata;
                    if(entry_word==31) state<=ST_HJ_DATA_CHECK;
                    else entry_word<=entry_word+1'b1;
                end
                ST_HJ_DATA_CHECK:begin
                    if(journal_checksum!=history_checksum_expected) begin response<=E_IO;state<=ST_ERROR;end
                    else begin entry_word<=0;state<=ST_HJ_ENTRY_LOAD;end
                end
                ST_HJ_ENTRY_LOAD:if(dma_ready) begin
                    if(entry_word==15) state<=ST_HJ_ENTRY_CHECK;
                    else entry_word<=entry_word+1'b1;
                end
                ST_HJ_ENTRY_CHECK:begin
                    // A replay after its generation write is still the same
                    // committed transaction. Reject a stale/wrong-file journal
                    // before issuing any target write.
                    if(!valid_entry(1'b1) || !is_miner_history(1'b1) ||
                       entry_index!=`SHAMA_MINER_HISTORY_ENTRY || entry_start!=history_start ||
                       (entry_generation!=history_generation &&
                        entry_generation!=(history_generation+1'b1))) begin response<=E_IO;state<=ST_ERROR;end
                    else begin
                        original_index<=entry_index;entry_index<=0;entry_word<=0;state<=ST_HJ_OWNER_LOAD;
                    end
                end
                ST_HJ_OWNER_LOAD:if(dma_ready) begin
                    if(entry_word==15) state<=ST_HJ_OWNER_CHECK;
                    else entry_word<=entry_word+1'b1;
                end
                ST_HJ_OWNER_CHECK:begin
                    // Validate target ownership without changing the bitmap or
                    // any file data. A corrupt overlapping file must not have
                    // its bytes overwritten before the later full mount fails.
                    if(!valid_entry(1'b1) ||
                       (entry_used && entry_index!=original_index && entry_blocks!=0 &&
                        entry_start<history_start+128 && history_start<entry_start+entry_blocks)) begin
                        response<=E_IO;state<=ST_ERROR;
                    end else if(entry_index==MAX_FILES-1) begin
                        entry_index<=original_index;replay_history_record();
                    end else begin entry_index<=entry_index+1'b1;entry_word<=0;state<=ST_HJ_OWNER_LOAD;end
                end
                ST_REBUILD_CLEAR:if(dma_ready) begin
                    if(bitmap_index==BITMAP_WORDS-1) begin
                        entry_index<=0;entry_word<=0;first_free_index<=0;state<=ST_REBUILD_LOAD;
                    end
                    else bitmap_index<=bitmap_index+1'b1;
                end
                ST_REBUILD_LOAD:if(dma_ready) begin
                    if(entry_word==15 || empty_header) state<=ST_REBUILD_CHECK;
                    else entry_word<=entry_word+1'b1;
                end
                ST_REBUILD_CHECK:begin
                    if(entry_used) first_free_index<=entry_index;
                    if(!valid_entry(1'b1)) begin response<=E_IO;state<=ST_ERROR;end
                    else if(REQUIRE_BOOT_BUNDLE && is_boot_bundle(1'b1) &&
                            (entry_type!=4 || entry_start*BLOCK_SIZE!=`SHAMA_BUNDLE_FLASH_OFFSET ||
                             entry_size!=`SHAMA_BUNDLE_BYTES)) begin response<=E_IO;state<=ST_ERROR;end
                    else if(entry_used && entry_blocks!=0) begin bitmap_offset<=0;state<=ST_REBUILD_MARK_READ;end
                    else next_rebuild_entry();
                    if(is_boot_bundle(1'b1)) boot_bundle_seen<=1;
                end
                ST_REBUILD_MARK_READ:if(dma_ready) begin
                    if(dma_rdata[bitmap_bit]) begin response<=E_IO;state<=ST_ERROR;end
                    else begin bitmap_word<=dma_rdata;state<=ST_REBUILD_MARK_WRITE;end
                end
                ST_REBUILD_MARK_WRITE:if(dma_ready) begin
                    used_blocks<=used_blocks+1'b1;
                    if(bitmap_offset+1>=entry_blocks) next_rebuild_entry();
                    else begin bitmap_offset<=bitmap_offset+1'b1;state<=ST_REBUILD_MARK_READ;end
                end
                ST_NS_LOAD:if(dma_ready) begin
                    if(end_of_name || empty_header) state<=ST_NS_PREP;
                    else if(entry_word==0) entry_word<=5;
                    else entry_word<=entry_word+1'b1;
                end
                ST_NS_PREP:begin
                    if(!entry_used) begin
                        if(original_index==namespace_last) state<=ST_MOUNT_DONE;
                        else begin original_index<=original_index+1'b1;entry_index<=original_index+1'b1;entry_word<=0;state<=ST_NS_LOAD;end
                    end else begin
                        query_len<=entry_name_len;
                        for(i=0;i<NAME_BYTES;i=i+1) query_name[i]<=entry_name[i];
                        state<=ST_NS_BEGIN;
                    end
                end
                ST_NS_BEGIN:begin
                    if(!path_ok) begin response<=E_PATH;state<=ST_ERROR;end
                    else begin parent_found<=parent_len==0;entry_index<=0;entry_word<=0;state<=ST_NS_SCAN;end
                end
                ST_NS_SCAN:if(dma_ready) begin
                    if(end_of_name || empty_header || wrong_length) state<=ST_NS_CHECK;
                    else if(entry_word==0) entry_word<=5;
                    else entry_word<=entry_word+1'b1;
                end
                ST_NS_CHECK:begin
                    if(names_equal && entry_index!=original_index) begin response<=E_EXISTS;state<=ST_ERROR;end
                    else begin
                        if(is_parent) parent_found<=1;
                        if(entry_index==namespace_last) begin
                            if(!(parent_found || is_parent)) begin response<=E_PATH;state<=ST_ERROR;end
                            else if(original_index==namespace_last) state<=ST_MOUNT_DONE;
                            else begin original_index<=original_index+1'b1;entry_index<=original_index+1'b1;entry_word<=0;state<=ST_NS_LOAD;end
                        end else begin entry_index<=entry_index+1'b1;entry_word<=0;state<=ST_NS_SCAN;end
                    end
                end
                ST_MOUNT_DONE:begin
                    if(REQUIRE_BOOT_BUNDLE && !boot_bundle_seen) begin response<=E_IO;state<=ST_ERROR;end
                    else begin mounted<=1;response<=used_blocks<<8;state<=ST_DONE;end
                end
                ST_NAME_READ:begin
                    if(!ram_range(query_ptr+query_len,1)) begin response<=E_RANGE;state<=ST_ERROR;end
                    else if(dma_ready) begin
                    if(selected_byte==0) begin
                        if(!path_ok) begin response<=E_PATH;state<=ST_ERROR;end
                        else start_search();
                    end else if(query_len==0 && selected_byte=="/" && !leading_slash) begin
                        leading_slash<=1;query_ptr<=query_ptr+1'b1;
                    end else if(query_len>=NAME_BYTES || selected_byte<32) begin response<=E_PATH;state<=ST_ERROR;end
                    else begin
                        path_info<=path_byte(path_info,query_len[5:0],selected_byte);
                        query_name[query_len]<=selected_byte;query_len<=query_len+1'b1;
                    end
                    end
                end
                ST_SEARCH_LOAD:if(dma_ready) begin
                    if(entry_word==15 || empty_header) begin entry_word<=0;state<=ST_SEARCH_CHECK;end
                    else entry_word<=entry_word+1'b1;
                end
                ST_SEARCH_CHECK:begin
                    if(!search_valid) begin response<=E_IO;state<=ST_ERROR;end
                    else if(action==ACT_DIR_DELETE_CHECK || action==ACT_DIR_RENAME_CHECK) begin
                        if(is_child) begin response<=E_BUSY;state<=ST_ERROR;end
                        else if(entry_index==MAX_FILES-1) begin
                            if(action==ACT_DIR_DELETE_CHECK) begin_load(original_index,ACT_DELETE_COMMIT);
                            else begin_load(original_index,ACT_RENAME_NAME);
                        end
                        else begin entry_index<=entry_index+1'b1;entry_word<=0;state<=ST_SEARCH_LOAD;end
                    end else begin
                        if(!entry_used && !first_free_valid) begin first_free_valid<=1;first_free_index<=entry_index;end
                        if(is_parent) parent_found<=1;
                        if(names_equal && action==ACT_OPEN) begin
                            response<=entry_index+1'b1;state<=ST_DONE;
                        end else if(names_equal && (action!=ACT_RENAME_SEARCH || entry_index!=original_index)) begin
                            response<=E_EXISTS;state<=ST_ERROR;
                        end else if(entry_index==MAX_FILES-1) begin
                            if(!(parent_found || is_parent)) begin response<=E_PATH;state<=ST_ERROR;end
                            else if(action==ACT_CREATE && (first_free_valid || !entry_used)) begin
                                entry_index<=first_free_valid?first_free_index:entry_index;state<=ST_CREATE_PREP;
                            end else if(action==ACT_RENAME_SEARCH) begin_load(original_index,ACT_RENAME_COMMIT);
                            else begin response<=action==ACT_CREATE?E_FULL:E_HANDLE;state<=ST_ERROR;end
                        end else begin entry_index<=entry_index+1'b1;entry_word<=0;state<=ST_SEARCH_LOAD;end
                    end
                end
                ST_CREATE_PREP:begin
                    if(used_blocks>=WRITE_LIMIT_BLOCKS) begin response<=E_PROTECTED;state<=ST_ERROR;end
                    else begin
                    clear_entry();entry_used<=1;entry_type<=a2[7:0];entry_generation<=1;entry_name_len<=query_len;
                    for(i=0;i<NAME_BYTES;i=i+1) entry_name[i]<=query_name[i];
                    begin_journal(ACT_CREATE);
                    end
                end
                ST_ENTRY_LOAD:if(dma_ready) begin
                    if(entry_word==15 || empty_header) begin entry_word<=0;state<=ST_ENTRY_DISPATCH;end
                    else entry_word<=entry_word+1'b1;
                end
                ST_ENTRY_DISPATCH:begin
                    if(!valid_entry(1'b1)) begin response<=E_IO;state<=ST_ERROR;end
                    else if(!entry_used && action==ACT_LIST) begin response<=0;state<=ST_DONE;end
                    else if(!entry_used) begin response<=E_HANDLE;state<=ST_ERROR;end
                    else if(is_boot_bundle(1'b1) &&
                            (action==ACT_WRITE || action==ACT_TRUNCATE || action==ACT_RENAME ||
                             action==ACT_DELETE || action==ACT_MINER_SAVE || action==ACT_MINER_LOG)) begin
                        response<=E_READONLY;state<=ST_ERROR;
                    end
                    else if(action==ACT_RENAME && used_blocks>=WRITE_LIMIT_BLOCKS) begin
                        response<=E_PROTECTED;state<=ST_ERROR;
                    end
                    else case(action)
                        ACT_READ:begin
                            // FILE_READ is the original three-argument ABI.
                            // r4 is ordinary caller scratch, never an offset.
                            if(entry_type==7 || !ram_range(a2,a3)) begin response<=E_RANGE;state<=ST_ERROR;end
                            else begin
                                copy_src<=entry_start*BLOCK_SIZE;copy_dst<=a2;
                                copy_count<=(a3<entry_size)?a3:entry_size;
                                copy_keep<=(a3<entry_size)?a3:entry_size;
                                copy_index<=0;copy_src_flash<=1;copy_dst_flash<=0;copy_commit<=0;
                                if(a3==0 || entry_size==0) begin response<=0;state<=ST_DONE;end
                                else state<=ST_COPY_READ;
                            end
                        end
                        ACT_WRITE:begin
                            if(entry_type==7 || !ram_range(a2,a3) || a3>`SHAMA_FLASH_BYTES) begin response<=E_RANGE;state<=ST_ERROR;end
                            else start_allocation(a3);
                        end
                        ACT_TRUNCATE:begin
                            if(entry_type==7 || a2>`SHAMA_FLASH_BYTES) begin response<=E_RANGE;state<=ST_ERROR;end
                            else start_allocation(a2);
                        end
                        ACT_RENAME,ACT_DELETE:begin
                            if(entry_type==7) begin
                                query_len<=entry_name_len;
                                for(i=0;i<NAME_BYTES;i=i+1) query_name[i]<=entry_name[i];
                                if(action==ACT_DELETE) action<=ACT_DIR_DELETE_CHECK;
                                else action<=ACT_DIR_RENAME_CHECK;
                                entry_index<=0;entry_word<=0;state<=ST_SEARCH_LOAD;
                            end else if(action==ACT_RENAME) begin
                                if(!ram_range(a2,44)) begin response<=E_RANGE;state<=ST_ERROR;end
                                else begin_name(a2,ACT_RENAME_SEARCH);
                            end else begin
                                old_start<=entry_start;old_blocks<=entry_blocks;clear_entry();begin_journal(ACT_DELETE);
                            end
                        end
                        ACT_RENAME_NAME:begin
                            if(!ram_range(a2,44)) begin response<=E_RANGE;state<=ST_ERROR;end
                            else begin_name(a2,ACT_RENAME_SEARCH);
                        end
                        ACT_RENAME_COMMIT:begin
                            entry_name_len<=query_len;entry_generation<=entry_generation+1'b1;
                            for(i=0;i<NAME_BYTES;i=i+1) entry_name[i]<=query_name[i];
                            begin_journal(ACT_RENAME);
                        end
                        ACT_DELETE_COMMIT:begin old_start<=entry_start;old_blocks<=entry_blocks;clear_entry();begin_journal(ACT_DELETE);end
                        ACT_STAT:begin response<={entry_size,entry_start[15:0],entry_name_len,entry_type};state<=ST_DONE;end
                        ACT_LIST:begin list_name_index<=0;state<=ST_LIST_WRITE;end
                        ACT_MINER_SAVE:begin
                            if(!is_miner_state(1'b1)) begin response<=E_IO;state<=ST_ERROR;end
                            else if(a2>256 || !ram_range(a1,a2)) begin response<=E_RANGE;state<=ST_ERROR;end
                            else start_allocation(256);
                        end
                        ACT_MINER_LOG:begin
                            if(!is_miner_history(1'b1)) begin response<=E_IO;state<=ST_ERROR;end
                            else if(a3>=256 || a2>128 || !ram_range(a1,a2)) begin response<=E_RANGE;state<=ST_ERROR;end
                            else if(used_blocks>=WRITE_LIMIT_BLOCKS) begin response<=E_PROTECTED;state<=ST_ERROR;end
                            else begin
                                // The whole history extent remains allocated.
                                // Stage one complete record in reserved metadata
                                // before committing, so no 32 KiB COW is needed.
                                history_slot<=a3[7:0];history_start<=entry_start;
                                history_generation<=entry_generation;
                                journal_checksum<=HISTORY_JOURNAL_SEED^entry_index^a3^entry_start^entry_generation;
                                copy_src<=a1;copy_dst<=HISTORY_JOURNAL_DATA;
                                copy_count<=HISTORY_RECORD_BYTES;copy_keep<=a2;copy_index<=0;
                                copy_src_flash<=0;copy_dst_flash<=1;copy_commit<=0;
                                history_copy_phase<=1;recovering<=0;state<=ST_COPY_READ;
                            end
                        end
                        ACT_MINER_LOAD:begin
                            if(!is_miner_history(1'b1)) begin response<=E_IO;state<=ST_ERROR;end
                            else if(a1>=256 || a3>128 || !ram_range(a2,a3)) begin response<=E_RANGE;state<=ST_ERROR;end
                            else begin
                                copy_src<=entry_start*BLOCK_SIZE+(a1<<7);copy_dst<=a2;copy_count<=a3;copy_keep<=a3;
                                copy_index<=0;copy_src_flash<=1;copy_dst_flash<=0;copy_commit<=0;
                                if(a3==0) state<=ST_DONE;else state<=ST_COPY_READ;
                            end
                        end
                        ACT_MINER_LOAD_STATE:begin
                            if(!is_miner_state(1'b1)) begin response<=E_IO;state<=ST_ERROR;end
                            else if(a2>256 || !ram_range(a1,a2)) begin response<=E_RANGE;state<=ST_ERROR;end
                            else begin
                                copy_src<=entry_start*BLOCK_SIZE;copy_dst<=a1;copy_count<=a2;copy_keep<=a2;
                                copy_index<=0;copy_src_flash<=1;copy_dst_flash<=0;copy_commit<=0;
                                if(a2==0) state<=ST_DONE;else state<=ST_COPY_READ;
                            end
                        end
                        default:begin response<=E_HANDLE;state<=ST_ERROR;end
                    endcase
                end
                ST_ALLOC_READ:if(dma_ready) begin bitmap_word<=dma_rdata;state<=ST_ALLOC_SCAN;end
                ST_ALLOC_SCAN:begin : scan_alloc
                    logic [BITMAP_BITS+4:0] candidate;
                    candidate={alloc_word_index,alloc_bit_index};
                    if(candidate>=BLOCK_COUNT) begin response<=E_FULL;state<=ST_ERROR;end
                    else if(candidate>=DATA_START_BLOCK && !bitmap_word[alloc_bit_index] && alloc_run_len+1>=alloc_needed) begin
                        if(alloc_run_len==0) alloc_start<=candidate;
                        bitmap_offset<=0;state<=ST_ALLOC_MARK_READ;
                    end else begin
                        if(candidate<DATA_START_BLOCK || bitmap_word[alloc_bit_index]) alloc_run_len<=0;
                        else begin if(alloc_run_len==0) alloc_start<=candidate;alloc_run_len<=alloc_run_len+1'b1;end
                        if(alloc_bit_index==31) begin alloc_bit_index<=0;alloc_word_index<=alloc_word_index+1'b1;state<=ST_ALLOC_READ;end
                        else alloc_bit_index<=alloc_bit_index+1'b1;
                    end
                end
                ST_ALLOC_MARK_READ:if(dma_ready) begin
                    bitmap_word<=dma_rdata;state<=ST_ALLOC_MARK_WRITE;
                end
                ST_ALLOC_MARK_WRITE:if(dma_ready) begin
                    used_blocks<=used_blocks+1'b1;
                    if(bitmap_offset+1>=alloc_needed) begin
                        entry_start<=alloc_start;entry_blocks<=alloc_needed;entry_size<=new_size;entry_generation<=entry_generation+1'b1;
                        copy_dst<=alloc_start*BLOCK_SIZE;copy_count<=new_size;copy_index<=0;copy_dst_flash<=1;copy_commit<=1;
                        if(action==ACT_TRUNCATE) begin
                            // entry_size still holds the old length on this edge.
                            copy_src<=old_start*BLOCK_SIZE;copy_src_flash<=1;copy_keep<=entry_size<new_size?entry_size:new_size;
                        end else begin
                            copy_src<=action==ACT_MINER_SAVE?a1:a2;copy_src_flash<=0;
                            copy_keep<=action==ACT_MINER_SAVE?a2:new_size;
                        end
                        state<=ST_COPY_READ;
                    end else begin bitmap_offset<=bitmap_offset+1'b1;state<=ST_ALLOC_MARK_READ;end
                end
                ST_COPY_READ:if(copy_zero || dma_ready) begin copy_byte<=copy_zero?8'd0:selected_byte;state<=ST_COPY_WRITE;end
                ST_COPY_WRITE:if(dma_ready) begin
                    if(history_copy_phase==1)
                        journal_checksum<=journal_checksum^({24'd0,copy_byte}<<(copy_index[1:0]*8));
                    if(copy_index+1>=copy_count) begin
                        if(history_copy_phase==1) begin entry_word<=0;state<=ST_HJ_HEADER_WRITE;end
                        else if(history_copy_phase==2) state<=ST_HJ_GENERATION_WRITE;
                        else if(copy_commit) begin_journal(action);
                        else begin response<=copy_count;state<=ST_DONE;end
                    end else begin copy_index<=copy_index+1'b1;state<=ST_COPY_READ;end
                end
                ST_FREE_READ:if(dma_ready) begin
                    bitmap_word<=dma_rdata;state<=ST_FREE_WRITE;
                end
                ST_FREE_WRITE:if(dma_ready) begin
                    if(bitmap_word[bitmap_bit]) used_blocks<=used_blocks-1'b1;
                    if(bitmap_offset+1>=old_blocks) begin response<=successful_result;state<=ST_DONE;end
                    else begin bitmap_offset<=bitmap_offset+1'b1;state<=ST_FREE_READ;end
                end
                ST_LIST_WRITE:if(dma_ready) begin
                    if(list_name_index>=entry_name_len) begin response<={entry_size,entry_start[15:0],entry_name_len,entry_type};state<=ST_DONE;end
                    else list_name_index<=list_name_index+1'b1;
                end
                ST_JINDEX_WRITE:if(dma_ready) begin entry_word<=0;state<=ST_JPAYLOAD_WRITE;end
                ST_JPAYLOAD_WRITE:if(dma_ready) begin
                    journal_checksum<=journal_checksum^encoded_entry_word;
                    if(entry_word==15) state<=ST_JCHECKSUM_WRITE;
                    else entry_word<=entry_word+1'b1;
                end
                ST_JCHECKSUM_WRITE:if(dma_ready) state<=ST_JCOMMIT;
                ST_JCOMMIT:if(dma_ready) begin entry_word<=0;state<=ST_ENTRY_FLUSH;end
                ST_ENTRY_FLUSH:if(dma_ready) begin
                    if(entry_word==15) state<=ST_JCLEAR;
                    else entry_word<=entry_word+1'b1;
                end
                ST_JCLEAR:if(dma_ready) begin
                    if(recovering) begin recovering<=0;bitmap_index<=0;used_blocks<=DATA_START_BLOCK;state<=ST_REBUILD_CLEAR;end
                    else state<=ST_ENTRY_FLUSH_DONE;
                end
                ST_HJ_HEADER_WRITE:if(dma_ready) begin
                    if(entry_word==4) state<=ST_HJ_COMMIT;
                    else entry_word<=entry_word+1'b1;
                end
                ST_HJ_COMMIT:if(dma_ready) replay_history_record();
                ST_HJ_GENERATION_WRITE:if(dma_ready) state<=ST_HJ_CLEAR;
                ST_HJ_CLEAR:if(dma_ready) begin
                    history_copy_phase<=0;
                    if(recovering) begin recovering<=0;bitmap_index<=0;used_blocks<=DATA_START_BLOCK;state<=ST_REBUILD_CLEAR;end
                    else begin response<={32'd0,a2};state<=ST_DONE;end
                end
                ST_ENTRY_FLUSH_DONE:begin
                    case(after_flush_action)
                        ACT_CREATE:begin response<=entry_index+1'b1;state<=ST_DONE;end
                        ACT_RENAME:begin response<=0;state<=ST_DONE;end
                        default:begin
                            if(old_blocks==0) begin response<=successful_result;state<=ST_DONE;end
                            else begin bitmap_offset<=0;state<=ST_FREE_READ;end
                        end
                    endcase
                end
                ST_DONE,ST_ERROR:begin end
                default:state<=ST_IDLE;
            endcase
        end
    end
endmodule


// The two independent decoders select rows (files) and columns (owners).
// Every selected cell takes its new owner bit on the same edge. A transfer
// back to the same owner sets that bit, just like a close followed by open.
module shama_fs_handles(
    input wire clk,rst,mount,cleanup,
    input wire [3:0] cleanup_owner,req_owner,owner,
    input wire [31:0] handle,recipient,
    input wire release_request,transfer,grant,remove_file,
    input wire [5:0] entry_index,
    output wire allowed
);
    logic [15:0] owners [0:63];
    wire [5:0] slot=handle[5:0]-1'b1;
    wire [15:0] requesting=16'h1<<req_owner;
    wire [63:0] owned;
    for(genvar row=0;row<64;row=row+1)
        assign owned[row]=|(owners[row] & requesting);
    assign allowed=handle!=0 && handle<=64 && owned[slot] && (!transfer || recipient<16);

    // Only reset/cleanup/mount broadcast. An ordinary request changes at
    // most one row. Unselected owners and unselected rows keep their state.
    wire broadcast=rst || cleanup || mount;
    wire relinquish=release_request && allowed;
    wire [5:0] target=relinquish ? slot : entry_index;
    wire [15:0] added=relinquish ? (transfer ? (16'h1<<recipient[3:0]) : 0) :
                              grant ? (16'h1<<owner) : 0;
    wire [15:0] new_bits=broadcast ? 16'b0 : added;
    wire [15:0] changed=rst ? 16'hffff : cleanup ? (16'h1<<cleanup_owner) :
                        mount ? 16'hffff : relinquish ? requesting | added :
                        grant ? added : remove_file ? 16'hffff : 0;
    always_ff @(posedge clk) begin
        if(broadcast || relinquish || grant || remove_file)
            for(integer row=0;row<64;row=row+1)
                if(broadcast || target==row)
                    for(integer col=0;col<16;col=col+1)
                        if(changed[col]) owners[row][col]<=new_bits[col];
    end
endmodule
