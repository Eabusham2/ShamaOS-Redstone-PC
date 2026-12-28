`include "shama_boot_params.svh"
`ifdef SHAMA_PRIVATE_ASM_TABLE
`include "shama_native_cells.svh"
`endif

module shama_asm_accel(
    input  logic         clk,
    input  logic         rst,

    input  logic         req_valid,
    input  logic [191:0] req_args,
    output logic         req_ready,
    output logic [63:0]  req_ret,

    output logic         dma_valid,
    output logic         dma_we,
    output logic         dma_flash,
    output logic [31:0]  dma_addr,
    output logic [31:0]  dma_wdata,
    output logic [3:0]   dma_wstrb,
    input  logic         dma_ready,
    input  logic [31:0]  dma_rdata
`ifdef SHAMA_PRIVATE_ASM_TABLE
    ,output logic [7:0]  table_row_address
    ,output logic [63:0] table_write_data
    ,output wire         table_write_commit
    ,input  wire [63:0]  table_selected_word
`endif
);
    localparam integer MAX_SOURCE=65536;
    // Read-only mapped flash is also a source for the ordinary two-pass scanner.
    // The destination stays in RAM. Normalize valid flash pointers for the DMA bus.
    localparam [31:0] FLASH_BASE=32'h01000000;
    wire request_flash=req_args[31:24]==FLASH_BASE[31:24];
    wire [31:0] request_src=request_flash?{8'd0,req_args[23:0]}:req_args[31:0];
    wire [31:0] source_limit=request_flash?`SHAMA_FLASH_BYTES:`SHAMA_RAM_BYTES;
    logic source_flash;
    // Each instruction before a label consumed at least one source byte
    // plus a line terminator, and produced at most two words. The largest
    // possible label PC therefore fits even with a full MAX_SOURCE input.
    localparam integer PC_BITS=$clog2(MAX_SOURCE+1);
    // The retired private table has two fixed 128-entry banks. Match the
    // CPU assembler's shared budget in the standalone parallel reference.
`ifdef SHAMA_PRIVATE_ASM_TABLE
    localparam integer MAX_SYMBOLS=128;
`else
    localparam integer MAX_SYMBOLS=256;
`endif
    localparam integer MAX_LINE_TOKENS=8;
    localparam integer MAX_TOKEN_CHARS=48;
    // Five prefix bytes plus the last character cover registers and
    // six-character escaped literals. Hashes and numbers keep streaming
    // through the full 48-character limit.
    localparam integer TOKEN_STORAGE_CHARS=5;

    localparam [3:0]
        FMT_NONE=0,FMT_R=1,FMT_RR=2,FMT_RRR=3,FMT_RRRR=4,
        FMT_RI32=5,FMT_J32=6,FMT_BR32=7,FMT_MEM=8,FMT_SYS=9,FMT_RSYS=10,FMT_BRCOND=11,
        FMT_RI20=12,FMT_J24=13,FMT_BR20=14,FMT_BRSCOND=15;

    localparam [31:0] HASH_DEFINE=32'h3b4f3492;
    localparam [31:0] FNV_OFFSET=32'h811c9dc5;
    localparam [31:0] FNV_PRIME=32'h01000193;

    typedef enum logic [3:0] {
        ST_IDLE,
        ST_SCAN,
        ST_READ,
        ST_SKIP_COMMENT,
        ST_SLASH,
        ST_FINALIZE,
        ST_PROCESS_LINE,
        ST_LINE_DONE,
        ST_WRITE0,
        ST_WRITE1,
        ST_DONE,
        ST_ERROR
`ifdef SHAMA_PRIVATE_ASM_TABLE
        ,ST_TABLE_SETUP, ST_TABLE_WRITE, ST_TABLE_HOLD
`endif
    } state_t;

    state_t state;

    logic [31:0] src_ptr,src_len,dst_ptr,dst_capacity;
    logic [31:0] scan_pos;
    logic [31:0] out_bytes;
    logic [PC_BITS-1:0] pc_words;
    logic [31:0] error_code,error_line;
    logic pass_two;
    logic [31:0] line_no;
    logic end_after_line;

    // Only the current token and current source line are buffered.  The old
    // implementation synthesized the complete 4 KiB source plus 1,024-token
    // database into state.  Streaming keeps the exact two-pass semantics while
    // making the physical assembler a controller rather than a RAM-shaped
    // forest of gates.
    logic token_active;
    logic [5:0] token_length;
    logic [31:0] hash_work;
    logic [7:0] token_chars [0:TOKEN_STORAGE_CHARS-1];
    logic [7:0] token_quote,token_last_char;
    logic token_quote_closed,token_escape;
    logic [1:0] after_token; // 0=scan, 1=line, 2=comment

    // The optional label shifts the mnemonic and operands by one token.
    // Store only the fields that survive until line processing.
    logic [3:0] line_token_count;
    logic line_has_label,line_is_define;
    logic [31:0] label_name,first_argument;
    logic label_reserved,definition_reserved;
    logic [18:0] dec;
    logic [3:0] r1,r2,r3,r4;
    logic valid_r1,valid_r2,valid_r3,valid_r4;
    logic [31:0] operand_value;
    logic operand_exists,operand_is_label;
    wire [3:0] slots_used=line_token_count-{3'd0,line_has_label};
    wire [3:0] arg_count=slots_used-1'b1;

    logic [$clog2(MAX_SYMBOLS):0] label_count,def_count;

    logic [31:0] emit0;
    wire emit_two=(dec[5:4]==2);

    integer i;
    logic args_valid;
    logic [7:0] selected_byte;

    function automatic [7:0] up(input [7:0] c);
        if(c>="a" && c<="z") up=c-8'd32;
        else up=c;
    endfunction

    function automatic logic is_space(input [7:0] c);
        is_space=(c==" " || c==8'h09 || c==8'h0d || c==",");
    endfunction

    function automatic [4:0] hex_digit(input [7:0] c);
        if(c>="0" && c<="9") hex_digit=c-"0";
        else if(up(c)>="A" && up(c)<="F") hex_digit=up(c)-"A"+10;
        else hex_digit=31;
    endfunction

    function automatic logic is_digit(input [7:0] c);
        is_digit=(c>="0" && c<="9");
    endfunction

    logic current_token_is_reg;
    logic [3:0] current_token_reg;
    logic current_token_is_number;
    logic current_token_bad;
    logic [31:0] current_token_number;
    integer parse_k;
    logic [8:0] parse_value;

    // A single numeric accumulator runs alongside the existing byte scanner.
    // Prefixes/signs consume the same source reads as before: numeric tokens
    // do not add finalize cycles or instantiate 48 cascaded arithmetic units.
    logic number_candidate,number_negative,number_invalid,number_has_digit;
    logic number_allow_prefix,number_after_sign;
    logic [1:0] number_base; // 0=decimal, 1=hexadecimal, 2=binary
    logic [31:0] number_value;
    logic [4:0] number_digit;
    logic number_bad_digit;
    logic [35:0] number_step;

    // Finalizing a token restores FNV_OFFSET, so the first byte uses the
    // same multiply as every later byte, including quoted characters.
    wire [31:0] hash_next=(hash_work ^ up(selected_byte))*FNV_PRIME;

    always_comb begin
        number_digit=hex_digit(selected_byte);
        number_bad_digit=(number_digit==31) ||
                         (number_base==0 && number_digit>=10) ||
                         (number_base==2 && number_digit>=2);
        case(number_base)
            1:number_step={number_value,number_digit[3:0]};
            2:number_step={3'd0,number_value,number_digit[0]};
            default:number_step=({4'd0,number_value}<<3)+({4'd0,number_value}<<1)+number_digit;
        endcase
    end

    // Keep live token parsing in combinational logic. Yosys 0.33 does not
    // accept functions that reach into unpacked token-character memories.
    always_comb begin
        current_token_is_reg=0;
        current_token_reg=0;
        if(up(token_chars[0])=="R") begin
            if(token_length==2 && is_digit(token_chars[1])) begin
                current_token_is_reg=1;
                current_token_reg=token_chars[1][3:0];
            end else if(token_length==3 && is_digit(token_chars[2])) begin
                if(token_chars[1]=="0") begin
                    current_token_is_reg=1;
                    current_token_reg=token_chars[2][3:0];
                end else if(token_chars[1]=="1" && token_chars[2]<="5") begin
                    current_token_is_reg=1;
                    current_token_reg=4'd10+token_chars[2][3:0];
                end
            end
        end

        current_token_is_number=0;
        current_token_bad=0;
        current_token_number=0;
        parse_k=0;
        parse_value=0;

        if(token_chars[0]==8'h27 || token_chars[0]==8'h22) begin
            if(token_length==3 && token_chars[2]==token_chars[0]) begin
                current_token_is_number=1;
                current_token_number={24'd0,token_chars[1]};
            end else if(token_length==4 && token_chars[1]==8'h5c &&
                        token_chars[3]==token_chars[0]) begin
                current_token_is_number=1;
                case(token_chars[2])
                    "n":current_token_number=10;
                    "r":current_token_number=13;
                    "t":current_token_number=9;
                    "0":current_token_number=0;
                    8'h27:current_token_number=39;
                    8'h22:current_token_number=34;
                    8'h5c:current_token_number=92;
                    default:begin
                        if(token_chars[2]>="1" && token_chars[2]<="7")
                            current_token_number=token_chars[2]-"0";
                        else begin current_token_is_number=0;current_token_bad=1;end
                    end
                endcase
            end else if(token_length==6 && token_chars[1]==8'h5c &&
                        token_chars[2]=="x" && token_last_char==token_chars[0] &&
                        hex_digit(token_chars[3])<16 && hex_digit(token_chars[4])<16) begin
                current_token_is_number=1;
                current_token_number=(hex_digit(token_chars[3])<<4)|hex_digit(token_chars[4]);
            end else if(token_length>=4 && token_length<=6 && token_chars[1]==8'h5c &&
                        token_last_char==token_chars[0]) begin
                current_token_is_number=1;
                parse_value=0;
                for(parse_k=2;parse_k<5;parse_k=parse_k+1) begin
                    if(parse_k<token_length-1) begin
                        if(token_chars[parse_k]<"0" || token_chars[parse_k]>"7") current_token_bad=1;
                        parse_value={parse_value[5:0],token_chars[parse_k][2:0]};
                    end
                end
                if(parse_value>255) current_token_bad=1;
                current_token_number={24'd0,parse_value[7:0]};
                if(current_token_bad) current_token_is_number=0;
            end else current_token_bad=1;
        end else if(number_candidate) begin
            current_token_bad=number_invalid || !number_has_digit ||
                              (number_negative && number_value>32'h80000000);
            current_token_is_number=!current_token_bad;
            current_token_number=number_negative ? (~number_value+1'b1) : number_value;
        end
    end

    function automatic [31:0] syscall_value(input [31:0] h);
        begin
            case(h)
                32'h1a25d85b: syscall_value=32'h00000001; // SYS_EXIT
                32'h641043a8: syscall_value=32'h00000002; // SYS_YIELD
                32'hf794ae3a: syscall_value=32'h00000003; // SYS_GET_EVENT
                32'h2a41aac7: syscall_value=32'h00000004; // SYS_GET_TIME
                32'hff50555e: syscall_value=32'h00000005; // SYS_GET_COUNTER
                32'h29e47bec: syscall_value=32'h00000006; // SYS_APP_LAUNCH
                32'hb0b016b5: syscall_value=32'h00000007; // SYS_APP_EXIT_FOREGROUND
                32'h5b39b9e5: syscall_value=32'h00000008; // SYS_BOOT_MOUNT
                32'h7feb842b: syscall_value=32'h00000009; // SYS_BOOT_LOAD_OS
                32'hb93159d1: syscall_value=32'h0000000a; // SYS_APP_EVENT
                32'h675886b0: syscall_value=32'h00000010; // SYS_ALLOC
                32'hb6c23fd1: syscall_value=32'h00000011; // SYS_FREE
                32'hdb0fe20d: syscall_value=32'h00000012; // SYS_RAM_USAGE
                32'h824631a7: syscall_value=32'h00000013; // SYS_CACHE_USAGE
                32'hfe2d959e: syscall_value=32'h00000014; // SYS_CACHE_FLUSH_APP
                32'h6c88129b: syscall_value=32'h00000015; // SYS_EDITOR_RESIZE
                32'h44901835: syscall_value=32'h00000016; // SYS_PEEK_WORD
                32'h5cb0cf86: syscall_value=32'h00000017; // SYS_MONITOR_SAMPLE
                32'h9e153869: syscall_value=32'h00000018; // SYS_NEXT_PROGRAM
                32'h7db48f24: syscall_value=32'h0000004f; // SYS_GPU_BATCH
                32'h6655e96a: syscall_value=32'h00000020; // SYS_FILE_CREATE
                32'h3c6dcb0e: syscall_value=32'h00000021; // SYS_FILE_OPEN
                32'h665b689a: syscall_value=32'h00000022; // SYS_FILE_CLOSE
                32'h3f885ec6: syscall_value=32'h00000023; // SYS_FILE_READ
                32'hff319d29: syscall_value=32'h00000024; // SYS_FILE_WRITE
                32'h78ec08d4: syscall_value=32'h00000025; // SYS_FILE_TRUNCATE
                32'h12a4ca48: syscall_value=32'h00000026; // SYS_FILE_RENAME
                32'h93c8dc59: syscall_value=32'h00000027; // SYS_FILE_DELETE
                32'h373912a4: syscall_value=32'h00000028; // SYS_FILE_STAT
                32'h91b7091a: syscall_value=32'h00000029; // SYS_FILE_LIST
                32'h8871dcab: syscall_value=32'h0000002a; // SYS_FLASH_USAGE
                32'h747b8b55: syscall_value=32'h00000030; // SYS_GET_KEY
                32'h8b87a5ce: syscall_value=32'h00000031; // SYS_GET_CONTROLLER
                32'h35ddd32c: syscall_value=32'h00000040; // SYS_GPU_SUBMIT
                32'hb7983119: syscall_value=32'h00000041; // SYS_DRAW_TEXT
                32'ha1423ec0: syscall_value=32'h00000042; // SYS_DRAW_RECT
                32'h3315a628: syscall_value=32'h00000043; // SYS_MESSAGE_BOX
                32'ha6aa9e7d: syscall_value=32'h00000044; // SYS_GPU_FENCE
                32'h7b469ded: syscall_value=32'h00000045; // SYS_UI_REDRAW
                32'h0cbaf039: syscall_value=32'h00000046; // SYS_UI_STATUSBAR
                32'h36bb730d: syscall_value=32'h00000047; // SYS_UI_FILE_LIST
                32'h24158d1d: syscall_value=32'h00000048; // SYS_UI_EDITOR_VIEW
                32'h571c9393: syscall_value=32'h00000049; // SYS_UI_MINER_VIEW
                32'h9c291c7c: syscall_value=32'h0000004a; // SYS_UI_MONITOR_VIEW
                32'hfa43f96a: syscall_value=32'h0000004b; // SYS_UI_TERMINAL_VIEW
                32'hdf51ec26: syscall_value=32'h0000004c; // SYS_UI_PAINT_VIEW
                32'hdfb1ad49: syscall_value=32'h0000004d; // SYS_UI_SETTINGS_VIEW
                32'hf2a12d1a: syscall_value=32'h0000004e; // SYS_UI_CALCULATOR_VIEW
                32'h7f3612cd: syscall_value=32'h00000050; // SYS_MINER_LOG_RESULT
                32'h967ebac4: syscall_value=32'h00000051; // SYS_MINER_SAVE_STATE
                32'h55e4c614: syscall_value=32'h00000052; // SYS_MINER_LOAD_HISTORY
                32'h17e68ca3: syscall_value=32'h00000060; // SYS_ASSEMBLE
                32'h8dad8fff: syscall_value=32'h00000061; // SYS_RUN_BUFFER
                32'h77a5afe5: syscall_value=32'h0000002b; // SYS_FILE_TRANSFER
                32'h9e825ba9: syscall_value=32'h00000053; // SYS_MINER_LOAD_STATE
                32'hfbea79a8: syscall_value=32'h0000000b; // SYS_LIFECYCLE_STATUS
                32'h9c3047f1: syscall_value=32'h0000000c; // SYS_SHUTDOWN
                32'h8a60b826: syscall_value=32'h0000002c; // SYS_FS_SYNC
                32'h3a80395c: syscall_value=32'h00000032; // SYS_INPUT_STATUS
                default: syscall_value=32'hffffffff;
            endcase
        end
    endfunction


    function automatic [18:0] decode_info(input [31:0] h);
        begin
            case(h)
                32'ha7ee415e: decode_info={1'b1,8'h00,4'd0,2'd1,4'd0}; // NOP
                32'h73a4c96f: decode_info={1'b1,8'h01,4'd0,2'd1,4'd0}; // HLT
                32'h5653dd99: decode_info={1'b1,8'h02,4'd2,2'd1,4'd0}; // MOV
                32'hdc47cc9c: decode_info={1'b1,8'h03,4'd5,2'd2,4'd0}; // LDI
                32'h986c3269: decode_info={1'b1,8'h04,4'd5,2'd2,4'd0}; // LUI
                32'h7d7558d4: decode_info={1'b1,8'h10,4'd3,2'd1,4'd0}; // ADD
                32'h7c755741: decode_info={1'b1,8'h11,4'd3,2'd1,4'd0}; // ADC
                32'h1f285035: decode_info={1'b1,8'h12,4'd3,2'd1,4'd0}; // SUB
                32'h35f01bd9: decode_info={1'b1,8'h13,4'd3,2'd1,4'd0}; // SBC
                32'h703c01a1: decode_info={1'b1,8'h14,4'd3,2'd1,4'd0}; // MUL
                32'h6a19bf68: decode_info={1'b1,8'h15,4'd3,2'd1,4'd0}; // DIV
                32'h6453f3a3: decode_info={1'b1,8'h16,4'd3,2'd1,4'd0}; // MOD
                32'hbad4c761: decode_info={1'b1,8'h17,4'd2,2'd1,4'd0}; // NEG
                32'hebc3b367: decode_info={1'b1,8'h18,4'd1,2'd1,4'd0}; // INC
                32'h470efaf3: decode_info={1'b1,8'h19,4'd1,2'd1,4'd0}; // DEC
                32'h91666dc6: decode_info={1'b1,8'h20,4'd3,2'd1,4'd0}; // AND
                32'h7ce4aa04: decode_info={1'b1,8'h21,4'd3,2'd1,4'd0}; // OR
                32'h4f46575e: decode_info={1'b1,8'h22,4'd3,2'd1,4'd0}; // XOR
                32'ha5ee3e38: decode_info={1'b1,8'h23,4'd3,2'd1,4'd0}; // NOR
                32'h81bd12ba: decode_info={1'b1,8'h24,4'd3,2'd1,4'd0}; // NAND
                32'h4376183a: decode_info={1'b1,8'h25,4'd3,2'd1,4'd0}; // XNOR
                32'habee47aa: decode_info={1'b1,8'h26,4'd2,2'd1,4'd0}; // NOT
                32'h230802d6: decode_info={1'b1,8'h27,4'd3,2'd1,4'd0}; // SHL
                32'h1d07f964: decode_info={1'b1,8'h28,4'd3,2'd1,4'd0}; // SHR
                32'h16f6a6d1: decode_info={1'b1,8'h29,4'd3,2'd1,4'd0}; // SAR
                32'h6fe81066: decode_info={1'b1,8'h2a,4'd3,2'd1,4'd0}; // ROL
                32'h89e83954: decode_info={1'b1,8'h2b,4'd3,2'd1,4'd0}; // ROR
                32'h8d6cf347: decode_info={1'b1,8'h30,4'd2,2'd1,4'd0}; // CMP
                32'hb2d739e5: decode_info={1'b1,8'h31,4'd2,2'd1,4'd0}; // TEST
                32'h48850ae0: decode_info={1'b1,8'h40,4'd6,2'd2,4'd0}; // JMP
                32'h2edd7375: decode_info={1'b1,8'h41,4'd11,2'd2,4'd0}; // BR
                32'hb14354e9: decode_info={1'b1,8'h42,4'd6,2'd2,4'd0}; // CALL
                32'h73ce7ecc: decode_info={1'b1,8'h43,4'd0,2'd1,4'd0}; // RET
                32'h33a4171d: decode_info={1'b1,8'h44,4'd1,2'd1,4'd0}; // PUSH
                32'h95e87c30: decode_info={1'b1,8'h45,4'd1,2'd1,4'd0}; // POP
                32'he747dded: decode_info={1'b1,8'h50,4'd8,2'd1,4'd0}; // LDB
                32'hdd47ce2f: decode_info={1'b1,8'h51,4'd8,2'd1,4'd0}; // LDH
                32'hd247bcde: decode_info={1'b1,8'h52,4'd8,2'd1,4'd0}; // LDW
                32'hf525cf80: decode_info={1'b1,8'h53,4'd8,2'd1,4'd0}; // STB
                32'hff25df3e: decode_info={1'b1,8'h54,4'd8,2'd1,4'd0}; // STH
                32'h0a25f08f: decode_info={1'b1,8'h55,4'd8,2'd1,4'd0}; // STW
                32'hc04561f1: decode_info={1'b1,8'h56,4'd8,2'd1,4'd0}; // LEA
                32'h46331af6: decode_info={1'b1,8'h60,4'd9,2'd1,4'd0}; // SYS
                32'h2ef25f43: decode_info={1'b1,8'h61,4'd0,2'd1,4'd0}; // IRET
                32'h9f365476: decode_info={1'b1,8'h62,4'd0,2'd1,4'd0}; // FENCE
                32'hf79e7d64: decode_info={1'b1,8'h63,4'd0,2'd1,4'd0}; // CFLUSH
                32'h6208173a: decode_info={1'b1,8'h64,4'd1,2'd1,4'd0}; // RDTIME
                32'he373b69d: decode_info={1'b1,8'h65,4'd10,2'd1,4'd0}; // RDPMC
                32'h7eda1fce: decode_info={1'b1,8'h70,4'd4,2'd1,4'd0}; // CH
                32'h2a59a883: decode_info={1'b1,8'h71,4'd4,2'd1,4'd0}; // MAJ
                32'h3ea827f6: decode_info={1'b1,8'h72,4'd2,2'd1,4'd0}; // BSIG0
                32'h3fa82989: decode_info={1'b1,8'h73,4'd2,2'd1,4'd0}; // BSIG1
                32'ha8367d31: decode_info={1'b1,8'h74,4'd2,2'd1,4'd0}; // SSIG0
                32'ha7367b9e: decode_info={1'b1,8'h75,4'd2,2'd1,4'd0}; // SSIG1
                32'hc2d2e393: decode_info={1'b1,8'h76,4'd0,2'd1,4'd0}; // SHAROUND
                32'hb0b2f99a: decode_info={1'b1,8'h77,4'd2,2'd1,4'd0}; // SHA256
                32'hb65afe44: decode_info={1'b1,8'h78,4'd2,2'd1,4'd0}; // DSHA256
                32'h22f949c3: decode_info={1'b1,8'h79,4'd2,2'd1,4'd0}; // HASHCMP
                32'ha563fc0e: decode_info={1'b1,8'h7a,4'd1,2'd1,4'd0}; // INCNONCE
                32'h314e4d5f: decode_info={1'b1,8'h42,4'd6,2'd2,4'd0}; // CAL
                32'hbf2bc878: decode_info={1'b1,8'h52,4'd8,2'd1,4'd0}; // LOD
                32'h0525e8b0: decode_info={1'b1,8'h55,4'd8,2'd1,4'd0}; // STR
                32'h8bb69fae: decode_info={1'b1,8'h2f,4'd2,2'd1,4'd0}; // RSH
                32'h02b3f7a7: decode_info={1'b1,8'h41,4'd7,2'd2,4'd0}; // BR.EQ
                32'h0ecfe108: decode_info={1'b1,8'h41,4'd7,2'd2,4'd1}; // BR.NE
                32'heb834b26: decode_info={1'b1,8'h41,4'd7,2'd2,4'd2}; // BR.C
                32'h14cfea7a: decode_info={1'b1,8'h41,4'd7,2'd2,4'd3}; // BR.NC
                32'h33ca0b19: decode_info={1'b1,8'h41,4'd7,2'd2,4'd4}; // BR.LT
                32'h42ca22b6: decode_info={1'b1,8'h41,4'd7,2'd2,4'd5}; // BR.LE
                32'h31b8bed2: decode_info={1'b1,8'h41,4'd7,2'd2,4'd6}; // BR.GT
                32'h42b8d995: decode_info={1'b1,8'h41,4'd7,2'd2,4'd7}; // BR.GE
                32'ha03faf5d: decode_info={1'b1,8'h41,4'd7,2'd2,4'd8}; // BR.NEG
                32'hbcf1dc95: decode_info={1'b1,8'h41,4'd7,2'd2,4'd9}; // BR.POS
                32'h24af496d: decode_info={1'b1,8'h41,4'd7,2'd2,4'd10}; // BR.VALID
                32'hc08f7079: decode_info={1'b1,8'h41,4'd7,2'd2,4'd11}; // BR.NVALID
                32'h1cba7f27: decode_info={1'b1,8'h1a,4'd5,2'd2,4'd0}; // ADDI
                32'h72754783: decode_info={1'b1,8'h1a,4'd5,2'd2,4'd0}; // ADI
                32'h8876b334: decode_info={1'b1,8'h1b,4'd5,2'd2,4'd0}; // SUBI
                32'h733e781d: decode_info={1'b1,8'h2c,4'd5,2'd2,4'd0}; // ANDI
                32'he8f81737: decode_info={1'b1,8'h2d,4'd5,2'd2,4'd0}; // ORI
                32'he2bb1935: decode_info={1'b1,8'h2e,4'd5,2'd2,4'd0}; // XORI
                32'hed3c0f27: decode_info={1'b1,8'h03,4'd5,2'd2,4'd0}; // LI32
                32'h8f7d474d: decode_info={1'b1,8'h2f,4'd2,2'd1,4'd0}; // RSH1
                32'h039c6907: decode_info={1'b1,8'h41,4'd11,2'd2,4'd0}; // BRH
                32'h04837281: decode_info={1'b1,8'h41,4'd7,2'd2,4'd0}; // BR.Z
                32'hb7a4746f: decode_info={1'b1,8'h41,4'd7,2'd2,4'd0}; // BR.ZERO
                32'hfdcfc645: decode_info={1'b1,8'h41,4'd7,2'd2,4'd1}; // BR.NZ
                32'he6d3d6c4: decode_info={1'b1,8'h41,4'd7,2'd2,4'd1}; // BR.NOTZERO
                32'h011f05d4: decode_info={1'b1,8'h41,4'd7,2'd2,4'd2}; // BR.CARRY
                32'h70bf47e5: decode_info={1'b1,8'h41,4'd7,2'd2,4'd3}; // BR.NOTCARRY
                32'h940769dd: decode_info={1'b1,8'h05,4'd12,2'd1,4'd0}; // LDIS
                32'had96a39c: decode_info={1'b1,8'h1c,4'd12,2'd1,4'd0}; // ADDIS
                32'h39dc6b25: decode_info={1'b1,8'h1d,4'd12,2'd1,4'd0}; // SUBIS
                32'hb95762ca: decode_info={1'b1,8'h32,4'd12,2'd1,4'd0}; // ANDIS
                32'h228cd26c: decode_info={1'b1,8'h33,4'd12,2'd1,4'd0}; // ORIS
                32'h5288fb92: decode_info={1'b1,8'h34,4'd12,2'd1,4'd0}; // XORIS
                32'hdc6fd7c9: decode_info={1'b1,8'h46,4'd13,2'd1,4'd0}; // JMPS
                32'hc6fe60ce: decode_info={1'b1,8'h48,4'd13,2'd1,4'd0}; // CALLS
                32'hec9c44d2: decode_info={1'b1,8'h47,4'd15,2'd1,4'd0}; // BRS
                32'h760347b6: decode_info={1'b1,8'h47,4'd14,2'd1,4'd0}; // BRS.EQ
                32'hb0f0beaa: decode_info={1'b1,8'h47,4'd14,2'd1,4'd0}; // BRS.Z
                32'h3a3f48f6: decode_info={1'b1,8'h47,4'd14,2'd1,4'd0}; // BRS.ZERO
                32'h3a1a4291: decode_info={1'b1,8'h47,4'd14,2'd1,4'd1}; // BRS.NE
                32'h431a50bc: decode_info={1'b1,8'h47,4'd14,2'd1,4'd1}; // BRS.NZ
                32'h15017063: decode_info={1'b1,8'h47,4'd14,2'd1,4'd1}; // BRS.NOTZERO
                32'hb9f0ccd5: decode_info={1'b1,8'h47,4'd14,2'd1,4'd2}; // BRS.C
                32'hb6ffeb63: decode_info={1'b1,8'h47,4'd14,2'd1,4'd2}; // BRS.CARRY
                32'h3c1a45b7: decode_info={1'b1,8'h47,4'd14,2'd1,4'd3}; // BRS.NC
                32'h1f36b790: decode_info={1'b1,8'h47,4'd14,2'd1,4'd3}; // BRS.NOTCARRY
                32'h8514a874: decode_info={1'b1,8'h47,4'd14,2'd1,4'd4}; // BRS.LT
                32'h761490d7: decode_info={1'b1,8'h47,4'd14,2'd1,4'd5}; // BRS.LE
                32'h47090de7: decode_info={1'b1,8'h47,4'd14,2'd1,4'd6}; // BRS.GT
                32'h3608f324: decode_info={1'b1,8'h47,4'd14,2'd1,4'd7}; // BRS.GE
                32'h4d5736e2: decode_info={1'b1,8'h47,4'd14,2'd1,4'd8}; // BRS.NEG
                32'hec379bfe: decode_info={1'b1,8'h47,4'd14,2'd1,4'd9}; // BRS.POS
                32'hf3f8b366: decode_info={1'b1,8'h47,4'd14,2'd1,4'd10}; // BRS.VALID
                32'h94f17680: decode_info={1'b1,8'h47,4'd14,2'd1,4'd11}; // BRS.NVALID
                default: decode_info=19'd0;
            endcase
        end
    endfunction

    function automatic [3:0] condition_code(input [31:0] h);
        case(h)
            32'h23cc1903:condition_code=4'd0;
            32'hdf0c214d:condition_code=4'd0;
            32'h9051b4a3:condition_code=4'd0;
            32'h37e67bfc:condition_code=4'd1;
            32'h2ee66dd1:condition_code=4'd1;
            32'h425c6d78:condition_code=4'd1;
            32'hc60bf9f2:condition_code=4'd2;
            32'h1a5a0fd0:condition_code=4'd2;
            32'h35e678d6:condition_code=4'd3;
            32'ha37491e1:condition_code=4'd3;
            32'h7ce26b6d:condition_code=4'd4;
            32'h6be250aa:condition_code=4'd5;
            32'h6ad105f6:condition_code=4'd6;
            32'h5bd0ee59:condition_code=4'd7;
            32'hbad4c761:condition_code=4'd8;
            32'h98e880e9:condition_code=4'd9;
            32'he6319411:condition_code=4'd10;
            32'h82daa9bd:condition_code=4'd11;
            default:condition_code=4'hf;
        endcase
    endfunction

    function automatic [31:0] enc_header(
        input [7:0] op,input [3:0] rd,input [3:0] ra,
        input [3:0] rb,input [11:0] imm
    );
        enc_header={op,rd,ra,rb,imm};
    endfunction

    // Both storage implementations resolve the token at ST_FINALIZE.
    // Duplicate names are rejected across the two namespaces, including
    // labels and definitions declared together on one source line.
    wire [31:0] lookup_hash=(state==ST_FINALIZE) ? hash_work : 32'd0;
    wire [31:0] token_syscall=syscall_value(lookup_hash);
    wire label_token=line_token_count==0 && (token_chars[0]=="." || token_last_char==":");
    wire [3:0] branch_condition=condition_code(first_argument);

    wire [9:0] symbol_count = {1'b0,label_count}+{1'b0,def_count};
    wire label_full = label_count>=MAX_SYMBOLS || symbol_count>=256;
    wire definition_full = def_count>=MAX_SYMBOLS || symbol_count+line_has_label>=256;
    wire label_error=line_has_label && (label_full || label_reserved);
    wire definition_error=arg_count!=2 || definition_full ||
                          definition_reserved || !operand_exists || operand_is_label;
    wire insert_line=!rst && state==ST_PROCESS_LINE && !pass_two && !label_error;
    wire insert_label=insert_line && line_has_label;
    wire insert_definition=insert_line && slots_used!=0 && line_is_define && !definition_error;

`ifdef SHAMA_PRIVATE_ASM_TABLE
    // Rows 0..127 are labels and 128..255 are definitions. Each half is an
    // independent open-addressed set. The low seven hash bits choose the
    // starting row only. Every hit requires the complete original hash.
    // No entry is deleted during a request, so an empty row terminates that
    // half's search. A full half stops after wrapping to its start.
    logic [2*MAX_SYMBOLS-1:0] table_live;
    logic [6:0] label_slot,definition_slot;
    logic [1:0] probing; // bit 0 labels, bit 1 definitions
    logic second_write;
    logic table_pending=1'b0;
    wire definition_name=line_is_define && slots_used==1;
    wire definition_value=line_is_define && slots_used==2;
    wire [63:0] definition_word={operand_value,first_argument};

    // A register-looking name is legal as an immediate. Bypass the table by
    // operand position, never just because a token was parsed as a register.
    logic immediate_slot;
    always_comb begin
        case(dec[9:6])
            FMT_J32,FMT_J24,FMT_BR32,FMT_BR20,FMT_SYS:
                immediate_slot=slots_used==1;
            FMT_RI32,FMT_RI20,FMT_BRCOND,FMT_BRSCOND,FMT_RSYS:
                immediate_slot=slots_used==2;
            FMT_MEM:immediate_slot=slots_used==3;
            default:immediate_slot=0;
        endcase
    end
    wire needs_symbol=token_syscall==32'hffffffff &&
        (pass_two ? (!line_is_define && dec[18] && immediate_slot && !current_token_is_number) :
                    (label_token || ((definition_name || definition_value) && !current_token_is_number)));

    // A DEFINE value may refer to an earlier definition, never a label.
    // Names and instruction immediates have to check both namespaces.
    wire [1:0] first_sets={def_count!=0, label_count!=0 && (pass_two || !definition_value)};
    wire [6:0] probe_index=table_row_address[6:0];
    wire probe_definition=table_row_address[7];
    wire occupied=table_live[table_row_address];
    wire symbol_hit=(|probing) && occupied && table_selected_word[31:0]==hash_work;
    wire label_hit=symbol_hit && !probe_definition;
    wire [31:0] symbol_value=symbol_hit ? table_selected_word[63:32] : 32'd0;
    wire token_reserved=symbol_hit || token_syscall!=32'hffffffff;
    wire [6:0] next_index=probe_index+1'b1;
    wire exhausted=!occupied || next_index==hash_work[6:0];
    wire [1:0] next_sets=exhausted ? (probing & (probe_definition ? 2'b01 : 2'b10)) : probing;

    // Register the entire write window. Reset inhibits the physical gate
    // immediately without moving the row or data during a pending write.
    // The first access always stages new pins before they are consumed.
    WRITE_GUARD table_gate(.A(table_pending), .B(rst), .Y(table_write_commit));
    integer slot;
    always_ff @(posedge clk) begin
        table_pending<=!rst && state==ST_TABLE_SETUP;
        if(rst || state==ST_IDLE)
            table_live<='0;
        else if(state==ST_TABLE_WRITE)
            for(slot=0;slot<2*MAX_SYMBOLS;slot=slot+1)
                if(table_row_address==slot) table_live[slot]<=1'b1;

        // Remember each declaration's own first vacancy while probing the
        // other half for a duplicate. Same-line declarations need both slots.
        if(state==ST_FINALIZE && !pass_two) begin
            if(label_token && (!probing || (!probe_definition && !occupied)))
                label_slot<=probing ? probe_index : hash_work[6:0];
            if(definition_name && (!probing || (probe_definition && !occupied)))
                definition_slot<=probing ? probe_index : hash_work[6:0];
        end
    end
`else
    // The parallel implementation masks uninitialized and stale rows by count.
    wire [MAX_SYMBOLS-1:0] label_hits,def_hits;
    wire [31:0] symbol_tree [1:2*MAX_SYMBOLS-1];
    wire label_hit=|label_hits;
    wire token_reserved=label_hit || (|def_hits) || token_syscall!=32'hffffffff;
    wire [31:0] symbol_value=symbol_tree[1];

    genvar row;
    generate
        for(row=0;row<MAX_SYMBOLS;row=row+1) begin: symbols
            logic [31:0] label_hash,def_hash,def_value;
            logic [PC_BITS-1:0] label_value;
            assign label_hits[row]=row<label_count && label_hash==lookup_hash;
            assign def_hits[row]=row<def_count && def_hash==lookup_hash;
            assign symbol_tree[MAX_SYMBOLS+row]=
                (label_hits[row] ? {{(32-PC_BITS){1'b0}},label_value} : 32'd0) |
                (def_hits[row] ? def_value : 32'd0);

            // Each row shares one write enable across its hash and value.
            always_ff @(posedge clk) begin
                if(insert_label && label_count==row) begin
                    label_hash<=label_name;
                    label_value<=pc_words;
                end
                if(insert_definition && def_count==row) begin
                    def_hash<=first_argument;
                    def_value<=operand_value;
                end
            end
        end

        // Balanced one-hot readout in place of a serial priority chain.
        for(row=1;row<MAX_SYMBOLS;row=row+1) begin: reduce_symbols
            assign symbol_tree[row]=symbol_tree[2*row] | symbol_tree[2*row+1];
        end
    endgenerate
`endif

    always_comb begin
        req_ready=(state==ST_DONE || state==ST_ERROR);
        // Failure returns no executable and a stable packed line/code diagnostic.
        req_ret=error_code ? {error_line[23:0],error_code[7:0],32'd0} : {32'd0,out_bytes};

        dma_valid=0;
        dma_we=0;
        dma_flash=0;
        dma_addr=0;
        dma_wdata=0;
        dma_wstrb=4'b1111;

        selected_byte=0;

        if((state==ST_READ || state==ST_SKIP_COMMENT || state==ST_SLASH) && scan_pos<src_len) begin
            dma_valid=1;
            dma_flash=source_flash;
            dma_addr=(src_ptr+scan_pos)&32'hfffffffc;
            case((src_ptr+scan_pos)&3)
                0:selected_byte=dma_rdata[7:0];
                1:selected_byte=dma_rdata[15:8];
                2:selected_byte=dma_rdata[23:16];
                default:selected_byte=dma_rdata[31:24];
            endcase
        end else if(state==ST_WRITE0) begin
            dma_valid=1;
            dma_we=1;
            dma_addr=dst_ptr+out_bytes;
            dma_wdata=emit0;
        end else if(state==ST_WRITE1) begin
            dma_valid=1;
            dma_we=1;
            dma_addr=dst_ptr+out_bytes+4;
            dma_wdata=operand_value;
        end
    end

    always_ff @(posedge clk) begin
        if(rst) begin
            state<=ST_IDLE;
`ifdef SHAMA_PRIVATE_ASM_TABLE
            probing<=0;second_write<=0;
`endif
            source_flash<=0;src_ptr<=0;src_len<=0;dst_ptr<=0;dst_capacity<=0;
            scan_pos<=0;out_bytes<=0;pc_words<=0;
            error_code<=0;error_line<=0;
            pass_two<=0;line_no<=0;end_after_line<=0;
            token_active<=0;token_length<=0;hash_work<=FNV_OFFSET;after_token<=0;
            token_quote<=0;token_last_char<=0;token_quote_closed<=0;token_escape<=0;
            number_candidate<=0;number_negative<=0;number_invalid<=0;number_has_digit<=0;
            number_allow_prefix<=0;number_after_sign<=0;number_base<=0;number_value<=0;
            line_token_count<=0;
            label_count<=0;def_count<=0;
            emit0<=0;dec<=0;
            line_has_label<=0;line_is_define<=0;
            label_name<=0;first_argument<=0;
            label_reserved<=0;definition_reserved<=0;
            r1<=0;r2<=0;r3<=0;r4<=0;
            valid_r1<=0;valid_r2<=0;valid_r3<=0;valid_r4<=0;
            operand_exists<=0;operand_is_label<=0;operand_value<=0;
            for(i=0;i<TOKEN_STORAGE_CHARS;i=i+1)
                token_chars[i]<=0;
        end else begin
            if((state==ST_DONE || state==ST_ERROR) && !req_valid)
                state<=ST_IDLE;

            case(state)
                ST_IDLE: if(req_valid) begin
                    source_flash<=request_flash;src_ptr<=request_src;
                    src_len<=req_args[63:32];
                    dst_ptr<=req_args[95:64];
                    dst_capacity<=req_args[127:96];

                    scan_pos<=0;
                    out_bytes<=0;
                    pc_words<=0;
                    error_code<=0;
                    error_line<=0;
                    pass_two<=0;
                    line_no<=0;
                    end_after_line<=0;
                    token_active<=0;
                    token_length<=0;
                    token_quote<=0;token_quote_closed<=0;token_escape<=0;
                    hash_work<=FNV_OFFSET;
                    line_token_count<=0;
                    line_has_label<=0;
                    label_count<=0;
                    def_count<=0;

                    if(req_args[63:32]==0 || req_args[63:32]>MAX_SOURCE ||
                       request_src>=source_limit || req_args[63:32]>source_limit-request_src ||
                       req_args[95:64]>=`SHAMA_RAM_BYTES || req_args[127:96]>`SHAMA_RAM_BYTES-req_args[95:64] ||
                       req_args[65:64]!=0 || req_args[127:96]<4 ||
                       (!request_flash && req_args[31:0]<req_args[95:64]+req_args[127:96] &&
                        req_args[95:64]<req_args[31:0]+req_args[63:32])) begin
                        error_code<=1;
                        error_line<=1;
                        state<=ST_ERROR;
                    end else
                        state<=ST_SCAN;
                end

                ST_SCAN: begin
                    if(scan_pos>=src_len) begin
                        end_after_line<=1;
                        if(token_active) begin
                            after_token<=1;
                            state<=ST_FINALIZE;
                        end else
                            state<=ST_PROCESS_LINE;
                    end else
                        state<=ST_READ;
                end

                ST_READ: if(dma_ready) begin
                    if(token_quote!=0 && !token_quote_closed) begin
                        scan_pos<=scan_pos+1'b1;
                        if(selected_byte==8'h0a || token_length>=MAX_TOKEN_CHARS) begin
                            error_code<=2;error_line<=line_no+1'b1;state<=ST_ERROR;
                        end else begin
                            for(i=1;i<TOKEN_STORAGE_CHARS;i=i+1)
                                if(token_length==i) token_chars[i]<=selected_byte;
                            token_last_char<=selected_byte;
                            token_length<=token_length+1'b1;
                            hash_work<=hash_next;
                            if(token_escape) token_escape<=0;
                            else if(selected_byte==8'h5c) token_escape<=1;
                            else if(selected_byte==token_quote) token_quote_closed<=1;
                            state<=ST_SCAN;
                        end
                    end else if(selected_byte==8'h0a) begin
                        scan_pos<=scan_pos+1'b1;
                        end_after_line<=0;
                        if(token_active) begin
                            after_token<=1;
                            state<=ST_FINALIZE;
                        end else
                            state<=ST_PROCESS_LINE;
                    end else if(selected_byte=="/") begin
                        scan_pos<=scan_pos+1'b1;
                        state<=ST_SLASH;
                    end else if(selected_byte==";") begin
                        scan_pos<=scan_pos+1'b1;
                        if(token_active) begin
                            after_token<=2;
                            state<=ST_FINALIZE;
                        end else
                            state<=ST_SKIP_COMMENT;
                    end else if(is_space(selected_byte)) begin
                        scan_pos<=scan_pos+1'b1;
                        if(token_active) begin
                            after_token<=0;
                            state<=ST_FINALIZE;
                        end else
                            state<=ST_SCAN;
                    end else begin
                        scan_pos<=scan_pos+1'b1;
                        if(!token_active) begin
                            token_active<=1;
                            token_length<=1;
                            token_chars[0]<=selected_byte;
                            token_last_char<=selected_byte;
                            number_candidate<=is_digit(selected_byte) || selected_byte=="-" || selected_byte=="+";
                            number_negative<=selected_byte=="-";
                            number_invalid<=0;
                            number_has_digit<=is_digit(selected_byte);
                            number_allow_prefix<=selected_byte=="0";
                            number_after_sign<=selected_byte=="-" || selected_byte=="+";
                            number_base<=0;
                            number_value<=is_digit(selected_byte) ? selected_byte-"0" : 0;
                            token_quote<=((selected_byte==8'h27 || selected_byte==8'h22)?selected_byte:0);
                            token_quote_closed<=0;token_escape<=0;
                            hash_work<=hash_next;
                            state<=ST_SCAN;
                        end else if(token_length>=MAX_TOKEN_CHARS) begin
                            error_code<=2;
                            error_line<=line_no+1'b1;
                            state<=ST_ERROR;
                        end else begin
                            for(i=1;i<TOKEN_STORAGE_CHARS;i=i+1)
                                if(token_length==i) token_chars[i]<=selected_byte;
                            token_last_char<=selected_byte;
                            token_length<=token_length+1'b1;
                            if(number_candidate) begin
                                number_after_sign<=0;
                                if(number_allow_prefix && (up(selected_byte)=="X" || up(selected_byte)=="B")) begin
                                    number_base<=(up(selected_byte)=="X")?1:2;
                                    number_has_digit<=0;
                                    number_allow_prefix<=0;
                                end else begin
                                    number_value<=number_step[31:0];
                                    number_invalid<=number_invalid || number_bad_digit || |number_step[35:32];
                                    number_has_digit<=1;
                                    number_allow_prefix<=number_after_sign && selected_byte=="0";
                                end
                            end
                            // A trailing colon marks a label and is not part of its name.
                            if(selected_byte!=":") hash_work<=hash_next;
                            state<=ST_SCAN;
                        end
                    end
                end

                ST_SLASH: begin
                    if(scan_pos>=src_len) begin error_code<=2;error_line<=line_no+1'b1;state<=ST_ERROR;end
                    else if(dma_ready) begin
                        if(selected_byte!="/") begin error_code<=2;error_line<=line_no+1'b1;state<=ST_ERROR;end
                        else begin
                            scan_pos<=scan_pos+1'b1;
                            if(token_active) begin after_token<=2;state<=ST_FINALIZE;end
                            else state<=ST_SKIP_COMMENT;
                        end
                    end
                end
                ST_SKIP_COMMENT: begin
                    if(scan_pos>=src_len) begin
                        end_after_line<=1;
                        state<=ST_PROCESS_LINE;
                    end else if(dma_ready) begin
                        if(selected_byte==8'h0a) begin
                            scan_pos<=scan_pos+1'b1;
                            end_after_line<=0;
                            state<=ST_PROCESS_LINE;
                        end else begin
                            scan_pos<=scan_pos+1'b1;
                        end
                    end
                end

                ST_FINALIZE: begin
                    if(line_token_count>=MAX_LINE_TOKENS || current_token_bad ||
                       (token_quote!=0 && !token_quote_closed)) begin
                        error_code<=2;
                        error_line<=line_no+1'b1;
                        state<=ST_ERROR;
`ifdef SHAMA_PRIVATE_ASM_TABLE
                    end else if(!probing && needs_symbol && (|first_sets)) begin
                        // Hold the token and scanner still. Each registered
                        // address gets a complete cycle before the next test.
                        probing<=first_sets;
                        table_row_address<={!first_sets[0],hash_work[6:0]};
                    end else if((|probing) && !symbol_hit && (|next_sets)) begin
                        probing<=next_sets;
                        // Interleave matching indices in the two halves, so
                        // a full table cannot delay a hit in the other one.
                        if(!probe_definition && next_sets[1])
                            table_row_address<={1'b1,probe_index};
                        else
                            table_row_address<={!next_sets[0],next_index};
`endif
                    end else begin
`ifdef SHAMA_PRIVATE_ASM_TABLE
                        probing<=0;
`endif
                        if(label_token) begin
                            line_has_label<=1;
                            label_name<=hash_work;
                            label_reserved<=token_reserved;
                        end else begin
                            case(slots_used)
                                0:begin
                                    dec<=decode_info(hash_work);
                                    line_is_define<=hash_work==HASH_DEFINE;
                                end
                                1:begin
                                    first_argument<=hash_work;
                                    definition_reserved<=current_token_is_number || token_reserved ||
                                                         (line_has_label && hash_work==label_name);
                                    r1<=current_token_reg;valid_r1<=current_token_is_reg;
                                end
                                2:begin r2<=current_token_reg;valid_r2<=current_token_is_reg;end
                                3:begin r3<=current_token_reg;valid_r3<=current_token_is_reg;end
                                4:begin r4<=current_token_reg;valid_r4<=current_token_is_reg;end
                                default:begin end
                            endcase
                        end

                        // Every immediate and DEFINE value is the last token.
                        // Exact arity checks below reject missing/extra tokens.
                        // DEFINE may alias other constants but never labels.
                        operand_exists<=current_token_is_number || token_reserved;
                        operand_is_label<=!current_token_is_number && label_hit;
                        if(current_token_is_number) operand_value<=current_token_number;
                        else if(token_syscall!=32'hffffffff) operand_value<=token_syscall;
                        else operand_value<=symbol_value;
                        line_token_count<=line_token_count+1'b1;

                        token_active<=0;
                        token_length<=0;
                        token_quote<=0;token_quote_closed<=0;token_escape<=0;
                        hash_work<=FNV_OFFSET;

                        case(after_token)
                            0:state<=ST_SCAN;
                            1:state<=ST_PROCESS_LINE;
                            default:state<=ST_SKIP_COMMENT;
                        endcase
                    end
                end

                ST_PROCESS_LINE: begin
                    if(insert_label) label_count<=label_count+1'b1;
                    if(insert_definition) def_count<=def_count+1'b1;

                    if(!pass_two && label_error) begin
                        error_code<=3;
                        error_line<=line_no+1'b1;
                        state<=ST_ERROR;
                    end else if(slots_used==0) begin
                        state<=ST_LINE_DONE;
                    end else if(line_is_define) begin
                        if(!pass_two && definition_error) begin
                            error_code<=4;
                            error_line<=line_no+1'b1;
                            state<=ST_ERROR;
                        end else
                            state<=ST_LINE_DONE;
                    end else if(!dec[18]) begin
                        error_code<=5;
                        error_line<=line_no+1'b1;
                        state<=ST_ERROR;
                    end else if(!pass_two) begin
                        pc_words<=pc_words+dec[5:4];
                        state<=ST_LINE_DONE;
                    end else begin
                        case(dec[9:6])
                            FMT_NONE: begin
                                args_valid=arg_count==0;
                                emit0<=enc_header(dec[17:10],0,0,0,0);
                            end
                            FMT_R: begin
                                args_valid=arg_count==1 && valid_r1;
                                emit0<=enc_header(dec[17:10],r1,0,0,0);
                            end
                            FMT_RR: begin
                                args_valid=arg_count==2 && valid_r1 && valid_r2;
                                emit0<=enc_header(dec[17:10],r1,r2,0,0);
                            end
                            FMT_RRR: begin
                                args_valid=arg_count==3 && valid_r1 && valid_r2 && valid_r3;
                                emit0<=enc_header(dec[17:10],r1,r2,r3,0);
                            end
                            FMT_RRRR: begin
                                args_valid=arg_count==4 && valid_r1 && valid_r2 && valid_r3 && valid_r4;
                                emit0<=enc_header(dec[17:10],r1,r2,r3,{8'd0,r4});
                            end
                            FMT_RI32,FMT_RI20: begin
                                args_valid=arg_count==2 && valid_r1 && operand_exists;
                                emit0<=enc_header(dec[17:10],r1,0,0,0);
                                if(dec[9:6]==FMT_RI20) begin
                                    args_valid=args_valid &&
                                        operand_value=={{12{operand_value[19]}},operand_value[19:0]};
                                    emit0<={dec[17:10],r1,operand_value[19:0]};
                                end
                            end
                            FMT_J32,FMT_J24: begin
                                args_valid=arg_count==1 && operand_exists;
                                emit0<=enc_header(dec[17:10],0,0,0,0);
                                if(dec[9:6]==FMT_J24) begin
                                    args_valid=args_valid && operand_value<=32'h00ffffff;
                                    emit0<={dec[17:10],operand_value[23:0]};
                                end
                            end
                            FMT_BR32,FMT_BR20: begin
                                args_valid=arg_count==1 && operand_exists;
                                emit0<=enc_header(dec[17:10],dec[3:0],0,0,0);
                                if(dec[9:6]==FMT_BR20) begin
                                    args_valid=args_valid && operand_value<=32'h000fffff;
                                    emit0<={dec[17:10],dec[3:0],operand_value[19:0]};
                                end
                            end
                            FMT_BRCOND,FMT_BRSCOND: begin
                                args_valid=arg_count==2 &&
                                           branch_condition!=4'hf && operand_exists;
                                emit0<=enc_header(dec[17:10],branch_condition,0,0,0);
                                if(dec[9:6]==FMT_BRSCOND) begin
                                    args_valid=args_valid && operand_value<=32'h000fffff;
                                    emit0<={dec[17:10],branch_condition,operand_value[19:0]};
                                end
                            end
                            FMT_MEM: begin
                                args_valid=arg_count==3 && valid_r1 && valid_r2 && operand_exists &&
                                           ($signed(operand_value)>=-2048 && $signed(operand_value)<=2047);
                                if(dec[17:10]>=8'h53 && dec[17:10]<=8'h55)
                                    emit0<=enc_header(dec[17:10],0,r1,r2,operand_value[11:0]);
                                else
                                    emit0<=enc_header(dec[17:10],r1,r2,0,operand_value[11:0]);
                            end
                            FMT_SYS: begin
                                args_valid=arg_count==1 && operand_exists && operand_value<=4095;
                                emit0<=enc_header(dec[17:10],0,0,0,operand_value[11:0]);
                            end
                            FMT_RSYS: begin
                                args_valid=arg_count==2 && valid_r1 && operand_exists && operand_value<=4095;
                                emit0<=enc_header(dec[17:10],r1,0,0,operand_value[11:0]);
                            end
                            default:args_valid=0;
                        endcase

                        if(!args_valid) begin
                            error_code<=6;
                            error_line<=line_no+1'b1;
                            state<=ST_ERROR;
                        end else if(out_bytes+(emit_two?8:4)>dst_capacity) begin
                            error_code<=7;
                            error_line<=line_no+1'b1;
                            state<=ST_ERROR;
                        end else
                            state<=ST_WRITE0;
                    end
`ifdef SHAMA_PRIVATE_ASM_TABLE
                    // Only successful pass-one lines write storage. Capture
                    // a label's PC before a same-line instruction advances it.
                    if((insert_label || insert_definition) &&
                       (slots_used==0 || (line_is_define ? !definition_error : dec[18]))) begin
                        second_write<=insert_label && insert_definition;
                        table_row_address<=insert_label ? {1'b0,label_slot} : {1'b1,definition_slot};
                        table_write_data<=insert_label ?
                            {{(32-PC_BITS){1'b0}},pc_words,label_name} : definition_word;
                        state<=ST_TABLE_SETUP;
                    end
`endif
                end

`ifdef SHAMA_PRIVATE_ASM_TABLE
                ST_TABLE_SETUP:state<=ST_TABLE_WRITE;
                ST_TABLE_WRITE:state<=ST_TABLE_HOLD;
                ST_TABLE_HOLD:begin
                    // Both banks have now had one full cycle to relock.
                    if(second_write) begin
                        second_write<=0;
                        table_row_address<={1'b1,definition_slot};
                        table_write_data<=definition_word;
                        state<=ST_TABLE_SETUP;
                    end else
                        state<=ST_LINE_DONE;
                end
`endif

                ST_WRITE0: if(dma_ready) begin
                    if(emit_two)
                        state<=ST_WRITE1;
                    else begin
                        out_bytes<=out_bytes+4;
                        state<=ST_LINE_DONE;
                    end
                end

                ST_WRITE1: if(dma_ready) begin
                    out_bytes<=out_bytes+8;
                    state<=ST_LINE_DONE;
                end

                ST_LINE_DONE: begin
                    line_token_count<=0;
                    line_has_label<=0;
                    token_active<=0;
                    token_length<=0;
                    token_quote<=0;token_quote_closed<=0;token_escape<=0;
                    hash_work<=FNV_OFFSET;

                    if(end_after_line) begin
                        end_after_line<=0;
                        if(!pass_two) begin
                            pass_two<=1;
                            scan_pos<=0;
                            line_no<=0;
                            pc_words<=0;
                            out_bytes<=0;
                            state<=ST_SCAN;
                        end else
                            state<=ST_DONE;
                    end else begin
                        line_no<=line_no+1'b1;
                        state<=ST_SCAN;
                    end
                end

                ST_DONE: begin end
                ST_ERROR: begin end
                default:state<=ST_IDLE;
            endcase
        end
    end
endmodule
